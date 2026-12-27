"""用临时资料库验证反馈与期次、设置相互独立。"""

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dawn_papers import feedback, reading, store


def issue(day, key):
    return {
        "day": day, "revision": 1, "coverage": [],
        "cards": [{"card_id": key, "event_ids": [key], "source_id": "X", "evidence_ids": [key]}],
        "evidence": [{"event_id": key, "evidence_id": key, "source_id": "X",
                      "url": "https://example.org/" + key}],
    }


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        store.create_library(self.root, store.DEFAULTS)

    def install(self):
        issues = [issue("2026-12-19", "a"), issue("2026-12-20", "b")]
        reading.install_issues(self.root, issues, {})
        return issues

    def test_no_issues_or_missing_card(self):
        for empty in (True, False):
            if not empty:
                self.install()
            with store.open_library(self.root) as (db, _):
                self.assertEqual(feedback.read_feedback(db, ["unknown"]), {})
            with store.open_library(self.root, writable=True) as (db, _):
                with self.assertRaises(KeyError):
                    feedback.update_feedback(db, "unknown", {"favorite": True}, {"favorite": 0}, "op")
                self.assertFalse(self.has_table(db))

    def test_log_does_not_grant_feedback_on_missing_card_or_hide_old_sample(self):
        self.install()
        with store.open_library(self.root, writable=True) as (db, _):
            db.execute("CREATE TABLE publication_log(day TEXT, card_id TEXT)")
            db.execute("INSERT INTO publication_log VALUES ('2026-12-20', 'unknown')")
            with self.assertRaises(KeyError):
                feedback.update_feedback(db, "unknown", {"favorite": True}, {"favorite": 0}, "op1")
            state = feedback.update_feedback(db, "a", {"favorite": True}, {"favorite": 0}, "op2")
            self.assertTrue(state["favorite"])

    @staticmethod
    def has_table(db):
        return db.execute("SELECT 1 FROM sqlite_schema WHERE name='feedback_changes'").fetchone()

    def test_defaults_no_change_or_conflict_do_not_create_table(self):
        self.install()
        expected = {"favorite": 0, "interest": 0}
        with store.open_library(self.root, writable=True) as (db, _):
            result = feedback.update_feedback(
                db, "a", {"favorite": False, "interest": None}, expected, "op1")
            self.assertEqual(result, {"card_id": "a", "favorite": False, "interest": None,
                                      "field_revisions": expected})
            self.assertEqual(result, feedback.empty_feedback("a"))
            with self.assertRaises(store.FieldConflict):
                feedback.update_feedback(db, "a", {"favorite": True}, {"favorite": 1}, "op2")
            self.assertFalse(self.has_table(db))

    def test_independent_fields_and_undo_across_reopens(self):
        issues = self.install()
        with store.open_library(self.root, writable=True) as (db, _):
            feedback.update_feedback(db, "a", {"interest": "interested"}, {"interest": 0}, "op1")
            feedback.update_feedback(db, "b", {"favorite": True}, {"favorite": 0}, "op2")
        with store.open_library(self.root, writable=True) as (db, _):
            state = feedback.update_feedback(db, "a", {"favorite": True}, {"favorite": 0}, "op3")
            self.assertEqual(state["interest"], "interested")
            state = feedback.update_feedback(db, "a", {"favorite": True, "interest": "dismissed"},
                                             {"favorite": 1, "interest": 1}, "op4")
            self.assertEqual(state["field_revisions"], {"favorite": 1, "interest": 2})
            self.assertEqual(state["interest"], "dismissed")
            feedback.update_feedback(db, "a", {"interest": None}, {"interest": 2}, "op5")
        with store.open_library(self.root) as (db, library):
            actual = feedback.read_feedback(db, iter(["a", "unknown", "a"]))
            self.assertEqual(actual, {"a": {"card_id": "a", "favorite": True, "interest": None,
                                            "field_revisions": {"favorite": 1, "interest": 3}}})
            self.assertEqual(feedback.read_feedback(db, []), {})
            self.assertEqual(set(feedback.read_feedback(db, ["a", "b"])), {"a", "b"})
            self.assertEqual(library.settings, store.DEFAULTS)
            for original in issues:
                self.assertEqual(reading.read_issue(db, self.root, original["day"]), original)
            rows = db.execute(
                "SELECT field, revision, operation_id, changed_at FROM feedback_changes "
                "WHERE card_id='a' ORDER BY field, revision").fetchall()
            self.assertEqual([r[:3] for r in rows], [
                ("favorite", 1, "op3"), ("interest", 1, "op1"),
                ("interest", 2, "op4"), ("interest", 3, "op5")])
            self.assertTrue(all(r[3] for r in rows))

    def test_stale_second_field_rejects_entire_update(self):
        self.install()
        with store.open_library(self.root, writable=True) as (db, _):
            before = feedback.update_feedback(db, "a", {"interest": "dismissed"}, {"interest": 0}, "op")
            with self.assertRaises(store.FieldConflict):
                feedback.update_feedback(db, "a", {"favorite": True, "interest": None},
                                         {"favorite": 0, "interest": 0}, "other")
            self.assertEqual(feedback.read_feedback(db, ["a"]), {"a": before})

    def test_caller_rollback_includes_first_table_creation(self):
        self.install()
        with self.assertRaises(sqlite3.OperationalError):
            with store.open_library(self.root, writable=True) as (db, _):
                feedback.update_feedback(db, "a", {"favorite": True}, {"favorite": 0}, "op")
                self.assertTrue(self.has_table(db))
                db.execute("SELECT * FROM missing_table")
        with store.open_library(self.root) as (db, _):
            self.assertFalse(self.has_table(db))

    def test_second_write_failure_rolls_back_first_field(self):
        self.install()
        with store.open_library(self.root, writable=True) as (db, _):
            before = feedback.update_feedback(db, "a", {"interest": "interested"},
                                              {"interest": 0}, "op1")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "blocked"):
            with store.open_library(self.root, writable=True) as (db, _):
                db.execute("""
                    CREATE TEMP TRIGGER reject_interest BEFORE INSERT ON feedback_changes
                    WHEN NEW.field = 'interest' BEGIN SELECT RAISE(ABORT, 'blocked'); END
                """)
                feedback.update_feedback(db, "a", {"favorite": True, "interest": None},
                                         {"favorite": 0, "interest": 1}, "op2")
        with store.open_library(self.root) as (db, _):
            self.assertEqual(feedback.read_feedback(db, ["a"]), {"a": before})

    def test_same_card_in_two_libraries(self):
        issues = self.install()
        with TemporaryDirectory() as other:
            directory = Path(other)
            store.create_library(directory, store.DEFAULTS)
            reading.install_issues(directory, issues, {})
            with store.open_library(self.root, writable=True) as (db, _):
                saved = feedback.update_feedback(db, "a", {"favorite": True}, {"favorite": 0}, "op")
            with store.open_library(directory, writable=True) as (db, _):
                self.assertEqual(feedback.read_feedback(db, ["a"]), {})
                feedback.update_feedback(db, "a", {"interest": "dismissed"}, {"interest": 0}, "op")
            with store.open_library(self.root) as (db, _):
                self.assertEqual(feedback.read_feedback(db, ["a"]), {"a": saved})
