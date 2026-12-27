"""离线导出从本机 HTTP、真实临时库到读者文件，不改原刊和反馈。"""

import json
import unittest

from dawn_papers import offline, reading, store

if __package__:
    from . import test_backend
else:
    import test_backend


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.client = test_backend.BackendTests()
        self.addCleanup(self.client.doCleanups)
        self.client.setUp()
        self.root = self.client.folder
        self.client.create()
        self.body = {"library_epoch": self.client.epoch}

    def install(self):
        issues, assets = self.client.sample_issues()
        # 文件头只用于测试登记路径。整份文档由独立样刊验收。
        for file in assets.values():
            data = b"%PDF-1.7\n%%EOF" if file.endswith("pdf") else b"\x89PNG\r\n\x1a\n"
            (self.root / file).write_bytes(data)
        reading.install_issues(self.root, issues, assets)
        return issues

    def save(self):
        return self.client.send("/exports", self.body)

    def test_empty_stale_invalid_and_unavailable(self):
        self.assertEqual(self.save(), dict(issues=0, notes=0, updated=0, failed=[], warnings=[]))
        self.assertFalse((self.root / "reports").exists())
        self.install()
        self.client.send("/exports", self.body, 403, Origin="https://example.org")
        self.client.send("/exports", self.body, 403, **{"X-Session-Token": "bad"})
        self.client.send("/exports", self.body | {"path": "elsewhere"}, 422)
        self.client.send("/exports?dir=other", self.body, 422)
        self.client.send("/exports", {"library_epoch": "old"}, 409, "stale_library")
        self.assertFalse((self.root / "reports").exists())
        self.root.rename(self.root.with_name("offline"))
        self.client.send("/exports", self.body, 503)
        self.assertFalse(self.root.exists())

    def test_all_issues_repair_privacy_and_retries(self):
        self.install()
        marked = self.body | dict(operation_id="private-feedback", favorite=True, field_revisions={"favorite": 0})
        self.client.request("PATCH", "/feedback/k-p", json.dumps(marked).encode(),
                            Origin=self.client.origin, **{"X-Session-Token": self.client.token,
                                                         "Content-Type": "application/json"})
        database = self.root / store.DATABASE
        saved = database.read_bytes()
        result = self.save()
        self.assertEqual(result, dict(issues=2, notes=3, updated=5, warnings=[], failed=[]))
        news = self.root / "reports/2026-12-20.html"
        earlier = self.root / "reports/2026-12-19.html"
        notes = list(self.root.glob("files/*/summary.md"))
        self.assertEqual(len(notes), 3)
        for page, other in ((news, earlier), (earlier, news)):
            self.assertIn(other.name, page.read_text("utf-8"))
        for output in [news, earlier, *notes]:
            data = output.read_text("utf-8")
            for private in (self.client.epoch, self.client.token, self.client.origin,
                            "private-feedback", str(self.root), self.root.as_uri(), "field_revisions"):
                self.assertNotIn(private, data)
        self.assertEqual(self.save()["updated"], 0)
        earlier.unlink()
        notes[0].unlink()
        self.assertEqual(self.save()["updated"], 2)
        self.assertEqual(database.read_bytes(), saved)
        news.write_text("个人修订稿", encoding="utf-8")
        earlier.unlink()
        result = self.save()
        self.assertEqual((result["failed"], result["issues"]), (["2026-12-20"], 1))
        self.assertTrue(earlier.is_file())
        self.assertEqual(news.read_text("utf-8"), "个人修订稿")

    def test_revised_issue_and_missing_attachment(self):
        issues = self.install()
        self.save()
        paper, other = issues
        first = self.root / offline._note_path("k-p")
        self.assertNotEqual(first, self.root / offline._note_path("K-P"))
        before = first.read_bytes()
        # 同一作品的第二篇独立报道与原刊并存。模拟已提交的追加与更正。
        other["revision"] += 1
        other["cards"][0]["detail"] = "本期更正已核对"
        other["cards"].append(other["cards"][0] | {"card_id": "K-P", "detail": "后续单独报道"})
        with store.open_library(self.root, writable=True) as (db, _):
            db.execute("UPDATE issues SET body=? WHERE day=?", (json.dumps(other), other["day"]))
        with store.open_library(self.root) as (db, lib):
            result = offline.export_issues(db, self.root, lib.issue_days, day=other["day"])
        self.assertEqual(result["updated"], 3)
        self.assertEqual(first.read_bytes(), before)
        self.assertIn("后续单独报道", (self.root / offline._note_path("K-P")).read_text("utf-8"))
        self.assertIn("本期更正已核对", (self.root / offline._note_path("k-r")).read_text("utf-8"))
        (self.root / "files/espa/paper.pdf").unlink()
        result = self.save()
        self.assertEqual(result["warnings"], [paper["day"]])
        self.assertEqual(result["failed"], [])
        self.assertNotIn("paper.pdf#page=", first.read_text("utf-8"))
