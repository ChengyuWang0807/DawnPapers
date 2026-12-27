"""为公开成果分配稳定编号，隔离工作目录与可读附件。"""

from datetime import datetime, timedelta
from hashlib import file_digest, sha256
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlsplit

from . import offline_evidence, reading, store


def _id(prefix, *parts):
    raw = "\x1f".join(str(s or "").strip() for s in parts)
    return prefix + "-" + sha256(raw.encode()).hexdigest()[:24]


def identify(item):
    source, material = item["source_id"], item["material"]
    url = urlsplit(item["url"])
    key = item.get("related_external_id") or item.get("external_id") or item["url"].rstrip("/")
    version = item.get("version")
    if material in ("release", "project") and url.hostname == "github.com":
        key = "/".join(url.path.strip("/").split("/")[:2]).casefold()
        source = "GitHub"
    elif material == "paper":
        key = re.sub(r"v[0-9]+$", "", str(key))
        version = "v" + str(version).lstrip("vV") if version else "pending"
    elif material in ("blog", "model"):
        # 模型仓库的每次提交、博客修订日期并不独立构成新版发布。
        version = ""
    if item.get("kind") == "brief":
        version = item.get("phase") or item.get("updated_at") or ""
    work = _id("w", source, key)
    return dict(item, event_id=_id("e", work, material, version), work_id=work)


def prepare(candidates, when):
    """过滤过期检索结果，保留未核实线索。没有发布日期时不虚构首发时间。"""
    from .publication_cache import check_public
    result = {}
    skipped = 0
    for item in candidates:
        try:
            if not offline_evidence.web_url(item["url"]) or not item.get("source_id"):
                raise ValueError
            check_public(item)
            times = [datetime.fromisoformat(item[k]) for k in
                     ("updated_at", "published_at", "event_at", "listed_at") if item.get(k)]
            if any(t.tzinfo is None for t in times):
                raise ValueError
            if times and (max(times) < when - timedelta(days=30) or min(times) > when):
                continue
            row = identify(item)
            key = row["event_id"]
            if key in result:
                via = result[key]["discovered_via"] + row.get("discovered_via", [])
                result[key]["discovered_via"] = list(dict.fromkeys(via))
            else:
                result[key] = row
        except (ValueError, TypeError, KeyError, AttributeError):
            skipped += 1
    return list(result.values()), skipped


def verified_ids(item, refs, assets):
    """版本在核验后才能确定。只替换内部编号，不改标题、网址、摘录或临时文件名。"""
    if item["material"] != "paper":
        return item, refs, assets
    old = item["event_id"]
    canonical = identify(item)
    new = canonical["event_id"]
    if old == new:
        return item, refs, assets
    if not item.get("version") or not all(r.get("event_id") == old for r in refs):
        raise ValueError("缺少原文版本或证据编号有误。")
    fields = {"event_id", "evidence_id", "asset_id", "preview_id"}
    refs = [{k: v.replace(old, new) if k in fields else v for k, v in r.items()} for r in refs]
    return canonical, refs, {k.replace(old, new): v for k, v in assets.items()}


def _digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").digest()


def _checked_path(folder, relative):
    path, info = reading._asset_path(folder, relative)
    signature = b"%PDF-" if path.suffix.lower() == ".pdf" else b"\x89PNG\r\n\x1a\n"
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())) or stream.read(len(signature)) != signature:
            raise ValueError("附件格式不符。")
        # 只对本程序带内容摘要的归档名复核，兼容旧样刊及核验器临时文件。
        digest = re.fullmatch(r"(?:paper-.+|evidence)-([0-9a-f]{16})(?:-r[0-9]+)?", path.stem)
        if digest:
            stream.seek(0)
            if file_digest(stream, "sha256").hexdigest()[:16] != digest[1]:
                raise ValueError("归档附件内容已变化。")
    return path


def _checked(folder, assets):
    for asset, relative in assets.items():
        if not reading._valid_id(asset):
            raise ValueError("附件编号无效。")
        yield asset, _checked_path(folder, relative)


def reusable(directory, row):
    if not row.get("evidence") or row.get("verification") != "verified":
        return False
    try:
        assets = dict(_checked(directory, row.get("assets", {})))
        if row.get("material") == "paper":
            return all(ref.get("asset_id") in assets and ref.get("preview_id") in assets
                       for ref in row["evidence"])
        return not assets
    except (OSError, ValueError):
        return False


def archive(directory, folder, row, assets):
    """只接受核验器在本次隔离目录实际生成的 PDF、PNG。已存在的其他文件不覆盖。"""
    sources = list(_checked(folder, assets))
    if not sources:
        return {}
    if not reading._valid_id(row["event_id"]):
        raise ValueError("事件编号无效。")
    parent = directory
    for part in ("files", row["event_id"]):
        parent /= part
        parent.mkdir(exist_ok=True)
        reading._check_directory(parent)
    saved = {}
    for asset, source in sources:
        digest = _digest(source)
        suffix = source.suffix.lower()
        prefix = "evidence"
        if suffix == ".pdf":
            title = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "-", row.get("original_title") or "").strip("-")
            prefix = "paper-" + (title[:36].rstrip("-") or row["event_id"])
            if re.fullmatch(r"v[0-9]{1,6}", row.get("version") or ""):
                prefix += "-" + row["version"]
        stem = prefix + "-" + digest.hex()[:16]
        target = parent / (stem + suffix)
        # 同名文件可能仍被历史记录引用。重验只另存，后续优先复用已恢复的副本。
        copy = 0
        while target.exists():
            store._check_file(target)
            if _digest(target) == digest:
                break
            copy += 1
            target = parent / f"{stem}-r{copy}{suffix}"
        else:
            with tempfile.NamedTemporaryFile(dir=parent, delete=False) as dest:
                temp = Path(dest.name)
                try:
                    with source.open("rb") as stream:
                        shutil.copyfileobj(stream, dest)
                except BaseException:
                    dest.close()
                    temp.unlink(missing_ok=True)
                    raise
            try:
                if _digest(temp) != digest:
                    raise ValueError("附件写入不完整。")
                store.publish(temp, target)
            finally:
                temp.unlink(missing_ok=True)
            store._check_file(target)
            if _digest(target) != digest:
                raise ValueError("同名附件已变化。")
        saved[asset] = target.relative_to(directory).as_posix()
    return saved


def entry(row, written):
    event = row["event_id"]
    if written.get("event_ids") != [event]:
        raise ValueError("正文与来源不匹配。")
    keys = ("title", "summary", "detail", "event_ids", "evidence_ids", "claims", "direction", "tags")
    card = {k: written[k] for k in keys if k in written}
    keys = ("source_id", "publisher", "product", "phase", "original_title", "material", "authors",
            "institutions", "published_at", "discovered_via", "display_name", "version", "date_precision")
    card.update({k: row[k] for k in keys if row.get(k)})
    card.setdefault("original_title", None)
    card.setdefault("direction", row["direction"])
    card.setdefault("tags", row.get("tags", []))
    card.update(card_id=_id("c", event), kind=row.get("kind", "regular"),
                event_at=row.get("event_at") or row.get("published_at"))
    if card["kind"] == "brief" and not (card["event_at"] and card.get("publisher") and card.get("product")):
        raise ValueError("产品事件缺少出处或时间。")
    if row["material"] == "paper" and not row.get("assets"):
        raise ValueError("论文缺少本地原文。")
    return dict(card=card, evidence=row["evidence"], assets=row.get("assets", {}), work_id=row["work_id"])
