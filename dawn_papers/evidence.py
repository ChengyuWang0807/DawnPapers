"""已入围候选的原文复核。单次只处理一篇论文，不解析网页脚本。"""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import io
import json
from math import isfinite
from pathlib import Path
import re
from threading import Lock
import unicodedata
from urllib.parse import urlencode, urlsplit

from . import _feeds as feeds
from . import _public as net
from . import _updates as updates


_pdf_lock = Lock()  # PDFium 不支持并发调用。
_PDF_LIMIT = 48 * 1024 * 1024


def _normal(text):
    return "".join(x for x in unicodedata.normalize("NFKC", text).casefold() if x.isalnum())


def _paper_version(candidate, cancelled):
    key = candidate["external_id"]
    url = candidate["url"]
    match = re.fullmatch(r"https://arxiv\.org/abs/" + feeds.ARXIV, url)
    if not match or match[1] != key or candidate["source_id"] != "arXiv":
        raise ValueError("论文编号与链接不一致")
    version = candidate.get("version") or match[2]
    if version and (not re.fullmatch(r"v[1-9]\d{0,5}", version) or match[2] and match[2] != version):
        raise ValueError("论文版本与链接不一致")

    published = candidate.get("published_at")
    revised = candidate.get("updated_at") or candidate.get("event_at")
    if version == "v1":
        revised = published or revised
    if not version or not revised:
        # 无版本榜单的日期不是当前修订日期。旧版本的 [vN] 在页面中带 a 链接。
        html = net.get(url, cancelled).decode()
        meta = net.Text(html).meta
        actual = re.fullmatch(r"https://arxiv\.org/abs/" + feeds.ARXIV, meta.get("og:url", ""))
        if (not actual or actual[1] != key or
                _normal(meta.get("citation_title", "")) != _normal(candidate["original_title"])):
            raise ValueError("未能核对论文题名或版本")
        history = dict(re.findall(
            r"\[(v[1-9]\d{0,5})\]\s*(?:</a>\s*)?</strong>\s*([^<()]{1,64}? UTC)", html))
        latest = max(history, key=lambda v: int(v[1:]), default=None)
        current = actual[2] or latest
        if (not current or (version and version != current)
                or (not version and latest and current != latest)):
            raise ValueError("修订号与原文不一致")
        version = current
        revised = feeds.stamp(history.get(version))
        published = feeds.stamp(history.get("v1"))
    if not revised or not datetime.fromisoformat(revised).tzinfo:
        raise ValueError("缺少该修订的原始时间")
    if published and datetime.fromisoformat(published) > datetime.fromisoformat(revised):
        raise ValueError("修订早于首次发表")
    dates = dict(event_at=revised, updated_at=revised, published_at=published)
    return key + version, version, dates


def _text(doc, index):
    with closing(doc[index]) as page, closing(page.get_textpage()) as text:
        # PDFium 将行尾连字符读成控制符。还原纸面上的短横线，保留模型名和量级。
        return net.clean(text.get_text_bounded().replace("\x02", "-"), 18000)


def _preview(doc, index):
    with closing(doc[index]) as page:
        width, height = page.get_size()
        if not all(isfinite(x) and 1 < x <= 20000 for x in (width, height)):
            raise ValueError("证据页尺寸异常")
        with closing(page.render(scale=min(3.0, 1800 / max(width, height)))) as bitmap:
            with bitmap.to_pil() as image, io.BytesIO() as buf:
                image.save(buf, format="PNG")
                return buf.getvalue()


def _signals(text):
    # 摘要和表格里的基准常用缩写、驼峰命名或带连字符的名称。
    text = re.sub("[‐‑–]", "-", text)
    names = set(re.findall(r"\b(?:[A-Z][A-Z0-9]{2,}|[A-Z]\w*[a-z][A-Z]\w*)(?:-[\w]+)*\b", text))
    metrics = set(re.findall(r"\b(?:accuracy|precision|recall|success|throughput|latency|speedup|"
                             r"reward|pass@\d+|bleu|perplexity|f1|psnr|ssim|fps)\b", text.casefold()))
    numbers = set(re.findall(r"(?<![\w.])\d+(?:\.\d+[%×]?|[%×])(?!\w)", text))
    return names, metrics, numbers


