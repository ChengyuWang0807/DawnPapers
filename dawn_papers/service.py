"""资料库设置与切换。路径只来自本机选择器，页面只持有短期选择凭据。"""

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import sqlite3
from threading import Lock

from . import reading, store
from .automation import automatic_directions


ROOT = Path(__file__).resolve().parents[1]
STORAGE_ERRORS = (OSError, ValueError, sqlite3.Error, RuntimeError)
ERRORS = {
    "forbidden": (403, "请重新打开本机页面。"),
    "not_found": (404, "未找到该期日报、卡片或附件。"),
    "pick_invalid": (409, "目录或选择已变化，请重新选择资料库。"),
    "picker_busy": (409, "已有文件夹选择窗口，请先完成选择。"),
    "field_conflict": (409, "设置已在另一页面修改，请重新核对。"),
    "operation_conflict": (409, "操作编号已用于其他请求。"),
    "stale_library": (409, "资料库已更换，请刷新。"),
    "invalid_input": (422, "请求字段或设置值无效。"),
    "unavailable": (503, "原资料库不可用，请恢复连接后刷新。"),
}


def remaining_cards(target: int, *, saved: int = 0) -> int:
    """只计算本次请求尚缺的普通卡片数，重试沿用原目标。"""
    return max(0, target - saved)


class SetupError(Exception):
    def __init__(self, code, message=None, *, diagnostic=None):
        self.code = code
        self.status, default = ERRORS[code]
        self.message = message or default
        self.diagnostic = diagnostic
        super().__init__(self.message)


def _id():
    return secrets.token_urlsafe(24)


def _valid_id(value):
    return isinstance(value, str) and bool(value.strip())


def _timing_update(body):
    """只在修改时间时核对最终组合，旧库仍可读取、修正或关闭原有自定义时间。"""
    paired = "advanced" in body
    if not paired and "reading_time" not in body["changes"]:
        return None
    from . import timing

    desired = timing.validate(body.get("advanced"))
    expected = timing.validate(body.get("expected_advanced"))

    def apply(db, settings):
        current = timing.preferences(db)
        if paired and current != expected:
            raise store.FieldConflict
        timing.check_morning(desired if paired else current, settings["reading_time"])
        if paired and current != desired:
            timing._save(db, desired)

    return apply


def _feedback_changes(card_id, body):
    fields = {"favorite", "interest"} & body.keys()
    expected = body.get("field_revisions")
    if (not reading._valid_id(card_id) or not fields
            or body.keys() != fields | {"library_epoch", "operation_id", "field_revisions"}
            or not isinstance(expected, dict) or expected.keys() != fields
            or any(type(n) is not int or n < 0 for n in expected.values())
            or ("favorite" in body and type(body["favorite"]) is not bool)
            or body.get("interest") not in (None, "interested", "dismissed")):
        raise SetupError("invalid_input")
    return {field: body[field] for field in fields}


def _issue_with_feedback(db, directory, day):
    from . import catalog, feedback

    issue = reading.read_issue(db, directory, day)
    if issue is not None:
        issue["coverage"] = catalog.day_coverage(db, day, issue.get("coverage", []))
        feedback.attach_unread(db, issue["cards"])
        values = feedback.read_feedback(db, [card["card_id"] for card in issue["cards"]])
        if values:
            issue["feedback"] = values
        parents = [c["follow_up_to"] for c in issue["cards"] if c.get("follow_up_to")]
        if parents:
            dates = dict(db.execute("""
                SELECT json_extract(c.value, '$.card_id'),day FROM issues, json_each(issues.body,'$.cards') c
                WHERE json_extract(c.value,'$.card_id') IN (SELECT value FROM json_each(?))
            """, (json.dumps(parents),)))
            for card in issue["cards"]:
                if card.get("follow_up_to") in dates:
                    card["follow_up_day"] = dates[card["follow_up_to"]]
    return issue


def _ready(location, library):
    return {
        "state": "ready", "library_epoch": location["library_epoch"],
        "display_path": location["path"], "settings": library.settings,
        "field_revisions": library.field_revisions,
        "issue_days": library.issue_days,
    }


