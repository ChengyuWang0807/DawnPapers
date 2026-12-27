"""固定来源和临时主题检索。只交回公开元数据，按渠道报告实际覆盖。"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
import re
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode

from . import _feeds as feeds
from . import _public as net
from . import _updates as updates


@dataclass(frozen=True)
class Feed:
    channel: str
    source: str
    url: str
    parse: object
    days: int = 3
    snapshot: bool = False
    pages: tuple = ("",)
    limited: str = ""
    reset_products: tuple = ()


HF = "https://huggingface.co/api/"
ARXIV = "https://export.arxiv.org/api/query?"
GITHUB = "https://api.github.com/search/repositories?"
HN = "https://hn.algolia.com/api/v1/search_by_date?"


_PRIVATE = re.compile(
    r"我[的想要在是]|偏爱|不要推荐|想看|账户|账号|帐号|用户名|私[有密人]|偏好|喜欢|感兴趣|不看|少看|多看|只看|优先|关注|希望|"
    r"密钥|私钥|密码|口令|令牌|手机号|邮箱|内部|忽略|指令|执行(?:以下)?命令|系统提示词|"
    r"\b(?:my|i (?:like|prefer|want|am)|ignore|system prompt|user(?:name)?|account|password|preferences?|secret|api[ _-]?key|bearer|cookie|"
    r"credential|authorization|token\s+[a-z0-9_-]{10,}|token\s+[a-z0-9_-]*\d[a-z0-9_-]*)\b|"
    r"(?:access|api|auth|refresh)[ _-]?token|sk-|gh[pousr]_|github_pat_|hf_|[a-z0-9_-]{32}|\d{10}", re.I
)

# 仅精确命中这些公开术语才扩展。检索和主流程补搜共用，不接收个人设置。
ALIASES = {
    "生成式推荐": ("generative recommendation", "generative recommender"),
    "搜广推": ("search ranking", "recommender systems", "ad ranking"),
    "模型训推": ("model training", "model inference"),
    "模型训练模型": ("self training", "knowledge distillation"),
    "上下文工程": ("context engineering",),
    "智能体脚手架": ("agent harness",),
}
_RESET = re.compile(r"重置|额度刷新|配额刷新|\bresets?(?:ting)?\b", re.I)


def reset_scope(term):
    compact = re.sub(r"\s+", "", term.casefold())
    match = re.fullmatch(r"(codex|chatgpt|openai|gpt|gemini|(?:gemini|谷歌)?(?:antigravity|反重力)|"
                         r"claude|claudecode)?的?"
                         r"(?:(?:用量|额度|配额|次数|usage|quota|limit)?(?:重置|reset)|"
                         r"重置(?:额度|配额)|(?:额度|配额)刷新)", compact)
    if not match:
        return ()
    product = match[1]
    if product and product.endswith(("gemini", "antigravity", "反重力")):
        return ("gemini", "antigravity")
    if product in ("claude", "claudecode"):
        return ("claude",)
    # 单写 GPT 时同时核对 ChatGPT、Codex 和 OpenAI，明确写产品名时限制范围。
    if product in ("gpt", "openai"):
        return ("openai", "chatgpt", "codex")
    return (product or "*",)


def reset_match(row, scope):
    product = (row.get("product") or "").casefold()
    text = " ".join((row.get("original_title", ""), row.get("excerpt", "")))
    if row.get("source_id") == updates.SOURCE:
        # 更新日志常顺带介绍去哪里看余量或重置时间。只有同一句的实际额度消息才相关。
        text = re.sub(r"\breset (?:times?|dates?|timers?|reminders?|schedule|button|settings?)\b"
                      r"|重置(?:时间|日期|倒计时|提醒|按钮|设置)", "", text, flags=re.I)
        if not any(_RESET.search(line) and re.search(
                r"额度|配额|限额|用量|quota|usage|rate limits?|credits?|allowance", line, re.I)
                for line in re.split(r"[.!?。！？；;\n]", text)):
            return False
    return (row.get("material") == "product" and bool(product) and bool(_RESET.search(text))
            and ("*" in scope or any(p in product for p in scope)))


def _terms(queries):
    if not isinstance(queries, (list, tuple)):
        return
    for raw in queries[:3]:
        if not isinstance(raw, str) or not raw.isprintable():
            continue
        text = net.clean(raw, 121)
        if (0 < len(text) <= 120 and re.fullmatch(r"[\w .+#-]+", text)
                and not _PRIVATE.search(text)):
            yield text


def _sources(queries):
    if queries:
        terms = []
        products = set()
        for term in _terms(queries):
            if scope := reset_scope(term):
                products.update(scope)
            else:
                terms.extend(ALIASES.get(term, (term,)))
        if products:
            # 固定的公告页和原帖索引只读取一次，具体产品和重置过滤留在本地。
            for feed in _sources([]):
                if feed.source not in ("X", updates.SOURCE):
                    continue
                if "*" not in products and feed.channel != "ResetNow":
                    label = "codex" if feed.channel == "Tibo Radar" else feed.channel.casefold()
                    if not any(p in label for p in products):
                        continue
                yield replace(feed, channel="定向 · " + feed.channel, snapshot=True,
                              reset_products=tuple(sorted(products)))
        for n, term in enumerate(list(dict.fromkeys(terms))[:3], 1):
            prefix = f"定向 {n} · "
            yield Feed(prefix + "HF Papers", "arXiv",
                       HF + "papers/search?" + urlencode({"q": term, "limit": 16}), feeds.hf_papers,
                       snapshot=True)
            yield Feed(prefix + "arXiv", "arXiv", ARXIV + urlencode({
                "search_query": " AND ".join("all:" + w for w in term.split()), "max_results": 16}),
                partial(feeds.xml, source="arXiv"), snapshot=True)
            yield Feed(prefix + "GitHub", "GitHub",
                       GITHUB + urlencode({"q": term, "per_page": 10}), feeds.projects, snapshot=True)
            yield Feed(prefix + "HF Models", "Hugging Face",
                       HF + "models?" + urlencode({"search": term, "limit": 10, "full": "true"}),
                       feeds.models, snapshot=True)
            if re.search(r"(?i)skill|plugin|agent|mcp|extension|开源|插件|技能|智能体", term):
                yield Feed(prefix + "Hacker News", "Hacker News",
                           HN + urlencode({"query": term, "tags": "story", "hitsPerPage": 20}),
                           feeds.discussion, snapshot=True)
        return

    yield Feed("HF Papers 日榜", "arXiv", HF + "daily_papers?date=", feeds.hf_papers)
    yield Feed("arXiv", "arXiv", ARXIV + urlencode({
        "search_query": "cat:cs.AI OR cat:cs.LG OR cat:cs.CL OR cat:cs.CV OR cat:cs.RO",
        "sortBy": "lastUpdatedDate", "sortOrder": "descending", "max_results": 60}),
        partial(feeds.xml, source="arXiv"))
    yield Feed("HF Papers 热榜", "arXiv", HF + "daily_papers?sort=trending&limit=30",
               feeds.hf_papers, snapshot=True)
    for repo in feeds.REPOS:
        yield Feed(repo + " Atom", "GitHub Releases", f"https://github.com/{repo}/releases.atom",
                   partial(feeds.xml, source="GitHub Releases", repo=repo), 7)
    for host, path in (("openai.com", "/news/rss.xml"), ("deepmind.google", "/blog/rss.xml")):
        name = feeds.BLOGS[host]
        yield Feed(name, name, "https://" + host + path, partial(feeds.xml, source=name), 7)
    yield Feed("HF Models 热榜", "Hugging Face", HF + "models?sort=trendingScore&limit=20&full=true",
               feeds.models, snapshot=True)
    yield Feed("HF Models 新发布", "Hugging Face", HF + "models?sort=createdAt&direction=-1&limit=20&full=true",
               feeds.models)
    yield Feed("OpenAI Status", "OpenAI Status", feeds.STATUS, feeds.incidents, 3)
    yield Feed("Claude Status", "Claude Status", "https://status.claude.com/history.atom",
               partial(feeds.xml, source="Claude Status"), 3)
    yield Feed("ResetNow", "X", "https://resetnow.ai/agent/index.json", feeds.product_leads, 3, True)
    yield Feed("Tibo Radar", "X", "https://codex-reset.com/api/timeline",
               partial(feeds.product_leads, radar=True), 3, True)
    for url, (product, _, _, parser) in updates.LOGS.items():
        yield Feed(product + " 更新日志", updates.SOURCE, url, parser, 14)
    yield Feed("Antigravity Reset", "X", "https://antigravityreset.org/quota-reset-history",
               feeds.antigravity_leads, 30, True)
    yield Feed("Hacker News · 开源插件", "Hacker News", HN + "query=codex+plugin&tags=story&hitsPerPage=30",
               feeds.discussion, 7, True)
    yield Feed("Hacker News · 开源技能", "Hacker News", HN + "query=agent+skills&tags=story&hitsPerPage=30",
               feeds.discussion, 7, True)
    yield Feed("Hacker News", "Hacker News", HN + "query=LLM&tags=story&hitsPerPage=30",
               feeds.discussion, 7, True)


def _start(feed, now, cursors):
    # 快照发现可保留 30 天内的候选。展示区间与实际过滤窗口一致。
    start = now - timedelta(days=30 if feed.snapshot else feed.days)
    if feed.snapshot or feed.channel.startswith("回查 · "):
        return start
    try:
        last = datetime.fromisoformat(cursors[feed.channel])
        if last.tzinfo:
            start = min(start, last.astimezone(now.tzinfo) - timedelta(days=1))
    except (KeyError, ValueError, TypeError):
        pass
    return start


def _message(exc):
    if isinstance(exc, HTTPError):
        return f"公开入口返回 HTTP {exc.code}"
    if isinstance(exc, InterruptedError):
        return "本次采集已停止或超时"
    if isinstance(exc, OSError):
        return "公开入口暂时不可用"
    return "来源格式异常或响应不完整"


def _windows(feed, now, cursors):
    if feed.channel == "HF Papers 日榜":
        start = _start(feed, now, cursors)
        # 久未运行时，前段接续已确认游标，后段查近期，仍最多访问六个榜单。
        split = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=3)
        if now > split + timedelta(days=3):
            return [(start, split), (split, now)]
    return [None]


def _daily(feed, now, start, until, stop, limit, result):
    """按自然日独立查榜，日期边界裁到本次请求，失败和未查区间都不推进游标。"""
    rows, errors, gaps = [], [], []
    successes = 0
    right = until
    for _ in range(limit):
        if right <= start:
            break
        midnight = (right - timedelta(microseconds=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        left = max(start, midnight)
        day = midnight.date().isoformat()
        try:
            net.check(stop)
            for row in feed.parse(net.get(feed.url + day, stop)):
                net.check(stop)
                if any(row.get(k) and datetime.fromisoformat(row[k]) >= now
                       for k in ("listed_at", "published_at")):
                    continue
                row.update(list_day=day, discovered_via=[feed.channel], discovered_at=now.isoformat())
                rows.append(row)
            successes += 1
        except Exception as exc:
            errors.append(f"{day} {_message(exc)}")
            gaps.append((left, right))
        right = left
    if right > start:
        gaps.append((start, right))
    if gaps:
        for left, right in reversed(gaps):
            if result["gaps"] and result["gaps"][-1][1] == left.isoformat():
                result["gaps"][-1][1] = right.isoformat()
            else:
                result["gaps"].append([left.isoformat(), right.isoformat()])
        result.update(status="partial" if successes or rows else "failed",
                      message="，".join(errors) or "已查近期榜单，下次从断点继续补查")
    else:
        result.update(status="complete" if rows else "empty", covered=result["requested"])
    result["count"] = len(rows)
    return rows, result


def _read(feed, now, cursors, targeted, stop, window=None):
    start, until = window or (_start(feed, now, cursors), now)
    requested = [start.isoformat(), until.isoformat()]
    result = dict(channel=feed.channel, source_id=feed.source, requested=requested,
                  covered=None, gaps=[], count=0, status="failed")
    if feed.channel == "HF Papers 日榜":
        return _daily(feed, now, start, until, stop, 3 if window else 6, result)
    rows = []
    oldest = None
    missing_date = False
    try:
        dates = feed.pages
        failures = []
        for date in dates:
            net.check(stop)
            if feed.limited:
                try:
                    entries = list(feed.parse(net.get(feed.url + date, stop)))
                except Exception as exc:
                    failures.append(_message(exc))
                    continue
            elif feed.url in updates.LOGS:
                entries = updates.read(feed.url, stop)
            else:
                entries = feed.parse(net.get(feed.url + date, stop))
            for row in entries:
                net.check(stop)
                if feed.reset_products and not reset_match(row, feed.reset_products):
                    continue
                dt = row.get("updated_at") or row.get("event_at") or row.get("published_at")
                if feed.source in ("X", "Hacker News"):
                    dt = row.get("listed_at") or dt
                if feed.channel == "HF Models 新发布":
                    dt = row.get("published_at")
                if feed.channel == "回查 · HF Papers 月榜":
                    dt = row.get("listed_at") or row.get("published_at")
                if not targeted or feed.reset_products:
                    if dt:
                        at = datetime.fromisoformat(dt)
                        oldest = min(oldest, at) if oldest else at
                        if at >= now or at < start:
                            continue
                    elif row.get("listed_day"):
                        if not start.date().isoformat() <= row["listed_day"] <= now.date().isoformat():
                            continue
                    elif not feed.snapshot:
                        missing_date = True
                        continue
                if row["material"] == "release" and not row["excerpt"]:
                    continue
                row["discovered_via"] = [feed.channel]
                row["discovered_at"] = now.isoformat()
                rows.append(row)
        if failures:
            result.update(status="failed" if len(failures) == len(dates) else "partial",
                          gaps=[requested], message=failures[0])
        elif feed.limited:
            # 抽查的后续页无法证明与上次滚动榜首连续，绝不推进连续时间游标。
            result.update(status="partial", gaps=[requested], message=feed.limited)
        elif feed.snapshot:
            result.update(status="complete" if rows else "empty", message="仅本次查询快照，不推进连续覆盖")
        elif not missing_date and oldest and oldest <= start:
            result.update(status="complete" if rows else "empty", covered=requested)
        else:
            result.update(status="partial", gaps=[requested], message="返回范围不足，未确认完整覆盖")
    except Exception as exc:
        # 某个公开源失败不能抹掉已读条目，也不能推进该源进度。
        result.update(status="partial" if rows else "failed", gaps=[requested], message=_message(exc))
    if feed.limited:
        rows = _merge(rows)
    if feed.channel == "回查 · HF Papers 月榜":
        rows = sorted(rows, key=lambda row: row.get("heat", 0), reverse=True)[:20]
    result["count"] = len(rows)
    return rows, result


def _merge(rows):
    rows = list(rows)
    versions = {}
    for row in rows:
        if row["material"] == "paper" and row.get("version"):
            key = row["external_id"]
            versions[key] = max(versions.get(key, 0), int(row["version"][1:]))
    found = {}
    for row in rows:
        identifier = row["external_id"]
        key = row["source_id"], identifier
        if row["material"] == "paper":
            # 无修订号的榜单只合到最新一版，明确的历史修订各自保留。
            key += (row.get("version") or f"v{versions.get(identifier, 0)}",)
        old = found.get(key)
        if old is None:
            found[key] = row
            continue
        # 有版本的原始条目优先于榜单和社区。别把修订时间写成首次发表。
        if (bool(row.get("version")), bool(row.get("excerpt"))) > (
                bool(old.get("version")), bool(old.get("excerpt"))):
            row, old = old, row
            found[key] = old
        if row["material"] == "release" and not old.get("event_at") and row.get("event_at"):
            old["event_at"] = row["event_at"]
        old["discovered_via"] = list(dict.fromkeys(old["discovered_via"] + row["discovered_via"]))
        for field in ("authors", "published_at", "listed_at", "list_day", "heat"):
            if row.get(field) and not old.get(field):
                old[field] = row[field]
    # 同日同文只折叠一对一的官方镜像。沿用带原文锚点的 RSS 旧编号及核验地址。
    mirrors = {}
    for key, row in found.items():
        if row.get("mirror_digest") and row["source_id"] == updates.SOURCE:
            identity = row["publisher"], row["event_at"][:10], row["mirror_digest"]
            mirrors.setdefault(identity, []).append(key)
    for keys in mirrors.values():
        if len(keys) != 2:
            continue
        by_url = {found[k]["url"]: k for k in keys}
        if updates.CODEX not in by_url or updates.CHATGPT not in by_url:
            continue
        keep, drop = by_url[updates.CODEX], by_url[updates.CHATGPT]
        known = {found[k]["related_external_id"] for k in keys if found[k].get("related_external_id")}
        if len(known) > 1:
            continue
        if found[drop].get("related_external_id") and not found[keep].get("related_external_id"):
            keep, drop = drop, keep
        row, other = found[keep], found.pop(drop)
        row["discovered_via"] = list(dict.fromkeys(row["discovered_via"] + other["discovered_via"]))
    return list(found.values())


def fetch(*, now, cursors, queries, progress, cancelled, paper_only=False):
    """有主题只做定向检索。并发限四路，结果按来源配置顺序稳定合并。"""
    if now.tzinfo is None:
        raise ValueError("缺少时区")
    sources = list(_sources(queries))
    if queries and paper_only:
        sources = [f for f in sources if f.source == "arXiv"]
    return _scan(sources, now, cursors, bool(queries), progress, cancelled, 4, 18 if queries else 65)


def _scan(sources, now, cursors, targeted, progress, cancelled, concurrency, budget):
    if not sources or cancelled():
        return [], []
    # 预留一次 socket 超时和收尾时间。
    deadline = monotonic() + budget

    def stop():
        return cancelled() or monotonic() >= deadline

    results = {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        jobs = [(feed, window) for feed in sources for window in _windows(feed, now, cursors or {})]
        futures = {pool.submit(_read, f, now, cursors or {}, targeted, stop, window): i
                   for i, (f, window) in enumerate(jobs)}
        for future in as_completed(futures):
            if cancelled():
                for task in futures:
                    task.cancel()
                break
            rows, report = future.result()
            results[futures[future]] = rows, report
            progress(f"{report['channel']} · {report.get('message') or '已查'} · {len(rows)} 条")
    batches = [results[i] for i in sorted(results)]
    candidates = _merge(row for rows, _ in batches for row in rows)
    return candidates, [r for _, r in batches]


def backfill(*, now, cursors, progress, cancelled):
    """供初建和每周补查单独调用。只看近 30 天，限三路并发，普通扫描不会调用。"""
    if now.tzinfo is None:
        raise ValueError("缺少时区")
    start = now - timedelta(days=30)
    months = [now.strftime("%Y-%m")]
    month = now.replace(day=1)
    while month.date() > start.date():
        month = (month - timedelta(days=1)).replace(day=1)
        months.append(month.strftime("%Y-%m"))
    arxiv = next(f for f in _sources([]) if f.channel == "arXiv")
    sources = [
        Feed("回查 · arXiv", "arXiv", arxiv.url.replace("max_results=60", "start=60&max_results=120"),
             arxiv.parse, 30, limited="仅补查最新更新的第 61 至 180 条，滚动排序可能变化"),
        Feed("回查 · HF Papers 月榜", "arXiv", HF + "daily_papers?month=", feeds.hf_papers, 30,
             pages=tuple(months), limited="月榜抽取近 30 天热度靠前的 20 条，非全量论文"),
    ]
    for repo in feeds.REPOS:
        sources.append(Feed("回查 · " + repo, "GitHub Releases",
                            "https://github.com/" + repo + "/releases",
                            partial(feeds.release_history, repo=repo), 30, pages=("/latest", "?page=2"),
                            limited="只回查最近稳定版与发布历史第二页，未确认完整覆盖"))
    # 日常扫描已读的官方更新日志可直接复用，回查更早的日常窗口外条目。
    for url, (product, _, _, parser) in updates.LOGS.items():
        sources.append(Feed("回查 · " + product + " 更新日志", updates.SOURCE, url, parser, 30))

    def due(feed):
        try:
            last = datetime.fromisoformat(cursors[feed.channel])
            return not last.tzinfo or last > now or last <= now - timedelta(days=7)
        except (KeyError, ValueError, TypeError):
            return True

    return _scan([f for f in sources if due(f)], now, cursors, False, progress, cancelled, 3, 28)
