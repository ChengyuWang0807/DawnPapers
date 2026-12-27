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


def _advance(progress, row):
    # 失败时保留首次请求起点。缺口后的成功区间暂存，等补漏后一起推进。
    state = progress.setdefault(row["channel"], dict(start=row["requested"][0], end=None, pending=[]))
    if row["status"] in ("partial", "failed") or row["gaps"] or not row["covered"]:
        return
    left, right = _interval(row["covered"])
    requested, until = _interval(row["requested"])
    if left > requested or right < until:
        return
    cursor = _instant(state["end"] or state["start"])
    pending = []
    for span in sorted(state["pending"] + [row["covered"]], key=lambda t: _instant(t[0])):
        left, right = _interval(span)
        if right <= cursor:
            continue
        if left <= cursor:
            cursor, state["end"] = right, span[1]
        elif pending and left <= _instant(pending[-1][1]):
            if right > _instant(pending[-1][1]):
                pending[-1] = [pending[-1][0], span[1]]
        else:
            pending.append(span)
    state["pending"] = pending


def _progress(db):
    if feedback._has_table(db, "publication_progress"):
        return {key: json.loads(body) for key, body in db.execute(
            "SELECT channel,body FROM publication_progress")}
    result = {}
    if feedback._has_table(db, "publication_scans"):
        for body, in db.execute("SELECT body FROM publication_scans WHERE targeted=0 ORDER BY rowid"):
            _advance(result, json.loads(body))
    return result


def cursors(db):
    return {key: state["end"] for key, state in _progress(db).items() if state["end"]}


def _merge(old, new):
    if old.get("work_id") and new.get("work_id", old["work_id"]) != old["work_id"]:
        raise ValueError("候选事件与既有作品冲突。")
    # 聚合站重发现只更新热度与发现渠道。原题、时间等全部按已核验原文保留。
    if (old.get("evidence") or old.get("verification") == "verified") and not new.get("evidence"):
        merged = old.copy()
        if new.get("heat") is not None:
            merged["heat"] = new["heat"]
    else:
        merged = old | new
        changed = new.get("evidence") and new["evidence"] != old.get("evidence")
        for key in ("assets", "written"):
            if changed:
                if key not in new:
                    merged.pop(key, None)
            elif old.get(key) and not new.get(key):
                merged[key] = old[key]
        # 重新核验可能沿用编号。原文或版本变化后，不让旧写稿继续以“已完成”参与追加。
        if old.get("written") and merged.get("written") == old["written"]:
            if changed or any(merged.get(k) != old.get(k) for k in ("version", "phase", "event_at")):
                merged.pop("written", None)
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
        if not targeted:
            progress = _progress(db)
            for row in coverage:
                _advance(progress, row)
            db.execute("""CREATE TABLE IF NOT EXISTS publication_progress (
                channel TEXT PRIMARY KEY, body TEXT NOT NULL)""")
            db.executemany("""INSERT INTO publication_progress VALUES (?, ?)
                ON CONFLICT(channel) DO UPDATE SET body=excluded.body WHERE body<>excluded.body""",
                           ((key, dumps(state)) for key, state in progress.items()))
        db.execute("""CREATE TABLE IF NOT EXISTS publication_scans (
            day TEXT NOT NULL, targeted INTEGER NOT NULL, body TEXT NOT NULL)""")
        db.executemany("INSERT INTO publication_scans VALUES (?, ?, ?)", scans)


def invalidate_draft_assets(db, day, events, assets):
    """保留已核验原文。仅撤下同日同事件的失效附件和写稿，重试时重新核验。"""
    if not feedback._has_table(db, "publication_candidates"):
        return
    for event in events:
        row = db.execute("SELECT body FROM publication_candidates WHERE day=? AND event_id=?",
                         (day, event)).fetchone()
        if row and json.loads(row[0]).get("assets") == assets:
            db.execute("""UPDATE publication_candidates SET body=json_remove(body,'$.assets','$.written')
                          WHERE day=? AND event_id=?""", (day, event))


def candidates_for(db, day):
    if feedback._has_table(db, "publication_candidates"):
        yield from db.execute("""SELECT event_id, body FROM publication_candidates
                              WHERE day=? ORDER BY rowid""", (day,))
