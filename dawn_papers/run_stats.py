"""按任务创建顺序读取本库统计。不返回原始任务、标识符或自由文本。"""

from datetime import date, datetime, timedelta
import json

from . import jobs, reading


def _number(value):
    if type(value) is int and 0 <= value < 2**53:
        return value


def _time(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp.astimezone(jobs.BEIJING)
    except (TypeError, ValueError, OverflowError):
        return None


def _kind(job):
    kind = job.get("kind")
    if kind in ("initial", "update", "append", "draft", "brief", "generate"):
        return kind
    if job.get("draft") is True:
        return "draft"
    if _number(job.get("brief_target")):
        return "brief"
    if job.get("action") == "append":
        return "append"
    if job.get("action") == "generate":
        if job.get("draft") is False and _number(job.get("target")) == 0:
            return "update"
        return "generate"


def _usage(raw, incomplete):
    usage = {k: _number(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    calls, writes = usage.get("calls"), usage.get("write_calls")
    missing = usage.get("missing_calls")
    inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
    total = usage.get("total_tokens")
    split = inputs is not None and outputs is not None
    known = inputs is not None or outputs is not None
    lower = _number((inputs or 0) + (outputs or 0))
    # 新汇总及接续重试的旧任务可能含只报合计的调用。原有旧记录优先用输入与输出之和。
    if split and (calls == 1 or (calls is None and not incomplete)):
        total = lower
    elif known and (total is None or lower is None or total < lower):
        total = lower
        incomplete = incomplete or not split

    # 计数器初值也是 0。中断或所有请求均缺报时，不能把初值当作实报零用量。
    reported = usage.get("select_reported") or usage.get("write_reported")
    no_report = not known and not reported and not total
    if calls == 0 and not incomplete and not (total or writes or known):
        state, total = "none", 0
        inputs = outputs = 0
    elif total is None or (no_report and (incomplete or (calls and missing == calls))):
        state, total = "unknown", None
    elif incomplete:
        state = "partial"
    elif calls is None:
        state = "legacy"
    elif calls and missing == 0:
        state = "full"
    else:
        state = "partial"

    def stage_tokens(stage, count):
        tokens = usage.get(stage + "_tokens")
        if not tokens and not usage.get(stage + "_reported") and (incomplete or (count and missing != 0)):
            return None
        return tokens

    if incomplete and not calls and not writes:
        calls = writes = None
    selects = calls - writes if calls is not None and writes is not None else None
    return dict(cli="Codex CLI" if calls or writes or total else None, model=None,
                calls=calls, write_calls=writes, usage_state=state, total_tokens=total,
                input_tokens=inputs, output_tokens=outputs,
                cached_input_tokens=0 if state == "none" else usage.get("cached_input_tokens"),
                select_tokens=stage_tokens("select", selects), write_tokens=stage_tokens("write", writes))


def _row(day, job):
    status = job.get("status")
    if status not in ("done", "failed", "cancelled", "running", "retry_wait"):
        status = None
    interrupted = job.get("failure_stage") == "interrupted" or job.get("stage") == "任务中断"
    incomplete = interrupted or status in ("running", "cancelled") or job.get("incomplete", False) is not False
    started = _time(job.get("started_at"))
    seconds = None
    if started and status in jobs.STOPPED and not interrupted:
        end = _time(job.get("finished_at"))
        if "finished_at" not in job and "retries" not in job and not incomplete:
            end = _time(job.get("updated_at"))
        if end and end >= started:
            seconds = int((end - started).total_seconds())
    retries = _number(job.get("retries"))
    attempt = _number(job.get("attempt"))
    # 定时新行可能继承前一任务的尝试编号，不能重复计算重试。
    if "retries" not in job and attempt and (attempt == 1 or job.get("automatic") is False):
        retries = attempt - 1
    stages = job.get("stage_ms")
    stages = stages if isinstance(stages, dict) else {}
    return dict(day=day, kind=_kind(job), status=status, seconds=seconds, retries=retries,
                started_at=started.isoformat(timespec="seconds") if started else None,
                automatic=job.get("automatic") if type(job.get("automatic")) is bool else None,
                stage_ms={k: _number(stages.get(k)) for k in ("collect", "verify", "select", "write")},
                **{k: _number(job.get(k)) for k in ("saved", "briefs", "pdf_count", "found", "checked")},
                **_usage(job.get("usage"), incomplete))


def statistics(db, directory, context):
    today, epoch = context
    tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    rows = []
    if jobs._table(db, "jobs"):
        for day, body in db.execute("SELECT day, body FROM jobs ORDER BY seq DESC"):
            try:
                job = json.loads(body)
            except (ValueError, TypeError, RecursionError):
                continue
            if not isinstance(job, dict) or not reading._valid_day(day):
                continue
            # 与任务窗口一样，仅在内存中判定进程中断或换库，绝不回写。
            if job.get("status") == "running" and job.get("epoch") and job.get("runner"):
                jobs._recover(job, directory, epoch)
            if job.get("status") == "retry_wait":
                target = tomorrow if job.get("draft") else today
                if rows or day != target or job.get("epoch", epoch) != epoch:
                    job["status"] = "cancelled"
            rows.append(_row(day, job))
    return dict(today=today, rows=rows)
