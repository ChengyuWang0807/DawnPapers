"""正式日报和隐藏草稿。调用方负责资料库身份、写事务、任务归属及附件归档。"""

from collections import ChainMap
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from . import artifacts, feedback, library, offline_evidence, reading, store
from .publication_cache import candidates_for, check_day, check_public, coverage_rows, cursors, dumps
from .publication_cache import invalidate_draft_assets, remember


__all__ = ["snapshot", "pool", "remember", "forget_pending", "publish", "promote",
           "draft_count", "has_draft"]


def _version(value):
    return re.sub(r"^v(?=[0-9])", "", str(value or "").strip().casefold())


def _numeric(version):
    # 仅比较明确的数字版本，不对哈希、预发布标签和自定义分支名猜测顺序。
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", version):
        return tuple((len(n.lstrip("0")), n.lstrip("0")) for n in version.split("."))
    return ()


def _release(card, refs):
    primary = refs[card["evidence_ids"][0]]
    return (card.get("event_at") or card.get("published_at"),
            _version(card.get("version") or primary.get("version")))


def _metadata(db, day=None):
    meta = {}
    if feedback._has_table(db, "publication_log"):
        sql = "SELECT card_id,work_id,origin FROM publication_log"
        if day:
            sql += " WHERE day=?"
        for key, work, origin in db.execute(sql + " ORDER BY rowid", (day,) if day else ()):
            meta.setdefault(key, (work, origin))
    return meta


def _summary(issue, meta):
    # 仅保留排重、首批统计和版本检查需要的字段。每次只重建发生变化的当天。
    versions = {}
    refs = {ref["evidence_id"]: ref for ref in issue["evidence"]}
    for ref in refs.values():
        if ref.get("asset_id"):
            offline_evidence._version_conflicts(ref, ref["url"], None, versions)
    cards = []
    for card in reversed(issue["cards"]):
        key = card["card_id"]
        work, origin = meta.get(key, (card.get("work_id"), "initial"))
        cards.append((key, work, origin if card["kind"] == "regular" else "brief",
                      card["event_ids"], *_release(card, refs)))
    return dict(cards=cards, versions=versions)


def _summaries(db, backfill=None, *, details=False):
    if feedback._has_table(db, "publication_index"):
        for day, body in db.execute("SELECT day,body FROM publication_index ORDER BY day DESC"):
            summary = json.loads(body)
            cards = summary["cards"]
            if details and cards and len(cards[0]) == 4:
                # 旧索引没有版本与时间。只读时临时补齐，下次正式登刊一并升级。
                meta = {key: (work, origin) for key, work, origin, _ in cards}
                summary = _summary(reading.read_issue(db, None, day), meta)
                if backfill is not None:
                    backfill.append((day, dumps(summary)))
            yield day, summary
    else:
        # 旧库与样刊只读时不建表。第一次正式写入时复用本次扫描。
        meta = _metadata(db)
        for day, issue in library._issues(db):
            summary = _summary(issue, meta)
            if backfill is not None:
                backfill.append((day, dumps(summary)))
            yield day, summary


