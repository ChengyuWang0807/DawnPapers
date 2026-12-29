"""只读来源目录与空间统计。所有统计按当前资料库重算，不另存一套索引。"""

import os
import shutil
import stat

from . import library, offline_evidence, reading, store


def _bytes(root):
    try:
        reading._check_directory(root)
    except FileNotFoundError:
        return 0
    total = 0
    with os.scandir(root) as entries:
        for item in entries:
            info = item.stat(follow_symlinks=False)
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if stat.S_ISDIR(info.st_mode):
                total += _bytes(root / item.name)
            elif stat.S_ISREG(info.st_mode):
                # Windows 的目录项快照常把链接数填 0，不能把真实文件误判成外部硬链接。
                if not info.st_nlink:
                    info = os.lstat(item.path)
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_size
    return total


def storage(db, directory, key):
    return dict(path=str(directory), free_bytes=shutil.disk_usage(directory).free,
                database_bytes=store._check_file(directory / store.DATABASE).st_size,
                **{name + "_bytes": _bytes(directory / name) for name in ("files", "reports", "work")})


def _lead_date(item):
    for key in ("listed_at", "listed_day", "event_at", "published_at", "updated_at"):
        stamp = item.get(key)
        if isinstance(stamp, str) and reading._valid_day(stamp[:10]):
            return stamp[:10]
    return ""


def day_coverage(db, day, published):
    """只叠加目标期最新任务的扫描结果，不改动已刊记录。"""
    from . import jobs, publication

    job = jobs._load(db, day=day)
    if not job or not job.get("coverage"):
        return published
    return publication._coverage(published, job["coverage"])


def sources(db, directory, day):
    from . import publication

    entries, coverage, leads = {}, [], []

    def entry(key):
        return entries.setdefault(key, dict(source_id=key, count=0, total=0, publishers=set(),
                                            channels=set(), status="unknown", url=None,
                                            message="", checked_at=None))

    for date, issue in library._issues(db):
        refs = {r["evidence_id"]: r for r in issue["evidence"]}
        for card in issue["cards"]:
            record = entry(card["source_id"])
            record["total"] += 1
            record["count"] += int(date == day)
            ref = refs.get(card["evidence_ids"][0], {})
            if date == day or not record["url"]:
                record["url"] = offline_evidence.web_url(ref.get("url"))
            if card.get("publisher"):
                record["publishers"].add(card["publisher"])
            if date == day:
                record["channels"].update(card.get("discovered_via", []))
        if date == day:
            coverage = issue.get("coverage", [])

    coverage = day_coverage(db, day, coverage)
    priorities = ["unknown", "empty", "unchanged", "complete", "partial", "failed"]
    for row in coverage:
        record = entry(row.get("source_id") or row["channel"])
        record["channels"].add(row["channel"])
        status = row.get("status", "unknown")
        if status in priorities and priorities.index(status) >= priorities.index(record["status"]):
            record["status"] = status
            record["message"] = row.get("message") or ""
        if row.get("requested"):
            record["checked_at"] = max(record["checked_at"] or "", row["requested"][1])

    pending = [item for item in publication.pool(db, day)
               if item.get("kind") == "brief" and item.get("verification") == "pending"
               and offline_evidence.export_url(item["url"])]
    # 公告索引有时从旧到新排列。日期只用于排序线索，不能冒充额度生效日。
    for item in sorted(pending, key=_lead_date, reverse=True)[:24]:
        leads.append(dict(title=item.get("original_title") or item.get("product") or "待核实线索",
                          url=item["url"], source_id=item["source_id"], phase="原文待核",
                          listed_day=_lead_date(item), product=item.get("product") or ""))
    for record in entries.values():
        for key in ("channels", "publishers"):
            record[key] = sorted(record[key])
    ordered = sorted(entries.values(), key=lambda s: (-s["count"], -s["total"], s["source_id"]))
    return dict(day=day, sources=ordered, coverage=coverage, leads=leads)
