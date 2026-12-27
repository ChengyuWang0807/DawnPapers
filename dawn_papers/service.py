"""首次设置会话。路径只来自本机选择器，页面只持有短期选择凭据。"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import sqlite3
from threading import Lock

from . import store


ROOT = Path(__file__).resolve().parents[1]
STORAGE_ERRORS = (OSError, ValueError, sqlite3.Error, RuntimeError)
ERRORS = {
    "forbidden": (403, "请重新打开本机页面。"),
    "not_found": (404, "未找到该期日报或附件。"),
    "pick_invalid": (409, "目录或选择已变化，请重新选择资料库。"),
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
    def __init__(self, code, message=None):
        self.code = code
        self.status, default = ERRORS[code]
        self.message = message or default
        super().__init__(self.message)


def _id():
    return secrets.token_urlsafe(24)


def _valid_id(value):
    return isinstance(value, str) and bool(value.strip())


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
    def __init__(self, config_dir, picker):
        self.config_dir = Path(config_dir).resolve()
        self.picker = picker
        self.token = _id()
        self.epoch = _id()
        self.associated = False
        self.selection = None
        self.operations = {}
        self.lock = Lock()
        self.dialog = Lock()

    def _preview(self, source):
        path = source.resolve(strict=True)
        for protected in (ROOT, self.config_dir):
            if path.is_relative_to(protected) or protected.is_relative_to(path):
                raise ValueError("程序、配置与资料库不能互相嵌套。")
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
        if os.name == "nt":
            identity += (info.st_ctime_ns,)
        library = store.inspect_library(path) if any(path.iterdir()) else None
        return Preview(source, path, identity, library)

    def _current(self):
        config = self.config_dir / "location.json"
        try:
            config.lstat()
        except FileNotFoundError:
            if self.associated:
                raise SetupError("unavailable")
            return {"state": "unconfigured", "library_epoch": self.epoch,
                    "defaults": store.DEFAULTS}, None
        self.associated = True
        location = json.loads(config.read_text(encoding="utf-8"))
        keys = ("library_epoch", "library_id", "path")
        if not isinstance(location, dict) or not all(_valid_id(location.get(k)) for k in keys):
            raise SetupError("unavailable")
        self.epoch = location["library_epoch"]
        path = Path(location["path"])
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise SetupError("unavailable")
        library = self._preview(path).library
        if library is None or library.library_id != location["library_id"]:
            raise SetupError("unavailable")
        return _ready(location, library), location

    def bootstrap(self):
        with self.lock:
            try:
                state, _ = self._current()
                return state
            except (SetupError, *STORAGE_ERRORS):
                return {"state": "unavailable", "library_epoch": self.epoch,
                        "message": ERRORS["unavailable"][1]}

    def read(self, lookup, key):
        with self.lock:
            try:
                _, location = self._current()
                if location is None:
                    raise SetupError("unavailable")
                directory = Path(location["path"])
                with store.open_library(directory) as (db, library):
                    if library.library_id != location["library_id"]:
                        raise SetupError("unavailable")
                    result = lookup(db, directory, key) if library.issue_days else None
            except STORAGE_ERRORS as exc:
                raise SetupError("unavailable") from exc
        if result is None:
            raise SetupError("not_found")
        return result

    def _require(self, epoch, state):
        current, location = self._current()
        if epoch != current["library_epoch"] or current["state"] != state:
            raise SetupError("stale_library")
        return current, location

    def pick(self, body):
        if set(body) != {"library_epoch"} or not _valid_id(body["library_epoch"]):
            raise SetupError("invalid_input")
        epoch = body["library_epoch"]
        # 等待原生窗口时仍可刷新页面。一次只允许一个窗口有效。
        with self.dialog:
            with self.lock:
                self._require(epoch, "unconfigured")
                self.selection = None
            try:
                chosen = self.picker()
            except Exception as exc:
                raise SetupError("unavailable", "无法打开本机目录选择器。") from exc
            if not chosen:
                return None
            source = Path(chosen)
            with self.lock:
                self._require(epoch, "unconfigured")
                try:
                    preview = self._preview(source)
                except STORAGE_ERRORS:
                    return {"result": "blocked", "display_path": str(source),
                            "message": "请选择独立的空目录或可识别的朝闻道资料库。"}
                pick_id = _id()
                self.selection = (pick_id, epoch, preview)
                result = {"result": "empty", "display_path": str(preview.path), "pick_id": pick_id}
                if preview.library is not None:
                    result.update(result="existing", settings=preview.library.settings)
                return result

    def _confirmation(self, body):
        keys = {"pick_id", "library_epoch", "operation_id"}
        if set(body) not in (keys, keys | {"settings"}) or not _valid_id(body["pick_id"]):
            raise SetupError("invalid_input")
        if not self.selection or self.selection[:2] != (body["pick_id"], body["library_epoch"]):
            raise SetupError("pick_invalid")
        preview = self.selection[2]
        if preview.library:
            if "settings" in body:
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

    def _confirm(self, body):
        preview = self._confirmation(body)
        library = preview.library
        if library is None:
            try:
                library = store.create_library(preview.path, store.DEFAULTS | body["settings"])
            except FileExistsError as exc:
                raise SetupError("pick_invalid") from exc
        location = {"path": str(preview.path), "library_id": library.library_id,
                    "library_epoch": _id()}
        store.save_location(self.config_dir, location)
        self.epoch = location["library_epoch"]
        self.associated = True
        self.selection = None
        return _ready(location, library), location

    def _patch(self, body, location):
        changes, expected = body.get("changes"), body.get("field_revisions")
        if (set(body) != {"changes", "field_revisions", "library_epoch", "operation_id"}
                or not changes or not store.valid_settings(changes, partial=True)
                or not isinstance(expected, dict) or expected.keys() != changes.keys()
                or any(type(v) is not int or v < 0 for v in expected.values())):
            raise SetupError("invalid_input")
        path = Path(location["path"])
        try:
            library = store.save_settings(path, location["library_id"], changes, expected)
        except store.FieldConflict as exc:
            raise SetupError("field_conflict") from exc
        return _ready(location, library)

    def write(self, action, body):
        op = body.get("operation_id")
        if not _valid_id(op):
            raise SetupError("invalid_input")
        request = (action, json.dumps(body, sort_keys=True))
        with self.lock:
            previous = self.operations.get(op)
            if previous and previous[0] != request:
                raise SetupError("operation_conflict")
            epoch = body.get("library_epoch")
            if not _valid_id(epoch):
                raise SetupError("invalid_input")
            if not previous and action == "confirm":
                # 无效预览、输入错误都不创建本机配置目录或锁文件。
                self._require(epoch, "unconfigured")
                self._confirmation(body)
            elif not self.config_dir.is_dir():
                self._require(epoch, "ready")
            with store.write_lock(self.config_dir):
                if previous:
                    current, location = self._require(previous[1], "ready")
                    if location["library_id"] != previous[2]:
                        raise SetupError("stale_library")
                    return current
                if action == "confirm":
                    self._require(epoch, "unconfigured")
                    result, location = self._confirm(body)
                else:
                    _, location = self._require(epoch, "ready")
                    result = self._patch(body, location)
                self.operations[op] = (request, result["library_epoch"], location["library_id"])
                return result
