"""独立临时库、合成来源与附件。生产读写入口均由调用方持有事务。"""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from dawn_papers import artifacts, feedback, library, offline, publication as pub, reading, store


DAY = "2026-12-27"
NEXT = "2026-12-28"


def entry(event, work=None, phase=None, *, paper=False, version="v1"):
    source = "arXiv" if paper else "示例公告"
    card = dict(card_id="c-" + event, event_ids=[event], kind="regular",
                direction="模型训练", source_id=source, original_title="Synthetic " + event,
                title="标题 " + event, summary="适用范围 " + event, detail="核实条件 " + event,
                evidence_ids=["ev-" + event], event_at=DAY + "T16:00:00+08:00", tags=["合成"])
    if phase:
        card.update(kind="brief", phase=phase, product="测试工具", publisher="测试组",
                    direction="AI 产品")
    ref = dict(evidence_id="ev-" + event, event_id=event, source_id=source,
               url="https://example.org/" + event, excerpt="原文 " + event)
    assets = {}
    if paper:
        ref.update(version=version, asset_id="pdf-" + event, preview_id="img-" + event, page=1)
        assets = {ref["asset_id"]: event + ".pdf", ref["preview_id"]: event + ".png"}
    return dict(card=card, evidence=[ref], assets=assets, work_id=work or "w-" + event)


def candidate(event):
    return dict(event_id=event, work_id="w-" + event, kind="regular", source_id="示例公告",
                url="https://example.org/" + event, verification="pending", discovered_via=["A"])


