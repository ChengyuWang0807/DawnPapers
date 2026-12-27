"""只在独立临时目录验证单期文件发布。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dawn_papers import offline_store


REPORT = "reports/2026-12-19.html"
NOTE = "files/card-" + "a0" * 12 + "/summary.md"
EXTRA = "files/card-" + "bc" * 12 + "/summary.md"
ISSUE = {REPORT: "<!doctype html>\n<title>朝闻道</title>", NOTE: "# 研究\n\n中文摘要"}


class OfflineStoreTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="dawn-offline-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "库 甲"
        self.root.mkdir()

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_create_skip_repair_and_correct(self):
        pdf = (self.root / NOTE).with_name("paper.pdf")
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"original")
        self.assertEqual(offline_store.write_issue(self.root, ISSUE), 2)
        for key, text in ISSUE.items():
            content = (self.root / key).read_bytes().decode("utf-8")
            self.assertTrue(content.startswith(text))
            self.assertIn("<!--", content)
            self.assertNotIn(str(self.root), content)
        original = self.snapshot()
        with patch.object(offline_store.tempfile, "NamedTemporaryFile", side_effect=AssertionError):
            self.assertEqual(offline_store.write_issue(self.root, ISSUE), 0)
        (self.root / NOTE).unlink()
        self.assertEqual(offline_store.write_issue(self.root, ISSUE), 1)
        self.assertEqual(self.snapshot(), original)
        self.assertEqual(offline_store.write_issue(self.root, ISSUE | {NOTE: "更正"}), 1)
        self.assertEqual((self.root / REPORT).read_bytes(), original[Path(REPORT)])
        self.assertEqual(pdf.read_bytes(), b"original")

    def test_strict_paths_and_payload_before_any_write(self):
        for files in ({}, {NOTE: "x"}, {REPORT: "x", "reports/2026-12-20.html": "y"},
                      {"reports/2026-02-29.html": "x"}, {REPORT: b"not text"},
                      {REPORT: "x", NOTE: "\ud800"}):
            with self.subTest(files=files), self.assertRaises(ValueError):
                offline_store.write_issue(self.root, files)
        for key in ("../elsewhere", "/absolute", "files/card-1/summary.md", NOTE.upper(),
                    NOTE.replace("/", "\\"), NOTE + ":stream", NOTE + "/../other", "dawn.sqlite3"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                offline_store.write_issue(self.root, ISSUE | {key: "x"})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_unknown_edited_and_misplaced_outputs_block_entire_batch(self):
        offline_store.write_issue(self.root, ISSUE)
        note = self.root / NOTE
        original = note.read_bytes()
        for conflict in (b"", b"personal", original.replace(b"#", b"!"), original + b"edit",
                         (self.root / REPORT).read_bytes()):
            note.write_bytes(conflict)
            before = self.snapshot()
            with self.assertRaises(ValueError):
                offline_store.write_issue(self.root, {REPORT: "changed", EXTRA: "new", NOTE: "x"})
            self.assertEqual(self.snapshot(), before)
            self.assertFalse((self.root / EXTRA).parent.exists())

    def test_directory_link_and_hardlink(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        linked = self.root / "files"
        if os.name == "nt":
            from _winapi import CreateJunction
            CreateJunction(str(outside), str(linked))
        else:
            linked.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            offline_store.write_issue(self.root, ISSUE)
        self.assertEqual(list(outside.iterdir()), [])
        offline_store.write_issue(self.root, {REPORT: "old"})
        os.link(self.root / REPORT, outside / "copy.html")
        before = (self.root / REPORT).read_bytes()
        with self.assertRaises(ValueError):
            offline_store.write_issue(self.root, {REPORT: "new"})
        self.assertEqual((self.root / REPORT).read_bytes(), before)

    def test_html_last_and_rollback(self):
        offline_store.write_issue(self.root, ISSUE)
        (self.root / NOTE).with_name("untouched.pdf").write_bytes(b"keep")
        before = self.snapshot()
        replace = os.replace

        def fail_html(src, dst):
            if dst == self.root / REPORT:
                self.assertIn(b"changed", (self.root / NOTE).read_bytes())
                self.assertTrue((self.root / EXTRA).exists())
                raise PermissionError("locked")
            replace(src, dst)

        updated = {REPORT: "new", NOTE: "changed", EXTRA: "extra"}
        with patch.object(os, "replace", fail_html), self.assertRaises(PermissionError):
            offline_store.write_issue(self.root, updated)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(offline_store.write_issue(self.root, updated), 3)

    def test_staging_failure_keeps_previous_issue(self):
        offline_store.write_issue(self.root, ISSUE)
        before = self.snapshot()
        stage = offline_store._stage

        def fail_after_staging(*args):
            stage(*args)
            raise OSError("disk full")

        with patch.object(offline_store, "_stage", fail_after_staging), self.assertRaises(OSError):
            offline_store.write_issue(self.root, {REPORT: "new", NOTE: "changed"})
        self.assertEqual(self.snapshot(), before)

    def test_recovery_copy_kept_if_rollback_also_fails(self):
        offline_store.write_issue(self.root, ISSUE)
        previous = (self.root / NOTE).read_bytes()
        replace = os.replace

        def fail_after_first(src, dst):
            if dst == self.root / REPORT or (self.root / NOTE).read_bytes() != previous:
                raise PermissionError("locked")
            replace(src, dst)

        with patch.object(os, "replace", fail_after_first), self.assertRaises(PermissionError):
            offline_store.write_issue(self.root, {REPORT: "new", NOTE: "changed"})
        self.assertEqual([p.read_bytes() for p in self.root.glob(".offline-*")], [previous])

    def test_late_conflict_never_overwrites_or_removes_other_files(self):
        offline_store.write_issue(self.root, ISSUE)
        before = self.snapshot()
        publish = offline_store.store.publish

        def appear_before_publish(src, dst):
            dst.write_bytes(b"personal")
            dst.with_name("proof.png").write_bytes(b"proof")
            publish(src, dst)

        with patch.object(offline_store.store, "publish", appear_before_publish), self.assertRaises(OSError):
            offline_store.write_issue(self.root, {NOTE: "changed", EXTRA: "extra", REPORT: "new"})
        before[Path(EXTRA)] = b"personal"
        before[Path(EXTRA).with_name("proof.png")] = b"proof"
        self.assertEqual(self.snapshot(), before)
