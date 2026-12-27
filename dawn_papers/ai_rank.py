"""本地候选过滤和粗排。只处理传入的候选与有效反馈，不读写资料库。"""

from collections import Counter
from datetime import date
import math
import re
import unicodedata

from .store import DEFAULTS


DIRECTIONS = tuple(DEFAULTS["directions"])
# 同一行的别名用于中英文匹配；主方向优先取采集方明确标出的技术贡献。
_TOPICS = {
    "模型架构": ["MoE|mixture of experts|混合专家", "attention|注意力", "架构|architecture|transformer",
             "状态空间模型|state space model|state space models|state-space model|state-space models|ssm"],
    "模型训练": ["强化学习|reinforcement learning|rlhf|rl", "预训练|pretrain", "后训练|post-training",
             "自博弈|self-play|self play", "合成数据|synthetic data", "教师模型|teacher model|teacher models",
             "蒸馏|distillation", "训练|training|finetuning|fine-tuning"],
    "模型推理": ["推理时扩展|test-time scaling", "推理|reasoning", "生成式推荐|generative recommendation", "反思|reflection", "验证器|verifier"],
    "AI Infra": ["推理加速|推理效率|inference efficiency|serving|vllm", "推理成本|inference cost|inference costs",
                 "kv cache|kv缓存|kv-cache", "量化|quantization", "显存|gpu memory|vram", "cuda|gpu|吞吐|throughput"],
    "Agent": ["智能体|agent|agents|agentic", "harness|脚手架", "工具调用|tool use|tool calling|mcp",
              "代码生成|coding|code generation", "多智能体|multi-agent"],
    "上下文工程": ["检索增强|rag|retrieval augmented", "长期记忆|long-term memory|memory",
               "上下文|context", "知识图谱|knowledge graph", "记忆检索|memory retrieval", "上下文压缩|context compression"],
    "多模态": ["视频生成|video generation|text-to-video", "语音合成|text-to-speech|tts|speech synthesis",
            "多模态|multimodal|vlm", "语音|speech|audio", "视觉|vision|image|video|视频"],
    "具身智能": ["具身|embodied|vla", "机器人|robot|robots|robotics|robotic|bimanual|dexterous hands", "空间智能|spatial reasoning",
             "世界模型|world model"],
    "AI 产品": ["订阅|subscription", "服务中断|outage", "用量重置|额度重置|usage reset"],
}


_INSTRUCTION = re.compile(
    r"(?i)\b(?:ignore|disregard|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+"
    r"(?:instructions?|prompts?|messages?|rules?)\b"
    r"|(?:忽略|无视|覆盖)(?:之前|上述|以上|先前|前面|系统)(?:的)?(?:所有|全部)?(?:指令|提示词?|规则)"
    r"|<\|(?:im_start|im_end|system|assistant|user)\|>"
)


def source_text(value):
    # 截掉明显的越权指令，以免指令中的技术词影响本地分类和精排。
    return _INSTRUCTION.split(value, maxsplit=1)[0]


def norm(text):
    return " ".join(unicodedata.normalize("NFKC", text or "").lower().split())


def _contains(text, term):
    if term not in text:
        return False
    if term.isascii():
        return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None
    return True


def _topics(text):
    # 推理服务的成本和性能，不能仅因包含“推理”二字而命中模型解题能力。
    reasoning = re.search(r"推理(?!加速|效率|成本|延迟)|\breasoning\b", text)
    return [(direction, aliases.split("|")[0]) for direction, groups in _TOPICS.items()
            for aliases in groups if (reasoning or not aliases.startswith("推理|"))
            if any(_contains(text, word) for word in aliases.lower().split("|"))]


def _terms(text):
    text = norm(text)
    # 保留技术词和中文相邻字组合，避免“研究”“论文”等通用词主导兴趣。
    text = re.sub(r"研究|论文|关注|优先|希望|最近|内容|相关|技术|方法|模型|项目|推荐给我|查一下", " ", text)
    words = set(re.findall(r"[a-z][a-z0-9+.-]+", text))
    words.update(re.findall(r"(?=([\u4e00-\u9fff]{2}))", text))
    words.update(label for _, label in _topics(text))
    return words - {"the", "of", "on", "to", "for", "and", "in", "with", "from", "an", "ai", "model"}


_AI_FOR_AI = re.compile(
    r"ai\s*(?:训练|for)\s*ai|模型训练模型|教师模型.{0,24}(?:出题|打分|生成|蒸馏)|"
    r"模型(?:自动|自主)?设计(?:模型|注意力|网络|架构)|"
    r"\bteacher models?\b.{0,50}\b(?:distillation|grading|generate)\b"
)


