"""由已刊内容生成离线副本，导出不更改 SQLite、个人状态或原始附件。"""

import json

from . import offline_evidence, offline_html, offline_notes, offline_store, reading


def _note_path(card_id):
    # 卡号区分大小写，Windows 文件名不区分。固定编码也避开设备名与过长路径。
    if not reading._valid_id(card_id):
        raise ValueError("无效卡片编号。")
    return f"files/{offline_evidence.anchor(card_id)}/summary.md"


def _previous(db, directory, issue, exported, partial):
    """仅使用明确的旧卡号。按期更新时，跨过相邻期的旧稿也须先核对。"""
    cards = issue["cards"]
    parents = {c["follow_up_to"] for c in cards if reading._valid_id(c.get("follow_up_to"))}
    if not parents:
        return {}
    day = issue["day"]
    linked = {}
    if partial and (missing := parents - exported.keys()):
        rows = db.execute("""
            SELECT json_extract(c.value,'$.card_id'),day FROM issues,json_each(body,'$.cards') c
            WHERE day < ? AND json_extract(c.value,'$.card_id') IN (SELECT value FROM json_each(?))
        """, (day, json.dumps(list(missing))))
        for key, old in rows:
            if not reading._valid_day(old):
                continue
            try:
                report = offline_store._read(directory, f"reports/{old}.html")
                tag = offline_evidence.anchor(key)
                if report and f'id="{tag}"'.encode() in report:
                    linked[key] = (old, True)
                elif offline_store._read(directory, _note_path(key)):
                    # 旧版日报没有卡片锚点，先指向已核对的独立总结。
                    linked[key] = (old, False)
            except (OSError, ValueError):
                continue
    previous = {}
    for card in cards:
        key, parent = card["card_id"], card.get("follow_up_to")
        if parent in exported:
            previous[key] = (exported[parent], True)
        elif parent in linked:
            previous[key] = linked[parent]
        linked[key] = (day, True)
    return previous


def _export(db, directory, day, older, newer, exported, partial):
    issue = reading.read_issue(db, directory, day)
    if not issue or issue["day"] != day or not issue["cards"]:
        raise ValueError("期次内容与日期不一致。")
    evidence = offline_evidence.resolve(db, directory, issue)
    previous = _previous(db, directory, issue, exported, partial)
    paths, files = {}, {}
    for card in issue["cards"]:
        key = card["card_id"]
        path = _note_path(key)
        if path in files:
            raise ValueError("总结路径重复。")
        paths[key] = path
        files[path] = offline_notes.render_note(day, card, evidence, path, report=True, previous=previous.get(key))
    files[f"reports/{day}.html"] = offline_html.render_html(issue, evidence, paths, older, newer, previous=previous)
    updated = offline_store.write_issue(directory, files)
    exported.update(dict.fromkeys(paths, day))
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
    # 先发布旧期，再为新期生成指向已成功发布卡片的链接。
    exported = {}
    for i in reversed(indices):
        current = days[i]
        older = days[i + 1] if i + 1 < len(days) else None
        newer = days[i - 1] if i else None
        try:
            if not all(reading._valid_day(d) for d in (older, current, newer) if d is not None):
                raise ValueError("无效日期。")
            updated, notes, warning = _export(db, directory, current, older, newer, exported, day is not None)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            result["failed"].append(current)
            continue
        result["issues"] += 1
        result["notes"] += notes
        result["updated"] += updated
        if warning:
            result["warnings"].append(current)
    result["warnings"].reverse()
    result["failed"].reverse()
    return result
