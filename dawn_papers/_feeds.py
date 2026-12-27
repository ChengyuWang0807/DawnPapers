"""将公开 JSON、RSS 和 Atom 转成候选。发现时间与正式发布时间分开。"""

from datetime import datetime
from email.utils import parsedate_to_datetime
import json
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from ._public import Text, clean, excerpt as public_excerpt, trusted


ARXIV = r"(\d{4}\.\d{4,5})(v[1-9]\d{0,5})?"
REPO = r"[\w-][\w.-]*/[\w-][\w.-]*"
BLOGS = {"openai.com": "OpenAI 官方博客", "deepmind.google": "Google DeepMind"}
STATUS = "https://status.openai.com/api/v2/incidents.json"
REPOS = ("anthropics/claude-code", "openai/codex", "vllm-project/vllm", "ggml-org/llama.cpp")


def stamp(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        dt = parsedate_to_datetime(value)
    return dt.isoformat() if dt.tzinfo else None


def publication(value):
    """日精度只供展示源站日期，不推算小时或使用收录时间。"""
    if value and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return stamp(value + "T00:00:00Z"), "day"
    return stamp(value), None


def candidate(material, source, key, title, url, excerpt, **extra):
    if not (key and clean(title) and trusted(url)):
        raise ValueError("缺少编号、题名或主出处")
    result = dict(material=material, kind="regular", source_id=source, external_id=str(key),
                  original_title=public_excerpt(clean(title, 500)), url=url,
                  excerpt=public_excerpt(clean(excerpt)),
                  published_at=None, event_at=None, verification="pending")
    result.update({k: v for k, v in extra.items() if v is not None})
    return result


def paper(identifier, title, summary, authors, **extra):
    match = re.fullmatch(ARXIV, identifier)
    if not match:
        raise ValueError("缺少 arXiv 编号")
    return candidate("paper", "arXiv", match[1], title, "https://arxiv.org/abs/" + identifier,
                     summary, version=match[2], authors=[clean(n, 100) for n in authors if n][:32],
                     **extra)


def entries(data, field=None):
    rows = json.loads(data)
    if field:
        rows = rows[field]
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        raise ValueError("列表响应异常")
    return rows


def hf_papers(data):
    for row in entries(data):
        p = row["paper"]
        yield paper(p["id"], p["title"], p.get("summary"), [a.get("name") for a in p.get("authors", [])],
                    published_at=stamp(p.get("publishedAt")), heat=int(p.get("upvotes") or 0),
                    listed_at=stamp(p.get("submittedOnDailyAt") or row.get("publishedAt")))


def models(data):
    for row in entries(data):
        name = row["id"]
        if row.get("private") or row.get("gated") or not re.fullmatch(REPO, name):
            continue
        tags = [clean(t, 60) for t in row.get("tags", []) if not t.startswith("region:")][:12]
        updated = stamp(row.get("lastModified"))
        created, precision = publication(row.get("createdAt"))
        yield candidate("model", "Hugging Face", name, name, "https://huggingface.co/" + name,
                        " ".join(tags), version=row.get("sha"), tags=tags, publisher=name.split("/")[0],
                        heat=int(row.get("likes") or 0), updated_at=updated,
                        published_at=created, date_precision=precision, display_name=name.split("/")[-1])


def projects(data):
    for row in entries(data, "items"):
        repo = row["full_name"]
        if row.get("private") or row.get("fork") or not re.fullmatch(REPO, repo):
            continue
        yield candidate("project", "GitHub", repo.casefold(), repo, "https://github.com/" + repo,
                        row.get("description"), repository_id=str(row["id"]), publisher=repo.split("/")[0],
                        tags=row.get("topics", [])[:10],
                        heat=int(row.get("stargazers_count", 0)), updated_at=stamp(row.get("pushed_at")))


def release_text(text, version):
    """剔除安装清单、签名、纯版本号、只改文案等不构成产品变化的发布。"""
    body = re.split(r"\b(?:website|attestations|full changelog|signed-off-by):", text,
                    maxsplit=1, flags=re.I)[0].strip()
    body = re.sub(r"\S+@\S+\.\S+", "", body)
    rest = re.sub(r"https?://\S+|#\d+", "", body, flags=re.I)
    rest = rest.casefold().replace(version.casefold().removeprefix("rust-").removeprefix("v"), "")
    rest = re.sub(r"^(?:(?:vllm|codex|cli|v|rust|[ .:-])+)?release notes\b", "", rest)
    # 混合公告按句检查，不能因为“修改内存说明”含有 memory 就判为能力变化。
    changes = re.split(r"[.;。；]\s+|\)\s+|\s+[•*]\s+", rest)
    rest = " ".join(x for x in changes if not re.search(
        r"\b(?:docs?|documentation|typos?|readme|wording|release notes|changelog|"
        r"comments?|spelling|descriptions?)\b|文档|说明文字|错别字", x))
    rest = re.sub(r"\b(?:what['’]s (?:new|changed)|release|version|bump|changes|pre-release|"
                  r"new features|bug fixes|rust|v|to|codex|cli|vllm|claude code|llama.cpp)\b", " ", rest)
    if len(re.findall(r"[a-z\u4e00-\u9fff]", rest)) < 10:
        return ""
    return body


def release(repo, version, title, body, *, updated=None, published=None):
    if repo not in REPOS or not re.fullmatch(r"[\w.+-]+", version):
        raise ValueError("版本链接不匹配")
    product = repo.split("/")[-1]
    return candidate("release", "GitHub Releases", repo + "/" + version, f"{product} · {title}",
                     f"https://github.com/{repo}/releases/tag/{version}", release_text(body, version),
                     version=version, updated_at=updated, published_at=published, event_at=published,
                     publisher=repo.split("/")[0], product=product, display_name=product,
                     tags=["版本更新"])


def release_details(html):
    page = Text(html, lambda t, a: "markdown-body" in (a.get("class") or "").split())
    match = re.search(r'released this\s*<relative-time[^>]*datetime="([^"]+)"', html)
    if not match or not (published := stamp(match[1])):
        raise ValueError("未确认正式发布时间")
    return page, published


def release_history(data, repo):
    html = data.decode()
    prefix = f"/{repo}/releases/tag/"
    sections = re.findall(r'<section\b[^>]*\bdata-release-anchor="[^"]+"[^>]*>(.*?)</section>', html, re.S)
    if not sections:
        # /latest 避开连续预发布淹没的稳定版。官网返回相对 og:url。
        page, date = release_details(html)
        link = page.meta.get("og:url", "").removeprefix("https://github.com")
        if not link.startswith(prefix):
            raise ValueError("发布页项目不一致")
        version = link[len(prefix):]
        yield release(repo, version, version, page.text(), published=date)
        return
    for section in sections:
        tag = re.search(r'href="' + re.escape(prefix) + r'([\w.+-]+)"', section)
        if tag and "released this" in section:
            page, date = release_details(section)
            yield release(repo, tag[1], tag[1], page.text(), published=date)


def xml_root(data):
    if b"<!" in data and re.search(br"<!DOCTYPE|<!ENTITY", data, re.I):
        raise ValueError("不支持的 XML 声明")
    return ET.fromstring(data.decode("utf-8-sig"))


def xml(data, source, repo=None):
    root = xml_root(data)
    rss = root.find("channel")
    if rss is not None and source in BLOGS.values():
        for item in rss.findall("item"):
            url = item.findtext("link", "").strip().rstrip("/")
            if not trusted(url, BLOGS) or BLOGS[urlsplit(url).netloc] != source:
                raise ValueError("博客出处异常")
            dt, precision = publication(item.findtext("pubDate", "").strip())
            yield candidate("blog", source, url, item.findtext("title"), url + "/",
                            Text(item.findtext("description", "")).text(), published_at=dt, event_at=dt,
                            publisher=source.split(" 官")[0], date_precision=precision)
        return
    if root.tag.split("}")[-1] != "feed" or source in BLOGS.values():
        raise ValueError("订阅格式不匹配")
    for item in root.findall("{*}entry"):
        title = item.findtext("{*}title")
        updated = stamp(item.findtext("{*}updated"))
        published = stamp(item.findtext("{*}published"))
        if source == "arXiv":
            identifier = item.findtext("{*}id").rsplit("/", 1)[-1]
            authors = [a.findtext("{*}name") for a in item.findall("{*}author")]
            yield paper(identifier, title, item.findtext("{*}summary"), authors, published_at=published,
                        event_at=updated or (published if identifier.endswith("v1") else None), updated_at=updated)
            continue
        url = item.find("{*}link").get("href")
        body = Text(item.findtext("{*}content", "")).text()
        if repo:
            prefix = f"https://github.com/{repo}/releases/tag/"
            version = url.removeprefix(prefix)
            if not url.startswith(prefix) or not re.fullmatch(r"[\w.+-]+", version):
                raise ValueError("发布链接不匹配")
            yield release(repo, version, title, body, updated=updated)
        elif source == "Claude Status":
            if not re.fullmatch(r"https://status\.claude\.com/incidents/[\w-]+", url):
                raise ValueError("事件地址异常")
            yield candidate("product", source, url.split("/")[-1], title, url, body, kind="brief",
                            publisher="Anthropic", product="Claude", direction="AI 产品",
                            published_at=published, event_at=updated or published, updated_at=updated)


def incidents(data):
    for row in entries(data, "incidents"):
        key = row["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError("事件编号异常")
        notes = [clean(x.get("body"), 500) for x in row["incident_updates"]]
        updated = stamp(row.get("updated_at"))
        yield candidate("product", "OpenAI Status", key, row["name"],
                        "https://status.openai.com/incidents/" + key, " ".join(notes),
                        kind="brief", product="OpenAI", publisher="OpenAI", direction="AI 产品",
                        event_at=updated, published_at=stamp(row["created_at"]), updated_at=updated)


def product_leads(data, radar=False):
    for row in entries(data, "events" if radar else "entries"):
        if not radar and (row.get("lang") != "zh-CN" or row.get("type") not in ("event", "news")):
            continue
        url = row.get("url" if radar else "source") or ""
        match = re.fullmatch(r"https://x\.com/(\w+)/status/(\d+)(?:\?.*)?", url)
        product = "Codex" if radar else clean(row.get("product"), 50)
        if match:
            author, key = match.groups()
            source = "X"
            url = url.split("?")[0]
        elif trusted(url, {"help.openai.com", "support.claude.com", "antigravity.google"}):
            author = urlsplit(url).hostname
            key = url
            source = "产品更新日志" if author == "antigravity.google" else "官方帮助中心"
        else:
            continue
        yield candidate("product", source, key, row.get("title") or row.get("summary") or product,
                        url, row.get("summary"), publisher=author, product=product, kind="brief",
                        direction="AI 产品", listed_at=stamp(row.get("announced_at")),
                        listed_day=row.get("date" if radar else "published"))


def antigravity_leads(data):
    dates = dict(re.findall(r'<time id="archive-time-(\d+)" datetime="([^"]+)"', data.decode()))
    matches = re.findall(r'<blockquote cite="(https://x\.com/(\w+)/status/(\d+))">(.*?)</blockquote>',
                         data.decode(), re.S)
    if not matches:
        raise ValueError("未找到可回查的公告索引")
    for url, author, key, body in matches:
        if key in dates:
            yield candidate("product", "X", key, "Antigravity · 额度线索", url, Text(body).text(),
                            kind="brief", direction="AI 产品", publisher=author, product="Antigravity",
                            listed_at=stamp(dates[key]))


def discussion(data):
    for row in entries(data, "hits"):
        url = row.get("url") or ""
        # 讨论热度只用于发现原始论文与仓库，不能独立证明结论。
        match = re.fullmatch(r"https?://arxiv\.org/abs/" + ARXIV, url)
        if match:
            yield paper(url.rsplit("/", 1)[-1], row["title"], "", [], heat=int(row.get("points") or 0))
        elif re.fullmatch("https://github.com/" + REPO + "/?", url):
            url = url.rstrip("/")
            repo = url.removeprefix("https://github.com/")
            yield candidate("project", "GitHub", repo.casefold(), repo, url, row["title"], tags=["社区线索"],
                            publisher=repo.split("/")[0], listed_at=stamp(row.get("created_at")),
                            heat=int(row.get("points") or 0))
