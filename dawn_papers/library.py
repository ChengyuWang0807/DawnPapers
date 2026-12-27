"""只读跨期检索。调用方已校验库身份和查询参数。"""

import json
import os

from . import feedback, reading


PAGE_SIZE = 10
_TEXT_FIELDS = ("display_name", "original_title", "title", "authors", "institutions",
                "tags", "source_id", "product", "publisher", "summary", "detail")


def _matches(card, words):
    if not words:
        return True
    parts = []
    for field in _TEXT_FIELDS:
        value = card.get(field)
        if isinstance(value, list):
            parts.extend(value)
        elif value:
            parts.append(value)
    text = " ".join(parts).casefold()
    return all(word in text for word in words)


def _asset_info(db, directory, key):
    asset = reading.read_asset(db, directory, key)
    if asset is None:
        return None
    stream, mime, _ = asset
    with stream:
        info = os.fstat(stream.fileno())
        return (info.st_dev, info.st_ino), mime, info.st_size


def _attachments(db, directory, refs, checked):
    pdf = None
    attached = {}
    for ref in refs:
        for field, mime in (("asset_id", "application/pdf"), ("preview_id", "image/png")):
            asset_id = ref.get(field)
            if not asset_id:
                continue
            if asset_id not in checked:
                checked[asset_id] = _asset_info(db, directory, asset_id)
            info = checked[asset_id]
            if info is None or info[1] != mime:
                continue
            identity, _, size = info
            attached[identity] = (mime, size)
            if field == "asset_id" and pdf is None:
                pdf = asset_id
    return pdf, attached


def _issues(db):
    # 尚未安装第一期的库没有 issues 表，空查不建表。
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='issues'").fetchone():
        for day, body in db.execute("SELECT day, body FROM issues ORDER BY day DESC"):
            yield day, json.loads(body)


def search(db, directory, params):
    """按收录日倒序、期内原刊序检索。统计覆盖所有匹配卡片。"""
    words = (params.get("q") or "").casefold().split()
    view = params.get("view") or "all"
    requested = params.get("page", 1)
    sources = set()
    checked = {}  # 本次查询内按附件编号复用检查结果
    files = {}    # 不同编号可能指向同一文件，按已打开文件的身份计数
    items = []
    total, page = 0, 1

    for day, issue in _issues(db):
        cards = issue["cards"]
        sources.update(card["source_id"] for card in cards)
        if params.get("day") and day != params["day"]:
            continue
        states = feedback.read_feedback(db, [card["card_id"] for card in cards])
        evidence = {ref["evidence_id"]: ref for ref in issue["evidence"]}
        for card in cards:
            if params.get("direction") and params["direction"] != card.get("direction"):
                continue
            if params.get("source_id") and params["source_id"] != card["source_id"]:
                continue
            key = card["card_id"]
            state = states.get(key) or feedback.empty_feedback(key)
            if view == "favorite" and not state["favorite"]:
                continue
            if view in ("interested", "dismissed") and state["interest"] != view:
                continue
            if not _matches(card, words):
                continue

            refs = [evidence[ref] for ref in card["evidence_ids"]]
            pdf, attached = _attachments(db, directory, refs, checked)
            if params.get("pdf") and pdf is None:
                continue
            files.update(attached)
            total += 1

            # 只有下一页出现第一条时才换页。请求越界时自然保留末页。
            if len(items) == PAGE_SIZE and page < requested:
                page += 1
                items.clear()
            if len(items) < PAGE_SIZE:
                items.append({"day": day, "card": card, "feedback": state,
                              "asset_id": pdf, "url": refs[0]["url"]})

    return {"items": items, "total": total, "page": page, "page_size": PAGE_SIZE,
            "sources": sorted(sources),
            "pdf_count": sum(mime == "application/pdf" for mime, _ in files.values()),
            "attachment_bytes": sum(size for _, size in files.values())}
