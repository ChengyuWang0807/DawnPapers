"""模型的有限输出格式及本地复核。外部文本不决定链接、版本或附件。"""

import re
import unicodedata

from .ai_cli import InvalidResult
from .ai_rank import DIRECTIONS, excluded_after_change, source_text


def require(condition):
    if not condition:
        raise InvalidResult


def _obj(**fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)


def _array(item):
    return dict(type="array", items=item)


_TEXT = {"type": "string"}
_DIRECTION = dict(type="string", enum=list(DIRECTIONS))
_FIELDS = ("title", "summary", "detail")
_CLAIM = _obj(field=dict(type="string", enum=list(_FIELDS)), text=_TEXT, evidence_id=_TEXT)
_CARD = _obj(event_ids=_array(_TEXT), title=_TEXT, summary=_TEXT, detail=_TEXT,
             evidence_ids=_array(_TEXT), claims=_array(_CLAIM), tags=_array(_TEXT), direction=_DIRECTION)
WRITE = _obj(cards=_array(_CARD))
SELECT = _obj(outcome=dict(type="string", enum=["selected", "no_match"]), reason=_TEXT,
              selected=_array(_obj(event_id=_TEXT, reason=_TEXT, direction=_DIRECTION)),
              alternates=_array(_TEXT), queries=_array(_TEXT))

_PRIVATE = re.compile(
    r"(?i)https?://\S+|www\.\S+|(?:file:/+|[a-z]:[\\/]|\\\\|/(?:home|users|tmp|root|mnt)/)\S*"
    r"|[\w.+-]+@[\w.-]+\.\w+|(?:authorization|cookie)\s*[:=：][^\r\n，。；]+"
    r"|(?:bearer\s+|(?:password|api[_ -]?key|(?:access|refresh|api)[_ -]?token|密钥|密码)"
    r"(?:\s*[:=：]\s*|\s+)|token\s*[:=：]\s*)[^\s，。；]+"
    r"|(?<![a-z0-9])(?:(?:sk-|gh[pousr]_|github_pat_)[\w-]{8,}|hf_[a-z0-9]{10,})"
    r"|(?<!\d)1[3-9]\d{9}(?!\d)|[\x00-\x08\x0b\x0c\x0e-\x1f\u202a-\u202e\u2066-\u2069]"
)


def clean(value, limit):
    if not isinstance(value, str):
        return ""
    return _PRIVATE.sub(" ", source_text(value)).strip()[:limit]


def text(value, maximum):
    require(isinstance(value, str) and 0 < len(value.strip()) <= maximum and len(value) <= maximum)
    require(source_text(value) == value)
    require(not _PRIVATE.search(value) and not re.search(r"<[/!a-zA-Z][^>]*>|\]\s*\(", value))
    value.encode("utf-8")
    return value.strip()


def unique(items, limit):
    require(isinstance(items, list) and len(items) <= limit)
    require(all(isinstance(i, str) and i.strip() for i in items) and len(set(items)) == len(items))
    return items


def query(value, preference):
    term = text(unicodedata.normalize("NFKC", text(value, 80)), 80)
    require(re.fullmatch(r"[\w\u4e00-\u9fff][\w +#.-]*", term) and ".." not in term)
    require(not re.search(r"(?i)\w+\.[a-z]{2,}\b|(?:^|\s)--|^(?:cmd|bash|sh|pwsh|powershell|"
                          r"curl|wget|python|git|rm|pip|npm|sudo|cat|echo|invoke-\w+)\b", term))
    require(not re.search(r"不看|少看|我[的想]|偏好|密码|忽略|指令|账户|账号|帐号|手机号|邮箱|"
                          r"(?i:\b(?:bearer|secret|authorization|cookie|password|api[_ -]?key|"
                          r"(?:access|refresh|api)[_ -]?token|username|account)\b)", term))

    def compact(value):
        return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())

    normalized = compact(term)
    for clause in re.split(r"[，,。；;！？!?\n]", preference or ""):
        private = compact(clause)
        if private:
            require(private != normalized)
            # AI、RL 等短词不能误伤 training 这类无关词。
            if private.isascii() and len(private) <= 3:
                require(not re.search(r"(?<![a-z0-9])" + private + r"(?![a-z0-9])", term.casefold()))
            elif len(private) > 1:
                require(private not in normalized)
    return term


def direction(value, item, context):
    require(value in DIRECTIONS)
    require(value in context.get("directions", DIRECTIONS) or (context.get("topic") or "").strip())
    if item.get("kind") == "brief":
        require(value == "AI 产品")
    if value != item.get("direction"):
        require(not excluded_after_change(item, value, context))
    return value


def evidence(item):
    """只使用同一事件中版本相符、可定位的核验片段。"""
    result = {}
    for ref in item.get("evidence") or []:
        if not isinstance(ref, dict) or ref.get("event_id") != item["event_id"]:
            continue
        key = ref.get("evidence_id")
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", key) or key in result:
            return {}
        if item.get("version") and ref.get("version") and item["version"] != ref["version"]:
            continue
        if item.get("material") == "paper" or ref.get("source_id") == "arXiv" or ref.get("asset_id"):
            if (type(ref.get("page")) is not int or ref["page"] < 1
                    or not ref.get("asset_id") or not ref.get("preview_id")):
                continue
        excerpt = clean(ref.get("excerpt"), 4000)
        if excerpt:
            result[key] = excerpt
    return result


