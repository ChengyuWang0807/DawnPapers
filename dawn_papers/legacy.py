"""试刊反馈的显式、非覆盖式导入。只按库中已知编号匹配，不按相似标题猜测。"""

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from . import feedback, library, reading, store
from .service import SetupError


def inspect_file(path):
    source = Path(path).absolute()
    if source.suffix.lower() != ".json" or store._check_file(source).st_size > 10_000_000:
        raise SetupError("invalid_input", "请选择试刊版的 user-state.json。")
    value = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("items"), dict):
        raise SetupError("invalid_input", "无法识别试刊反馈。")
    return value["items"]


def import_feedback(manager, epoch, path, *, apply=False):
    records = inspect_file(path)
    stats = Counter(total=len(records), unmatched=0, conflict=0, invalid=0, matched=0, changed=0)
    with manager.library(epoch, writable=apply) as (db, _, lib):
        keys = {c["card_id"] for _, issue in library._issues(db) for c in issue["cards"]}
        known = feedback.read_feedback(db, keys & records.keys())
        for key, fields in records.items():
            if (not isinstance(fields, dict) or not reading._valid_id(key)
                    or type(fields.get("saved", False)) is not bool
                    or fields.get("feedback") not in ("interested", "dismissed", None)):
                stats["invalid"] += 1
                continue
            if key not in keys:
                stats["unmatched"] += 1
                continue
            stats["matched"] += 1
            state = known.get(key, feedback.empty_feedback(key))
            new = {}
            if fields.get("saved"):
                new["favorite"] = True
            if fields.get("feedback"):
                new["interest"] = fields["feedback"]
            expected = state["field_revisions"]
            changes = {k: v for k, v in new.items() if not expected[k]}
            if new and not changes:
                stats["conflict"] += 1
            if changes:
                if apply:
                    feedback.update_feedback(db, key, changes, expected, "import-" + uuid4().hex)
                    timestamp = fields.get("updatedAt")
                    if isinstance(timestamp, str):
                        try:
                            when = datetime.fromisoformat(timestamp)
                            if when.utcoffset() is not None and when <= manager.clock():
                                db.executemany("UPDATE feedback_changes SET changed_at=? "
                                               "WHERE card_id=? AND field=? AND revision=1",
                                               ((when.astimezone(timezone.utc).isoformat(), key, k)
                                                for k in changes))
                        except (ValueError, OverflowError):
                            pass
                stats["changed"] += 1
    return dict(stats, applied=apply)
