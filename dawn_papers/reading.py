"""样刊内部安装与只读查询。期次保存为已组装的 Issue 快照。"""

from contextlib import ExitStack
from datetime import date
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

from . import store


def _valid_day(day):
    try:
        return isinstance(day, str) and date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def _valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value)


def _check_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("资料目录不能是链接或重解析点。")


def _asset_path(directory, relative):
    if not isinstance(relative, str) or any(c in relative for c in "\\:\0"):
        raise ValueError("附件路径无效。")
    parts = relative.split("/")
    path = directory
    for part in parts:
        if not part or part.endswith((".", " ")) or Path(part).is_reserved():
            raise ValueError("附件路径无效。")
        _check_directory(path)
        path /= part
    if path.suffix.lower() not in (".pdf", ".png"):
        raise ValueError("附件类型无效。")
    info = store._check_file(path)
    if not path.resolve(strict=True).is_relative_to(directory):
        raise ValueError("附件类型或位置无效。")
    return path, info


def _check_issue(issue, assets, used, cards):
    if (not isinstance(issue, dict) or not _valid_day(issue.get("day"))
            or type(issue.get("revision")) is not int or issue["revision"] < 1
            or not isinstance(issue.get("coverage"), list)
            or not isinstance(issue.get("cards"), list) or not issue["cards"]
            or not isinstance(issue.get("evidence"), list)):
        raise ValueError("期次结构无效。")
    evidence = {}
    for item in issue["evidence"]:
        key = item["evidence_id"]
        url = urlsplit(item["url"])
        if (not _valid_id(key) or key in evidence or not _valid_id(item["event_id"])
                or url.scheme not in ("http", "https") or not url.hostname):
            raise ValueError("证据编号或出处无效。")
        evidence[key] = item
        if item["source_id"] == "arXiv" or "asset_id" in item or "preview_id" in item:
            if type(item.get("page")) is not int or item["page"] < 1:
                raise ValueError("论文缺少有效物理页码。")
            for field, suffix in (("asset_id", ".pdf"), ("preview_id", ".png")):
                asset = item[field]
                if asset not in assets or not assets[asset].lower().endswith(suffix):
                    raise ValueError("附件未登记或类型错误。")
                used.add(asset)

    for card in issue["cards"]:
        key, events, refs = card["card_id"], card["event_ids"], card["evidence_ids"]
        if (not _valid_id(key) or key in cards or not isinstance(events, list) or not events
                or not all(map(_valid_id, events)) or not isinstance(refs, list) or not refs
                or any(ref not in evidence or evidence[ref]["event_id"] not in events for ref in refs)
                or evidence[refs[0]]["source_id"] != card["source_id"]):
            raise ValueError("卡片编号或证据引用无效。")
        cards.add(key)
        for claim in card.get("claims", []):
            if claim["evidence_id"] not in refs:
                raise ValueError("数字引用了本卡以外的证据。")


def install_issues(directory: Path, issues: list[dict], assets: dict[str, str]):
    """仅供组装样本使用。库须已初始化，附件已复制，整批只安装一次。"""
    directory = directory.absolute()
    _check_directory(directory)
    if directory.resolve(strict=True) != directory:
        raise ValueError("库根目录无效。")
    if not isinstance(issues, list) or not issues or not isinstance(assets, dict):
        raise ValueError("样刊或附件清单无效。")
    for key, relative in assets.items():
        if not _valid_id(key):
            raise ValueError("附件编号无效。")
        _asset_path(directory, relative)

    with store.open_library(directory, writable=True) as (db, library):
        if library.issue_days:
            raise ValueError("已有期次，不能重复安装。")
        db.execute("CREATE TABLE issues(day TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.execute("CREATE TABLE assets(asset_id TEXT PRIMARY KEY, path TEXT NOT NULL)")
        db.executemany("INSERT INTO assets VALUES (?, ?)", assets.items())
        used, cards, days = set(), set(), set()
        for issue in issues:
            try:
                _check_issue(issue, assets, used, cards)
            except (KeyError, TypeError) as exc:
                raise ValueError("卡片或证据字段不完整。") from exc
            if issue["day"] in days:
                raise ValueError("期次日期重复。")
            days.add(issue["day"])
            body = json.dumps(issue, ensure_ascii=False, allow_nan=False)
            db.execute("INSERT INTO issues VALUES (?, ?)", (issue["day"], body))
        if used != assets.keys():
            raise ValueError("存在未引用的附件。")


def read_issue(db, directory, day):
    if _valid_day(day):
        row = db.execute("SELECT body FROM issues WHERE day=?", (day,)).fetchone()
        if row:
            return json.loads(row[0])


def read_asset(db, directory, asset_id):
    if not _valid_id(asset_id):
        return None
    row = db.execute("SELECT path FROM assets WHERE asset_id=?", (asset_id,)).fetchone()
    if not row:
        return None
    try:
        # 每次打开都重查登记路径，并核对实际打开的文件，避免校验后被替换。
        path, info = _asset_path(directory, row[0])
        with ExitStack() as stack:
            stream = stack.enter_context(path.open("rb"))
            if os.path.samestat(info, os.fstat(stream.fileno())):
                mime = "application/pdf" if path.suffix.lower() == ".pdf" else "image/png"
                stack.pop_all()  # 交给响应关闭，在设置锁之外分块读取。
                return stream, mime, info.st_size
    except (OSError, ValueError, RuntimeError):
        return None