class _History:
    """卡片只存日期，读取正文限本期、近期反馈和需要回查的旧卡。"""

    def __init__(self, db, day, *, paths=None):
        check_day(day)
        self.db = db
        self.issue = (reading.read_issue(db, None, day)
                      if feedback._has_table(db, "issues") else None)
        self.issues = {day: self.issue} if self.issue else {}
        self.initial = 0
        self.cards, self.used, self.previous = {}, {}, {}
        self.previous_times, self.published_versions = {}, {}
        self.excerpts, self.versions = {}, {}
        self.backfill = [] if paths is not None else None
        for date, summary in _summaries(db, self.backfill, details=True):
            if paths:
                for asset, version in summary["versions"].items():
                    if asset in paths:
                        self.versions.setdefault(Path(paths[asset]), version)
            for key, work, origin, events, stamp, version in summary["cards"]:
                self.cards[key] = date
                if date == day and origin == "initial":
                    self.initial += 1
                for event in events:
                    self.used.setdefault(event, key)
                if work:
                    self.previous.setdefault(work, key)
                    self.record(work, stamp, version)

    def record(self, work, stamp, version):
        previous = self.previous_times.get(work)
        if stamp and (not previous or datetime.fromisoformat(stamp) > datetime.fromisoformat(previous)):
            self.previous_times[work] = stamp
        if version and self.backfill is not None:
            self.published_versions.setdefault(work, set()).add(version)

    def stale_release(self, work, stamp, version, correction):
        latest = self.previous_times.get(work)
        if stamp and latest:
            at, prior = datetime.fromisoformat(stamp), datetime.fromisoformat(latest)
            if at < prior:
                return True
        if correction:
            return False
        seen = self.published_versions.get(work, ())
        if version in seen:
            return True
        # 新日期可能是旧分支安全更新；仅在时间无法区分时用数字版本辅助判断。
        if not stamp or not latest or at == prior:
            number = _numeric(version)
            if number and any(_numeric(old) > number for old in seen):
                return True
        return False

    def card(self, key):
        day = self.cards[key]
        if day not in self.issues:
            self.issues[day] = reading.read_issue(self.db, None, day)
        return next(c for c in self.issues[day]["cards"] if c["card_id"] == key)

    def previous_excerpts(self, work):
        if work not in self.excerpts:
            key = self.previous[work]
            card = self.card(key)
            refs = self.issues[self.cards[key]]["evidence"]
            self.excerpts[work] = _excerpts(card, {r["evidence_id"]: r for r in refs})
        return self.excerpts[work]


def _excerpts(card, refs):
    return {" ".join(refs[key]["excerpt"].split()).casefold() for key in card["evidence_ids"]}


def _interests(db, history):
    if not feedback._has_table(db, "feedback_changes"):
        return []
    rows = db.execute("""
        SELECT card_id,value,changed_at,MAX(revision) FROM feedback_changes
        WHERE field='interest' GROUP BY card_id HAVING value IS NOT NULL
        ORDER BY changed_at DESC,card_id LIMIT 12
    """)
    result = []
    for key, value, stamp, _ in rows:
        if key in history.cards:
            card = history.card(key)
            result.append(dict(direction=card["direction"], title=card["title"],
                               tags=card.get("tags", []), interest=value, changed_at=stamp))
    return result


def snapshot(db, day):
    history = _History(db, day)
    return dict(issue=history.issue, initial_saved=history.initial, used=list(history.used),
                previous=history.previous, previous_times=history.previous_times,
                feedback=_interests(db, history),
                cursors=cursors(db))


def pool(db, day, *, used=None):
    """同一库同一事务中可直接传入 snapshot 的 used；正式入刊始终重查。"""
    check_day(day)
    candidates = list(candidates_for(db, day))
    if not candidates:
        return []
    if used is None:
        used = {event for _, summary in _summaries(db)
                for card in summary["cards"] for event in card[3]}
    else:
        used = set(used)
    return [json.loads(body) for event, body in candidates if event not in used]


def forget_pending(db, day, event_id):
    """改号时只移除指定日期的待核行。实际删除返回 True，调用方负责事务。"""
    check_day(day)
    if not reading._valid_id(event_id) or not feedback._has_table(db, "publication_candidates"):
        return False
    row = db.execute("SELECT body FROM publication_candidates WHERE day=? AND event_id=?",
                     (day, event_id)).fetchone()
    if not row:
        return False
    item = json.loads(row[0])
    if (item.get("verification") != "pending" or item.get("evidence") or item.get("assets")
            or item.get("written") or any(event_id in card[3] for _, summary in _summaries(db)
                                          for card in summary["cards"])):
        return False
    return db.execute("DELETE FROM publication_candidates WHERE day=? AND event_id=? AND body=?",
                      (day, event_id, row[0])).rowcount == 1


def _directions(db):
    if not feedback._has_table(db, "library"):
        return store.DEFAULTS["directions"]
    row = db.execute("SELECT settings FROM library").fetchone()
    return json.loads(row[0])["directions"]