def _result_excerpt(text, signals):
    names, metrics, numbers = signals
    best = (0, "")
    hits = re.finditer(r"\b(?:table\s+\d+|main results|experimental setup|"
                       r"(?:evaluation|experimental) results)\b", text, re.I)
    for n, hit in enumerate(hits):
        if n == 8:
            break
        start = max(0, hit.start() - 100)
        snippet = text[start:start + 1450]
        labels, measures, values = _signals(snippet)
        if not values and not re.search(r"\b\d{2,3}\b", snippet):
            continue
        # 数字只给有限的基础分；命中摘要的基准、指标和具体结果更重要。
        score = (min(4, len(values)) + 2 * min(5, len(names & labels))
                 + 2 * min(3, len(metrics & measures)) + 3 * min(2, len(numbers & values)))
        # 表题比正文中 “(Table 3)” 之类的跨页引用更可能包含实际数据。
        if re.match(r"Table\s+\d+(?:[.:]\s|\s+[A-Z])", text[hit.start():hit.start() + 32]):
            score += 2
        if re.search(r"\b(?:main results|end[- ]to[- ]end results|comparison|test set|benchmark results)\b",
                     snippet[:400], re.I):
            score += 3
        if re.search(r"\b(?:ablations?|(?:step-by-step|progressive|component) removal|"
                     r"training (?:data|set)|data(?:set)? (?:composition|statistics))\b",
                     text[:180] + " " + snippet[:300], re.I):
            score -= 8
        if re.match(r"(?:\d+\s+)?(?:appendix|appendices|supplementary material)\b", text, re.I):
            score -= 8
        if score > best[0]:
            best = score, snippet
    return best


def _pages(data, identifier, title, cancelled):
    import pypdfium2 as pdfium

    if not data.startswith(b"%PDF-"):
        raise ValueError("原件不是 PDF")
    with _pdf_lock, pdfium.PdfDocument(data) as doc:
        net.check(cancelled)
        if not len(doc):
            raise ValueError("空白论文")
        first = _text(doc, 0)
        marker = re.search(r"arXiv\s*:\s*" + feeds.ARXIV + r"\b", first, re.I)
        if not marker or marker[1] + (marker[2] or "") != identifier:
            raise ValueError("PDF 未标明对应论文及版本")
        name = _normal(title)
        if (not name or name not in _normal(first[:2400])) and (
                not name or name != _normal(doc.get_metadata_dict().get("Title", ""))):
            raise ValueError("PDF 题名不一致")
        if len(first) < 160:
            raise ValueError("论文首页没有可用文字")
        abstract = re.split(r"\babstract\b\s*[:.—-]?", first, maxsplit=1, flags=re.I)[-1].strip()
        chosen = [(0, (abstract if len(abstract) >= 120 else first)[:1400])]
        # 首页交代任务与结论。另找含条件及具体数字的实验或结果页，避开参考文献。
        signals = _signals(chosen[0][1])
        best = (0, 0, "")
        for index in range(1, min(len(doc), 24)):
            net.check(cancelled)
            text = _text(doc, index)
            if re.search(r"\b(?:references|bibliography)\b", text[:160], re.I):
                break
            if len(text) < 200:
                continue
            score, snippet = _result_excerpt(text, signals)
            if score > best[0]:
                best = (score, index, snippet)
        if best[0] >= 3:
            chosen.append(best[1:])
        for index, excerpt in chosen:
            net.check(cancelled)
            yield index + 1, excerpt, _preview(doc, index)


