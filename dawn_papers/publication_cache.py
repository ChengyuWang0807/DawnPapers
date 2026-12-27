"""本地候选与各渠道覆盖记录。定向补搜单独保留，不推进常规游标。"""

from datetime import datetime
import json

from . import feedback, offline_evidence, reading


def check_day(day):
    if not reading._valid_day(day):
        raise ValueError("期次日期无效。")


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def check_public(value):
    if isinstance(value, dict):
        for key, item in value.items():
            check_public(key)
            check_public(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            check_public(item)
    elif isinstance(value, str):
        if value.startswith(("/", "\\")) or offline_evidence.public_text(value) != value:
            raise ValueError("资料中不能包含本地路径。")


def _instant(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("采集时间缺少时区。")
    return stamp


def _interval(pair):
    start, end = map(_instant, pair)
    if end < start:
        raise ValueError("采集时间区间无效。")
    return start, end


def coverage_rows(coverage):
    check_public(coverage)
    for row in coverage:
        if (not isinstance(row.get("channel"), str) or not row["channel"].strip()
                or row["status"] not in ("complete", "empty", "unchanged", "partial", "failed")):
            raise ValueError("采集渠道或覆盖状态无效。")
        _interval(row["requested"])
        if row["covered"] is not None:
            _interval(row["covered"])
        for gap in row["gaps"]:
            _interval(gap)
    return coverage


def cursors(db):
    if not feedback._has_table(db, "publication_scans"):
        return {}
    # 从首次请求的起点拼接真实区间。后到的补漏可接回已成功的后半段。
    starts, ranges = {}, {}
    for body, in db.execute("SELECT body FROM publication_scans WHERE targeted=0 ORDER BY rowid"):
        row = json.loads(body)
        key = row["channel"]
        starts.setdefault(key, _instant(row["requested"][0]))
        if row["status"] in ("partial", "failed") or row["gaps"] or not row["covered"]:
            continue
        left, right = _interval(row["covered"])
        requested, until = _interval(row["requested"])
        if left <= requested and right >= until:
            ranges.setdefault(key, []).append((left, right, row["covered"][1]))
    result = {}
    for key, spans in ranges.items():
        cursor = starts[key]
        for left, right, stamp in sorted(spans):
            if left <= cursor < right:
                cursor = right
                result[key] = stamp
    return result


def _merge(old, new):
    if old.get("work_id") and new.get("work_id", old["work_id"]) != old["work_id"]:
        raise ValueError("候选事件与既有作品冲突。")
    # 不能让重复采集的元数据冲掉可直接复用的证据、写卡结果及附件。
    merged = old | new
    if old.get("evidence") and not new.get("evidence"):
        for key in ("evidence", "written", "assets", "url", "version", "excerpt", "source_id"):
            if key in old:
                merged[key] = old[key]
    else:
        if new.get("evidence") and new["evidence"] != old.get("evidence"):
            for key in ("assets", "written"):
                if key not in new:
                    merged.pop(key, None)
        else:
            for key in ("written", "assets"):
                if old.get(key) and not new.get(key):
                    merged[key] = old[key]
    if old.get("verification") == "verified":
        merged["verification"] = "verified"
    merged["discovered_via"] = list(dict.fromkeys(
        old.get("discovered_via", []) + new.get("discovered_via", [])))
    return merged


def _check_candidate(item):
    event = item["event_id"]
    if not reading._valid_id(event) or not offline_evidence.web_url(item["url"]):
        raise ValueError("候选编号或原文地址无效。")
    check_public(item)
    if any(k in ("path", "files", "folder", "output", "filename") or k.endswith("_path")
           for k in item):
        raise ValueError("候选仅可通过证据和附件编号引用文件。")
    linked = {}
    for ref in item.get("evidence", []):
        if (ref["event_id"] != event or not reading._valid_id(ref["evidence_id"])
                or not offline_evidence.web_url(ref["url"]) or not ref["excerpt"].strip()):
            raise ValueError("候选证据无效。")
        if ref.get("asset_id") or ref.get("preview_id") or ref.get("source_id") == "arXiv":
            if type(ref.get("page")) is not int or ref["page"] < 1:
                raise ValueError("候选论文缺少证据页。")
            linked[ref["asset_id"]] = ".pdf"
            linked[ref["preview_id"]] = ".png"
    # 缓存只保留已核验片段引用的相对路径，尚不授予附件读取权。入刊时重查实物。
    for key, path in item.get("assets", {}).items():
        if (key not in linked or not reading._valid_id(key)
                or not offline_evidence.relative_url(path, "index.html", linked[key])):
            raise ValueError("候选附件缺少对应证据或路径无效。")


def remember(db, day, candidates, coverage, *, targeted=False):
    check_day(day)
    scans = [(day, targeted, dumps(row)) for row in coverage_rows(coverage)]
    if candidates:
        db.execute("""CREATE TABLE IF NOT EXISTS publication_candidates (
            day TEXT NOT NULL, event_id TEXT NOT NULL, body TEXT NOT NULL,
            PRIMARY KEY(day, event_id))""")
        db.execute("""CREATE INDEX IF NOT EXISTS candidate_history
                      ON publication_candidates(event_id,day)""")
        for item in candidates:
            _check_candidate(item)
            key = item["event_id"]
            row = db.execute("""SELECT body FROM publication_candidates
                WHERE event_id=? AND day<=? ORDER BY day DESC LIMIT 1""", (key, day)).fetchone()
            if row:
                item = _merge(json.loads(row[0]), item)
            db.execute("""INSERT INTO publication_candidates VALUES (?, ?, ?)
                ON CONFLICT(day,event_id) DO UPDATE SET body=excluded.body""",
                       (day, key, dumps(item)))
    if scans:
        db.execute("""CREATE TABLE IF NOT EXISTS publication_scans (
            day TEXT NOT NULL, targeted INTEGER NOT NULL, body TEXT NOT NULL)""")
        db.executemany("INSERT INTO publication_scans VALUES (?, ?, ?)", scans)


def candidates_for(db, day):
    if feedback._has_table(db, "publication_candidates"):
        yield from db.execute("""SELECT event_id, body FROM publication_candidates
                              WHERE day=? ORDER BY rowid""", (day,))