def _draft(db, day):
    check_day(day)
    if feedback._has_table(db, "publication_drafts"):
        row = db.execute("SELECT body FROM publication_drafts WHERE day=?", (day,)).fetchone()
        if row:
            # 预备稿尚未登刊。读取时按当前库的方向重查，关自动运行不影响已有准备。
            pending = json.loads(row[0])
            enabled = _directions(db)
            pending["entries"] = [e for e in pending["entries"] if e["card"]["direction"] in enabled]
            return pending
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
            or card.keys() & {"feedback", "unread", "assets", "written", "path"}
            or any(not isinstance(card[name], list) or not all(isinstance(v, str) for v in card[name])
                   for name in ("authors", "institutions", "tags") if name in card)):
        raise ValueError("卡片或作品字段无效。")
    check_public(entry)
    for field in ("event_at", "published_at"):
        if card.get(field) is not None and datetime.fromisoformat(card[field]).tzinfo is None:
            raise ValueError("事件时间缺少时区。")
    if card["kind"] == "brief" and (card["direction"] != "AI 产品" or not card["event_at"]
                                    or not card["product"].strip() or not card["publisher"].strip()):
        raise ValueError("短讯缺少产品、发布者或事件时间。")
    used = set()
    reading._check_issue(dict(day=day, revision=1, cards=[card], evidence=refs, coverage=[]),
                         assets, used, set())
    events, keys = card["event_ids"], card["evidence_ids"]
    by_id = {ref["evidence_id"]: ref for ref in refs}
    primary_version = by_id[keys[0]].get("version")
    if (card["kind"] == "regular" and card.get("version") and primary_version
            and _version(card["version"]) != _version(primary_version)):
        raise ValueError("卡片版本与主证据不一致。")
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
        artifacts._checked_path(directory, relative)
    # 一条草稿的所有证据均通过后才登记版本，避免跳过的条目影响后一条。
    checked = ChainMap({}, versions)
    for ref in refs:
        pdf = assets.get(ref.get("asset_id"))
        if pdf and offline_evidence._version_conflicts(ref, ref["url"], pdf, checked):
            raise ValueError("证据版本与原文不符。")
    versions.update(checked.maps[0])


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
    # 断点补查和近期扫描可能在同一轮分段返回，保留各段的实际缺口。
    merged = {}
    for group in (old, coverage_rows(new)):
        current = {}
        for row in group:
            current.setdefault(row["channel"], {})[tuple(row["requested"])] = row
        merged.update(current)
    return [row for spans in merged.values() for row in spans.values()]


def _result(revision):
    return dict(saved=0, briefs=0, first_new_card_id=None, revision=revision, changed=False)


