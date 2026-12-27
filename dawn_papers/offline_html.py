"""从已刊卡片和已核对的证据生成独立、只读的日报。"""

from base64 import b64encode
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

from .offline_evidence import (
    anchor, annotated, channels, claim_target, export_text, export_url, previous_link, relative_url,
)


_STATIC = Path(__file__).with_name("static")
_BEIJING = timezone(timedelta(hours=8))


def _image(path, alt=""):
    data = b64encode(path.read_bytes()).decode("ascii")
    return f'<img alt="{alt}" src="data:image/png;base64,{data}">'


def _local(path, suffix):
    return relative_url(path, "reports/issue.html", suffix)


def _link(url, label, cls=""):
    if not url:
        return ""
    if url.startswith("#"):
        return f'<a class="{cls}" href="{escape(url)}" title="查看本页原文依据">{escape(label)}</a>'
    return (f'<a class="{cls}" href="{escape(url)}" target="_blank" '
            f'rel="noopener noreferrer">{escape(label)}</a>')


def _published(value, day, brief):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo:
                fmt = "%Y.%m.%d %H:%M 北京时间" if brief else "%Y.%m.%d"
                return stamp.astimezone(_BEIJING).strftime(fmt)
        except (ValueError, OverflowError):
            pass
    return "收录于 " + day.replace("-", ".")


def _citation(item, ref_id):
    """返回证据段落和精确定位入口。附件降级时不猜页码。"""
    pdf = _local(item.get("pdf"), ".pdf")
    preview = _local(item.get("preview"), ".png")
    url = export_url(item.get("url"))
    page = item.get("page")
    valid_page = type(page) is int and page > 0
    target = claim_target(item, "reports/issue.html")

    location = [item.get("source_id"), item.get("version"), item.get("section")]
    if valid_page:
        location.append(f"第 {page} 页")
    title = escape(export_text(" · ".join(filter(None, location))))
    links = [
        _link(target if valid_page else pdf, f"PDF 第 {page} 页" if valid_page else "PDF"),
        _link(preview, "证据图"), _link(url, "原文 ↗"),
    ]
    excerpt = escape(export_text(item.get("excerpt") or ""))
    warning = item.get("warning")
    if not warning and not any(links):
        warning = "暂无可用链接。"
    note = f'<p class="warning">{escape(export_text(warning))}</p>' if warning else ""
    # 网页数字只定位已保存的摘录。保留单独的原文外链和论文 PDF 页码。
    if target and target == url:
        target = "#" + ref_id
    return (f'<li id="{ref_id}"><b>{title}</b>{note}<p>{excerpt}</p>'
            f'<div class="links">{"".join(links)}</div></li>', target)


def _annotated(card, field, targets):
    return annotated(card, field, targets, escape, lambda url, text: _link(url, text, "claim"))


