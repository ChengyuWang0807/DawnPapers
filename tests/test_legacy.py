"""旧试刊标记按卡片编号及字段修订导入，测试只用临时库和合成文件。"""

import json

from dawn_papers import feedback, store
from test_commands import CommandLibrary, DAY


class LegacyTests(CommandLibrary):
    def setUp(self):
        super().setUp()
        self.source = self.base / "user-state.json"

    def data(self, items):
        self.source.write_text(json.dumps(dict(version=1, items=items)), "utf-8-sig")

    def load(self, *args, code=0):
        return self.command("import-feedback", str(self.source), *args, code=code)

    def test_preview_no_write_and_repeat_apply(self):
        self.publish()
        self.data({"c-paper": dict(saved=True, feedback="interested", updatedAt="2021-05-01T08:00:00+08:00"),
                   "c-blog": dict(feedback="dismissed"), "c-unknown": dict(saved=True),
                   "bad/id": dict(saved=True), "c-invalid": dict(saved="true")})
        original = self.source.read_bytes()
        before = self.database.read_bytes()
        preview = self.load()
        self.assertEqual(preview, dict(total=5, matched=2, unmatched=1, invalid=2, conflict=0,
                                       changed=2, applied=False))
        self.assertEqual(before, self.database.read_bytes())
        self.assertEqual(self.load("--apply"), dict(preview, applied=True))
        self.assertEqual(self.command("search", "--view", "favorite")["total"], 1)
        self.assertEqual(self.command("search", "--view", "interested")["total"], 1)
        self.assertEqual(self.command("search", "--view", "dismissed")["total"], 1)
        with store.open_library(self.folder) as (db, _):
            stamp = db.execute("SELECT changed_at FROM feedback_changes WHERE card_id='c-paper'").fetchone()
            self.assertEqual(stamp[0], "2021-05-01T00:00:00+00:00")
        self.assertEqual(self.load("--apply")["changed"], 0)
        self.assertEqual(self.source.read_bytes(), original)

    def test_keep_newer_field_including_explicit_undo(self):
        self.publish()
        with store.open_library(self.folder, writable=True) as (db, _):
            feedback.update_feedback(db, "c-paper", {"favorite": True}, {"favorite": 0}, "added")
            feedback.update_feedback(db, "c-paper", {"favorite": False}, {"favorite": 1}, "undone")
            feedback.update_feedback(db, "c-blog", {"interest": "dismissed"}, {"interest": 0}, "new")
        self.data({key: dict(saved=True, feedback="interested") for key in ("c-paper", "c-blog")})
        self.assertEqual(self.load("--apply")["changed"], 2)
        states = self.service.issue(DAY, self.epoch)["feedback"]
        self.assertFalse(states["c-paper"]["favorite"])
        self.assertEqual(states["c-paper"]["field_revisions"]["favorite"], 2)
        self.assertEqual(states["c-paper"]["interest"], "interested")
        self.assertTrue(states["c-blog"]["favorite"])
        self.assertEqual(states["c-blog"]["interest"], "dismissed")

    def test_empty_library_no_tables_created(self):
        self.data({"c-paper": dict(saved=True)})
        before = self.database.read_bytes()
        self.assertEqual(self.load()["unmatched"], 1)
        self.assertEqual(self.load("--apply")["changed"], 0)
        self.assertEqual(before, self.database.read_bytes())

    def test_invalid_json_or_shortened_apply_cannot_write(self):
        self.publish()
        before = self.database.read_bytes()
        self.data({"c-paper": dict(saved=True)})
        self.load("--app", code=2)
        self.assertEqual(before, self.database.read_bytes())
        for body in ('{', '[]', '{"version":true,"items":{"c-paper":{"saved":true}}}',
                     '{"version":1,"items":[]}', '{"version":1,"items":{"c-blog":{"saved":false,"saved":true}}}'):
            with self.subTest(body=body):
                self.source.write_text(body, encoding="utf-8")
                self.assertIn("error", self.load("--apply", code=1))
                self.assertEqual(before, self.database.read_bytes())
