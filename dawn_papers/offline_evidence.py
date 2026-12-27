"""从已刊证据生成离线引用，不读反馈、不改原刊、不复制文件。"""

from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path
import posixpath
import re
from urllib.parse import quote, unquote, urlsplit

from . import reading


_LOCAL_PATH = re.compile(
    r"(?i)(?:file:/+|(?<![a-z])[a-z]:[\\/]|\\\\[^\\\s]+\\|(?<![\w:/])/(?:home|Users|private|tmp|var|root|mnt|Volumes)/)"
    r"[^\s，。；、）)<>]*"
)


def public_text(text):
    return _LOCAL_PATH.sub("〔本地路径已省略〕", text)


def relative_url(path, origin, suffix):
    """按输出文件所在目录，生成经编码的库内相对链接。"""
    if (not isinstance(path, str) or not path.lower().endswith(suffix)
            or re.search(r"[\\:\x00-\x1f]", path)
            or any(not s or s.endswith((".", " ")) for s in path.split("/"))):
        return None
    return quote(posixpath.relpath("/" + path, "/" + posixpath.dirname(origin)))


def web_url(value):
    if not isinstance(value, str) or re.search(r"""[\s\x00-\x1f\x7f\\<>"']""", value):
        return None
    try:
        parts = urlsplit(value)
        if (parts.scheme in ("http", "https") and parts.hostname
                and parts.username is None and parts.port != 0):
            return value
    except ValueError:
        pass
    return None


_SENSITIVE = re.compile(
    r"(?i)\b(?:[\w.-]+@[\w.-]+\.[a-z]+|(?:[\w-]*token|session\w*|api[_-]?key|"
    r"password|secret|signature|authorization|library_epoch|email)\s*[=:]\s*(?:bearer\s+)?[^\s，。；]+)"
)


def export_url(value):
    """导出只保留公开原文，禁止本机服务地址和含凭据的查询串。"""
    if not web_url(value):
        return None
    parts = urlsplit(value)
    host = parts.hostname.rstrip(".")
    decoded = unquote(value)
    if (_SENSITIVE.search(decoded) or re.search(r"(?i)[?&#](?:q|query|search_query|search)=", decoded)
            or _LOCAL_PATH.search(decoded) or "%" in host
            or host.endswith((".localhost", ".local", ".internal"))):
        return None
    try:
        return value if ip_address(host).is_global else None
    except ValueError:
        return value if "." in host and not host.split(".")[-1].isdigit() else None


def export_text(value, *, work_title=False):
    def replace(match):
        return export_url(match[0]) or "〔地址已省略〕"
    value = re.sub(r"""(?i)https?://[^\s，。；、）)<>"']+""", replace, value)
    def mask(match):
        # 英文题名常把 Token 作为主标题末词，冒号后紧接副标题。
        # 只对公开题名中的自然语言断句例外。正文、地址与凭据字段仍严格过滤。
        if (work_title and re.fullmatch(r"Token: [A-Z][a-z]{2,20}", match[0])
                and re.search(r"\w\s$", match.string[:match.start()])
                and not re.search(r"(?i)\b(?:access|api|refresh|bearer|auth|session|secret)\s$",
                                  match.string[:match.start()])
                and re.match(r" [A-Za-z]{2,}\b", match.string[match.end():])):
            return match[0]
        return "〔已省略〕"

    return _SENSITIVE.sub(mask, public_text(value))


def channels(card):
    via = card.get("discovered_via")
    if not isinstance(via, list):
        return ""
    labels = []
    for name in via:
        if not isinstance(name, str):
            continue
        name = re.sub(r"^(?:定向 \d+|回查) · ", "", name.strip())
        if (re.fullmatch(r"[\w.+-][\w .+·/-]{0,79}", name) and not name.startswith(("定向", "回查"))
                and not re.search(r"(?i)token|query|secret|password|session|密钥|偏好|检索词", name)):
            labels.append(name)
    return "、".join(dict.fromkeys(labels))


def anchor(card_id):
    return "card-" + sha256(card_id.encode("utf-8")).hexdigest()[:24]


def previous_link(card, previous, origin):
    day, report = previous
    if not reading._valid_day(day) or not reading._valid_id(card.get("follow_up_to")):
        raise ValueError("前文定位无效。")
    tag = anchor(card["follow_up_to"])
    if report:
        return relative_url(f"reports/{day}.html", origin, ".html") + "#" + tag
    return relative_url(f"files/{tag}/summary.md", origin, ".md")


