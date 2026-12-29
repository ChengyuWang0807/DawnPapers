"""每个资料库一次出刊。SQLite 保存进度，操作系统文件锁用来识别活着的进程。"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import Thread
from time import monotonic, monotonic_ns
from uuid import uuid4

from . import reading, store
from .service import SetupError, STORAGE_ERRORS

BEIJING = timezone(timedelta(hours=8))
_PRIVATE = {"epoch", "runner", "topic", "settings_version", "automatic_key", "resume_items", "resume_order",
            "kind", "stage_ms", "finished_at", "incomplete"}
_TIMED_STAGES = ("collect", "select", "verify", "write")
_FAILURE_STAGES = ("library", "collect", "select", "verify", "write", "save", "export", "interrupted")
STOPPED = {"done", "cancelled", "failed"}


def now():
    return datetime.now(BEIJING)


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)).fetchone()


def _load(db, key=None, *, day=None):
    if not _table(db, "jobs"):
        return None
    if key is not None:
        row = db.execute("SELECT body FROM jobs WHERE id=?", (key,)).fetchone()
    elif day:
        row = db.execute("SELECT body FROM jobs WHERE day=? ORDER BY seq DESC LIMIT 1", (day,)).fetchone()
    else:
        row = db.execute("SELECT body FROM jobs ORDER BY seq DESC LIMIT 1").fetchone()
    return json.loads(row[0]) if row else None


def _check_failure_stage(job):
    if job["status"] not in ("failed", "retry_wait") or job.get("failure_stage") not in _FAILURE_STAGES:
        job.pop("failure_stage", None)


def _save(db, job, clock):
    _check_failure_stage(job)
    job["updated_at"] = clock().isoformat(timespec="seconds")
    if job["status"] in STOPPED:
        # 中断恢复时无法确定实际结束时刻，保留显式的未知值。
        job.setdefault("finished_at", job["updated_at"])
    else:
        job.pop("finished_at", None)
    db.execute("INSERT INTO jobs(id,day,body) VALUES(?,?,?) "
               "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
               (job["job_id"], job["day"], _json(job)))


def _lease(directory, *, create=False):
    """锁归工作线程所有。电脑休眠不失锁，退出进程自动释放，不凭上次心跳猜测。"""
    root = directory / "work"
    path = root / "running.lock"
    if not create and not path.exists():
        return None
    if create:
        root.mkdir(exist_ok=True)
    reading._check_directory(root)
    if not path.exists() and create:
        try:
            path.touch(exist_ok=False)
        except FileExistsError:
            pass
    info = store._check_file(path)
    handle = path.open("r+b")
    try:
        if not os.path.samestat(info, os.fstat(handle.fileno())):
            raise ValueError("任务锁已变化。")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        handle.close()
        return False
    except BaseException:
        handle.close()
        raise
    return handle


def _recover(job, directory, epoch):
    if not job or job["status"] != "running":
        return False
    if job["epoch"] != epoch:
        job.update(status="cancelled", stage="已停止", incomplete=True, finished_at=None,
                   reason="资料库已切换，已保存的内容仍可阅读。")
        return True
    handle = _lease(directory)
    if handle is False:
        return False
    if handle is not None:
        handle.close()
    job.update(status="failed", stage="任务中断", failure_stage="interrupted", incomplete=True, finished_at=None,
               reason="上次进程已退出，可重试补齐未完成的部分。")
    return True


def _validate(body, controls=False):
    fields = {"library_epoch", "request_id"}
    if not controls:
        fields |= {"action", "day", "revision"}
    if (not isinstance(body, dict) or set(body) != fields
            or not isinstance(body.get("library_epoch"), str) or not body["library_epoch"].strip()
            or not isinstance(body.get("request_id"), str) or not body["request_id"].strip()
            or len(body["request_id"]) > 160):
        raise SetupError("invalid_input")
    if not controls and (body["action"] not in ("append", "generate")
                         or type(body["revision"]) is not int or body["revision"] < 0
                         or not reading._valid_day(body["day"])):
        raise SetupError("invalid_input")


class Stopped(Exception):
    """取消或工作权已撤回。外部操作不得再发布结果。"""


class Jobs:
    def __init__(self, service, *, clock=now, worker=None):
        self.service = service
        self.clock = clock
        self.worker = worker

    def today(self):
        return self.clock().date().isoformat()

    @contextmanager
    def library(self, epoch, *, writable=False):
        svc = self.service
        if not svc.config_dir.is_dir():
            raise SetupError("unavailable")
        try:
            with svc.lock, store.write_lock(svc.config_dir):
                loc = svc._active_location(epoch)
                directory = Path(loc["path"])
                with store.open_library(directory, writable=writable) as (db, lib):
                    svc._check_binding(loc, lib.file_id)
                    if loc["library_id"] != lib.library_id:
                        raise SetupError("unavailable")
                    yield db, directory, lib
        except STORAGE_ERRORS as exc:
            raise SetupError("unavailable") from exc

    def bootstrap(self):
        state = self.service.bootstrap()
        if state["state"] == "ready":
            today = self.today()
            with self.library(state["library_epoch"]) as (db, _, lib):
                from . import publication
                if publication.has_draft(db, today):
                    state["prepared_day"] = today
        return state

    def release(self, epoch):
        """仅在读者明确取正文或尝试出刊时，将今天的完整草稿变为已刊。"""
        day = self.today()
        with self.library(epoch) as (db, _, _):
            from . import publication
            if not publication.has_draft(db, day):
                return None
        with self.library(epoch, writable=True) as (db, directory, lib):
            result = publication.promote(db, directory, day, limit=lib.settings["initial_limit"])
            if result.get("skipped"):
                db.execute("CREATE TABLE IF NOT EXISTS draft_warnings(day TEXT PRIMARY KEY, skipped INTEGER)")
                db.execute("INSERT OR REPLACE INTO draft_warnings VALUES(?,?)", (day, result["skipped"]))
                result["notice"] = self._draft_notice(db, day)
        if result["changed"]:
            self.export(epoch, day)
        return result

    @staticmethod
    def _draft_notice(db, day):
        if _table(db, "draft_warnings"):
            row = db.execute("SELECT skipped FROM draft_warnings WHERE day=?", (day,)).fetchone()
            if row:
                return f"本次发布跳过了 {row[0]} 条附件缺失或损坏的预备稿。可点击「更新今日日报」，其他资料不受影响。"

    def export(self, epoch, day):
        from .offline import export_issues
        with self.library(epoch) as (db, directory, lib):
            return export_issues(db, directory, lib.issue_days, day=day)

    def status(self, epoch, key=None):
        today = self.today()
        with self.library(epoch) as (db, directory, lib):
            job = _load(db, key)
            _recover(job, directory, epoch)
            job = self._public(db, job, lib, epoch)
            if key is not None:
                if job is None:
                    raise SetupError("not_found")
                return job
            issue = reading.read_issue(db, directory, today) if today in lib.issue_days else None
            from . import publication
            prepared = publication.draft_count(db, today)
            if job and job["day"] != today and job["status"] not in ("running", "retry_wait"):
                job = _load(db, day=today)
                _recover(job, directory, epoch)
                job = self._public(db, job, lib, epoch)
            from . import timing
            schedule = timing.describe(self, lib.settings, timing.preferences(db))
            result = dict(today=today, revision=issue["revision"] if issue else 0, job=job,
                          prepared=prepared, next_run=schedule["next_run"], schedule_status=schedule["status"])
            if note := self._draft_notice(db, today):
                result["notice"] = note
        return result

    def _public(self, db, job, lib, epoch):
        """重试资格仅用于展示，不回写旧任务。实际重试仍在写锁内重新核对。"""
        if not job:
            return None
        result = {k: v for k, v in job.items() if k not in _PRIVATE}
        if job["status"] in ("retry_wait", "failed", "cancelled"):
            latest = db.execute("SELECT id FROM jobs ORDER BY seq DESC LIMIT 1").fetchone()[0]
            try:
                if job["epoch"] != epoch or job["job_id"] != latest:
                    raise SetupError("operation_conflict")
                self._eligible(job, lib)
            except SetupError:
                result["retryable"] = False
                if job["status"] == "retry_wait":
                    result.update(status="cancelled", stage="等待已结束", reason="任务、日期、设置或当前资料库已变化。")
                    result.pop("next_retry_at", None)
        _check_failure_stage(result)
        return result

    def submit(self, body, *, wait=False, topic="", batch=None, automatic_key="", draft=False, attempt=1):
        _validate(body)
        if not isinstance(topic, str) or len(topic) > 80 or (topic and body["action"] != "append"):
            raise SetupError("invalid_input")
        if topic:
            from .lookup import _queries
            try:
                _queries(topic)
            except ValueError as exc:
                raise SetupError("invalid_input", "请用 80 字以内的公开技术主题词。不要包含网址或私人信息。") from exc
        if batch is not None and (type(batch) is not int or not 1 <= batch <= store.MAX_BATCH_COUNT):
            raise SetupError("invalid_input")
        if not draft and body["day"] == self.today():
            self.release(body["library_epoch"])
        return self._run_request(body, "", "", wait, topic.strip(), batch, automatic_key, draft, attempt)

    def control(self, key, op, body, *, wait=False):
        _validate(body, True)
        if not reading._valid_id(key) or op not in ("cancel", "retry"):
            raise SetupError("invalid_input")
        return self._run_request(body, key, op, wait)

    def _run_request(self, body, key, op, wait, topic="", batch=None, automatic_key="", draft=False, attempt=1):
        epoch = body["library_epoch"]
        fingerprint = sha256(_json([key, op, body, topic, batch, automatic_key, draft]).encode()).hexdigest()
        handle = None
        try:
            with self.library(epoch, writable=True) as (db, directory, lib):
                db.execute("CREATE TABLE IF NOT EXISTS jobs(seq INTEGER PRIMARY KEY, id TEXT UNIQUE, "
                           "day TEXT NOT NULL, body TEXT NOT NULL)")
                db.execute("CREATE TABLE IF NOT EXISTS job_requests(id TEXT PRIMARY KEY, "
                           "fingerprint TEXT NOT NULL, job_id TEXT NOT NULL)")
                previous = db.execute("SELECT fingerprint,job_id FROM job_requests WHERE id=?",
                                      (body["request_id"],)).fetchone()
                if previous:
                    if previous[0] != fingerprint:
                        raise SetupError("operation_conflict")
                    job = _load(db, previous[1])
                    if _recover(job, directory, epoch):
                        _save(db, job, self.clock)
                    return self._public(db, job, lib, epoch)
                last = _load(db)
                if _recover(last, directory, epoch):
                    _save(db, last, self.clock)
                if key:
                    job = _load(db, key)
                    if not job:
                        raise SetupError("not_found")
                    if op == "cancel":
                        if job["status"] in ("running", "retry_wait"):
                            if job["status"] == "running":
                                job["incomplete"] = True
                            job.pop("next_retry_at", None)
                            job.update(status="cancelled", stage="已停止", reason="已保留本次保存的内容。")
                            _save(db, job, self.clock)
                        start = False
                    else:
                        if job["epoch"] != epoch or job["job_id"] != last["job_id"]:
                            raise SetupError("operation_conflict", "已有较新的操作，请查看当前进度。")
                        if job["status"] not in ("failed", "retry_wait", "cancelled", "running"):
                            raise SetupError("operation_conflict", "该任务已完成。")
                        start = job["status"] != "running"
                        if start:
                            if "retries" in job:
                                job["retries"] += 1
                            else:
                                # 旧任务的 attempt 可能继承其他记录，不据此回填本行重试次数。
                                job["incomplete"] = True
                            if job.get("settings_version") != lib.field_revisions:
                                job.pop("resume_items", None)
                                job.pop("resume_order", None)
                            job.update(attempt=job["attempt"] + 1, warnings=[], reason="", message="",
                                       checked=0, total=0, found=0,
                                       attempt_started_at=self.clock().isoformat(timespec="seconds"))
                elif last and last["status"] == "running":
                    equivalent = (last["action"], last["day"], last["topic"], last["draft"]) == (
                        body["action"], body["day"], topic, draft)
                    requested = batch or lib.settings["append_count"]
                    same_count = (last["brief_target"] == min(requested, 3) if "brief_target" in last
                                  else last["target"] == requested)
                    if not equivalent or (body["action"] == "append" and not same_count):
                        raise SetupError("operation_conflict", "该资料库已有任务运行中。")
                    job, start = last, False
                else:
                    job = self._create(db, body, lib, topic, batch, automatic_key, draft)
                    job["attempt"] = attempt
                    start = True
                if start:
                    if self.service.official:
                        from .upgrader import is_switching
                        if is_switching(self.service.config_dir):
                            raise SetupError("operation_conflict", "程序正在更新，请稍后再试。")
                    self._eligible(job, lib)
                    handle = _lease(directory, create=True)
                    if not handle:
                        raise SetupError("operation_conflict", "上一项任务正在结束，请稍后再试。")
                    job.pop("next_retry_at", None)
                    job.update(status="running", stage="核对资料库", runner=uuid4().hex,
                               write_one_by_one=not job["draft"] and lib.settings["write_one_by_one"],
                               settings_version=lib.field_revisions)
                    _save(db, job, self.clock)
                db.execute("INSERT INTO job_requests VALUES (?,?,?)",
                           (body["request_id"], fingerprint, job["job_id"]))
                public = self._public(db, job, lib, epoch)
            if not start:
                return public
            task = Task(self, job)
            if wait:
                task.run(handle)
                handle = None
                return self.status(epoch, job["job_id"])
            thread = Thread(target=task.run, args=(handle,), name="DawnPapers", daemon=True)
            thread.start()
            handle = None
            return public
        finally:
            if handle:
                handle.close()

    def _create(self, db, body, lib, topic, batch, automatic_key, draft):
        from . import publication

        day, action = body["day"], body["action"]
        snap = publication.snapshot(db, day)
        revision = (snap["issue"] or {}).get("revision", 0)
        if body["revision"] != revision:
            raise SetupError("operation_conflict", "日报已有更新，请刷新后重试。")
        extra = {}
        if action == "append":
            kind = "append"
            if not revision and not topic:
                raise SetupError("operation_conflict", "请先生成今日日报。")
            target = batch or lib.settings["append_count"]
            if topic:
                from . import collect, lookup
                terms, paper_only = lookup._queries(topic)
                if not paper_only and collect.reset_scope(terms[0]):
                    kind = "brief"
                    extra["brief_target"], target = min(3, target), 0
        else:
            kind = "draft" if draft else ("update" if revision else "initial")
            count = publication.draft_count(db, day) if draft else snap["initial_saved"]
            target = max(0, (batch or lib.settings["initial_limit"]) - count)
        return dict(job_id="j-" + uuid4().hex, action=action, day=day, epoch=body["library_epoch"],
                    kind=kind, retries=0, stage_ms=dict.fromkeys(_TIMED_STAGES, 0),
                    reason="", saved=0, target=target, briefs=0, pdf_count=0, found=0, checked=0,
                    total=0, first_new_card_id=None, warnings=[], coverage=[], attempt=1,
                    started_at=self.clock().isoformat(timespec="seconds"), topic=topic,
                    automatic=bool(automatic_key), automatic_key=automatic_key, draft=draft,
                    message="", usage=dict(calls=0, write_calls=0, missing_calls=0, total_tokens=0,
                                           select_tokens=0, write_tokens=0), **extra)

    def _eligible(self, job, lib):
        when = self.clock().date() + timedelta(days=int(job["draft"]))
        if job["day"] != when.isoformat():
            raise SetupError("operation_conflict", "日期已变化，请回到今天的日报。")
        if job["draft"] and not job["automatic"]:
            raise SetupError("invalid_input")
        if job["automatic"]:
            from . import timing
            if (not self.service.official or not lib.settings["auto_run"]
                    or not timing.authorized(self.service.config_dir)):
                raise SetupError("operation_conflict", "自动运行已关闭。")
        if not (lib.settings["directions"] or job["topic"]):
            raise SetupError("operation_conflict", "日常推荐已暂停，可在设置中开启方向。")


class Task:
    """对工作线程仅暴露短事务。任务与已刊数据一起提交，失败后按真实存量接续。"""

    def __init__(self, manager, job):
        self.manager = manager
        self.job = job
        self.clock = manager.clock
        self.epoch = job["epoch"]
        self.day = job["day"]
        self.key = job["job_id"]
        self.runner = job["runner"]
        self.last_poll = -1.0
        self._cancelled = False
        self.failure_stage = None
        # 事务会重新读取 self.job。计时独立累计，沿用现有写入时机保存绝对值。
        stages = job.get("stage_ms")
        self._stage_ns = {k: v * 1_000_000 for k, v in (stages if isinstance(stages, dict) else {}).items()
                          if k in _TIMED_STAGES and type(v) is int and v >= 0}

    @contextmanager
    def measure(self, stage):
        start = monotonic_ns()
        try:
            yield
        finally:
            if stage in self._stage_ns:
                self._stage_ns[stage] += monotonic_ns() - start

    @property
    def remaining(self):
        return max(0, self.job["target"] - self.job["saved"])

    @contextmanager
    def transaction(self, *, write=False, finish=False):
        with self.manager.library(self.epoch, writable=write) as (db, directory, lib):
            job = _load(db, self.key)
            if not job or job["status"] != "running" or job["runner"] != self.runner:
                raise Stopped
            if not finish:
                self.manager._eligible(job, lib)
                keys = ["directions", "research_preference"]
                if job["automatic"]:
                    keys.extend(["reading_time", "auto_run"])
                if any(lib.field_revisions[k] != job["settings_version"][k] for k in keys):
                    raise SetupError("field_conflict", "推荐设置已更改，可按最新偏好重试。")
            self.job = job
            yield db, directory, lib
            if write:
                if self._stage_ns:
                    self.job["stage_ms"] = {k: v // 1_000_000 for k, v in self._stage_ns.items()}
                _save(db, self.job, self.clock)

    def cancelled(self):
        if not self._cancelled and monotonic() - self.last_poll > 0.4:
            self.last_poll = monotonic()
            try:
                with self.transaction():
                    pass
            except (Stopped, SetupError):
                self._cancelled = True
        return self._cancelled

    def update(self, **kwargs):
        with self.transaction(write=True):
            self.job.update(kwargs)

    def progress(self, message):
        if message and message != self.job.get("message"):
            self.update(message=str(message)[:180])

    def warning(self, message):
        if message and message not in self.job["warnings"] and len(self.job["warnings"]) < 12:
            self.update(warnings=self.job["warnings"] + [str(message)[:220]])

    def finish(self, status, reason):
        try:
            with self.transaction(write=True, finish=True) as (db, _, lib):
                if status == "cancelled":
                    self.job["incomplete"] = True
                if status == "failed":
                    self.job["failure_stage"] = self.failure_stage
                if status == "failed" and self.job["automatic"]:
                    from . import timing
                    preferences = timing.preferences(db) or {}
                    if (self.job["attempt"] <= preferences.get("retries", 2)
                            and lib.settings["auto_run"] and lib.settings["directions"]
                            and timing.authorized(self.manager.service.config_dir)):
                        later = self.clock() + timedelta(minutes=preferences.get("retry_minutes", 15))
                        status = "retry_wait"
                        self.job["next_retry_at"] = later.isoformat(timespec="seconds")
                if status == "done":
                    self.job.pop("resume_items", None)
                    self.job.pop("resume_order", None)
                self.job.update(status=status, reason=reason, message="",
                                stage={"failed": "未全部完成", "done": "已完成", "retry_wait": "等待重试",
                                       "cancelled": "已停止"}[status])
        except (Stopped, SetupError):
            # 切库或显式停止后不得写旧库。重新连接时由进程锁判定能否接续。
            pass

    def run(self, handle):
        try:
            if self.manager.worker:
                result = self.manager.worker(self)
            else:
                from .pipeline import generate
                result = generate(self)
            self.finish(*result)
        except Stopped:
            self.finish("cancelled", "任务已停止，已保存内容保留。")
        except SetupError as exc:
            self.finish("cancelled" if exc.status == 409 else "failed", exc.message)
        except Exception as exc:
            # 只保留阶段和异常类别。异常消息可能包含个人路径、来源原文或模型输入。
            reason = f"{self.job['stage']}时中断（{type(exc).__name__}），已保存内容保留，可重试。"
            self.finish("failed", reason)
        finally:
            handle.close()