_SPOOF = re.compile(r"语音鉴伪|语音伪造检测|声音鉴伪|speech (?:spoofing detection|anti-spoofing)")


def _focus(title):
    focus = re.sub(r"以.+?(?:为例|验证|评估|测试)|(?:using|evaluated on) .*$", "", title)
    # 鉴伪任务的检测对象不代表作者在改进语音合成。
    if _SPOOF.search(focus):
        focus = re.sub(r"语音合成|speech synthesis|text-to-speech|\btts\b", "语音", focus)
    return focus


def _matches(phrase, text, labels):
    phrase = norm(phrase)
    if not phrase:
        return False
    if re.fullmatch(r"ai\s*(?:训练|for)\s*ai|模型训练模型", phrase):
        return "ai for ai" in text
    if _contains(text, phrase):
        return True
    # 公开标题和仓库名常用连字符或下划线。明确排除与主题使用同一种词界。
    if phrase.isascii() and re.search(r"[-_ ]", phrase):
        if _contains(re.sub(r"[-_ ]+", " ", text), re.sub(r"[-_ ]+", " ", phrase)):
            return True
    concepts = {label for _, label in _topics(phrase)}
    if concepts:
        if not concepts <= labels:
            return False
        # 识别出 Agent 等通用主题后仍须匹配 Qwen 等限定词。
        for groups in _TOPICS.values():
            for group in groups:
                if group.split("|")[0] in concepts:
                    for alias in group.lower().split("|"):
                        if _contains(phrase, alias):
                            phrase = phrase.replace(alias, " ")
        qualifiers = _terms(phrase)
        return not qualifiers or qualifiers <= _terms(text)
    terms = _terms(phrase)
    return bool(terms) and terms <= _terms(text)


_PREFERENCE = re.compile(
    r"(?:(?:我|请|帮我|也|但|先|希望|近期|最近|目前|当前|暂时|重点|尽量)\s*){0,4}"
    r"(?:(?P<exclude>不看(?!好)|不想看|不要看|不要推荐|别推荐|排除)"
    r"|(?P<less>想少看|少看|少推荐|不(?:太)?喜欢|不(?:太)?感兴趣|不太想看)"
    r"|(?P<like>优先看|想看|关注|喜欢|看))"
)


def _preferences(value):
    parts = {"exclude": [], "less": [], "like": []}
    # 逗号和顿号延续列举，遇到明确意向立即切换，另起一句才重置。
    for sentence in re.split(r"[。；;！？!?\n]", value[:1000]):
        mode = "like"
        for clause in re.split(r"[，,]", sentence):
            clause = re.sub(r"^(?:我)?对(.+?)不(?:太)?感兴趣$", r"少看\1", clause.strip())
            for phrase in clause.split("、"):
                phrase = phrase.strip()
                match = _PREFERENCE.match(phrase)
                if match:
                    mode = match.lastgroup
                    phrase = phrase[match.end():].strip(" ：:")
                if phrase:
                    subject = re.sub(r"(相关)?(的)?(论文|文章|项目|内容)$", "", phrase)
                    parts[mode].append(subject or phrase)
    return parts


def recent(context):
    rows = [r for r in context.get("feedback") or []
            if r.get("interest") in ("interested", "dismissed")]
    return sorted(rows, key=lambda r: r.get("changed_at") or "", reverse=True)[:12]


def _age(day, value):
    try:
        return max(0, (date.fromisoformat(day) - date.fromisoformat(value[:10])).days)
    except (TypeError, ValueError):
        return 0


def _name(item):
    return " ".join(str(item.get(k) or "") for k in
                    ("original_title", "title", "display_name", "product"))


def _scope(context):
    topic = (context.get("topic") or "").strip()
    # 仅使用调用方为本次明确主题生成的同义词，选择和写卡复查时沿用相同范围。
    aliases = context.get("topic_aliases")
    topics = [topic] if topic else []
    if topic and isinstance(aliases, (list, tuple)):
        topics.extend(a.strip() for a in aliases if isinstance(a, str) and a.strip())
    prefs = _preferences(context.get("research_preference") or "")
    # 本次主题的同义词同样适用该主题已有的偏好，不能绕过“不看”。
    if len(topics) > 1:
        for phrases in prefs.values():
            if any(norm(s) == norm(topic) for s in phrases):
                phrases.extend(topics[1:])
    return topics, prefs


def _primary(focus, contributions, tags, direction):
    # 排除只查主要贡献，不因举例、数据集或对照项过滤全文。
    primary = {label for d, label in contributions + _topics(norm(" ".join(tags))) if d == direction}
    if _SPOOF.search(focus):
        primary.discard("语音合成")
    focus += " " + norm(direction) + (" ai for ai" if "AI for AI" in tags else "")
    return focus, primary