@dataclass(frozen=True)
class Preview:
    source: Path
    path: Path
    identity: tuple
    library: store.Library | None


class SetupService:
    def __init__(self, config_dir, picker, opener=None, *, official=False):
        self.official = official
        self._config_source = Path(config_dir).absolute()
        self.config_dir = Path(config_dir).resolve()
        self.picker = picker
        self.opener = opener
        self.token = _id()
        self.epoch = _id()
        self.associated = False
        self._binding = None
        self.selection = None
        self.operations = {}
        self.lock = Lock()
        self.dialog = Lock()

    def _directory(self, source):
        path = source.resolve(strict=True)
        if not path.is_dir():
            raise ValueError("请选择文件夹。")
        for protected in (ROOT, self.config_dir):
            if path.is_relative_to(protected) or protected.is_relative_to(path):
                raise ValueError("程序、配置与资料库不能互相嵌套。")
        return path

    def _preview(self, source):
        path = self._directory(source)
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
        if os.name == "nt":
            identity += (info.st_ctime_ns,)
        library = store.inspect_library(path) if any(path.iterdir()) else None
        if library:
            identity += (library.file_id,)
        return Preview(source, path, identity, library)

    def _check_binding(self, location, identity):
        # 同一库的副本沿用库编号和字段修订。旧窗口不能把未保存的操作带入替换文件。
        if self._binding and self._binding[0]["library_epoch"] == location["library_epoch"]:
            if self._binding != (location, identity):
                raise SetupError("unavailable", "资料库文件已更换，请恢复原件，或核对副本后重启服务。")

    def _location(self):
        config = self.config_dir / "location.json"
        try:
            config.lstat()
        except FileNotFoundError:
            if self.associated:
                raise SetupError("unavailable")
            return None
        self.associated = True
        location = json.loads(config.read_text(encoding="utf-8"))
        keys = ("library_epoch", "library_id", "path")
        if not isinstance(location, dict) or not all(_valid_id(location.get(k)) for k in keys):
            raise SetupError("unavailable")
        self.epoch = location["library_epoch"]
        path = Path(location["path"])
        if not path.is_absolute() or self._directory(path) != path:
            raise SetupError("unavailable")
        if self._binding:
            self._check_binding(location, store.file_id(path / store.DATABASE))
        return location

    def _current(self):
        location = self._location()
        if location is None:
            return {"state": "unconfigured", "library_epoch": self.epoch,
                    "defaults": store.DEFAULTS}, None
        library = store.inspect_library(Path(location["path"]))
        if library.library_id != location["library_id"]:
            raise SetupError("unavailable")
        self._check_binding(location, library.file_id)
        self._binding = (location, library.file_id)
        return _ready(location, library), location

    def _read_lock(self):
        # 当前服务与独立 CLI/已启用调度共用读取边界，避免把正常的写入日志误报为断电。
        if (self.config_dir / "write.lock").is_file():
            return store.write_lock(self.config_dir)
        return nullcontext()

    def bootstrap(self):
        with self.lock:
            try:
                with self._read_lock():
                    state, _ = self._current()
                return state
            except (SetupError, *STORAGE_ERRORS) as exc:
                message = exc.message if isinstance(exc, SetupError) else ERRORS["unavailable"][1]
                if self.official:
                    try:
                        location = self._location()
                        if location and os.path.lexists(Path(location["path"]) / (store.DATABASE + "-journal")):
                            message = "资料库可能正在写入或上次写入中断。请稍后刷新，若仍不可用请保留数据库和日志，先校验副本。"
                    except (SetupError, *STORAGE_ERRORS):
                        pass
                return {"state": "unavailable", "library_epoch": self.epoch,
                        "message": message}

    def verify_recovery(self, epoch, output_parent):
        """显式校验当前正式库的隔离副本。返回核对目录，不改变关联，不供目录预览调用。"""
        if not self.official or not _valid_id(epoch):
            raise SetupError("unavailable")
        with self.lock:
            try:
                store._plain_directory(self._config_source)
                store._check_file(self.config_dir / "location.json")
                lock = self.config_dir / "write.lock"
                if os.path.lexists(lock):
                    store._check_file(lock)
                with store.write_lock(self.config_dir):
                    location = self._active_location(epoch)
                    parent = Path(output_parent)
                    if parent.is_relative_to(self.config_dir) or parent.is_relative_to(ROOT):
                        raise SetupError("invalid_input")
                    with store._verified_copy(Path(location["path"]), location["library_id"], parent) as staged:
                        if self._active_location(epoch) != location:
                            raise SetupError("stale_library")
                        return staged.rename(parent / ("dawn-verify-" + _id()))
            except STORAGE_ERRORS as exc:
                raise SetupError("unavailable", "副本校验未通过。请保留原库和全部日志，检查占用、文件状态与关联。") from exc

    @contextmanager
    def automatic_stage(self, expected, *, notification=False):
        """仅供正式调度入口。短时锁内核验或写回，网络、模型调用留在锁外。"""
        if not self.official or not self.config_dir.is_dir():
            yield ()
            return
        with self.lock, store.write_lock(self.config_dir):
            allowed = ()
            try:
                state, location = self._current()
                settings = state.get("settings")
                if settings and (not notification or settings["notify"]):
                    allowed = automatic_directions(location, settings, expected, official=self.official)
            except (SetupError, *STORAGE_ERRORS):
                pass  # 失联或无法识别时停止，禁止新建替代库。
            yield allowed

    def _active_location(self, epoch):
        location = self._location()
        if location is None:
            raise SetupError("unavailable")
        if location["library_epoch"] != epoch:
            raise SetupError("stale_library")
        return location

    def search(self, params, epoch):
        from . import library

        return self.read(library.search, params, epoch, allow_empty=True)

    def issue(self, day, epoch):
        return self.read(_issue_with_feedback, day, epoch)

    def read(self, lookup, key, epoch, *, allow_empty=False):
        with self.lock:
            try:
                with self._read_lock():
                    location = self._active_location(epoch)
                    directory = Path(location["path"])
                    with store.open_library(directory) as (db, library):
                        self._check_binding(location, library.file_id)
                        if library.library_id != location["library_id"]:
                            raise SetupError("unavailable")
                        result = lookup(db, directory, key) if allow_empty or library.issue_days else None
            except STORAGE_ERRORS as exc:
                raise SetupError("unavailable") from exc
        if result is None:
            raise SetupError("not_found")
        return result

    def _require(self, epoch, state=None):
        current, location = self._current()
        if epoch != current["library_epoch"] or (state and current["state"] != state):
            raise SetupError("stale_library")
        return current, location

    def export_reports(self, body):
        from .offline import export_issues

        if set(body) != {"library_epoch"} or not _valid_id(body["library_epoch"]):
            raise SetupError("invalid_input")
        with self.lock:
            if not self.config_dir.is_dir():
                raise SetupError("unavailable")
            with store.write_lock(self.config_dir):
                location = self._active_location(body["library_epoch"])
                directory = Path(location["path"])
                with store.open_library(directory) as (db, library):
                    self._check_binding(location, library.file_id)
                    if library.library_id != location["library_id"]:
                        raise SetupError("unavailable")
                    return export_issues(db, directory, library.issue_days)

    def open_folder(self, body):
        if set(body) != {"library_epoch"} or not _valid_id(body["library_epoch"]):
            raise SetupError("invalid_input")
        with self.lock:
            if not self.config_dir.is_dir():
                raise SetupError("unavailable")
            with store.write_lock(self.config_dir):
                _, location = self._require(body["library_epoch"])
                if not location:
                    raise SetupError("unavailable")
                try:
                    (self.opener or os.startfile)(location["path"])
                except (AttributeError, OSError) as exc:
                    raise SetupError("unavailable", "无法打开当前资料库文件夹。") from exc

    def pick(self, body):
        if set(body) != {"library_epoch"} or not _valid_id(body["library_epoch"]):
            raise SetupError("invalid_input")
        epoch = body["library_epoch"]
        # 等待原生窗口时仍可刷新页面。一次只允许一个窗口有效。
        if not self.dialog.acquire(blocking=False):
            raise SetupError("picker_busy")
        try:
            with self.lock:
                self._require(epoch)
            try:
                chosen = self.picker()
            except Exception as exc:
                raise SetupError("unavailable", "无法打开本机目录选择器。") from exc
            if not chosen:
                return None
            source = Path(chosen)
            with self.lock:
                _, location = self._require(epoch)
                try:
                    preview = self._preview(source)
                except STORAGE_ERRORS:
                    return {"result": "blocked", "display_path": str(source),
                            "message": "请选择独立的空目录或可识别的朝闻道资料库。"}
                if location and preview.path == Path(location["path"]):
                    return {"result": "current", "display_path": str(preview.path)}
                # 只有新的有效目标才替换原预览，确认时仍重新核对目录身份及版本。
                pick_id = _id()
                self.selection = (pick_id, epoch, preview, location)
                return {"result": "existing" if preview.library else "empty",
                        "display_path": str(preview.path), "pick_id": pick_id,
                        "settings": preview.library.settings if preview.library else store.DEFAULTS}
        finally:
            self.dialog.release()

    def _confirmation(self, body, origin):
        keys = {"pick_id", "library_epoch", "operation_id"}
        if set(body) not in (keys, keys | {"settings"}, keys | {"changes"}) or not _valid_id(body["pick_id"]):
            raise SetupError("invalid_input")
        if not self.selection or self.selection[:2] != (body["pick_id"], body["library_epoch"]):
            raise SetupError("pick_invalid")
        preview = self.selection[2]
        if origin != self.selection[3]:
            raise SetupError("stale_library")
        if preview.library:
            if "settings" in body or ("changes" in body and (
                    not body["changes"] or not store.valid_settings(body["changes"], partial=True))):
                raise SetupError("invalid_input")
        elif not store.valid_settings(body.get("settings"), partial=True):
            raise SetupError("invalid_input")
        try:
            unchanged = self._preview(preview.source) == preview
        except STORAGE_ERRORS:
            unchanged = False
        if not unchanged:
            self.selection = None
            raise SetupError("pick_invalid")
        return preview

    def _restore_location(self, previous, target):
        """目标事务提交失败。只撤销本次发布，不覆盖其他位置。"""
        self.selection = None
        try:
            config = self.config_dir / "location.json"
            if json.loads(config.read_text(encoding="utf-8")) != target:
                raise ValueError("位置已变化。")
            if previous:
                store.save_location(self.config_dir, previous, replace=True)
            else:
                config.unlink()
        except STORAGE_ERRORS as exc:
            try:
                _, actual = self._current()
                if actual == target:
                    message = "当前已关联目标库，设置未保存。请刷新核对。"
                elif actual == previous:
                    message = "关联状态未变，设置未保存。请刷新核对。"
                else:
                    message = "关联位置已变化，请刷新核对。"
            except (SetupError, *STORAGE_ERRORS):
                message = "无法确认当前资料库，请恢复连接后刷新核对。"
            raise SetupError("unavailable", message) from exc

    def _confirm(self, body, origin):
        preview = self._confirmation(body, origin)
        library = preview.library
        if library is None:
            try:
                library = store.create_library(preview.path, store.DEFAULTS | body["settings"])
            except FileExistsError as exc:
                raise SetupError("pick_invalid") from exc
        location = {"path": str(preview.path), "library_id": library.library_id,
                    "library_epoch": _id()}
        transaction = (store.edit_settings(preview.path, library.library_id, body["changes"],
                                           library.field_revisions, expected_file=library.file_id,
                                           on_save=_timing_update(body))
                       if "changes" in body else nullcontext(library))
        published = False
        try:
            with transaction as library:
                if store.file_id(preview.path / store.DATABASE) != library.file_id:
                    raise store.LibraryMismatch("目标库已变化。")
                store.save_location(self.config_dir, location, replace=origin is not None)
                published = True
        except (store.FieldConflict, store.LibraryMismatch) as exc:
            self.selection = None
            raise SetupError("pick_invalid") from exc
        except STORAGE_ERRORS as exc:
            if published:
                self._restore_location(origin, location)
            if preview.library is None:
                self.selection = None
                raise SetupError("unavailable", "新库已建立但未关联，请重新选择该文件夹。") from exc
            raise SetupError("unavailable", "切换未完成，原关联未变，请重新选择资料库。") from exc
        self.epoch = location["library_epoch"]
        self.associated = True
        self._binding = (location, library.file_id)
        self.selection = None
        return _ready(location, library), location

    def _patch(self, body, location):
        changes, expected = body.get("changes"), body.get("field_revisions")
        keys = {"changes", "field_revisions", "library_epoch", "operation_id"}
        if (set(body) not in (keys, keys | {"advanced", "expected_advanced"})
                or (not changes and "advanced" not in body) or not store.valid_settings(changes, partial=True)
                or not isinstance(expected, dict) or expected.keys() != changes.keys()
                or any(type(v) is not int or v < 0 for v in expected.values())):
            raise SetupError("invalid_input")
        path = Path(location["path"])
        try:
            library = store.save_settings(path, location["library_id"], changes, expected,
                                          expected_file=self._binding[1], on_save=_timing_update(body))
        except store.FieldConflict as exc:
            raise SetupError("field_conflict") from exc
        return _ready(location, library)

    def _feedback(self, body, card_id, changes, previous):
        from . import feedback

        location = self._active_location(body["library_epoch"])
        if previous and location["library_id"] != previous[2]:
            raise SetupError("stale_library")
        try:
            with store.open_library(Path(location["path"]), writable=not previous) as (db, current):
                self._check_binding(location, current.file_id)
                if current.library_id != location["library_id"]:
                    raise SetupError("unavailable")
                if not current.issue_days:
                    raise SetupError("not_found")
                if previous:
                    records = feedback.read_feedback(db, [card_id])
                    return records.get(card_id) or feedback.empty_feedback(card_id), location
                result = feedback.update_feedback(db, card_id, changes, body["field_revisions"],
                                                  body["operation_id"])
        except KeyError as exc:
            raise SetupError("not_found") from exc
        except store.FieldConflict as exc:
            raise SetupError("field_conflict", "反馈已在另一页面修改，请重新核对。") from exc
        return result, location

    def write(self, action, body, card_id=None):
        op = body.get("operation_id")
        if not _valid_id(op):
            raise SetupError("invalid_input")
        changes = _feedback_changes(card_id, body) if action == "feedback" else None
        request = (action, card_id, json.dumps(body, sort_keys=True))
        with self.lock:
            previous = self.operations.get(op)
            if previous and previous[0] != request:
                raise SetupError("operation_conflict")
            epoch = body.get("library_epoch")
            if not _valid_id(epoch):
                raise SetupError("invalid_input")
            if not previous and action == "confirm":
                # 无效预览、输入错误都不创建本机配置目录或锁文件。
                _, origin = self._require(epoch)
                self._confirmation(body, origin)
            elif not self.config_dir.is_dir():
                if action == "feedback":
                    raise SetupError("unavailable")
                self._require(epoch, "ready")
            with store.write_lock(self.config_dir):
                if action == "feedback":
                    result, location = self._feedback(body, card_id, changes, previous)
                elif previous:
                    current, location = self._require(previous[1], "ready")
                    if location["library_id"] != previous[2]:
                        raise SetupError("stale_library")
                    return current
                elif action == "confirm":
                    _, origin = self._require(epoch)
                    result, location = self._confirm(body, origin)
                else:
                    _, location = self._require(epoch, "ready")
                    result = self._patch(body, location)
                self.operations[op] = (request, location["library_epoch"], location["library_id"])
                return result
