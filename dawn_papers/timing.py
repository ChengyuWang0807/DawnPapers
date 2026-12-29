"""本库的高级时间和本机计划分开保存。仅用户明确启用时更改 Windows 计划。"""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys

from . import jobs, schedule, service, windows_tasks
from .service import SetupError


def validate(advanced):
    if advanced is None:
        return None
    if (not isinstance(advanced, dict)
            or advanced.keys() != {"evening", "morning", "retry_minutes", "retries"}
            or not isinstance(advanced["evening"], str) or not isinstance(advanced["morning"], str)
            or not re.fullmatch(r"(?:1[89]|2[0-3]):[0-5][0-9]", advanced["evening"])
            or not re.fullmatch(r"(?:0[0-9]|1[01]):[0-5][0-9]", advanced["morning"])
            or type(advanced["retry_minutes"]) is not int or not 1 <= advanced["retry_minutes"] <= 1440
            or type(advanced["retries"]) is not int or not 0 <= advanced["retries"] <= 96):
        raise SetupError("invalid_input", "请检查前夜和清晨时刻、重试间隔（1～1440 分钟）和次数（0～96）。")
    return advanced


def check_morning(prefs, reading_time):
    if prefs is not None and prefs["morning"] >= reading_time:
        raise SetupError("invalid_input", f"该库在 {prefs['morning']} 更新，请选择更晚的阅读时间。"
                         "也可先保留原阅读时间，进入该库后再调整高级设置。")


def preferences(db):
    if jobs._table(db, "timing"):
        row = db.execute("SELECT body FROM timing WHERE id=1").fetchone()
        if row:
            return validate(json.loads(row[0]))


def _save(db, prefs):
    db.execute("CREATE TABLE IF NOT EXISTS timing(id INTEGER PRIMARY KEY,body TEXT NOT NULL)")
    db.execute("INSERT INTO timing VALUES(1,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
               (jobs._json(prefs),))


def _spec(settings, prefs):
    return dict(reading_time=settings["reading_time"] if prefs is None else None, advanced=prefs)


def _installed(config):
    try:
        data = json.loads((config / "schedule.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (FileNotFoundError, ValueError):
        pass
    return {}


def _program():
    return os.path.normcase(str(service.ROOT.resolve()))


def authorized(config):
    """升级后仅最后一次确认计划的目录能承担任务。试用库另由调用方隔离。"""
    state = _installed(config)
    return state.get("enabled") is True and state.get("program") == _program()


def _previous(config):
    try:
        state = _installed(config)
    except OSError as exc:
        raise SetupError("unavailable", "无法核对本机计划配置，未修改系统计划。") from exc
    return state.get("program") if state.get("enabled") is True else None


def _remember(config, data):
    import tempfile
    text = jobs._json(dict(data, program=_program()))
    with tempfile.NamedTemporaryFile(dir=config, delete=False) as output:
        path = Path(output.name)
    try:
        path.write_text(text, encoding="utf-8")
        os.replace(path, config / "schedule.json")
    except OSError:
        path.unlink(missing_ok=True)
        raise


def _diagnostic(state):
    data = {k: state[k] for k in ("stage", "windows_code", "timeout") if k in state}
    data["result"] = state["status"]
    if state["status"] == "restored" and type(state.get("enabled")) is bool:
        data["enabled"] = state["enabled"]
    return data


def describe(manager, settings, prefs, *, actual=None):
    svc = manager.service
    state = _installed(svc.config_dir) if svc.official else {}
    enabled = bool(state.get("enabled")) if actual is None else bool(actual.get("enabled"))
    same_program = state.get("program") == _program()
    synced = (enabled and state.get("enabled") is True and same_program
              and state.get("spec") == _spec(settings, prefs))
    result = dict(official=svc.official, enabled=enabled, synced=synced, next_run=None, advanced=prefs)
    if not svc.official:
        result["status"] = "独立体验环境，系统计划未启用"
    elif actual and not actual.get("ok"):
        result.update(status=actual["message"], synced=False, available=False, diagnostic=_diagnostic(actual))
    elif not enabled:
        result["status"] = "Windows 计划尚未启用"
    elif not settings["auto_run"] or not settings["directions"]:
        result["status"] = "已暂停日常出刊"
    elif not same_program:
        result["status"] = "计划尚未连接到本程序，请更新 Windows 计划"
    elif not synced:
        result["status"] = "已保存本库时间，请更新 Windows 计划"
    else:
        upcoming = schedule.next_run(manager.clock(), settings, advanced=prefs)
        result["status"] = "已启用系统计划，按北京时间准备日报"
        if upcoming:
            result["next_run"] = upcoming.isoformat(timespec="minutes")
    return result


def get(manager, epoch, *, check=True):
    svc = manager.service
    actual = (windows_tasks.status(svc.config_dir, previous=_previous(svc.config_dir))
              if svc.official and check else None)
    with manager.library(epoch) as (db, _, lib):
        return describe(manager, lib.settings, preferences(db), actual=actual)


def change(manager, body):
    svc = manager.service
    action, epoch = body.get("action"), body.get("library_epoch")
    keys = {"action", "library_epoch"}
    if action == "save":
        keys.add("advanced")
    if (not isinstance(epoch, str) or not epoch.strip() or set(body) != keys
            or action not in ("save", "install", "remove")):
        raise SetupError("invalid_input")
    if action == "save":
        prefs = validate(body["advanced"])
        with manager.library(epoch, writable=True) as (db, _, lib):
            check_morning(prefs, lib.settings["reading_time"])
            _save(db, prefs)
            return describe(manager, lib.settings, prefs)
    if not svc.official:
        raise SetupError("forbidden", "体验环境不会更改系统计划。")
    with manager.library(epoch) as (db, _, lib):
        prefs = preferences(db)
        previous = _previous(svc.config_dir)

        def commit():
            _remember(svc.config_dir, dict(enabled=action == "install", spec=_spec(lib.settings, prefs)))

        if action == "install":
            if not lib.settings["auto_run"] or not lib.settings["directions"]:
                raise SetupError("invalid_input", "请先开启自动运行并至少选一个方向，再启用计划。")
            state = windows_tasks.install(svc.config_dir, sys.executable, service.ROOT,
                                          lib.settings, advanced=prefs, previous=previous, commit=commit)
        else:
            state = windows_tasks.remove(svc.config_dir, previous=previous, commit=commit)
        if not state.get("ok"):
            raise SetupError("unavailable", state["message"], diagnostic=_diagnostic(state))
        return describe(manager, lib.settings, prefs, actual=state)
