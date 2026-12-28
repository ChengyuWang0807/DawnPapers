"""当前库的逐字段反馈历史和独立的未读标记。事务、库身份和操作重放由调用方管理。"""

from datetime import datetime, timezone
import json

from . import store


def empty_feedback(card_id):
    return {"card_id": card_id, "favorite": False, "interest": None,
            "field_revisions": {"favorite": 0, "interest": 0}}


def _has_table(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def attach_unread(db, cards):
    """只装饰本次返回的卡片，不修改期次正文或推荐反馈。"""
    if not cards or not _has_table(db, "unread_cards"):
        return
    keys = {card["card_id"]: card for card in cards}
    for (key,) in db.execute("SELECT card_id FROM unread_cards WHERE card_id IN "
                             "(SELECT value FROM json_each(?))", (json.dumps(list(keys)),)):
        keys[key]["unread"] = True


def mark_read(db, card_id):
    if not _has_card(db, card_id):
        raise KeyError(card_id)
    if _has_table(db, "unread_cards"):
        db.execute("DELETE FROM unread_cards WHERE card_id=?", (card_id,))
    return {"card_id": card_id, "unread": False}


def read_feedback(db, card_ids):
    """仅返回有变更记录的卡片，包括已经撤销的记录。"""
    ids = list(card_ids)
    if not ids or not _has_table(db, "feedback_changes"):
        return {}
    # SQLite 在单个 MAX 下取该行的其他列。复合主键保证每个字段的最大修订唯一。
    rows = db.execute("""
        SELECT card_id, field, value, MAX(revision)
        FROM feedback_changes
        WHERE card_id IN (SELECT value FROM json_each(?))
        GROUP BY card_id, field
    """, (json.dumps(ids),))
    result = {}
    for key, field, value, revision in rows:
        state = result.setdefault(key, empty_feedback(key))
        state[field] = bool(value) if field == "favorite" else value
        state["field_revisions"][field] = revision
    return result


def _has_card(db, card_id):
    if not _has_table(db, "issues"):
        return False
    # 登刊记录只用于定位，仍核实该期正文。旧样刊没有登刊记录，沿用跨期查找。
    day = None
    if _has_table(db, "publication_log"):
        day = db.execute("SELECT day FROM publication_log WHERE card_id=? LIMIT 1", (card_id,)).fetchone()
    sql = """SELECT 1 FROM issues, json_each(issues.body, '$.cards') AS card
             WHERE json_extract(card.value, '$.card_id') = ?"""
    if day:
        return db.execute(sql + " AND issues.day=? LIMIT 1", (card_id, day[0])).fetchone() is not None
    return db.execute(sql + " LIMIT 1", (card_id,)).fetchone() is not None


def update_feedback(db, card_id, changes, expected, operation_id):
    """在调用方的写事务内校验卡片和全部目标字段的修订号，再追加实际变化。"""
    if not _has_card(db, card_id):
        raise KeyError(card_id)

    state = read_feedback(db, [card_id]).get(card_id, empty_feedback(card_id))
    revisions = state["field_revisions"]
    if any(revisions[field] != expected[field] for field in changes):
        raise store.FieldConflict

    changed = [field for field in changes if changes[field] != state[field]]
    if not changed:
        return state

    db.execute("""
        CREATE TABLE IF NOT EXISTS feedback_changes (
            card_id TEXT NOT NULL, field TEXT NOT NULL, revision INTEGER NOT NULL,
            value, changed_at TEXT NOT NULL, operation_id TEXT NOT NULL,
            PRIMARY KEY (card_id, field, revision),
            CHECK ((field = 'favorite' AND value IS NOT NULL AND value IN (0, 1))
                OR (field = 'interest' AND (value IS NULL OR value IN ('interested', 'dismissed'))))
        ) WITHOUT ROWID
    """)
    now = datetime.now(timezone.utc).isoformat()
    for field in changed:
        state[field] = changes[field]
        revisions[field] += 1
        db.execute("""
            INSERT INTO feedback_changes (card_id, field, revision, value, changed_at, operation_id)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (card_id, field, revisions[field], state[field], now, operation_id))
    return state
