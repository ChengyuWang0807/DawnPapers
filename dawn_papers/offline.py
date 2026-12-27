"""由已刊内容生成离线副本，导出不更改 SQLite、个人状态或原始附件。"""

from hashlib import sha256

from . import offline_evidence, offline_html, offline_notes, offline_store, reading


def _note_path(card_id):
    # 卡号区分大小写，Windows 文件名不区分。固定编码也避开设备名与过长路径。
    if not reading._valid_id(card_id):
        raise ValueError("无效卡片编号。")
    key = sha256(card_id.encode("utf-8")).hexdigest()[:24]
    return f"files/card-{key}/summary.md"


def _export(db, directory, day, older, newer):
    issue = reading.read_issue(db, directory, day)
    if not issue or issue["day"] != day or not issue["cards"]:
        raise ValueError("期次内容与日期不一致。")
    evidence = offline_evidence.resolve(db, directory, issue)
    paths, files = {}, {}
    for card in issue["cards"]:
        key = card["card_id"]
        path = _note_path(key)
        if path in files:
            raise ValueError("总结路径重复。")
        paths[key] = path
        files[path] = offline_notes.render_note(day, card, evidence, path)
    files[f"reports/{day}.html"] = offline_html.render_html(issue, evidence, paths, older, newer)
    updated = offline_store.write_issue(directory, files)
    return updated, len(paths), any(ref.get("warning") for ref in evidence.values())


def export_issues(db, directory, days, *, day=None):
    """days 沿用资料库日期倒序。指定日期时连同相邻期次补齐翻页链接。"""
    if day is not None and day not in days:
        raise ValueError("未收录该期。")
    result = dict(issues=0, notes=0, updated=0, warnings=[], failed=[])
    indices = range(len(days))
    if day is not None:
        index = days.index(day)
        indices = indices[max(0, index - 1):index + 2]
    for i in indices:
        current = days[i]
        older = days[i + 1] if i + 1 < len(days) else None
        newer = days[i - 1] if i else None
        try:
            if not all(reading._valid_day(d) for d in (older, current, newer) if d is not None):
                raise ValueError("无效日期。")
            updated, notes, warning = _export(db, directory, current, older, newer)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            result["failed"].append(current)
            continue
        result["issues"] += 1
        result["notes"] += notes
        result["updated"] += updated
        if warning:
            result["warnings"].append(current)
    return result
