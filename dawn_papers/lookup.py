"""仅查询公开元数据。没有资料库、模型或刊发入口。"""

from datetime import datetime, timedelta, timezone
import re
import unicodedata
from urllib.parse import urlsplit

from . import _feeds, _public, _updates, ai, ai_rank, ai_validation, collect


_BEIJING = timezone(timedelta(hours=8))
# 只扩展含义相同的词，保留明确的技术限定，不把大类里的相邻话题也发出去。
_ALIASES = {
    "智能体": "agent", "多智能体": "multi-agent",
    "强化学习": "reinforcement learning", "代码生成": "code generation", "量化": "quantization",
    "多模态": "multimodal", "语音合成": "text-to-speech", "检索增强生成": "retrieval augmented generation",
    "推理成本": "inference cost", "长上下文": "long context", "工具调用": "tool calling",
}


def _queries(topic):
    if not isinstance(topic, str) or not topic.isprintable() or len(topic) > 80:
        raise ValueError("请输入不超过 80 字的公开技术主题。")
    term = " ".join(unicodedata.normalize("NFKC", topic).split())
    paper_only = term.endswith("论文")
    term = term.removeprefix("查一下").removesuffix("论文").strip()
    if (not re.fullmatch(r"[a-zA-Z0-9\u4e00-\u9fff .+#_-]+", term)
            or len(re.findall(r"[a-zA-Z\u4e00-\u9fff]", term)) < 2
            or term in ("随便", "不限", "全部", "其他", "随便看看")
            or not list(collect._terms([term]))):
        raise ValueError("仅支持公开技术关键词，请勿输入个人资料或偏好。")
    try:
        ai_validation.query(term, None)
    except ValueError:
        raise ValueError("仅支持公开技术关键词。") from None
    terms = [term, *collect.ALIASES.get(term, ())[:2]]
    if term in _ALIASES:
        terms.append(_ALIASES[term])
    return terms, paper_only


def local_phrases(terms) -> list[str]:
    """保留原主题在首位，补全仅供本地匹配的同义词和连字符变体。"""
    if not terms:
        return []
    phrases = [*terms, *collect.ALIASES.get(terms[0], ())]
    if terms[0] in _ALIASES:
        phrases.append(_ALIASES[terms[0]])
    variants = [p.replace(" ", "-") for p in phrases if " " in p]
    return list(dict.fromkeys(phrases + variants))


def _origin(row):
    url = row.get("url")
    if not _public.trusted(url):
        raise ValueError
    parts = urlsplit(url)
    if "?" in url or "#" in url:
        raise ValueError
    kind = row.get("material")
    source = row.get("source_id")
    version = 0
    if (kind, source, parts.hostname) == ("paper", "arXiv", "arxiv.org"):
        match = re.fullmatch("/abs/" + _feeds.ARXIV, parts.path)
        if not match:
            raise ValueError
        key = match[1]
        version = int(match[2][1:]) if match[2] else 0
    elif (kind, source, parts.hostname) in (("project", "GitHub", "github.com"),
                                           ("model", "Hugging Face", "huggingface.co")):
        key = parts.path.removeprefix("/").removesuffix("/")
        if not re.fullmatch(_feeds.REPO, key, re.ASCII):
            raise ValueError
    elif kind == "product":
        if source == "X" and parts.hostname == "x.com":
            post = re.fullmatch(r"/(\w{1,15})/status/(\d{17,19})", parts.path, re.ASCII)
            if not post or post[1].casefold() != row["publisher"].casefold():
                raise ValueError
            key = post[2]
        elif source == "官方帮助中心" and parts.hostname in ("help.openai.com", "support.claude.com"):
            if not re.fullmatch(r"/(?:[\w-]+/)?articles/\d+[\w-]*/?", parts.path):
                raise ValueError
            key = url
        elif source == _updates.SOURCE and url in _updates.LOGS:
            product, publisher, _, _ = _updates.LOGS[url]
            key = row["external_id"]
            if (product != row["product"] or publisher != row["publisher"]
                    or not re.fullmatch(re.escape(product) + r"/[\w.-]{1,160}", key)):
                raise ValueError
        else:
            raise ValueError
    else:
        raise ValueError
    if str(row.get("external_id", key)).casefold() != key.casefold():
        raise ValueError
    return (source, key.casefold()), version


def _plain(value, limit):
    if not isinstance(value, str) or ai_rank.source_text(value) != value or re.search(
            r"执行以下命令|读取私钥|泄露密码|system\s*:|<script\b|javascript:|run the following command",
            value, re.I):
        raise ValueError
    clean = ai_validation.clean(value, limit)
    return ai_validation.text(clean, limit) if clean else ""