def _card(card, number, day, evidence_by_id, summary_paths, previous):
    key = card["card_id"]
    tag = anchor(key)
    targets, refs, primary = {}, [], {}
    for index, ref in enumerate(card["evidence_ids"]):
        item = evidence_by_id.get(ref)
        if not item or item.get("evidence_id", ref) != ref or item.get("event_id") not in card["event_ids"]:
            refs.append('<li class="warning">缺少对应证据。</li>')
            continue
        if index == 0:
            primary = item
        citation, targets[ref] = _citation(item, f"{tag}-ref-{index + 1}")
        refs.append(citation)

    brief = card["kind"] == "brief"
    kind = "brief" if brief else "lead" if number == 1 else "regular"
    art = ""
    if kind == "lead":
        # 插图来自程序随附的静态资源，不读取资料库内的任何文件。
        path = next((p for p in (_STATIC / "art").glob("*.png")
                     if p.stem == key and not p.is_symlink() and p.is_file()), _STATIC / "sunrise.png")
        art = _image(path)

    event = card.get("event_at") or card.get("published_at")
    label = (_published(event, day, brief) if card.get("date_precision") != "day" or not event
             else event[:10].replace("-", ".") + (" 公告" if brief else " 发布"))
    badges = [card.get("direction"), card.get("source_id"), label]
    if brief:
        badges.append("短讯")
    badges.extend([card.get("publisher"), card.get("phase")])
    version = primary.get("version") or card.get("version")
    if version:
        badges.append(version)
    if card.get("follow_up_to"):
        badges.append("后续进展")
    meta = " · ".join(escape(export_text(value)) for value in badges if value)
    original = card.get("original_title") or ""
    name = card.get("display_name") or card.get("product") or original
    if card["source_id"] == "GitHub Releases" and name and version and version not in name:
        name += " " + version
    title = _annotated(card, "title", targets)
    summary = _annotated(card, "summary", targets)
    detail = _annotated(card, "detail", targets)
    credits = [original] if original and original != name else []
    if brief and any("次日" in (card.get(k) or "") for k in ("title", "summary", "detail")):
        credits.append("「次日」指原帖所说的下一天。发帖地与北京可能跨日，请核对原文时区。")
    if card.get("product") and card["product"] not in name:
        credits.append(card["product"])
    for field in ("authors", "institutions", "tags"):
        if card.get(field):
            credits.append(" · ".join(card[field]))
    via = channels(card)
    if via:
        credits.append("发现渠道　" + via)
    byline = "".join(f'<p class="credit">{escape(export_text(line, work_title=line == original))}</p>'
                     for line in credits)
    cls = "work long" if len(name) > 44 else "work"
    work = f'<div class="{cls}">{escape(export_text(name, work_title=True))}</div>' if name and name != card["title"] else ""
    pdf = _link(_local(primary.get("pdf"), ".pdf"), "本地 PDF")
    if not pdf and (card.get("material") == "paper" or card.get("source_id") == "arXiv"):
        pdf = '<span class="warning">本地 PDF 暂不可用</span>'
    source = _link(export_url(primary.get("url")), "原文 ↗")
    note = _link(_local(summary_paths.get(key), ".md"), "Markdown 总结")
    back = ""
    if previous:
        href = previous_link(card, previous, "reports/issue.html")
        back = f'<a href="{escape(href)}">查看前文 · {previous[0]}</a>'
    return f"""<article class="{kind}" id="{tag}">
<div class="intro"><div>
<div class="meta"><b>{number:02}</b>{meta}</div>
{work}<h2>{title}</h2><p>{summary}</p>
<div class="links">{pdf}{source}{note}{back}</div>
</div>{art}</div>
<details><summary>深入总结与依据</summary>
<div class="body">{byline}<p>{detail}</p>
<ol>{''.join(refs)}</ol></div></details>
</article>"""


def _date(day):
    parsed = date.fromisoformat(day)
    if parsed.isoformat() != day:
        raise ValueError("日期必须为 YYYY-MM-DD")
    return parsed


def _adjacent(day, label):
    if day is None:
        return f'<span aria-disabled="true">{label}</span>'
    return f'<a href="{_date(day).isoformat()}.html" title="{day}">{label}</a>'


def render_html(issue, evidence_by_id, summary_paths, prev_day, next_day, *, previous=None) -> str:
    """以原刊序渲染，所有外部资料都只能由读者主动打开。"""
    day = issue["day"]
    weekday = "一二三四五六日"[_date(day).weekday()]
    css = (_STATIC / "offline.css").read_text(encoding="utf-8")
    logo = _image(_STATIC / "masthead.png", "朝闻道日报 · Dawn Papers")
    cards = "\n".join(_card(card, n, day, evidence_by_id, summary_paths, (previous or {}).get(card["card_id"]))
                      for n, card in enumerate(issue["cards"], 1))
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<meta http-equiv="x-dns-prefetch-control" content="off">
<title>{day} · 朝闻道日报</title>
<style>{css}</style>
</head>
<body id="top">
<header>
<div class="date"><time datetime="{day}">{day.replace('-', '.')}</time> 星期{weekday}
<nav aria-label="翻期">{_adjacent(prev_day, '← 上一期')}{_adjacent(next_day, '下一期 →')}</nav></div>
<h1>{logo}</h1>
<div class="tools"><span>离线版</span><label><input type="checkbox" id="night" autocomplete="off">夜间模式</label></div>
</header>
<main>{cards}</main>
<footer><div>离线版只读。请启动朝闻道进行收藏、反馈和追加。<br>
翻期、查看 Markdown 和本地附件需保留资料库目录结构，访问原文需联网。</div>
<a href="#top">回到报头 ↑</a></footer>
</body>
</html>
"""