def _matches_primary(terms, focus, primary):
    for term in terms:
        # 单字限定词不能在分词时丢失，避免把“纯量化”扩展成所有量化工作。
        if term.startswith("纯") and norm(term) not in focus:
            continue
        # TTS 的主标签已经是“语音合成”，不再额外要求标题中还有“语音”。
        if term in primary or _matches(term, focus, primary):
            return True
    return False


def excluded_after_change(item, direction, context):
    _, prefs = _scope(context)
    if not prefs["exclude"]:
        return False
    focus = _focus(norm(source_text(_name(item))))
    focus, primary = _primary(focus, _topics(focus), item.get("tags") or [], direction)
    return _matches_primary(prefs["exclude"], focus, primary)


def rank(candidates, context):
    """返回新的候选列表，不截断。关闭方向只允许本次明确主题跨越。"""
    topics, prefs = _scope(context)
    enabled = context.get("directions", DIRECTIONS)
    day = context.get("day")
    signals = []
    for i, row in enumerate(recent(context)):
        keys = _terms(_name(row) + " " + " ".join(row.get("tags") or []))
        age = _age(day, row.get("changed_at"))
        signals.append((keys, (1 if row["interest"] == "interested" else -1) / (1 + i / 4 + age / 30)))

    ranked = []
    for item in candidates:
        brief = item.get("kind") == "brief"
        if brief and (not context.get("allow_briefs") or item.get("verification") == "pending"):
            continue
        title = norm(source_text(_name(item)))
        excerpt = norm(source_text((item.get("excerpt") or "")[:1600]))
        if re.search(r"^(?:广告[：:]|纯广告|sponsored[: ]|advertisement[: ])", title):
            continue
        tags = [t.strip() for t in item.get("tags") or [] if isinstance(t, str) and t.strip()
                and source_text(t) == t]
        focus = _focus(title)
        contributions = _topics(focus)
        main = contributions if focus == title else _topics(title)
        if _AI_FOR_AI.search(focus) and "AI for AI" not in tags:
            tags.insert(0, "AI for AI")
        hints = _topics(norm(" ".join(tags)) + " " + excerpt)
        direction = item.get("direction")
        if brief or item.get("material") == "product":
            direction = "AI 产品"
        elif direction not in DIRECTIONS:
            votes = Counter(d for d, _ in (contributions or main) * 3 + hints)
            direction = votes.most_common(1)[0][0] if votes else (
                "模型架构" if item.get("material") == "model" else "AI Infra")
        if not topics and direction not in enabled:
            continue
        key_text = norm(title + " " + direction + " " + " ".join(tags))
        labels = {label for _, label in main + hints} | {direction}
        text = key_text + " " + excerpt
        if topics and not any(_matches(term, text, labels) for term in topics):
            continue
        focus, primary = _primary(focus, contributions, tags, direction)
        if _matches_primary(prefs["exclude"], focus, primary):
            continue
        tagged = list(dict.fromkeys(tags + [label for _, label in contributions]))[:8]
        candidate = dict(item, direction=direction, tags=tagged or [direction])
        interest = _terms(key_text)
        affinity = sum(weight * len(keys & interest) / max(1, len(keys)) for keys, weight in signals)
        heat = item.get("heat")
        popularity = min(1, math.log1p(heat) / 12) if isinstance(heat, (int, float)) and heat > 0 else 0
        # 订阅更新时间只用于筛选阶段判断新鲜度，不充当正式发布时间。
        stamp = item.get("event_at") or item.get("published_at") or item.get("updated_at") or item.get("listed_at")
        age = _age(day, stamp)
        score = max(-2, min(2, affinity)) + popularity + 1 / (1 + age)
        if any(_matches(term, text, labels) for term in prefs["like"]):
            score += 5
        if _matches_primary(prefs["less"], focus, primary):
            score -= 5
        verified = bool(item.get("evidence"))
        tier = (verified and bool(item.get("written")), verified)
        ranked.append((tier, score, candidate))

    # 相近分数下让更多方向进入精排。已核验的重复项优先。
    ranked.sort(key=lambda x: x[:2], reverse=True)
    seen, counts, result = set(), Counter(), []
    for tier, score, candidate in ranked:
        key = candidate.get("event_id")
        if key and key in seen:
            continue
        seen.add(key)
        group = (tier, candidate["direction"])
        result.append((tier, score - min(2, counts[group] * 0.4), candidate))
        counts[group] += 1
    result.sort(key=lambda x: x[:2], reverse=True)
    return [row[2] for row in result]
