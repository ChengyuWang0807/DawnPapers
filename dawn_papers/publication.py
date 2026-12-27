"""正式日报和隐藏草稿。调用方负责资料库身份、写事务、任务归属及附件归档。"""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

from . import feedback, library, offline_evidence, reading, store
from .publication_cache import candidates_for, check_day, check_public, coverage_rows, cursors, dumps
from .publication_cache import remember


__all__ = ["snapshot", "pool", "remember", "publish", "promote", "draft_count", "has_draft"]


class _History:
    """以实际刊序为准，也纳入尚无登刊记录的旧样刊。"""

    def __init__(self, db, day, *, paths=None):
        check_day(day)
        self.issue = None
        self.initial = 0
        self.cards, self.used, self.previous = {}, {}, {}
        self.excerpts, self.versions = {}, {}
        meta = {}
        if feedback._has_table(db, "publication_log"):
            for key, work, origin in db.execute(
                    "SELECT card_id,work_id,origin FROM publication_log ORDER BY rowid"):
                meta.setdefault(key, (work, origin))
        for date, issue in library._issues(db):
            if date == day:
                self.issue = issue
            refs = {r["evidence_id"]: r for r in issue["evidence"]}
            if paths:
                for ref in refs.values():
                    pdf = paths.get(ref.get("asset_id"))
                    if pdf:
                        offline_evidence._version_conflicts(ref, ref["url"], pdf, self.versions)
            for card in reversed(issue["cards"]):
                key = card["card_id"]
                work, origin = meta.get(key, (card.get("work_id"), "initial"))
                self.cards[key] = card
                if date == day and card["kind"] == "regular" and origin == "initial":
                    self.initial += 1
                for event in card["event_ids"]:
                    self.used.setdefault(event, key)
                if work and work not in self.previous:
                    self.previous[work] = key
                    self.excerpts[work] = _excerpts(card, refs)


def _excerpts(card, refs):
    return {" ".join(refs[key]["excerpt"].split()).casefold() for key in card["evidence_ids"]}


def _interests(db, cards):
    if not feedback._has_table(db, "feedback_changes"):
        return []
    rows = db.execute("""
        SELECT card_id,value,changed_at,MAX(revision) FROM feedback_changes
        WHERE field='interest' GROUP BY card_id HAVING value IS NOT NULL
        ORDER BY changed_at DESC,card_id LIMIT 12
    """)
    return [dict(direction=cards[key]["direction"], title=cards[key]["title"],
                 tags=cards[key].get("tags", []), interest=value, changed_at=stamp)
            for key, value, stamp, _ in rows if key in cards]


def snapshot(db, day):
    history = _History(db, day)
    return dict(issue=history.issue, initial_saved=history.initial, used=list(history.used),
                previous=history.previous, feedback=_interests(db, history.cards),
                cursors=cursors(db))


def pool(db, day):
    check_day(day)
    used = set()
    if feedback._has_table(db, "issues"):
        used = {event for event, in db.execute("""
            SELECT event.value FROM issues, json_each(issues.body, '$.cards') AS card,
                json_each(card.value, '$.event_ids') AS event
        """)}
    return [json.loads(body) for event, body in candidates_for(db, day) if event not in used]


def _draft(db, day):
    check_day(day)
    if feedback._has_table(db, "publication_drafts"):
        row = db.execute("SELECT body FROM publication_drafts WHERE day=?", (day,)).fetchone()
        if row:
            return json.loads(row[0])
    return {"entries": [], "coverage": []}


def draft_count(db, day):
    return sum(e["card"]["kind"] == "regular" for e in _draft(db, day)["entries"])


def has_draft(db, day):
    return bool(_draft(db, day)["entries"])


def _validate(entry, day):
    card, refs, assets = entry["card"], entry["evidence"], entry["assets"]
    if (not isinstance(entry["work_id"], str) or not entry["work_id"].strip()
            or not isinstance(assets, dict) or not all(map(reading._valid_id, assets))
            or card["kind"] not in ("regular", "brief")
            or card["direction"] not in store.DEFAULTS["directions"]
            or any(not card[field].strip() for field in ("title", "summary", "detail", "source_id"))
            or card.keys() & {"feedback", "assets", "written", "path"}
            or any(not isinstance(card[name], list) or not all(isinstance(v, str) for v in card[name])
                   for name in ("authors", "institutions", "tags") if name in card)):
        raise ValueError("卡片或作品字段无效。")
    check_public(entry)
    if card.get("event_at") is not None and datetime.fromisoformat(card["event_at"]).tzinfo is None:
        raise ValueError("事件时间缺少时区。")
    if card["kind"] == "brief" and (card["direction"] != "AI 产品" or not card["event_at"]
                                    or not card["product"].strip() or not card["publisher"].strip()):
        raise ValueError("短讯缺少产品、发布者或事件时间。")
    used = set()
    reading._check_issue(dict(day=day, revision=1, cards=[card], evidence=refs, coverage=[]),
                         assets, used, set())
    events, keys = card["event_ids"], card["evidence_ids"]
    by_id = {ref["evidence_id"]: ref for ref in refs}
    if (used != assets.keys() or len(set(events)) != len(events) or len(set(keys)) != len(keys)
            or {by_id[k]["event_id"] for k in keys} != set(events)):
        raise ValueError("卡片引用重复，或事件与证据不匹配。")
    for ref in refs:
        if (ref["event_id"] not in events or not ref["excerpt"].strip()
                or not offline_evidence.web_url(ref["url"])
                or ref["source_id"] == "arXiv" and not ref.get("version")):
            raise ValueError("证据原文、版本或链接无效。")
    for claim in card.get("claims", []):
        field = claim["field"]
        if (field not in ("title", "summary", "detail") or not claim["text"].strip()
                or card[field].count(claim["text"]) != 1):
            raise ValueError("正文证据标注不能唯一定位。")


