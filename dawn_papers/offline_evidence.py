"""从已刊证据生成离线引用，不读反馈、不改原刊、不复制文件。"""

from pathlib import Path
import posixpath
import re
from urllib.parse import quote, urlsplit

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
    versions = {}
    resolved = {}
    for key in dict.fromkeys(primary + list(refs)):
        if key not in refs:
            continue
        ref = refs[key]
        item = {field: ref[field] for field in (
            "evidence_id", "event_id", "source_id", "excerpt", "version", "section"
        ) if field in ref}
        url = web_url(ref.get("url"))
        warnings = [] if url else ["原文地址无效"]
        preview = page = None
        pdf = _attachment(db, directory, ref.get("asset_id"), "application/pdf", b"%PDF-")
        if _version_conflicts(ref, url, pdf, versions):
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