def scan(start, end, status="complete", channel="公告"):
    span = [DAY + f"T{hour:02}:00:00+08:00" for hour in (start, end)]
    return dict(channel=channel, source_id="示例公告", requested=span, status=status, count=0,
                covered=None if status == "failed" else span, gaps=[])


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        store.create_library(self.root, store.DEFAULTS)

    def write(self, entries, coverage=None, *, day=DAY, **options):
        with store.open_library(self.root, writable=True) as (db, _):
            return pub.publish(db, self.root, day, entries, coverage or [], **options)

    def read(self, day=DAY):
        with store.open_library(self.root) as (db, _):
            return pub.snapshot(db, day)

    def paper(self, key):
        item = entry(key, paper=True)
        (self.root / (key + ".pdf")).write_bytes(b"%PDF-1.7\nsynthetic")
        (self.root / (key + ".png")).write_bytes(b"\x89PNG\r\n\x1a\nsynthetic")
        return item

    def test_empty_read_and_noop(self):
        before = (self.root / store.DATABASE).read_bytes()
        with store.open_library(self.root) as (db, _):
            self.assertEqual(pub.snapshot(db, DAY), dict(issue=None, initial_saved=0,
                             used=[], previous={}, previous_times={}, feedback=[], cursors={}))
            self.assertEqual(pub.pool(db, DAY), [])
            self.assertEqual(pub.draft_count(db, DAY), 0)
            self.assertEqual(pub.promote(db, self.root, DAY)["revision"], 0)
            with self.assertRaises(ValueError):
                pub.snapshot(db, "2026-02-30")
        self.assertFalse(self.write([], [scan(0, 2)])["changed"])
        self.assertEqual((self.root / store.DATABASE).read_bytes(), before)

    def test_sample_dedup_order_append_and_feedback(self):
        sample = entry("s")
        issue = dict(day=DAY, revision=1, cards=[sample["card"]],
                     evidence=sample["evidence"], coverage=[])
        reading.install_issues(self.root, [issue], {})
        with store.open_library(self.root, writable=True) as (db, _):
            feedback.update_feedback(db, "c-s", {"favorite": True, "interest": "dismissed"},
                                     {"favorite": 0, "interest": 0}, "op")
        batch = [sample, entry("a"), entry("a"), entry("b"), entry("c")]
        result = self.write(batch, append=True, limit=2)
        self.assertEqual(result, dict(saved=2, briefs=0, changed=True, revision=2,
                                      first_new_card_id="c-a"))
        self.assertFalse(self.write(batch[:4])["changed"])
        self.assertEqual(self.write([entry("c")], append=False)["saved"], 1)
        state = self.read()
        self.assertEqual(state["initial_saved"], 2)
        self.assertEqual([c["card_id"] for c in state["issue"]["cards"]],
                         ["c-s", "c-a", "c-b", "c-c"])
        self.assertEqual(set(self.read(NEXT)["used"]), {"s", "a", "b", "c"})
        self.assertFalse(self.write([sample], day=NEXT)["changed"])
        self.assertIsNone(self.read(NEXT)["issue"])
        self.assertEqual(state["feedback"][0]["interest"], "dismissed")
        self.assertEqual(set(state["feedback"][0]),
                         {"direction", "title", "tags", "interest", "changed_at"})
        with store.open_library(self.root, writable=True) as (db, _):
            feedback.update_feedback(db, "c-s", {"interest": None}, {"interest": 1}, "op2")
            self.assertTrue(feedback.read_feedback(db, ["c-s"])["c-s"]["favorite"])
        self.assertEqual(self.read()["feedback"], [])

    def test_recent_effective_interests_only(self):
        self.write([entry(str(i)) for i in range(15)], limit=15)
        with store.open_library(self.root, writable=True) as (db, _):
            for i in range(15):
                feedback.update_feedback(db, f"c-{i}", {"interest": "interested"},
                                         {"interest": 0}, str(i))
                db.execute("UPDATE feedback_changes SET changed_at=? WHERE card_id=?",
                           (DAY + f"T10:{i:02}:00Z", f"c-{i}"))
            feedback.update_feedback(db, "c-14", {"interest": None}, {"interest": 1}, "undo")
        self.assertEqual([row["title"] for row in self.read()["feedback"]],
                         [f"标题 {i}" for i in range(13, 1, -1)])

    def test_unread_rolls_back_with_append_and_never_changes_exports(self):
        self.write([entry("a")])
        with self.assertRaises(RuntimeError), store.open_library(self.root, writable=True) as (db, _):
            pub.publish(db, self.root, DAY, [entry("b")], [], append=True)
            self.assertEqual(db.execute("SELECT count(*) FROM unread_cards").fetchone()[0], 2)
            raise RuntimeError("模拟提交前中断")
        with store.open_library(self.root, writable=True) as (db, lib):
            self.assertEqual(db.execute("SELECT card_id FROM unread_cards").fetchall(), [("c-a",)])
            self.assertNotIn("unread", reading.read_issue(db, self.root, DAY)["cards"][0])
            result = offline.export_issues(db, self.root, lib.issue_days)
            self.assertEqual((result["issues"], result["notes"], result["updated"]), (1, 1, 2))
            feedback.mark_read(db, "c-a")
            self.assertFalse(feedback._has_table(db, "feedback_changes"))
            self.assertEqual(offline.export_issues(db, self.root, lib.issue_days)["updated"], 0)
        for file in (self.root / "reports" / (DAY + ".html"), self.root / offline._note_path("c-a")):
            self.assertNotIn("unread", file.read_text(encoding="utf-8"))
        self.write([entry("a"), entry("b")], append=True)
        with store.open_library(self.root) as (db, _):
            self.assertEqual(db.execute("SELECT card_id FROM unread_cards").fetchall(), [("c-b",)])

    def test_retry_fills_only_remaining_ordinary_slots(self):
        cards = [entry(str(i)) for i in range(20)]
        self.write(cards[:10] + [entry("x", phase="预告"), entry("y", phase="预告")])
        first = self.write(cards[10:12], append=True, limit=5)
        self.assertEqual(first["saved"], 2)
        retry = self.write(cards[10:] + [entry("z", phase="预告")], append=True,
                           limit=5 - first["saved"])
        self.assertEqual((retry["saved"], retry["briefs"], retry["first_new_card_id"]),
                         (3, 1, "c-12"))
        self.assertEqual(self.write(cards[15:], append=True, limit=5)["saved"], 5)
        state = self.read()
        self.assertEqual((state["initial_saved"], len(state["issue"]["cards"])), (10, 23))
        self.assertEqual(len(set(state["used"])), 23)

    def test_draft_recheck_after_other_day_publication(self):
        self.assertEqual(self.write([entry("a")], draft=True)["saved"], 1)
        self.assertEqual(self.write([entry("a"), entry("b")], [scan(0, 2)],
                                    draft=True, limit=1)["saved"], 1)
        self.assertEqual(self.read()["used"], [])
        self.assertIsNone(self.read()["issue"])
        self.write([entry("a")], day="2026-12-26")
        with store.open_library(self.root, writable=True) as (db, lib):
            self.assertNotIn(DAY, lib.issue_days)
            self.assertEqual(pub.draft_count(db, DAY), 2)
            result = pub.promote(db, self.root, DAY, limit=1)
            self.assertEqual((result["revision"], result["first_new_card_id"]), (1, "c-b"))
            self.assertFalse(pub.promote(db, self.root, DAY)["changed"])
            self.assertEqual(pub.draft_count(db, DAY), 0)
        self.assertEqual(self.read()["issue"]["coverage"], [scan(0, 2)])

    def test_draft_assets_private_and_revalidated_before_promotion(self):
        self.write([self.paper("a"), self.paper("b"), self.paper("good"),
                    entry("news", phase="预告")], draft=True)
        (self.root / "a.pdf").write_bytes(b"damaged")
        (self.root / "b.png").unlink()
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertFalse(feedback._has_table(db, "assets"))
            self.assertFalse(feedback._has_table(db, "unread_cards"))
            self.assertEqual(pub.promote(db, self.root, DAY, limit=1),
                             dict(saved=1, briefs=1, first_new_card_id="c-good", revision=1,
                                  changed=True, skipped=2))
            self.assertEqual(set(db.execute("SELECT card_id FROM unread_cards")), {("c-good",), ("c-news",)})
            self.assertFalse(pub.has_draft(db, DAY))
            self.assertNotIn("skipped", pub.promote(db, self.root, DAY))
        self.assertEqual((self.root / "a.pdf").read_bytes(), b"damaged")
        self.assertFalse((self.root / "b.png").exists())
        self.assertTrue((self.root / "b.pdf").exists())
        self.assertEqual(set(self.read()["used"]), {"good", "news"})
        with store.open_library(self.root) as (db, lib):
            self.assertEqual(dict(db.execute("SELECT * FROM assets")),
                             {"pdf-good": "good.pdf", "img-good": "good.png"})
            stream, mime, _ = reading.read_asset(db, self.root, "pdf-good")
            stream.close()
            self.assertEqual(mime, "application/pdf")
            self.assertEqual(offline.export_issues(db, self.root, lib.issue_days)["warnings"], [])

    def test_all_damaged_drafts_allow_search_and_regeneration(self):
        self.write([entry("old")])
        history = self.read()["issue"]
        with store.open_library(self.root, writable=True) as (db, lib):
            state = feedback.update_feedback(db, "c-old", {"favorite": True}, {"favorite": 0}, "mark")
        item = self.paper("bad")
        path = self.root / "bad.pdf"
        digest = sha256(path.read_bytes()).hexdigest()[:16]
        path = path.rename(self.root / f"paper-demo-v1-{digest}.pdf")
        item["assets"]["pdf-bad"] = path.name
        cached = dict(candidate("bad"), material="paper", evidence=item["evidence"],
                      verification="verified", assets=item["assets"], written=item["card"])
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, NEXT, [cached], [])
        self.write([item], [scan(0, 3)], day=NEXT, draft=True)
        path.write_bytes(b"%PDF-1.7\nchanged")
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertEqual(pub.promote(db, self.root, NEXT), dict(saved=0, briefs=0, revision=0,
                             first_new_card_id=None, changed=False, skipped=1))
        with store.open_library(self.root) as (db, current):
            self.assertEqual(current, lib)
            self.assertFalse(pub.has_draft(db, NEXT))
            row, = pub.pool(db, NEXT)
            self.assertFalse(artifacts.reusable(self.root, row))
            self.assertNotIn("written", row)
            self.assertEqual(row["evidence"], cached["evidence"])
            self.assertEqual(library.search(db, self.root, {"view": "favorite"})["items"][0]["feedback"], state)
            self.assertIsNone(reading.read_issue(db, self.root, NEXT))
        self.assertEqual(self.read()["issue"], history)
        self.assertEqual(path.read_bytes(), b"%PDF-1.7\nchanged")
        self.assertEqual(self.write([self.paper("bad")], day=NEXT)["saved"], 1)

    def test_draft_cleanup_failure_rolls_back_partial_promotion(self):
        item = self.paper("bad")
        cached = dict(candidate("bad"), material="paper", evidence=item["evidence"],
                      verification="verified", assets=item["assets"], written=item["card"])
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [cached], [])
        self.write([item, entry("ok")], draft=True)
        (self.root / "bad.pdf").unlink()
        with self.assertRaises(sqlite3.IntegrityError), store.open_library(self.root, writable=True) as (db, _):
            db.execute("""CREATE TEMP TRIGGER stop BEFORE DELETE ON publication_drafts
                       BEGIN SELECT RAISE(ABORT,'模拟草稿清理失败'); END""")
            pub.promote(db, self.root, DAY)
        self.assertIsNone(self.read()["issue"])
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertEqual(pub.draft_count(db, DAY), 2)
            self.assertEqual(pub.pool(db, DAY), [cached])
            result = pub.promote(db, self.root, DAY)
            self.assertEqual((result["saved"], result["skipped"]), (1, 1))

    def test_all_skipped_do_not_change_existing_issue_or_newer_candidate(self):
        self.write([entry("old")], [scan(0, 1)])
        old = self.read()["issue"]
        item = self.paper("bad")
        self.write([item], [scan(0, 3)], draft=True)
        (self.root / "bad.png").unlink()
        replacement = dict(candidate("bad"), material="paper", evidence=item["evidence"],
                           verification="verified", assets=item["assets"] | {"img-bad": "replacement.png"})
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [replacement], [])
            result = pub.promote(db, self.root, DAY)
            self.assertEqual((result["changed"], result["revision"], result["skipped"]), (False, 1, 1))
            self.assertEqual(pub.pool(db, DAY), [replacement])
        self.assertEqual(self.read()["issue"], old)

    def test_follow_up_and_corrections_preserve_history(self):
        first = entry("a", "work")
        self.write([first])
        prior = self.read()["issue"]
        repeated = entry("b", "work")
        repeated["evidence"][0].update(version="v2", excerpt="  原文  a ")
        self.assertFalse(self.write([repeated], day=NEXT)["changed"])
        self.write([entry("c", "work")], day=NEXT)
        amendments = [entry(x, "work") for x in ("d", "e")]
        for am in amendments:
            am["card"]["phase"] = "更正"
            am["evidence"][0]["version"] = "v2"
        result = self.write(amendments, day=NEXT, append=True, limit=0)
        self.assertEqual(result["saved"], 0)
        self.assertEqual(self.read()["issue"], prior)
        state = self.read(NEXT)
        self.assertEqual(state["initial_saved"], 1)
        self.assertEqual(state["previous"], {"work": "c-e"})
        self.assertEqual([c["follow_up_to"] for c in state["issue"]["cards"]],
                         ["c-a", "c-c", "c-d"])
        self.assertNotIn("follow_up_to", amendments[0]["card"])

    def test_brief_phase_merge_preserves_old_refs_and_feedback(self):
        entries = [entry(key, phase="预告") for key in "abcd"]
        self.assertEqual(self.write(entries, limit=0)["briefs"], 3)
        with store.open_library(self.root, writable=True) as (db, _):
            feedback.mark_read(db, "c-a")
            feedback.update_feedback(db, "c-a", {"interest": "interested"}, {"interest": 0}, "i")
        done = entry("a", phase="兑现")
        done["card"].update(card_id="different", title="新进展", claims=[
            dict(field="title", text="新进展", evidence_id="ev-a")])
        done["evidence"][0]["excerpt"] = "已兑现"
        before = deepcopy(done)
        result = self.write([done], limit=0)
        self.assertEqual(result, dict(saved=0, briefs=0, changed=True, revision=2,
                                      first_new_card_id=None))
        self.assertEqual(before, done)
        self.assertFalse(self.write([done])["changed"])
        with store.open_library(self.root) as (db, _):
            self.assertEqual(set(db.execute("SELECT card_id FROM unread_cards")), {("c-b",), ("c-c",)})
        state = self.read()
        card = state["issue"]["cards"][0]
        self.assertEqual((card["card_id"], card["phase"]), ("c-a", "兑现"))
        self.assertEqual(card["claims"][0]["evidence_id"], card["evidence_ids"][0])
        self.assertEqual(len(set(card["evidence_ids"])), 2)
        self.assertEqual(len(state["issue"]["evidence"]), 4)
        self.assertEqual(state["feedback"][0]["title"], "新进展")
        self.assertEqual(self.write([entry("f", "w-b", "兑现")])["briefs"], 0)
        self.assertEqual(self.read()["issue"]["cards"][1]["event_ids"], ["f", "b"])
        self.assertEqual(self.write([entry("regular")])["saved"], 1)

    def test_pool_reuses_verified_work_until_published(self):
        item = candidate("a")
        item.update(verification="verified", evidence=entry("a")["evidence"],
                    written={"summary": "已核实", "event_ids": ["a"]})
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [item, candidate("b")], [scan(0, 2)])
            pub.remember(db, DAY, [candidate("a") | {"discovered_via": ["B"]}], [], targeted=True)
            pub.remember(db, DAY, [], [scan(2, 3, "failed")])
        with store.open_library(self.root) as (db, _):
            a, b = pub.pool(db, DAY)
            self.assertEqual(a, item | {"discovered_via": ["A", "B"]})
            self.assertEqual(b, candidate("b"))
        self.write([entry("b")])
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertEqual(pub.pool(db, DAY), [a])
            self.assertEqual(pub.pool(db, NEXT), [])
            pub.remember(db, NEXT, [candidate("a")], [])
            self.assertEqual(pub.pool(db, NEXT), [a])
            pub.remember(db, NEXT, [a | {"evidence": [a["evidence"][0] | {"excerpt": "新依据"}],
                                              "written": None}], [])
            self.assertFalse(pub.pool(db, NEXT)[0].get("written"))

    def test_cursors_do_not_skip_failure_or_truncation(self):
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [], [scan(1, 4), scan(1, 5, "failed", "B")])
            pub.remember(db, DAY, [], [scan(4, 8)], targeted=True)
            pub.remember(db, DAY, [], [scan(4, 5, "partial"), scan(4, 6, "failed"),
                                      scan(4, 8) | {"gaps": [scan(4, 5)["requested"]]},
                                      scan(4, 8) | {"covered": scan(4, 7)["covered"]},
                                      scan(6, 8), scan(5, 6, "complete", "B")])
        self.assertEqual(self.read()["cursors"], {"公告": DAY + "T04:00:00+08:00"})
        bridge = scan(4, 6, "empty")
        bridge["covered"][0] = "2026-12-26T20:00:00Z"
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, NEXT, [], [bridge, scan(1, 5, "unchanged", "B")])
        self.assertEqual(self.read(NEXT)["cursors"], {"公告": DAY + "T08:00:00+08:00",
                                                       "B": DAY + "T06:00:00+08:00"})

    def test_cache_rejects_unrelated_files_and_local_paths(self):
        for extra in ({"assets": {"tmp": "../a.pdf"}}, {"assets": {"tmp": "a.pdf"}},
                      {"extra": [r"D:\private\report"]}, {"url": "file:///private"},
                      {"nested": {"pdf": "/other/secret.pdf"}}, {"evidence": entry("b")["evidence"]},
                      {"pdf_path": "output/local.pdf"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError), \
                    store.open_library(self.root, writable=True) as (db, _):
                pub.remember(db, DAY, [candidate("a") | extra], [])
        with store.open_library(self.root) as (db, _):
            self.assertEqual(pub.pool(db, DAY), [])

    def test_issue_coverage_merges_and_revision_is_stable_on_replay(self):
        first, second = scan(0, 2), scan(0, 2, "failed", "B")
        self.write([entry("a")], [first, second])
        updated = scan(0, 3, channel="B")
        self.assertEqual(self.write([], [updated])["revision"], 2)
        self.assertFalse(self.write([], [updated])["changed"])
        self.assertEqual(self.read()["issue"]["coverage"], [first, updated])

    def test_bad_reference_aborts_batch_and_caller_controls_rollback(self):
        for field, value in (("event_ids", ["wrong"]), ("evidence_ids", ["ev-a", "ev-a"]),
                             ("claims", [dict(field="summary", text="99", evidence_id="ev-a")]),
                             ("title", ""), ("direction", "未知")):
            item = entry("a")
            item["card"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.write([entry("b"), item])
        with self.assertRaises(RuntimeError), store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [candidate("a")], [scan(0, 2)])
            pub.publish(db, self.root, DAY, [self.paper("a")], [])
            self.assertTrue(db.in_transaction)
            raise RuntimeError("模拟任务中止")
        self.assertIsNone(self.read()["issue"])
        self.assertEqual(self.read()["cursors"], {})
        self.write([entry("x")])
        with self.assertRaises(sqlite3.IntegrityError), \
                store.open_library(self.root, writable=True) as (db, _):
            db.execute("""CREATE TEMP TRIGGER stop BEFORE UPDATE ON issues
                       BEGIN SELECT RAISE(ABORT,'模拟写入失败'); END""")
            pub.publish(db, self.root, DAY, [self.paper("a")], [])
        self.assertEqual(self.read()["used"], ["x"])
        with store.open_library(self.root) as (db, _):
            self.assertIsNone(reading.read_asset(db, self.root, "pdf-a"))
        self.assertEqual(self.write([self.paper("a")])["saved"], 1)

    def test_attachment_conflicts_and_versions(self):
        a = self.paper("a")
        self.write([a])
        for relative in ("../b.pdf", str(self.root / "b.pdf"), "missing.pdf", "b.png"):
            item = self.paper("b")
            item["assets"]["pdf-b"] = relative
            with self.assertRaises((OSError, ValueError)):
                self.write([item])
        b = self.paper("b")
        b["evidence"][0]["asset_id"] = "pdf-a"
        b["assets"]["pdf-a"] = b["assets"].pop("pdf-b")
        with self.assertRaises(ValueError):
            self.write([b])
        b["assets"]["pdf-a"] = "a.pdf"
        b["evidence"][0]["version"] = "v2"
        with self.assertRaises(ValueError):
            self.write([b], day=NEXT)
        b["evidence"][0]["version"] = "v1"
        self.assertEqual(self.write([b], day=NEXT)["saved"], 1)
        with store.open_library(self.root) as (db, _):
            self.assertEqual(db.execute("SELECT count(*) FROM assets").fetchone()[0], 3)

    def test_replaying_old_brief_cannot_restore_announcement(self):
        first, done = entry("a", phase="预告"), entry("a", phase="兑现")
        done["evidence"][0]["excerpt"] = "已兑现"
        self.write([first, done])
        self.assertFalse(self.write([first])["changed"])
        self.assertEqual(self.read()["issue"]["cards"][0]["phase"], "兑现")

    def test_brief_only_draft_and_pending_leads_are_scoped_by_day(self):
        self.write([entry("x", phase="预告")], draft=True, limit=0)
        lead = candidate("x") | {"kind": "brief", "material": "product", "phase": "待核实"}
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [lead], [])
            pub.remember(db, NEXT, [candidate("y")], [])
            self.assertEqual(pub.pool(db, DAY), [lead])
            self.assertTrue(pub.has_draft(db, DAY))
            self.assertFalse(pub.has_draft(db, NEXT))
            self.assertEqual(pub.draft_count(db, DAY), 0)
            self.assertEqual(pub.promote(db, self.root, DAY, limit=0)["briefs"], 1)
            self.assertFalse(pub.has_draft(db, DAY))
            self.assertEqual(pub.pool(db, DAY), [])

    def test_verified_candidate_keeps_files_on_refresh_without_freezing_metadata(self):
        paper = self.paper("p")
        item = candidate("p") | dict(verification="verified", original_title="A: example",
                                     evidence=paper["evidence"], assets=paper["assets"], heat=1)
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [item], [])
            pub.remember(db, DAY, [candidate("p") | dict(heat=10, assets={})], [])
            self.assertEqual(pub.pool(db, DAY), [item | {"heat": 10}])
            self.assertFalse(feedback._has_table(db, "assets"))

    def test_cross_day_all_duplicates_and_only_brief_remaining(self):
        self.write([entry("a"), entry("b")], day=NEXT, draft=True)
        self.write([entry("a"), entry("b")], append=True)
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertFalse(pub.promote(db, self.root, NEXT)["changed"])
            self.assertIsNone(pub.snapshot(db, NEXT)["issue"])
            self.assertFalse(pub.has_draft(db, NEXT))
            self.assertEqual(pub.publish(db, self.root, NEXT, [entry("x", phase="预告")], [],
                                         draft=True, limit=0)["briefs"], 1)
            self.assertEqual(pub.promote(db, self.root, NEXT)["briefs"], 1)
            self.assertEqual(pub.snapshot(db, NEXT)["initial_saved"], 0)
            self.assertFalse(pub.promote(db, self.root, NEXT)["changed"])

    def test_draft_uses_current_library_and_current_directions(self):
        self.write([entry("a"), entry("product", phase="预告")], draft=True)
        other = self.root.parent
        with TemporaryDirectory(dir=other) as folder:
            second = Path(folder)
            store.create_library(second, store.DEFAULTS)
            with store.open_library(second, writable=True) as (db, _):
                self.assertFalse(pub.has_draft(db, DAY))
                pub.publish(db, second, DAY, [entry("b")], [], draft=True)
                self.assertEqual(pub.promote(db, second, DAY)["first_new_card_id"], "c-b")

        lib = store.inspect_library(self.root)
        paused = store.save_settings(self.root, lib.library_id, dict(directions=[], auto_run=False),
                                     lib.field_revisions)
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertFalse(pub.has_draft(db, DAY))
            self.assertFalse(pub.promote(db, self.root, DAY)["changed"])
            self.assertIsNone(pub.snapshot(db, DAY)["issue"])
        store.save_settings(self.root, lib.library_id, dict(directions=["AI 产品"]), paused.field_revisions)
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertTrue(pub.has_draft(db, DAY))
            self.assertEqual(pub.draft_count(db, DAY), 0)
            self.assertEqual(pub.promote(db, self.root, DAY)["briefs"], 1)
            self.assertEqual(pub.snapshot(db, DAY)["used"], ["product"])
            # 临时主题显式追加由调用方授权，不套用日常方向。
            self.assertEqual(pub.publish(db, self.root, DAY, [entry("manual")], [], append=True)["saved"], 1)

    def test_day_pool_does_not_backdate_or_autofill_old_candidates(self):
        earlier, later = "2026-09-01", "2026-12-29"
        seen = candidate("x") | dict(event_at="2026-09-01T20:00:00-07:00", verification="verified",
                                      evidence=entry("x")["evidence"], written={"title": "已核实"})
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, earlier, [seen], [])
            pub.remember(db, later, [candidate("future")], [])
            self.assertEqual(pub.pool(db, DAY), [])
            pub.remember(db, DAY, [candidate("x")], [scan(0, 1)])
            current = pub.pool(db, DAY)[0]
            self.assertEqual(current["event_at"], seen["event_at"])
            self.assertEqual(current["written"], seen["written"])
            state = pub.snapshot(db, DAY)
            self.assertEqual(pub.pool(db, DAY, used=state["used"]), [current])
            pub.publish(db, self.root, DAY, [entry("x")], [])
            self.assertFalse(pub.publish(db, self.root, NEXT, [entry("x")], [])["changed"])
            self.assertEqual(pub.pool(db, DAY), [])

    def test_failed_coverage_then_disjoint_backfill_and_rollback(self):
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [], [scan(1, 3, "failed"), scan(5, 7), scan(6, 8)])
            pub.remember(db, DAY, [], [scan(1, 3)], targeted=True)
            self.assertEqual(pub.snapshot(db, DAY)["cursors"], {})
            pub.remember(db, DAY, [], [scan(1, 4)])
            self.assertEqual(pub.snapshot(db, DAY)["cursors"]["公告"], scan(1, 4)["covered"][1])
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, NEXT, [], [scan(3, 6)])
            self.assertEqual(pub.snapshot(db, NEXT)["cursors"]["公告"], scan(6, 8)["covered"][1])
            db.rollback()
        self.assertEqual(self.read()["cursors"]["公告"], scan(1, 4)["covered"][1])

    def test_legacy_database_read_only_and_lazy_backfill(self):
        self.write([entry("a")])
        self.write([entry("b")], append=True)
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [candidate("a"), candidate("c")], [scan(0, 2)])
            state = pub.snapshot(db, DAY)
            db.execute("DROP TABLE publication_index")
            db.execute("DROP TABLE publication_progress")
        with store.open_library(self.root) as (db, _):
            self.assertEqual(pub.snapshot(db, DAY), state)
            self.assertEqual(pub.pool(db, DAY), [candidate("c")])
            self.assertFalse(feedback._has_table(db, "publication_index"))
            self.assertFalse(feedback._has_table(db, "publication_progress"))
        with store.open_library(self.root, writable=True) as (db, _):
            pub.publish(db, self.root, NEXT, [entry("c", "w-a")], [])
            pub.remember(db, NEXT, [], [scan(2, 4)])
            self.assertEqual(pub.snapshot(db, DAY)["initial_saved"], 1)
            self.assertEqual(pub.snapshot(db, NEXT)["issue"]["cards"][0]["follow_up_to"], "c-a")
            self.assertEqual(pub.snapshot(db, NEXT)["cursors"]["公告"], scan(2, 4)["covered"][1])
            self.assertEqual(pub.pool(db, DAY), [])

    def test_rediscovery_cannot_replace_verified_source_with_aggregator_metadata(self):
        source = candidate("verified") | dict(
            verification="verified", original_title="原帖限定条件", event_at=DAY + "T07:30:00+08:00",
            publisher="原作者", phase="预告", published_at=DAY + "T07:00:00+08:00",
            product="工具", authors=["原作者"], display_name="官方名称", version="v1",
            excerpt="尚未兑现", external_id="original", heat=1, institutions=["原机构"],
            metadata={"scope": "部分账号"})
        for proof in (False, True):
            with self.subTest(evidence=proof), store.open_library(self.root, writable=True) as (db, _):
                verified = source.copy()
                if proof:
                    verified.update(evidence=entry("verified")["evidence"], written={"title": "核实稿"})
                pub.remember(db, DAY, [verified], [])
                aggregate = candidate("verified") | dict(
                    source_id="聚合站", original_title="全部到账", event_at=None, publisher="转载者",
                    phase="兑现", published_at=None, product="其他", authors=[], display_name="推测",
                    url="https://example.org/copy", excerpt="转发", external_id="copy", version="v2",
                    heat=20, discovered_via=["B", "A"], institutions=[], metadata={"scope": "全部"},
                    spurious="未经核实的来源字段")
                pub.remember(db, NEXT, [aggregate], [], targeted=True)
                self.assertEqual(pub.pool(db, NEXT), [verified | dict(heat=20, discovered_via=["A", "B"])])
                self.assertEqual(pub.pool(db, DAY), [verified])
                db.rollback()

    def test_previous_times_and_chronology_use_exact_instants_and_ignore_unknown(self):
        current, older = entry("latest", "repo"), entry("old", "repo")
        current["card"].update(event_at="2026-12-26T23:30:00-08:00", version="v3")
        older["card"].update(event_at="2026-12-27T15:00:00+08:00", version="v2")
        unknown = entry("undated", "unknown")
        unknown["card"]["event_at"] = None
        self.write([current, older, unknown])
        self.assertEqual(self.read()["previous_times"], {"repo": current["card"]["event_at"]})
        self.assertFalse(self.write([older], day=NEXT, append=True)["changed"])
        self.assertIsNone(self.read(NEXT)["issue"])
        other = entry("other", "repo")
        other["card"].update(event_at=None, published_at="2026-12-27T07:31:00Z", version="v4")
        self.assertEqual(self.write([older, other], day=NEXT, limit=1)["saved"], 1)
        self.assertEqual(self.read()["previous_times"], {"repo": "2026-12-27T07:31:00Z"})
        self.assertEqual(self.read(NEXT)["issue"]["cards"][0]["follow_up_to"], "c-latest")
        older["card"].update(event_at=None, published_at="2026-12-27T07:30:30Z")
        self.assertFalse(self.write([older], day=NEXT)["changed"])

    def test_draft_promotion_rechecks_work_time_and_version(self):
        early, later = entry("night", "repo"), entry("new", "repo")
        early["card"].update(event_at="2026-12-25T11:00:00Z", version="v1.0")
        later["card"].update(event_at="2026-12-26T11:00:00Z", version="v2.0")
        self.write([early], day=NEXT, draft=True)
        self.assertEqual(self.read()["previous_times"], {})
        self.write([later], append=True)
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertFalse(pub.promote(db, self.root, NEXT)["changed"])
            self.assertFalse(pub.has_draft(db, NEXT))
        self.assertIsNone(self.read(NEXT)["issue"])

    def test_same_version_under_different_ids_and_real_correction(self):
        a, b = entry("release", "repo"), entry("blog", "repo")
        a["evidence"][0]["version"] = "v1.2.0"
        b["card"].update(version="1.2.0", event_at="2026-12-28T01:00:00Z")
        self.write([a])
        self.assertFalse(self.write([b], day=NEXT)["changed"])
        b["card"]["phase"] = "更正"
        result = self.write([b], day=NEXT, limit=0)
        self.assertEqual((result["saved"], result["changed"]), (0, True))
        self.assertEqual(self.read(NEXT)["issue"]["cards"][0]["follow_up_to"], "c-release")
        wrong = entry("incorrect")
        wrong["card"]["version"] = "v1"
        wrong["evidence"][0]["version"] = "v2"
        with self.assertRaises(ValueError):
            self.write([wrong])

    def test_legacy_index_times_derived_read_only_then_upgraded(self):
        first = entry("a", "work")
        first["card"]["version"] = "v2"
        self.write([first])
        with store.open_library(self.root, writable=True) as (db, _):
            db.execute("""UPDATE publication_index SET body=json_remove(body,'$.cards[0][5]','$.cards[0][4]')""")
        self.assertEqual(self.read()["previous_times"], {"work": first["card"]["event_at"]})
        with store.open_library(self.root) as (db, _):
            self.assertEqual(db.execute("SELECT json_array_length(body,'$.cards[0]') FROM publication_index").fetchone()[0], 4)
        clone = entry("alternate", "work")
        clone["card"]["version"] = "V2"
        self.assertFalse(self.write([clone], day=NEXT)["changed"])
        self.write([entry("different")], day=NEXT)
        with store.open_library(self.root) as (db, _):
            self.assertEqual(db.execute("SELECT min(json_array_length(body,'$.cards[0]')) FROM publication_index").fetchone()[0], 6)

    def test_unknown_time_does_not_clear_last_known_and_brief_can_advance(self):
        first, second = entry("notice", "product", "预告"), entry("done", "product", "兑现")
        for actual in (first, second):
            actual["card"]["version"] = "v1"
        second["card"]["event_at"] = NEXT + "T01:00:00Z"
        self.write([first])
        self.assertTrue(self.write([second], limit=0)["changed"])
        state = self.read()
        self.assertEqual(state["previous_times"]["product"], second["card"]["event_at"])
        self.assertEqual(len(state["issue"]["cards"]), 1)
        self.assertEqual(state["issue"]["cards"][0]["phase"], "兑现")
        self.assertFalse(self.write([first])["changed"])
        a, b = entry("dated", "work"), entry("unknown", "work")
        b["card"]["event_at"] = None
        self.write([a, b])
        self.assertEqual(self.read()["previous_times"]["work"], a["card"]["event_at"])

    def test_forget_pending_is_day_scoped_idempotent_and_transactional(self):
        original, correct = candidate("guess-v1"), candidate("actual-v2")
        correct.update(work_id=original["work_id"], verification="verified", version="v2",
                       evidence=entry("actual-v2")["evidence"])
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertFalse(pub.forget_pending(db, DAY, "guess-v1"))
            pub.remember(db, DAY, [original], [])
            pub.remember(db, NEXT, [original], [])
        with store.open_library(self.root, writable=True) as (db, _):
            self.assertTrue(pub.forget_pending(db, DAY, "guess-v1"))
            db.rollback()
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [correct], [])
            self.assertTrue(pub.forget_pending(db, DAY, "guess-v1"))
            self.assertFalse(pub.forget_pending(db, DAY, "guess-v1"))
            self.assertFalse(pub.forget_pending(db, DAY, "actual-v2"))
            self.assertEqual(pub.pool(db, DAY), [correct])
            self.assertEqual(pub.pool(db, NEXT), [original])

    def test_forget_pending_never_removes_published_or_verified(self):
        self.write([entry("published")])
        rows = [candidate("published"), candidate("verified") | {"verification": "verified"},
                candidate("proof") | {"evidence": entry("proof")["evidence"]}]
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, NEXT, rows, [])
            for row in rows:
                self.assertFalse(pub.forget_pending(db, NEXT, row["event_id"]))
            self.assertEqual(db.execute("SELECT count(*) FROM publication_candidates").fetchone()[0], 3)
            self.assertEqual(pub.snapshot(db, DAY)["used"], ["published"])

    def test_missing_release_time_numeric_versions_are_not_sorted_as_text(self):
        old, current, later = [entry(k, "numbers") for k in ("a", "b", "c")]
        for row, version in zip((old, current, later), ("v2.9", "v2.10", "v2.11")):
            row["card"].update(event_at=None, version=version)
        self.write([current])
        result = self.write([old, later], day=NEXT, limit=1)
        self.assertEqual(result["first_new_card_id"], "c-c")
        self.assertEqual(self.read()["previous_times"], {})

    def test_backfill_changed_proof_cannot_reuse_previous_write_up(self):
        first = candidate("x") | dict(
            verification="verified", version="v1", evidence=entry("x")["evidence"],
            written={"event_ids": ["x"], "title": "旧结论", "evidence_ids": ["ev-x"]})
        changed = deepcopy(first)
        changed["evidence"][0]["excerpt"] = "原帖已经更正"
        with store.open_library(self.root, writable=True) as (db, _):
            pub.remember(db, DAY, [first], [])
            pub.remember(db, NEXT, [changed], [])
            self.assertNotIn("written", pub.pool(db, NEXT)[0])
            self.assertEqual(pub.pool(db, DAY), [first])
            changed["written"]["title"] = "新结论"
            pub.remember(db, NEXT, [changed], [])
            self.assertEqual(pub.pool(db, NEXT), [changed])
            pub.remember(db, NEXT, [changed | {"phase": "更正"}], [])
            self.assertNotIn("written", pub.pool(db, NEXT)[0])