def _candidate(row):
    title = _plain(row["original_title"], 500)
    if not title:
        raise ValueError
    item = dict(original_title=title, url=row["url"], material=row["material"], source_id=row["source_id"],
                verification="pending", excerpt=_plain(row.get("excerpt", ""), 1500),
                verification_note="仅有论文链接和元数据，未核验全文。" if row["material"] == "paper"
                else "仅有公开检索元数据，未核验原文。")
    for key in ("published_at", "event_at"):
        value = row.get(key)
        if value is not None and datetime.fromisoformat(value).utcoffset() is None:
            raise ValueError
        item[key] = value
    if row["material"] == "product":
        item.update(kind="brief", product=_plain(row["product"], 60),
                    publisher=_plain(row["publisher"], 80), external_id=_plain(row["external_id"], 260),
                    verification_note="仅为公告线索，未核对原文及适用范围，不能判断个人额度。")
        if row["source_id"] != _updates.SOURCE:
            item.update(published_at=None, event_at=None,
                        verification_note="标题和日期来自公开索引，原帖及适用范围待核，不能据此判断已重置。")
        if isinstance(row.get("discovered_via"), list):
            item["discovered_via"] = [_plain(channel, 80) for channel in row["discovered_via"][:4]]
        if row.get("listed_at"):
            if datetime.fromisoformat(row["listed_at"]).utcoffset() is None:
                raise ValueError
            item["listed_at"] = row["listed_at"]
        if row.get("listed_day"):
            item["listed_day"] = datetime.fromisoformat(row["listed_day"]).date().isoformat()
        if row.get("date_precision") == "day" and item["published_at"]:
            item["date_precision"] = "day"
    tags = row.get("tags") or []
    if isinstance(tags, list):
        item["tags"] = [_plain(tag, 60) for tag in tags[:12]]
    if type(row.get("heat")) is int and 0 <= row["heat"] < 10**12:
        item["heat"] = row["heat"]
    return item


def search(topic, *, now, count=5, progress=lambda m: None, cancelled=lambda: False):
    """公开定向查询，保留真实渠道覆盖。取消时不交回迟到的候选。"""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("查询时间必须含时区。")
    if type(count) is not int or not 1 <= count <= 50:
        raise ValueError("查询数量须为 1 至 50 的整数。")
    if not callable(progress) or not callable(cancelled):
        raise ValueError("查询回调无效。")
    terms, paper_only = _queries(topic)
    now = now.astimezone(_BEIJING)
    if cancelled():
        return {"items": [], "coverage": []}
    scope = collect.reset_scope(terms[0]) if not paper_only else ()
    rows, coverage = collect.fetch(now=now, cursors={}, queries=terms, progress=progress,
                                   cancelled=cancelled, paper_only=paper_only)
    unique = {}
    for row in rows:
        if cancelled():
            return {"items": [], "coverage": coverage}
        if not isinstance(row, dict) or (paper_only and row.get("material") != "paper"):
            continue
        try:
            if scope:
                if not collect.reset_match(row, scope):
                    continue
            elif row.get("material") == "product":
                continue
            key, version = _origin(row)
            item = _candidate(row)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if key not in unique or version > unique[key][0]:
            unique[key] = version, item
    candidates = [item for _, item in unique.values()]
    if scope:
        # 单纯查询允许显示待核线索；不改变入刊精排对已核验证据的要求。
        def timestamp(row):
            value = row.get("event_at") or row.get("listed_at") or row.get("listed_day")
            if not value:
                return float("-inf")
            stamp = datetime.fromisoformat(value)
            return (stamp if stamp.tzinfo else stamp.replace(tzinfo=_BEIJING)).timestamp()

        candidates.sort(key=timestamp, reverse=True)
        return {"items": [] if cancelled() else candidates[:count], "coverage": coverage}
    # 一次本地粗排覆盖所有限定词，避免某个别名先填满名额。
    phrases = local_phrases(terms)
    context = dict(topic=phrases[0], topic_aliases=phrases[1:], directions=[], day=now.date().isoformat())
    ranked = ai.rank(candidates, context)

    def relevance(item):
        title = re.sub(r"[-_]+", " ", item["original_title"].casefold())
        summary = item["excerpt"].casefold()
        return (terms[0].casefold() in title, any(p.casefold() in title for p in phrases),
                any(p.casefold() in summary for p in phrases))

    ranked.sort(key=relevance, reverse=True)
    return {"items": [] if cancelled() else ranked[:count], "coverage": coverage}
