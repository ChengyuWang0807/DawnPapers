"""将已刊卡片及处理后的证据渲染为单篇 Markdown，不读写文件。"""

from datetime import datetime, timedelta, timezone
from html import escape
import re
from urllib.parse import quote

from .offline_evidence import (
    anchor, annotated, channels, claim_target, export_text, export_url, previous_link, relative_url,
)


_BEIJING = timezone(timedelta(hours=8))


def _text(value, *, multiline=False, work_title=False):
    """正文只保留文字和段落。链接、图片与标题由模板生成。"""
    if not isinstance(value, str):
        return ""
    lines = [line.strip() for line in value.splitlines()]
    text = ("\n" if multiline else " ").join(lines).strip()
    return _escape(export_text(text, work_title=work_title))


def _escape(text):
    text = escape(text, quote=False)
    text = re.sub(r"([\\`*\[\]~|$]|(?<!\w)_|_(?!\w))", r"\\\1", text)
    return re.sub(r"^(?=[#=+\-](?:\s|[#=+\-]|$))|^([0-9]{1,9})(?=[.)]\s)",
                  r"\1\\", text, flags=re.MULTILINE)


def _link(url, text):
    encoded = quote(url, safe=":/?#[]@!$&'*+,;=%")
    return f"[{_escape(text)}]({encoded})"


def _evidence(item, note_path):
    url = export_url(item.get("url"))
    pdf = relative_url(item.get("pdf"), note_path, ".pdf")
    image = relative_url(item.get("preview"), note_path, ".png")
    page = item.get("page")
    has_page = type(page) is int and page > 0
    links = []
    if url:
        links.append(_link(url, "原文"))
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


def render_note(day, card, evidence_by_id, note_path, *, report=False, previous=None) -> str:
    """note_path 和证据附件均使用未编码的库根相对路径。"""
    refs = {}
    for key in card["evidence_ids"]:
        item = evidence_by_id.get(key)
        if item and item.get("evidence_id") == key and item.get("event_id") in card["event_ids"]:
            refs[key] = item
    targets = {key: claim_target(item, note_path) for key, item in refs.items()}
    title = " ".join(annotated(card, "title", targets, _escape, _link).splitlines())
    original = _text(card.get("original_title"), work_title=True)
    name = _text(card.get("display_name"), work_title=True) or _text(card.get("product"))
    blocks = ["# " + (title or original or name)]
    if title and original and original != _text(card.get("title")):
        blocks.append(original)
    if (title or original) and name and name not in original and name != title:
        blocks.append(name)
    meta = [_text(card.get("direction")), _text(card.get("source_id"))]
    if card.get("kind") == "brief":
        meta.append("短讯")
    meta.extend([_text(card.get("publisher")), _text(card.get("phase"))])
    primary = refs.get(card["evidence_ids"][0], {})
    meta.append(_text(primary.get("version") or card.get("version")))
    if card.get("follow_up_to"):
        meta.append("后续进展")
    blocks.append(" · ".join(filter(None, meta)))

    dates = ["收录日 " + _text(day)]
    try:
        event = datetime.fromisoformat(card.get("event_at") or card.get("published_at"))
        if card.get("date_precision") == "day":
            label = "公告日期" if card.get("kind") == "brief" else "发布日期"
            dates.append(f"{label} {event:%Y-%m-%d}")
        elif event.tzinfo:
            dates.append(f"事件日期 {event.astimezone(_BEIJING):%Y-%m-%d}（北京时间）")
    except (TypeError, ValueError, OverflowError):
        pass
    blocks.append(" · ".join(dates))
    if report:
        path = relative_url(f"reports/{day}.html", note_path, ".html")
        blocks.append(_link(path + "#" + anchor(card["card_id"]), "本期原卡"))
    if previous:
        blocks.append(_link(previous_link(card, previous, note_path), "查看前文 · " + previous[0]))
    via = channels(card)
    if via:
        blocks.append("**发现渠道**　" + _text(via))
    for key, label in (("authors", "作者"), ("institutions", "机构")):
        names = "、".join(filter(None, map(_text, card.get(key) or [])))
        if names:
            blocks.append(f"**{label}**　{names}")

    for key, label in (("summary", "摘要"), ("detail", "深入总结")):
        body = annotated(card, key, targets, _escape, _link).strip()
        if body:
            blocks.extend(["## " + label, body])

    blocks.append("## 出处与依据")
    for number, key in enumerate(card["evidence_ids"], 1):
        item = refs.get(key)
        if not item:
            blocks.append(f"证据 {number} 缺失或与本卡不符。")
            continue
        fields = (_text(item.get(k)) for k in ("source_id", "version", "section"))
        blocks.append(f"### {number}. " + " · ".join(filter(None, fields)))
        blocks.extend(_evidence(item, note_path))
    return "\n\n".join(filter(None, blocks)) + "\n"
