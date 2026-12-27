"""将已刊卡片及处理后的证据渲染为单篇 Markdown，不读写文件。"""

from datetime import datetime, timedelta, timezone
from html import escape
import re
from urllib.parse import quote

from .offline_evidence import public_text, relative_url, web_url


_BEIJING = timezone(timedelta(hours=8))


def _text(value, *, multiline=False):
    """正文只保留文字和段落。链接、图片与标题由模板生成。"""
    if not isinstance(value, str):
        return ""
    lines = [line.strip() for line in value.splitlines()]
    text = ("\n" if multiline else " ").join(lines).strip()
    text = escape(public_text(text), quote=False)
    text = re.sub(r"([\\`*\[\]~|$]|(?<!\w)_|_(?!\w))", r"\\\1", text)
    return re.sub(r"^(?=[#=+\-](?:\s|[#=+\-]|$))|^([0-9]{1,9})(?=[.)]\s)",
                  r"\1\\", text, flags=re.MULTILINE)


def _evidence(item, note_path):
    url = web_url(item.get("url"))
    pdf = relative_url(item.get("pdf"), note_path, ".pdf")
    image = relative_url(item.get("preview"), note_path, ".png")
    page = item.get("page")
    has_page = type(page) is int and page > 0
    links = []
    if url:
        encoded = quote(url, safe=":/?#[]@!$&'*+,;=%")
        links.append(f"[原文]({encoded})")
    if pdf:
        if has_page:
            links.append(f"[本地 PDF · 第 {page} 页]({pdf}#page={page})")
        else:
            links.append(f"[本地 PDF]({pdf})")
    yield " · ".join(links)
    yield _text(item.get("excerpt"), multiline=True)
    if image:
        caption = f"第 {page} 页证据图" if has_page else "证据图"
        yield f"![{caption}]({image})"
    warning = _text(item.get("warning"))
    if warning or not (links or image):
        yield "提示　" + (warning or "暂无可用的原文或附件链接。")


def render_note(day, card, evidence_by_id, note_path) -> str:
    """note_path 和证据附件均使用未编码的库根相对路径。"""
    title = _text(card.get("title"))
    original = _text(card.get("original_title"))
    name = original or _text(card.get("display_name")) or _text(card.get("product"))
    blocks = ["# " + (title or name), name if name != title else ""]
    meta = [_text(card.get("direction")), _text(card.get("source_id"))]
    if card.get("kind") == "brief":
        meta.extend(["短讯", _text(card.get("publisher")), _text(card.get("phase"))])
    if card.get("follow_up_to"):
        meta.append("后续进展")
    blocks.append(" · ".join(filter(None, meta)))

    dates = ["收录日 " + _text(day)]
    try:
        event = datetime.fromisoformat(card.get("event_at"))
        if card.get("date_precision") == "day":
            dates.append(f"公告日期 {event:%Y-%m-%d}")
        elif event.tzinfo:
            dates.append(f"事件日期 {event.astimezone(_BEIJING):%Y-%m-%d}（北京时间）")
    except (TypeError, ValueError, OverflowError):
        pass
    blocks.append(" · ".join(dates))
    for key, label in (("authors", "作者"), ("institutions", "机构")):
        names = "、".join(filter(None, map(_text, card.get(key) or [])))
        if names:
            blocks.append(f"**{label}**　{names}")

    for key, label in (("summary", "摘要"), ("detail", "深入总结")):
        body = _text(card.get(key), multiline=True)
        if body:
            blocks.extend(["## " + label, body])

    blocks.append("## 出处与依据")
    for number, key in enumerate(card["evidence_ids"], 1):
        item = evidence_by_id.get(key)
        if not item or item.get("evidence_id") != key or item.get("event_id") not in card["event_ids"]:
            blocks.append(f"证据 {number} 缺失或与本卡不符。")
            continue
        fields = (_text(item.get(k)) for k in ("source_id", "version", "section"))
        blocks.append(f"### {number}. " + " · ".join(filter(None, fields)))
        blocks.extend(_evidence(item, note_path))
    return "\n\n".join(filter(None, blocks)) + "\n"