def _save(db, issue, assets, log, backfill=()):
    db.execute("CREATE TABLE IF NOT EXISTS issues(day TEXT PRIMARY KEY, body TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS assets(asset_id TEXT PRIMARY KEY, path TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS publication_log (
        day TEXT NOT NULL, card_id TEXT NOT NULL, work_id TEXT NOT NULL, origin TEXT NOT NULL,
        recommended_at TEXT NOT NULL, replaced_card TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS publication_log_day ON publication_log(day)")
    db.execute("CREATE TABLE IF NOT EXISTS publication_index(day TEXT PRIMARY KEY, body TEXT NOT NULL)")
    db.executemany("""INSERT INTO publication_index VALUES (?, ?)
                      ON CONFLICT(day) DO UPDATE SET body=excluded.body""", backfill)
    db.executemany("INSERT INTO assets VALUES (?, ?) ON CONFLICT(asset_id) DO NOTHING",
                   assets.items())
    db.executemany("INSERT INTO publication_log VALUES (?, ?, ?, ?, ?, ?)", log)
    # 同卡短讯更新沿用原来的阅读状态。补建旧期索引也不补标。
    new_cards = [(key,) for _, key, _, _, _, replaced in log if replaced is None]
    if new_cards:
        db.execute("CREATE TABLE IF NOT EXISTS unread_cards(card_id TEXT PRIMARY KEY) WITHOUT ROWID")
        db.executemany("INSERT INTO unread_cards(card_id) VALUES (?)", new_cards)
    db.execute("""INSERT INTO publication_index VALUES (?, ?)
                  ON CONFLICT(day) DO UPDATE SET body=excluded.body""",
               (issue["day"], dumps(_summary(issue, _metadata(db, issue["day"])))))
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

    def add(self, directory, entry, limit, *, promoting=False):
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
        refs = {r["evidence_id"]: r for r in entry["evidence"]}
        stamp, version = _release(card, refs)
        old = self.issue["cards"][self.positions[prior]] if prior in self.positions else None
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
                if card.get("phase") in ("更正", "已更正", "勘误", "撤回"):
                    origin = "correction"
                if history.stale_release(work, stamp, version, origin == "correction"):
                    return False
                if _excerpts(card, refs) <= history.previous_excerpts(work):
                    return False
                card["follow_up_to"] = previous
            if origin != "correction" and self.result["saved"] >= limit:
                return False
        if card.get("follow_up_to") and card["follow_up_to"] not in history.cards:
            raise ValueError("后续进展引用了未知卡片。")

        try:
            _attachments(directory, entry["assets"], self.registered, entry["evidence"],
                         history.versions)
        except (FileNotFoundError, NotADirectoryError, ValueError):
            if not promoting:
                raise
            invalidate_draft_assets(history.db, self.issue["day"], events, entry["assets"])
            self.result["skipped"] = self.result.get("skipped", 0) + 1
            return False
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
        history.cards[key] = self.issue["day"]
        history.previous[work] = key
        history.record(work, stamp, version)
        history.excerpts[work] = _excerpts(card, self.refs)
        history.used.update(dict.fromkeys(card["event_ids"], key))
        return True


def _restore_order(rows, order, draft):
    """只排列本轮的单事件卡片，往期、已在刊的卡和合并短讯保留原位。"""
    if not order:
        return
    rank = {event: n for n, event in enumerate(order)}
    slots, ranked = [], []
    for i, row in enumerate(rows):
        events = (row["card"] if draft else row)["event_ids"]
        if len(events) == 1 and events[0] in rank:
            slots.append(i)
            ranked.append((rank[events[0]], row))
    ranked.sort(key=lambda pair: pair[0])
    for i, (_, row) in zip(slots, ranked):
        rows[i] = row


def publish(db, directory: Path, day, entries, coverage, *, append=False, draft=False, limit=10, order=None):
    """先在内存校验合并，再在调用方事务中同时登记附件、正文和登刊记录。"""
    return _publish(db, directory, day, entries, coverage, append=append, draft=draft, limit=limit, order=order)


def _publish(db, directory, day, entries, coverage, *, append=False, draft=False, limit, promoting=False,
             order=None):
    if type(limit) is not int or limit < 0 or not isinstance(entries, list):
        raise ValueError("本次数量或条目无效。")
    batch = _Batch(db, day, append)
    issue = batch.issue
    pending = _draft(db, day) if draft else None
    old_coverage = pending["coverage"] if draft else issue["coverage"]
    combined = _coverage(old_coverage, coverage)
    if draft:
        # 上一次保存的预备稿不占本次新增数。草稿仅存原始输入，转正时重新排重。
        enabled = _directions(db)
        for entry in pending["entries"]:
            batch.add(directory, deepcopy(entry), len(pending["entries"]))
        batch.result = _result(issue["revision"])
    before = len(batch.log)
    for entry in entries:
        try:
            _validate(entry, day)
            if draft and entry["card"]["direction"] not in enabled:
                continue
            if batch.add(directory, deepcopy(entry), limit, promoting=promoting) and draft:
                pending["entries"].append(entry)
        except (KeyError, AttributeError, TypeError, IndexError) as exc:
            raise ValueError("卡片或证据字段不完整。") from exc

    result = batch.result
    if len(batch.log) == before and (not issue["cards"] or combined == old_coverage or result.get("skipped")):
        return result
    _restore_order(pending["entries"] if draft else issue["cards"], order, draft)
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
        _save(db, issue, batch.assets, batch.log, batch.history.backfill)
        result["revision"] = issue["revision"]
    result["changed"] = True
    return result


def promote(db, directory, day, *, limit=10):
    """仅附件失效时跳过对应草稿并返回 skipped 正整数。未刊条目不占名额。"""
    pending = _draft(db, day)
    if not pending["entries"]:
        issue = reading.read_issue(db, directory, day) if feedback._has_table(db, "issues") else None
        return _result(issue["revision"] if issue else 0)
    result = _publish(db, directory, day, pending["entries"], pending["coverage"], limit=limit, promoting=True)
    db.execute("DELETE FROM publication_drafts WHERE day=?", (day,))
    return result