def _paper(candidate, folder, prefix, cancelled, already_seen):
    identifier, version, dates = _paper_version(candidate, cancelled)
    # 榜单常省略修订号。先按原始发布页确定版本，确认确有新内容才下载全文。
    if already_seen and already_seen(dict(candidate, version=version, **dates)):
        return None
    data = net.get("https://arxiv.org/pdf/" + identifier, cancelled, limit=_PDF_LIMIT, timeout=40)
    url = "https://arxiv.org/abs/" + identifier
    assets, refs = {}, []
    files = {"paper.pdf": data}
    for page, text, png in _pages(data, identifier, candidate["original_title"], cancelled):
        preview = f"img-{prefix}-{page}"
        name = f"page-{page}.png"
        files[name] = png
        assets[preview] = name
        refs.append(dict(evidence_id=f"ev-{prefix}-{len(refs)+1}", event_id=candidate["event_id"],
                         source_id="arXiv", version=version, url=url, excerpt=net.excerpt(text),
                         asset_id="pdf-" + prefix, preview_id=preview, page=page))
    if not refs:
        raise ValueError("没有可核对的物理页")
    assets["pdf-" + prefix] = "paper.pdf"
    created = []
    try:
        if folder.resolve(strict=True) != folder.absolute() or any(folder.iterdir()):
            raise ValueError("需要独立空目录")
        for name, payload in files.items():
            net.check(cancelled)
            path = folder / name
            with path.open("xb") as f:
                created.append(path)
                f.write(payload)
        net.check(cancelled)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return refs, assets, dates


_RECURRING = re.compile(
    r"\b(?:(?:every|each) (?:(?:other|\d+|[a-z]+) )?(?:minutes?|hours?|days?|weeks?|months?|years?|"
    r"morning|evening|night|midnight|noon|(?:mon|tues|wednes|thurs|fri|satur|sun|week)day|weekend|\d+[hm])|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun|week)days|weekends|(?:once|twice|\d+ times) (?:a|per) (?:hour|day|week|month)|"
    r"(?:hourly|daily|weekly|monthly)(?=$|,| (?:at|on|from|we|for|basis)\b)|routinely|regularly)\b"
)


def _reset_phase(text, author):
    """仅用已核对作者和编号的原帖判断，不能从同帖另一个动作借用额度或时态。"""
    text = text.casefold().replace("’", "'")
    if re.search(r"\b(?:might|maybe|rumor|joke|hopefully|not|never|if|would|could|no)\b|n't\b|\?", text):
        raise ValueError("公告含义待核")
    done = planned = issuing = underway = False
    # 保留 “Plus reset was delayed, but done now” 的主语；独立的下一动作分开判断。
    clauses = re.split(r"[.!;]+|(?:,\s*|\s+(?:and|but)\s+)(?=(?:and )?(?:we\b|will\b|"
                       r"another\b|tomorrow\b|expect\b|(?:the )?(?:next one\b|(?:next )?(?:quota |usage )?reset\b)))", text)
    for clause in clauses:
        clause = clause.strip()
        if not clause or re.search(
                r"\b(?:timers?|countdown|clock|passwords?|credentials?|keys?|tokens?|settings?|"
                r"cache|buttons?|links?|schedule|reset (?:time|date|reminder)|internal|sandbox|tests?|demo)\b",
                clause):
            continue
        # 周期规则不代表临时重置。保留同帖其他分句中的独立公告。
        if _RECURRING.search(clause):
            continue
        future = re.search(r"(?:'ll|\bwill|tomorrow|going to|next week|expect|scheduled|lands?|landing)\b", clause)
        if done and future and re.search(r"\b(?:(?:another|next) (?:one|reset)|do so again)\b", clause):
            planned = True
            continue
        if not re.search(r"\breset(?:ting|s)?\b", clause):
            continue
        if re.search(r"\b(?:banked reset|reset credits?|reset vouchers?)\b", clause):
            if future:
                planned = True
            elif re.search(r"\b(?:issued|granted|given)\b", clause):
                issuing = True
            continue
        scoped = re.search(r"\b(?:quotas?|usage|limits?|allowances?)\b|"
                           r"\b(?:plus|pro|codex|chatgpt|gemini|claude) reset\b", clause)
        if not scoped:
            # Tibo 的简短公告允许省略额度主语，但不能把任意 “we reset X” 当成兑现。
            if author != "thsottiaux":
                continue
            if future and re.search(r"\b(?:global |another )?reset (?:will |lands? |landing |tomorrow)|"
                                    r"\b(?:expect|will) (?:a |another )?reset\b", clause):
                planned = True
            elif re.fullmatch(r"(?:(?:we(?:'ve| have)? )?(?:just )?reset(?: for)? everyone|"
                              r"(?:we(?:'ve| have)? )?just reset(?: codex)?|we(?:'ve| have) reset|"
                              r"(?:global )?reset (?:is )?(?:live|done(?: now)?|completed?))", clause):
                done = True
            continue
        if future:
            planned = True
        elif re.search(r"\b(?:we(?:'ve| have)?|just|has been|have been)\s+(?:just )?reset\b|"
                       r"\breset\b.{0,45}\b(?:done now|is done|completed?|is (?:now )?live)\b", clause):
            done = True
        elif re.search(r"\bresetting\b", clause):
            underway = True
    if done:
        return "兑现及预告" if planned else "兑现"
    if issuing:
        return "已发券"
    if planned:
        return "预告"
    if underway:
        return "进行中"
    raise ValueError("缺少明确的公告原文")