def _attachments(directory, assets, registered, refs, versions):
    for key, relative in assets.items():
        if key in registered and registered[key] != relative:
            raise ValueError("不能更改既有附件的路径。")
        path, _ = reading._asset_path(directory, relative)
        magic = b"%PDF-" if path.suffix.lower() == ".pdf" else b"\x89PNG\r\n\x1a\n"
        with path.open("rb") as stream:
            if stream.read(len(magic)) != magic:
                raise ValueError("附件格式无效。")
    for ref in refs:
        pdf = assets.get(ref.get("asset_id"))
        if pdf and offline_evidence._version_conflicts(ref, ref["url"], pdf, versions):
            raise ValueError("证据版本与原文不符。")


def _merge_brief(old, card, evidence, refs):
    # 同一事件的两个阶段可能由采集器分配同一证据编号。保留旧编号，改新引用。
    for ref in evidence:
        key = ref["evidence_id"]
        if key in refs and refs[key] != ref:
            n = 2
            while f"{key}-{n}" in refs or f"{key}-{n}" in card["evidence_ids"]:
                n += 1
            ref["evidence_id"] = new = f"{key}-{n}"
            card["evidence_ids"] = [new if k == key else k for k in card["evidence_ids"]]
            for claim in card.get("claims", []):
                if claim["evidence_id"] == key:
                    claim["evidence_id"] = new
    card["card_id"] = old["card_id"]
    if card.get("follow_up_to") == old["card_id"]:
        card.pop("follow_up_to")
    for field in ("event_ids", "evidence_ids"):
        card[field] = list(dict.fromkeys(card[field] + old[field]))


def _coverage(old, new):
    merged = {row["channel"]: row for row in old}
    merged.update((row["channel"], row) for row in coverage_rows(new))
    return list(merged.values())


def _result(revision):
    return dict(saved=0, briefs=0, first_new_card_id=None, revision=revision, changed=False)