def claim_target(item, origin):
    pdf = relative_url(item.get("pdf"), origin, ".pdf")
    page = item.get("page")
    if pdf and type(page) is int and page > 0:
        return f"{pdf}#page={page}"
    if (not item.get("pdf") and not item.get("preview") and page is None and item.get("excerpt")
            and item.get("source_id") != "arXiv" and not item.get("warning")):
        return export_url(item.get("url"))


def annotated(card, field, targets, plain, link):
    """两种格式只链接唯一且不重叠的已刊数字片段，不猜测缺失的证据。"""
    text = export_text(card.get(field) or "")
    matches = []
    for claim in card.get("claims", []):
        needle = claim.get("text")
        if claim.get("field") != field or not needle or not re.search(r"\d", needle):
            continue
        start = text.find(needle)
        if start >= 0 and start == text.rfind(needle):
            matches.append((start, start + len(needle), targets.get(claim.get("evidence_id"))))
    parts, cursor = [], 0
    for match in sorted(matches, key=lambda m: m[0]):
        start, end, url = match
        if not url or any(m is not match and m[0] < end and m[1] > start for m in matches):
            continue
        parts.extend([plain(text[cursor:start]), link(url, text[start:end])])
        cursor = end
    return "".join(parts) + plain(text[cursor:])


def _attachment(db, directory, key, mime, signature):
    try:
        asset = reading.read_asset(db, directory, key)
        if asset is not None:
            stream, actual, _ = asset
            with stream:
                if actual == mime and stream.read(len(signature)) == signature:
                    return Path(stream.name).relative_to(directory).as_posix()
    except (OSError, ValueError):
        pass
    return None


def _version_conflicts(ref, url, pdf, versions):
    """只比较明确的版本标记，不从任意文件名或 PDF 内容推断版本。"""
    version = ref.get("version")
    if url and ref.get("source_id") == "arXiv":
        parts = urlsplit(url)
        if parts.hostname == "arxiv.org" or parts.hostname.endswith(".arxiv.org"):
            match = re.search(r"\d(v\d+)(?:\.pdf)?/?$", parts.path)
            if match:
                if version and version != match[1]:
                    return True
                version = match[1]
    # 不同登记编号可能复用同一文件。缺 PDF 时仍按编号核对预览归属。
    key = Path(pdf) if pdf else ref.get("asset_id")
    if not version or not (pdf or reading._valid_id(key)):
        return False
    return versions.setdefault(key, version) != version


def resolve(db, directory, issue) -> dict[str, dict]:
    """返回当期公开证据，路径相对库根，编码与相对链接换算交给渲染端。"""
    refs = {ref["evidence_id"]: ref for ref in issue["evidence"]}
    # 先看各卡主证据，避免次要证据的版本覆盖同一 PDF 的已刊版本。
    primary = [card["evidence_ids"][0] for card in issue.get("cards", [])
               if card.get("evidence_ids")]
    paper_versions = {card["event_ids"][0]: str(card["version"]).lower().removeprefix("v")
                      for card in issue.get("cards", [])
                      if card.get("source_id") == "arXiv" and card.get("version")}
    versions = {}
    resolved = {}
    for key in dict.fromkeys(primary + list(refs)):
        if key not in refs:
            continue
        ref = refs[key]
        item = {field: ref[field] for field in (
            "evidence_id", "event_id", "source_id", "excerpt", "version", "section"
        ) if field in ref}
        original = web_url(ref.get("url"))
        url = export_url(original)
        warnings = [] if url else ["原文地址无效"]
        preview = page = None
        pdf = _attachment(db, directory, ref.get("asset_id"), "application/pdf", b"%PDF-")
        expected = paper_versions.get(ref["event_id"]) if ref.get("source_id") == "arXiv" else None
        mismatch = expected and str(ref.get("version")).lower().removeprefix("v") != expected
        if mismatch or _version_conflicts(ref, original, pdf, versions):
            url = pdf = None
            warnings.append("原文版本冲突，已停用相关链接")
        elif ref.get("source_id") == "arXiv" or "asset_id" in ref or "preview_id" in ref:
            preview = _attachment(db, directory, ref.get("preview_id"), "image/png",
                                  b"\x89PNG\r\n\x1a\n")
            if not pdf:
                warnings.append("本地 PDF 缺失或无效")
            if not preview:
                warnings.append("证据预览缺失或无效")
            number = ref.get("page")
            if type(number) is not int or number < 1:
                warnings.append("证据页码无效")
            elif pdf:
                page = number
        item.update(url=url, pdf=pdf, preview=preview, page=page, warning="。".join(warnings))
        resolved[key] = item
    return resolved