def _post_link(row):
    url = row.get("url")
    if not isinstance(url, str):
        return None
    match = re.fullmatch(r"https://x\.com/(\w+)/status/(\d{17,19})", url)
    if (match and match[2] == row.get("external_id") and
            match[1].lower() in {"thsottiaux", "openai", "claudedevs", "claudeai",
                                 "_mohansolo", "kevinhou22", "antigravity"}):
        return match
    return None


def post_batch(originals):
    """X 编号高位仅用于预排。保留两类重点产品的最新线索，其余共用四条核验预算。"""
    posts = {}
    for row in originals:
        match = _post_link(row)
        if match:
            posts.setdefault(int(match[2]), row)
    priority, others = {}, []
    for key in sorted(posts, reverse=True):
        row = posts[key]
        product = str(row.get("product", "")).strip().casefold()
        if product in ("codex", "antigravity") and product not in priority:
            priority[product] = row
        else:
            others.append(row)
    return [*priority.values(), *others][:4]


def _post(candidate, cancelled):
    """索引只用于发现。公开嵌入原文不可读时，不沿用聚合站文案。"""
    match = _post_link(candidate)
    if not match:
        raise ValueError("非监测账号或编号异常")
    url = candidate["url"]
    data = json.loads(net.get("https://publish.x.com/oembed?" +
                              urlencode({"url": url, "omit_script": "true"}), cancelled))
    if not re.fullmatch(r"https://(?:twitter|x)\.com/" + match[1], data["author_url"], re.I):
        raise ValueError("发布者不一致")
    body = data["html"]
    canonical = re.compile(r"https://(?:twitter|x)\.com/" + match[1] + "/status/" + match[2]
                           + r"(?:\?[^\"'\s<>]*)?", re.I)
    links = re.findall(r"""<a\b[^>]*?\bhref=["']([^"']+)["']""", body, re.I)
    if (not canonical.fullmatch(data.get("url", "")) or not links
            or not canonical.fullmatch(links[-1])):
        raise ValueError("原帖不一致")
    text = net.Text(body, lambda t, a: t == "p").text()
    phase = _reset_phase(text, match[1].lower())
    # 仅从已核实的原帖编号还原发帖时刻，不据此推断额度生效或个人到账。
    published = datetime.fromtimestamp(((int(match[2]) >> 22) + 1288834974657) / 1000,
                                       timezone.utc).isoformat()
    return text, dict(phase=phase, original_title=text[:160], publisher=data.get("author_name") or match[1],
                      event_at=published, published_at=published)