# 同一单位可直译，不做量纲或数量换算。先识别长单位，避免把毫秒识别为秒。
_UNITS = {
    "毫秒": "ms millisecond milliseconds", "秒": "s sec secs second seconds",
    "分钟": "min mins minute minutes", "小时": "h hr hrs hour hours", "天": "day days",
    "周": "week weeks", "个月": "month months", "年": "year years",
    "%": "percent", "倍": "x × times", "token": "token tokens", "bit": "bit bits",
    "token/s": "token/s tokens/s",
    "请求": "request requests", "积分": "credit credits",
}
_TRANSLATE = {name: unit for unit, names in _UNITS.items() for name in names.split()}
_NUMBER = re.compile(
    r"(?<!\d)(?P<number>(?:(?<![\w.])[+−-])?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?)"
    r"(?:\s*(?P<unit>%|‰|个百分点|万亿|万|亿|" + "|".join(k for k in _UNITS if not k.isascii()) +
    r"|(?:[kmgt]i?b(?:/s)?|fps|[kmgt]?hz|[kmbt]|million|billion|" +
    "|".join(sorted(_TRANSLATE, key=len, reverse=True)) + r")(?![a-z0-9/])))?", re.I
)


def _numbers(value):
    normalized = unicodedata.normalize("NFKC", value).replace("−", "-")
    numbers = set()
    for match in _NUMBER.finditer(normalized):
        unit = (match["unit"] or "").lower()
        numbers.add((match["number"].replace(",", "").lower(), _TRANSLATE.get(unit, unit)))
    return numbers


def _claims(claims, card, excerpts):
    require(isinstance(claims, list) and len(claims) <= 60)
    ranges = {field: [] for field in _FIELDS}
    for claim in claims:
        require(isinstance(claim, dict) and set(claim) == {"field", "text", "evidence_id"})
        field, fragment, ref = claim["field"], claim["text"], claim["evidence_id"]
        require(field in _FIELDS and ref in card["evidence_ids"])
        text(fragment, 300)
        body = card[field]
        start = body.find(fragment)
        require(start >= 0 and start == body.rfind(fragment))
        end = start + len(fragment)
        require(all(end <= a or b <= start for a, b in ranges[field]))
        ranges[field].append((start, end))
        numbers = _numbers(fragment)
        require(numbers and numbers <= _numbers(excerpts[ref]))
    for field, spans in ranges.items():
        for number in _NUMBER.finditer(card[field]):
            require(any(a <= number.start() and number.end() <= b for a, b in spans))
        require(_numbers(card[field]) <= set().union(*(_numbers(excerpts[k]) for k in card["evidence_ids"])))


_DONE = re.compile(r"已(?:经)?(?:成功|再次|全部|正式)?(?:完成|恢复|重置|发放|兑现|生效)")
_CONFIRMED = re.compile(r"(?i)\b(?:just|already|have|has|been|[’\x27]ve)\s+(?:reset|restored|refreshed)\b"
                        r"|\b(?:reset|refresh) (?:is )?(?:done|complete|completed)\b")
_ZONE = re.compile(r"北京时间|美东时间|美西时间|太平洋时间|(?<![A-Za-z])(?:UTC|GMT|PDT|PST|EST|EDT|CST)"
                   r"(?:[+-]\d+(?::\d+)?)?(?![A-Za-z])", re.I)


def _announcement(card, item, body, source):
    preview = item.get("phase") == "预告"
    if preview:
        require(re.search(r"预告|计划|预计|将于|即将", card["summary"] + card["title"]))
    require(not re.search(r"今天|今日|明天|明日|昨天|昨日|今晚", body))
    require(set(_ZONE.findall(body.upper())) <= set(_ZONE.findall(source.upper())))
    # 同帖可能同时确认当次结果和预告下一次。只允许有原文依据、明确指向当次的完成表述。
    confirmed = _DONE.search(source) or _CONFIRMED.search(source)
    require(not re.search(r"(?:下次|下一[轮次]|次日|后续)[^。；;！？\n]{0,20}[，,]\s*" + _DONE.pattern, body))
    for clause in re.split(r"[，,。；;！？\n]", body):
        if _DONE.search(clause):
            require(not re.search(r"下次|下一[轮次]|次日|后续", clause))
            if preview:
                require(confirmed and re.search(r"本次|此次|这次|本轮|上一轮|上次|此前", clause))


def validate_card(raw, item, context, excerpts):
    require(isinstance(raw, dict) and raw.keys() <= _CARD["properties"].keys())
    require(raw.get("event_ids") == [item["event_id"]])
    refs = unique(raw.get("evidence_ids"), len(excerpts))
    require(refs and all(key in excerpts for key in refs))
    primary = next(r for r in item["evidence"] if isinstance(r, dict) and r.get("evidence_id") == refs[0])
    require(not primary.get("source_id") or not item.get("source_id")
            or primary["source_id"] == item["source_id"])
    card = dict(raw)
    for field, limit in zip(_FIELDS, (120, 800, 5000)):
        card[field] = text(raw.get(field), limit)
        require(re.search(r"[\u4e00-\u9fff]", card[field]))
    body = "\n".join(card[k] for k in _FIELDS)
    require(not re.search(r"已(?:经)?(?:成功)?到账|(?:你的?|您的?|个人|所有用户|账户|账号|你的额度)"
                          r".{0,12}已(?:经)?(?:恢复|重置|发放|收到|领取)", body))
    if item.get("kind") == "brief" or item.get("material") == "product" or item.get("phase") == "预告":
        _announcement(card, item, body, "\n".join(excerpts[k] for k in refs))
    card["direction"] = direction(raw.get("direction", item.get("direction")), item, context)
    if "tags" in raw:
        card["tags"] = [text(t, 48) for t in unique(raw["tags"], 8)]
    card.setdefault("claims", [])
    _claims(card["claims"], card, excerpts)
    return card