def _save(db, issue, assets, log):
    db.execute("CREATE TABLE IF NOT EXISTS issues(day TEXT PRIMARY KEY, body TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS assets(asset_id TEXT PRIMARY KEY, path TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS publication_log (
        day TEXT NOT NULL, card_id TEXT NOT NULL, work_id TEXT NOT NULL, origin TEXT NOT NULL,
        recommended_at TEXT NOT NULL, replaced_card TEXT)""")
    db.executemany("INSERT INTO assets VALUES (?, ?) ON CONFLICT(asset_id) DO NOTHING",
                   assets.items())
    db.executemany("INSERT INTO publication_log VALUES (?, ?, ?, ?, ?, ?)", log)
    db.execute("""INSERT INTO issues VALUES (?, ?)
                  ON CONFLICT(day) DO UPDATE SET body=excluded.body""",
               (issue["day"], dumps(issue)))


class _Batch:
    def __init__(self, db, day, append):
        self.registered = dict(db.execute("SELECT asset_id,path FROM assets")) if (
            feedback._has_table(db, "assets")) else {}
        self.history = history = _History(db, day, paths=self.registered)
        self.issue = history.issue or dict(day=day, revision=0, cards=[], evidence=[], coverage=[])
        self.refs = {e["evidence_id"]: e for e in self.issue["evidence"]}
        self.positions = {c["card_id"]: i for i, c in enumerate(self.issue["cards"])}
        self.assets, self.log = {}, []
        self.origin = "append" if append else "initial"
        self.result = _result(self.issue["revision"])

    def add(self, directory, entry, limit):
        card = entry["card"]
        key, work = card["card_id"], entry["work_id"]
        events = card["event_ids"]
        history = self.history
        previous = history.previous.get(work)
        brief = card["kind"] == "brief"
        # 合卡中有重复时不裁剪正文，由上游重新核对其余事件。
        matches = {history.used[e] for e in events if e in history.used}
        if matches and (not brief or len(matches) > 1):
            return False
        prior = next(iter(matches), previous)
        old = history.cards.get(prior)
        update = (brief and prior in self.positions and old["kind"] == "brief"
                  and old["product"] == card["product"] and card.get("phase")
                  and old.get("phase") != card["phase"])
        if matches and not update:
            return False
        origin = self.origin
        if update:
            if (old.get("event_at") and datetime.fromisoformat(old["event_at"])
                    > datetime.fromisoformat(card["event_at"])):
                return False
            if all(ref in self.refs.values() for ref in entry["evidence"]):
                return False
            _merge_brief(old, card, entry["evidence"], self.refs)
            key, origin = prior, "phase"
        elif key in history.cards:
            raise ValueError("卡片编号已用于其他事件。")
        elif brief:
            if sum(c["kind"] == "brief" for c in self.issue["cards"]) >= 3:
                return False
        else:
            if previous:
                # 事件划分由上游完成。仅变版本号、热度或改写同一段证据不重发。
                refs = {r["evidence_id"]: r for r in entry["evidence"]}
                if _excerpts(card, refs) <= history.excerpts[work]:
                    return False
                card["follow_up_to"] = previous
                if card.get("phase") in ("更正", "已更正", "勘误", "撤回"):
                    origin = "correction"
            if origin != "correction" and self.result["saved"] >= limit:
                return False
        if card.get("follow_up_to") and card["follow_up_to"] not in history.cards:
            raise ValueError("后续进展引用了未知卡片。")

        _attachments(directory, entry["assets"], self.registered, entry["evidence"], history.versions)
        self.assets.update(entry["assets"])
        self.registered.update(entry["assets"])
        for ref in entry["evidence"]:
            if self.refs.setdefault(ref["evidence_id"], ref) != ref:
                raise ValueError("证据编号冲突。")
        if update:
            self.issue["cards"][self.positions[key]] = card
        else:
            self.positions[key] = len(self.issue["cards"])
            self.issue["cards"].append(card)
            if origin != "correction":
                self.result["briefs" if brief else "saved"] += 1
            if self.result["first_new_card_id"] is None:
                self.result["first_new_card_id"] = key
        self.log.append((self.issue["day"], key, work, origin,
                         datetime.now(timezone.utc).isoformat(), dumps(old) if update else None))
        history.cards[key] = card
        history.previous[work] = key
        history.excerpts[work] = _excerpts(card, self.refs)
        history.used.update(dict.fromkeys(card["event_ids"], key))
        return True


def publish(db, directory: Path, day, entries, coverage, *, append=False, draft=False, limit=10):
    """先在内存校验合并，再在调用方事务中同时登记附件、正文和登刊记录。"""
    if type(limit) is not int or limit < 0 or not isinstance(entries, list):
        raise ValueError("本次数量或条目无效。")
    batch = _Batch(db, day, append)
    issue = batch.issue
    pending = _draft(db, day) if draft else None
    old_coverage = pending["coverage"] if draft else issue["coverage"]
    combined = _coverage(old_coverage, coverage)
    if draft:
        # 上一次保存的预备稿不占本次新增数。草稿仅存原始输入，转正时重新排重。
        for entry in pending["entries"]:
            batch.add(directory, deepcopy(entry), len(pending["entries"]))
        batch.result = _result(issue["revision"])
    before = len(batch.log)
    for entry in entries:
        try:
            _validate(entry, day)
            if batch.add(directory, deepcopy(entry), limit) and draft:
                pending["entries"].append(entry)
        except (KeyError, AttributeError, TypeError, IndexError) as exc:
            raise ValueError("卡片或证据字段不完整。") from exc

    result = batch.result
    if len(batch.log) == before and (not issue["cards"] or combined == old_coverage):
        return result
    if draft:
        if not pending["entries"]:
            return result
        pending["coverage"] = combined
        db.execute("""CREATE TABLE IF NOT EXISTS publication_drafts (
            day TEXT PRIMARY KEY, body TEXT NOT NULL)""")
        db.execute("""INSERT INTO publication_drafts VALUES (?, ?)
            ON CONFLICT(day) DO UPDATE SET body=excluded.body""", (day, dumps(pending)))
    else:
        issue["revision"] += 1
        issue["coverage"] = combined
        issue["evidence"] = list(batch.refs.values())
        _save(db, issue, batch.assets, batch.log)
        result["revision"] = issue["revision"]
    result["changed"] = True
    return result


def promote(db, directory, day, *, limit=10):
    pending = _draft(db, day)
    if not pending["entries"]:
        issue = reading.read_issue(db, directory, day) if feedback._has_table(db, "issues") else None
        return _result(issue["revision"] if issue else 0)
    result = publish(db, directory, day, pending["entries"], pending["coverage"], limit=limit)
    db.execute("DELETE FROM publication_drafts WHERE day=?", (day,))
    return result