def _web(candidate, cancelled):
    url, material, source = candidate["url"], candidate["material"], candidate["source_id"]
    if not net.trusted(url):
        raise ValueError("公开地址不受支持")
    host = urlsplit(url).netloc
    path = urlsplit(url).path
    version = candidate.get("version")
    changes = {}
    if material == "release" and source == "GitHub Releases":
        repo, sep, tag = path.lstrip("/").partition("/releases/tag/")
        if (host != "github.com" or repo not in feeds.REPOS or not sep or tag != version
                or not re.fullmatch(r"[\w.+-]+", tag)):
            raise ValueError("版本链接不匹配")
        html = net.get(url, cancelled).decode()
        page, dt = feeds.release_details(html)
        canonical = page.meta.get("og:url", "").removeprefix("https://github.com")
        matches = canonical == path if canonical else re.search(
            r"(?<![\w.-])" + re.escape(tag) + r"(?![\w.-])", page.meta.get("og:title", ""))
        if not matches:
            raise ValueError("版本页不匹配")
        changes.update(event_at=dt, published_at=dt)
        text = feeds.release_text(page.text(), tag)
        if not text:
            raise ValueError("缺少实质变更")
        if re.search(r"(?i)(?:^|[._-]|\d)(?:alpha|beta|rc|preview)(?:[.-]?\d*)\b", tag):
            changes["tags"] = ["预发布"]
            text = "预发布版本 " + tag + "。 " + text
    elif material == "blog" and feeds.BLOGS.get(host) == source:
        if not path.startswith(("/index/", "/blog/", "/research/")):
            raise ValueError("博客路径异常")
        html = net.get(url, cancelled).decode()
        page = net.Text(html, lambda t, a: t in ("article", "main"))
        title = _normal(candidate["original_title"])
        if not title or (title not in _normal(page.meta.get("og:title", "")) and
                         title != _normal(net.Text(html, lambda t, a: t == "h1").text())):
            raise ValueError("官方题名不匹配")
        # DeepMind 的 RSS pubDate 有时对应最后修订时间。
        published, precision = feeds.publication(page.meta.get("article:published_time"))
        modified = feeds.stamp(page.meta.get("article:modified_time"))
        listed = candidate.get("published_at")
        if not published and listed and (
                not modified or datetime.fromisoformat(listed) != datetime.fromisoformat(modified)):
            published = listed
            precision = candidate.get("date_precision")
        changes.update(event_at=published, published_at=published)
        if precision or candidate.get("date_precision"):
            changes["date_precision"] = precision
        if modified:
            changes["updated_at"] = modified
        text = page.text()
    elif material == "model" and source == "Hugging Face":
        name = candidate["external_id"]
        if (not re.fullmatch(feeds.REPO, name) or url != "https://huggingface.co/" + name
                or not re.fullmatch("[0-9a-f]{40}", version or "")):
            raise ValueError("缺少公开模型版本")
        raw = net.get(url + "/raw/" + version + "/README.md", cancelled, limit=700000).decode()
        raw = re.sub(r"\A---\s*\n.*?\n---\s*\n", "", raw, flags=re.S)
        if raw.lstrip().lower().startswith(("<!doctype", "<html")):
            raise ValueError("模型卡无效")
        text = net.Text(raw).text()
        url += "/blob/" + version + "/README.md"
        # 仓库最后一次提交仅作修订线索，不据此声称模型发布。
        changes["event_at"] = candidate.get("published_at")
    elif material == "project" and source == "GitHub":
        if host != "github.com" or not re.fullmatch("/" + feeds.REPO, path):
            raise ValueError("仓库路径异常")
        page = net.Text(net.get(url, cancelled).decode(), lambda t, a: t == "article")
        if path[1:].lower() not in page.meta.get("og:title", "").lower():
            raise ValueError("仓库名称不匹配")
        text = page.text()
    elif material == "product" and source in ("OpenAI Status", "Claude Status"):
        domain = "status.openai.com" if source == "OpenAI Status" else "status.claude.com"
        if host != domain or path != "/incidents/" + candidate["external_id"]:
            raise ValueError("状态页地址不匹配")
        page = net.Text(net.get(url, cancelled).decode(), lambda t, a: t == "body")
        heading = candidate["original_title"]
        text = page.text(6000)
        pos = text.find(heading)
        if pos < 0 or heading not in page.meta.get("og:title", ""):
            raise ValueError("状态页事件不匹配")
        text = text[pos:pos + 1250]
        changes.update(phase="已恢复" if re.search(r"\bResolved\b", text[:250]) else "已确认",
                       event_at=candidate.get("updated_at") or candidate.get("event_at") or
                       candidate.get("published_at"))
    elif material == "product" and source == updates.SOURCE and url in updates.LOGS:
        url, text, changes = updates.confirm(candidate, cancelled)
    elif material == "product" and source == "X":
        text, changes = _post(candidate, cancelled)
    elif material == "product" and source == "官方帮助中心" and host in (
            "help.openai.com", "support.claude.com") and "/articles/" in path:
        html = net.get(url, cancelled).decode()
        page = net.Text(html, lambda t, a: t in ("main", "article"))
        title = page.meta.get("og:title", "").split("|")[0].strip()
        text = page.text()
        if not title or title not in text:
            raise ValueError("帮助页缺少正文")
        # 只用官方页面修订时间。索引日期和正文中的相对时间都不能证明已重置。
        modified = page.meta.get("article:modified_time")
        match = re.search(r'"updatedAt",(\d{10}(?:\.\d+)?),"fetchedAt"', html.replace('\\"', '"'))
        if modified:
            changes["event_at"] = feeds.stamp(modified)
        elif match:
            changes["event_at"] = datetime.fromtimestamp(float(match[1]), timezone.utc).isoformat()
        changes.update(phase="规则更新", original_title=title,
                       publisher="OpenAI" if host == "help.openai.com" else "Anthropic")
    else:
        raise ValueError("没有可核验的原始发布页")
    if material == "product" and not (changes.get("event_at") and changes.get("phase")):
        raise ValueError("缺少原始公告时间或阶段")
    if len(text) < 24 and source != "X":
        raise ValueError("原文内容不足")
    return url, text, changes


