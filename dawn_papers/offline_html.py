"""从已刊卡片和已核对的证据生成独立、只读的日报。"""

from base64 import b64encode
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
import re
from urllib.parse import quote, urlsplit


_STATIC = Path(__file__).with_name("static")
_BEIJING = timezone(timedelta(hours=8))


def _image(path, alt=""):
    data = b64encode(path.read_bytes()).decode("ascii")
    return f'<img alt="{alt}" src="data:image/png;base64,{data}">'


def _local(path, suffix):
    # 输入是未编码的库根相对路径。先拒绝非法段，再从 reports/ 换算。
    if (not isinstance(path, str) or not path.lower().endswith(suffix)
            or re.search(r"[\\:\x00-\x1f]", path)
            or any(not part or part.endswith((".", " ")) for part in path.split("/"))):
        return None
    return "../" + quote(path, safe="/")


def _web(url):
    if not isinstance(url, str) or re.search(r'[\s\\\x00-\x1f]', url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None:
            return url
    except ValueError:
        pass
    return None


def _link(url, label, cls=""):
    if not url:
        return ""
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


def _citation(item):
    """返回证据段落和精确定位入口。附件降级时不猜页码。"""
    pdf = _local(item.get("pdf"), ".pdf")
    preview = _local(item.get("preview"), ".png")
    url = _web(item.get("url"))
    page = item.get("page")
    valid_page = type(page) is int and page > 0
    target = None
    if pdf and valid_page:
        target = f"{pdf}#page={page}"
    elif (not pdf and not preview and page is None and item.get("excerpt")
          and item.get("source_id") != "arXiv" and not item.get("warning")):
        target = url

    location = [item.get("source_id"), item.get("version"), item.get("section")]
    if valid_page:
        location.append(f"第 {page} 页")
    title = escape(" · ".join(filter(None, location)))
    links = [
        _link(target if valid_page else pdf, f"PDF 第 {page} 页" if valid_page else "PDF"),
        _link(preview, "证据图"), _link(url, "原文 ↗"),
    ]
    excerpt = escape(item.get("excerpt") or "")
    warning = item.get("warning")
    if not warning and not any(links):
        warning = "暂无可用链接。"
    note = f'<p class="warning">{escape(warning)}</p>' if warning else ""
    return (f'<li><b>{title}</b><p>{excerpt}</p>{note}'
            f'<div class="links">{"".join(links)}</div></li>', target)


def _annotated(card, field, targets):
    text = card.get(field) or ""
    matches = []
    for claim in card.get("claims", []):
        needle = claim.get("text")
        url = targets.get(claim.get("evidence_id"))
        if claim.get("field") != field or not url or not needle or not re.search(r"\d", needle):
            continue
        start = text.find(needle)
        if start >= 0 and start == text.rfind(needle):
            matches.append((start, start + len(needle), url))

    # 有重叠或多重绑定时，保留原文，不任意选择一条依据。
    parts = []
    cursor = 0
    for match in sorted(matches):
        start, end, url = match
        if any(other is not match and other[0] < end and other[1] > start for other in matches):
            continue
        parts.append(escape(text[cursor:start]))
        parts.append(_link(url, text[start:end], "claim"))
        cursor = end
    return "".join(parts) + escape(text[cursor:])


def _card(card, number, day, evidence_by_id, summary_paths):
    key = card["card_id"]
    targets, refs, primary = {}, [], {}
    for index, ref in enumerate(card["evidence_ids"]):
        item = evidence_by_id.get(ref)
        if not item or item.get("event_id") not in card["event_ids"]:
            refs.append('<li class="warning">缺少对应证据。</li>')
            continue
        if index == 0:
            primary = item
        citation, targets[ref] = _citation(item)
        refs.append(citation)

    brief = card["kind"] == "brief"
    kind = "brief" if brief else "lead" if number == 1 else "regular"
    art = ""
    if kind == "lead":
        # 插图来自程序随附的静态资源，不读取资料库内的任何文件。
        path = next((p for p in (_STATIC / "art").glob("*.png")
                     if p.stem == key and not p.is_symlink() and p.is_file()), _STATIC / "sunrise.png")
        art = _image(path)

    badges = [card.get("direction"), card.get("source_id"), _published(card.get("event_at"), day, brief)]
    if brief:
        badges.extend(["短讯", card.get("publisher"), card.get("phase")])
    if card.get("follow_up_to"):
        badges.append("后续进展")
    meta = " · ".join(escape(value) for value in badges if value)
    original = card.get("original_title") or ""
    name = card.get("display_name") or card.get("product") or original.split(": ")[0] or card["source_id"]
    version = primary.get("version")
    if card["source_id"] == "GitHub Releases" and version and version not in name:
        name += " " + version
    title = _annotated(card, "title", targets)
    summary = _annotated(card, "summary", targets)
    detail = _annotated(card, "detail", targets)
    credits = [original] if original and original != name else []
    if brief and card.get("product") and card["product"] not in name:
        credits.append(card["product"])
    for field in ("authors", "institutions", "tags"):
        if card.get(field):
            credits.append(" · ".join(card[field]))
    byline = "".join(f'<p class="credit">{escape(line)}</p>' for line in credits)
    work = f'<div class="work">{escape(name)}</div>' if name else ""
    pdf = _link(_local(primary.get("pdf"), ".pdf"), "本地 PDF")
    source = _link(_web(primary.get("url")), "原文 ↗")
    note = _link(_local(summary_paths.get(key), ".md"), "Markdown 总结")
    return f"""<article class="{kind}">
<div class="intro"><div>
<div class="meta"><b>{number:02}</b>{meta}</div>
{work}<h2>{title}</h2><p>{summary}</p>
<div class="links">{pdf}{source}{note}</div>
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


def render_html(issue, evidence_by_id, summary_paths, prev_day, next_day) -> str:
    """以原刊序渲染，所有外部资料都只能由读者主动打开。"""
    day = issue["day"]
    weekday = "一二三四五六日"[_date(day).weekday()]
    css = (_STATIC / "offline.css").read_text(encoding="utf-8")
    logo = _image(_STATIC / "masthead.png", "朝闻道日报 · Dawn Papers")
    cards = "\n".join(_card(card, n, day, evidence_by_id, summary_paths)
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
