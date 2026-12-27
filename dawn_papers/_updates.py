"""官方产品日志。日期只取原始条目，正文按来源短时复用，不缓存用户查询。"""

from datetime import datetime, timezone
from hashlib import sha256
import re
from time import monotonic

from . import _feeds as feeds
from . import _public as net

SOURCE = "产品更新日志"
GEMINI = "https://aistudio.google.com/docs/changelog"
ANTIGRAVITY = "https://antigravity.google/docs/changelog/"
OPENAI = "https://developers.openai.com/api/docs/changelog"
CODEX = "https://learn.chatgpt.com/docs/changelog"
CHATGPT = "https://help.openai.com/en/articles/6825453-chatgpt-release-notes"
_CACHE = {}


def _plain(markdown, limit=1800):
    text = re.sub(r"\[([^\]\n]{1,200})\]\([^)\n]{1,500}\)", r"\1", markdown)
    return net.clean(text.replace("**", "").replace(chr(96), ""), limit)


def _day(label):
    # 只有日期的日志以 UTC 零点保存日期键，绝不推算具体生效时刻。
    return feeds.stamp(label + " 00:00:00 GMT")


def _entry(url, date, title, body, *, key=None, version=None, anchor=None):
    product, publisher, _, _ = LOGS[url]
    if not date or not title or not body:
        raise ValueError("官方日志缺少日期、标题或正文")
    if key is None:
        # 帮助中心原编号使用 Text.text() 默认截取的前 1800 字。
        key = date[:10] + "-" + sha256(title[:1800].encode()).hexdigest()[:16]
    # 在摘录截短前比较原文。仅用于同批镜像识别，不替换原有事件编号。
    mirror = None
    if url in (CODEX, CHATGPT):
        mirror = sha256((net.clean(title, None) + "\n" + body).encode()).hexdigest()
    return feeds.candidate("product", SOURCE, product + "/" + key, title, url, body,
                           kind="brief", product=product, publisher=publisher, direction="AI 产品",
                           version=version, published_at=date, event_at=date, date_precision="day",
                           anchor=anchor, mirror_digest=mirror)


def _gemini(data):
    chunks = re.split(r"(?m)^## ([A-Za-z]+ \d{1,2}, \d{4}) \{#([\d-]+)\}\s*$", data.decode())
    for date, anchor, content in zip(chunks[1::3], chunks[2::3], chunks[3::3]):
        body = _plain(content).lstrip("* ")
        yield _entry(GEMINI, _day(date), body.split(":")[0][:135], body, key=anchor, anchor=anchor)


def _openai(data):
    chunks = re.split(r"(?m)^### [a-zA-Z]+, (\d{4})\s*$", data.decode())
    for year, month in zip(chunks[1::2], chunks[2::2]):
        days = re.split(r"(?m)^#### ([A-Za-z]+ \d{1,2})\s*$", month)
        for date, item in zip(days[1::2], days[2::2]):
            body = _plain(item)
            yield _entry(OPENAI, _day(date + ", " + year), body[:120], body)


def _chatgpt(data):
    # 每条公告须有本段日期，不能借用帮助中心整体的 Updated 时间。
    chunks = re.split(r"<h1\b[^>]*>(.*?)</h1>", data.decode(), flags=re.S)
    for heading, section in zip(chunks[1::2], chunks[2::2]):
        date = net.Text(heading).text()
        if not re.fullmatch(r"[A-Za-z]+ \d{1,2}, \d{4}", date):
            continue
        items = re.split(r"<h2\b[^>]*>(.*?)</h2>", section, flags=re.S)
        for title, item in zip(items[1::2], items[2::2]):
            text = net.Text(item).text(None)
            if text:
                yield _entry(CHATGPT, _day(date), net.Text(title).text(None), text)


def _codex(data):
    channel = feeds.xml_root(data).find("channel")
    if channel is None:
        raise ValueError("官方订阅格式异常")
    for item in channel.findall("item"):
        link = item.findtext("link", "")
        anchor = link.partition("#")[2]
        # GitHub 版本由 Releases 独立核实，避免同版重复入选。
        if anchor.startswith("github-release-"):
            continue
        if (not link.startswith(("https://developers.openai.com/codex/changelog/",
                                 CODEX + "#", CODEX + "/#"))
                or not re.fullmatch(r"[\w.-]+", anchor)):
            continue
        body = _plain(item.findtext("{*}encoded", ""), None)
        if body:
            yield _entry(CODEX, feeds.stamp(item.findtext("pubDate")), item.findtext("title"),
                         body, key=anchor, anchor=anchor)


def _antigravity(data):
    for attrs, content in re.findall(r"<article\b([^>]*)>(.*?)</article>", data.decode(), re.S):
        key = re.search(r'\bid="(rel-[\w.-]+)"', attrs)
        date = re.search(r'\bdata-release-time="(\d{13})"', attrs)
        if not key or not date:
            continue
        day = datetime.fromtimestamp(int(date[1]) / 1000, timezone.utc).isoformat()
        body = net.Text(content).text()
        yield _entry(ANTIGRAVITY, day, "Antigravity " + key[1][4:] + " · " + body[:110],
                     body, key=key[1], anchor=key[1], version=key[1].split("-")[-1])


LOGS = {
    GEMINI: ("Gemini API", "Google", GEMINI + ".md", _gemini),
    ANTIGRAVITY: ("Antigravity", "Google", ANTIGRAVITY, _antigravity),
    OPENAI: ("OpenAI API", "OpenAI", OPENAI + ".md", _openai),
    CODEX: ("ChatGPT 与 Codex", "OpenAI", CODEX + "/rss.xml", _codex),
    CHATGPT: ("ChatGPT", "OpenAI", CHATGPT, _chatgpt),
}


def read(url, cancelled):
    net.check(cancelled)
    expires, rows = _CACHE.get(url, (0, ()))
    if monotonic() >= expires:
        _, _, endpoint, parse = LOGS[url]
        data = net.get(endpoint, cancelled, limit=7_000_000) if url == CODEX else net.get(endpoint, cancelled)
        rows = []
        for row in parse(data):
            net.check(cancelled)
            rows.append(row)
            if url != ANTIGRAVITY and len(rows) >= 80:
                break
        # Antigravity 按 App、CLI、IDE 分组，不能只读第一组。
        if url == ANTIGRAVITY:
            rows.sort(key=lambda row: row["event_at"], reverse=True)
            rows = rows[:80]
        if not rows:
            raise ValueError("官方更新日志格式变化")
        _CACHE[url] = monotonic() + 120, rows
    return [row.copy() for row in rows]


def confirm(candidate, cancelled):
    url = candidate["url"]
    for row in read(url, cancelled):
        if row["external_id"] != candidate["external_id"]:
            continue
        if row.get("anchor"):
            url += "#" + row["anchor"]
        changes = {k: row[k] for k in ("product", "publisher", "original_title", "event_at",
                                      "published_at", "date_precision", "version") if k in row}
        changes["phase"] = "更新公告"
        return url, row["excerpt"], changes
    raise ValueError("未找到对应的官方更新条目")