def verify(candidate, folder, *, cancelled, already_seen=None):
    """已见版本返回 None。不能访问或无法匹配时返回空证据，保留为线索。"""
    if cancelled():
        return [], {}
    event = candidate["event_id"]
    prefix = event if re.fullmatch(r"[\w.-]{1,90}", event, re.ASCII) else hashlib.sha256(
        event.encode()).hexdigest()[:24]
    try:
        if candidate["material"] == "paper":
            paper = _paper(candidate, Path(folder), prefix, cancelled, already_seen)
            if paper is None:
                return None
            refs, assets, dates = paper
            candidate.update(dates, version=refs[0]["version"], url=refs[0]["url"], verification="verified")
            return refs, assets
        url, text, changes = _web(candidate, cancelled)
        net.check(cancelled)
        text = net.excerpt(text)
        if "original_title" in changes:
            changes["original_title"] = net.excerpt(changes["original_title"])
        ref = dict(evidence_id=f"ev-{prefix}-1", event_id=event, source_id=candidate["source_id"],
                   url=url, excerpt=text)
        if candidate.get("version"):
            ref["version"] = candidate["version"]
        candidate.update(changes, verification="verified", excerpt=text)
        if not candidate.get("date_precision"):
            candidate.pop("date_precision", None)
        return [ref], {}
    except (OSError, HTTPException, KeyError, TypeError, ValueError, RuntimeError, OverflowError):
        return [], {}
