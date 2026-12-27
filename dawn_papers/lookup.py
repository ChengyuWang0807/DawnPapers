"""仅查询公开元数据。没有资料库、模型或刊发入口。"""

from datetime import datetime, timedelta, timezone
import re
import unicodedata
from urllib.parse import urlsplit

from . import _feeds, _public, ai, ai_rank, ai_validation, collect


_BEIJING = timezone(timedelta(hours=8))
_PRIVATE = re.compile(
    r"我[的想要在是]|偏爱|不要推荐|想看|账户|账号|帐号|用户名|私[有密人]|偏好|喜欢|感兴趣|不看|少看|多看|只看|优先|关注|希望|"
    r"密钥|私钥|密码|口令|令牌|手机号|邮箱|内部|忽略|指令|执行(?:以下)?命令|系统提示词|"
    r"\b(?:my|i (?:like|prefer|want|am)|ignore|system prompt|user(?:name)?|account|password|preferences?|secret|api[ _-]?key|bearer|cookie|"
    r"credential|authorization|token\s+[a-z0-9_-]{10,}|token\s+[a-z0-9_-]*\d[a-z0-9_-]*)\b|"
    r"(?:access|api|auth|refresh)[ _-]?token|sk-|gh[pousr]_|github_pat_|hf_|[a-z0-9_-]{32}|\d{10}", re.I
)
# 只扩展含义相同的词，保留明确的技术限定，不把大类里的相邻话题也发出去。
_ALIASES = {
    "生成式推荐": "generative recommendation", "智能体": "agent", "多智能体": "multi-agent",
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
            or _PRIVATE.search(term) or not list(collect._terms([term]))):
        raise ValueError("仅支持公开技术关键词，请勿输入个人资料或偏好。")
    try:
        ai_validation.query(term, None)
    except ValueError:
        raise ValueError("仅支持公开技术关键词。") from None
    terms = [term]
    if term in _ALIASES:
        terms.append(_ALIASES[term])
    return terms, paper_only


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
    rows, coverage = collect.fetch(now=now, cursors={}, queries=terms, progress=progress, cancelled=cancelled)
    unique = {}
    for row in rows:
        if cancelled():
            return {"items": [], "coverage": coverage}
        if not isinstance(row, dict) or (paper_only and row.get("material") != "paper"):
            continue
        try:
            key, version = _origin(row)
            item = _candidate(row)
        except (KeyError, TypeError, ValueError):
            continue
        if key not in unique or version > unique[key][0]:
            unique[key] = version, item
    # 先保留直接命中中文主题的候选，再以同义词补足。两轮共用同一份公开快照。
    ranked = {}
    candidates = [item for _, item in unique.values()]
    for term in terms:
        if cancelled() or len(ranked) >= count:
            break
        context = dict(topic=term, directions=[], day=now.date().isoformat())
        for item in ai.rank(candidates, context):
            ranked.setdefault(item["url"], item)
    return {"items": [] if cancelled() else list(ranked.values())[:count], "coverage": coverage}
