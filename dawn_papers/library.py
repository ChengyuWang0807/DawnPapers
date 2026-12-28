"""只读跨期检索。调用方已校验库身份和查询参数。"""

import json

from . import feedback, reading, store


PAGE_SIZE = 10
_TEXT_FIELDS = ("display_name", "original_title", "title", "authors", "institutions",
                "tags", "source_id", "product", "publisher", "summary", "detail")


def _matches(card, words):
    if not words:
        return True
    parts = []
    for field in _TEXT_FIELDS:
        value = card.get(field)
        if isinstance(value, list):
            parts.extend(value)
        elif value:
            parts.append(value)
    text = " ".join(parts).casefold()
    return all(word in text for word in words)


class _Files:
    """仅在一次查询内复用目录与文件元数据。真正打开附件仍走 reading 的完整检查。"""

    def __init__(self, db, directory):
        self.db, self.root = db, directory
        self.paths = None
        self.dirs = set()
        self.checked = {}
        self.verified = set()
        self.strict = False

    def info(self, key):
        if key not in self.checked:
            try:
                self.checked[key] = self._stat(key)
            except (OSError, ValueError, RuntimeError):
                self.checked[key] = None
        info = self.checked[key]
        if self.strict and info and info[1] == "application/pdf" and not self.verify_pdf(key):
            return None
        return info

    def _stat(self, key):
        if not reading._valid_id(key):
            return None
        if self.paths is None:
            self.paths = dict(self.db.execute("SELECT asset_id,path FROM assets"))
        relative = self.paths.get(key)
        if not isinstance(relative, str) or any(c in relative for c in "\\:\0"):
            return None
        # 同 reading._asset_path，只统计根目录下无链接的普通文件。逐层拒绝跳转。
        path = self.root
        for part in relative.split("/"):
            if not part or part.endswith((".", " ")):
                return None
            if path not in self.dirs:
                reading._check_directory(path)
                if path == self.root and path.resolve(strict=True) != self.root:
                    return None
                self.dirs.add(path)
            path /= part
            if path.is_reserved():
                return None
        mime = {".pdf": "application/pdf", ".png": "image/png"}.get(path.suffix.lower())
        if mime:
            info = store._check_file(path)
            return (info.st_dev, info.st_ino), mime, info.st_size

    def verify_pdf(self, key):
        if key in self.verified:
            return True
        resource = reading.read_asset(self.db, self.root, key)
        if resource:
            stream, mime, _ = resource
            stream.close()
            if mime == "application/pdf":
                self.verified.add(key)
                return True
        self.checked[key] = None
        return False


def _attachments(refs, files):
    pdf = None
    attached = {}
    for ref in refs:
        for field, mime in (("asset_id", "application/pdf"), ("preview_id", "image/png")):
            asset_id = ref.get(field)
            if not asset_id:
                continue
            info = files.info(asset_id)
            if info is None or info[1] != mime:
                continue
            identity, _, size = info
            attached[identity] = (mime, size)
            if field == "asset_id" and pdf is None:
                pdf = asset_id
    return pdf, attached


def _issues(db):
    # 尚未安装第一期的库没有 issues 表，空查不建表。
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='issues'").fetchone():
        for day, body in db.execute("SELECT day, body FROM issues ORDER BY day DESC"):
            yield day, json.loads(body)


def search(db, directory, params):
    """按收录日倒序、期内原刊序检索。统计覆盖所有匹配卡片。"""
    assets = _Files(db, directory)
    for _ in range(2):
        result = _page(db, params, assets)
        # 仅打开最终页的 PDF。若权限不足或刚被替换，排除失败编号后重选备用附件和页码。
        keys = {item["asset_id"] for item in result["items"] if item["asset_id"]}
        failed = {key for key in keys if not assets.verify_pdf(key)}
        if not failed:
            return result
    # 连续两次补页都遇到不可打开的 PDF，按实际打开结果完成一次筛选，防止反复扫描全年。
    assets.strict = True
    return _page(db, params, assets)


def _page(db, params, assets):
    words = (params.get("q") or "").casefold().split()
    view = params.get("view") or "all"
    requested = params.get("page", 1)
    sources = set()
    files = {}    # 不同编号可能指向同一文件，按文件身份计数
    items = []
    total, page = 0, 1

    for day, issue in _issues(db):
        cards = issue["cards"]
        sources.update(card["source_id"] for card in cards)
        if params.get("day") and day != params["day"]:
            continue
        states = (feedback.read_feedback(db, [card["card_id"] for card in cards])
                  if view != "all" else {})
        evidence = {ref["evidence_id"]: ref for ref in issue["evidence"]}
        for card in cards:
            if params.get("direction") and params["direction"] != card.get("direction"):
                continue
            if params.get("source_id") and params["source_id"] != card["source_id"]:
                continue
            key = card["card_id"]
            state = states.get(key)
            if view == "favorite" and not (state and state["favorite"]):
                continue
            if view in ("interested", "dismissed") and not (state and state["interest"] == view):
                continue
            if not _matches(card, words):
                continue

            refs = [evidence[ref] for ref in card["evidence_ids"]]
            pdf, attached = _attachments(refs, assets)
            if params.get("pdf") and pdf is None:
                continue
            files.update(attached)
            total += 1

            # 只有下一页出现第一条时才换页。请求越界时自然保留末页。
            if len(items) == PAGE_SIZE and page < requested:
                page += 1
                items.clear()
            if len(items) < PAGE_SIZE:
                items.append({"day": day, "card": card, "feedback": state,
                              "asset_id": pdf, "url": refs[0]["url"]})

    feedback.attach_unread(db, [item["card"] for item in items])
    if view == "all":
        states = feedback.read_feedback(db, [item["card"]["card_id"] for item in items])
        for item in items:
            key = item["card"]["card_id"]
            item["feedback"] = states.get(key) or feedback.empty_feedback(key)
    return {"items": items, "total": total, "page": page, "page_size": PAGE_SIZE,
            "sources": sorted(sources),
            "pdf_count": sum(mime == "application/pdf" for mime, _ in files.values()),
            "attachment_bytes": sum(size for _, size in files.values())}
