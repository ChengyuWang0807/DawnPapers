"""一年合成库。以 -m tests.test_publication_scale 复测同一事务中三个接口的中位耗时。"""

from datetime import date, timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest

from dawn_papers import feedback, publication as pub, store

if __package__:
    from .test_publication import candidate, entry
else:
    from test_publication import candidate, entry


def seed_year(root):
    store.create_library(root, store.DEFAULTS)
    with store.open_library(root, writable=True) as (db, _):
        for i in range(365):
            day = date(2026, 1, 1) + timedelta(days=i)
            key = day.isoformat()
            period = [str(d) + "T08:00:00+08:00" for d in (day, day + timedelta(days=1))]
            scans = [dict(channel=f"channel-{n}", source_id="来源", status="complete",
                          count=10, requested=period, covered=period, gaps=[]) for n in range(8)]
            cards, evidence, log = [], [], []
            for n in range(10):
                item = entry(f"{i}-{n}")
                card = item["card"]
                card["detail"] += "这是模拟论文的数据、实验条件和适用范围。" * 40
                item["evidence"][0]["excerpt"] += "对照实验原文片段。" * 30
                cards.append(card)
                evidence.extend(item["evidence"])
                log.append((key, card["card_id"], item["work_id"], "initial", period[0], None))
            pub._save(db, dict(day=key, revision=1, cards=cards, evidence=evidence,
                               coverage=scans), {}, log)
            pub.remember(db, key, [], scans)
            if not i:
                feedback.update_feedback(db, "c-0-0", {"interest": "interested"}, {"interest": 0}, "seed")
            db.executemany("INSERT INTO feedback_changes VALUES (?,'interest',1,'dismissed',?,?)",
                           [(c["card_id"], period[0], c["card_id"]) for c in cards if c["card_id"] != "c-0-0"])
        pub.remember(db, key, [candidate("0-1")] + [candidate(f"new-{i}") for i in range(100)], [])
    return key


def measure(root, day, *, share=False):
    with store.open_library(root, writable=True) as (db, _):
        start = perf_counter()
        state = pub.snapshot(db, day)
        read = perf_counter()
        choices = pub.pool(db, day, used=state["used"]) if share else pub.pool(db, day)
        pooled = perf_counter()
        result = pub.publish(db, root, day, [entry("0-1"), entry("new-1")], [], append=True)
        saved = perf_counter()
        db.rollback()
    assert len(state["used"]) == len(state["previous"]) == len(state["previous_times"]) == 3650
    assert state["initial_saved"] == 10
    assert len(state["feedback"]) == 12 and len(state["cursors"]) == 8
    assert len(choices) == 100 and result["first_new_card_id"] == "c-new-1"
    return tuple(1000 * t for t in (read - start, pooled - read, saved - pooled, saved - start))


class YearTests(unittest.TestCase):
    def test_full_year(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            measure(root, seed_year(root))


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        root = Path(folder)
        day = seed_year(root)
        measure(root, day)
        print("MiB", round((root / store.DATABASE).stat().st_size / 2**20, 2))
        for share in (False, True):
            runs = [measure(root, day, share=share) for _ in range(7)]
            print("share", share, "snapshot, pool, publish, total (ms)",
                  [round(median(s), 2) for s in zip(*runs)])
