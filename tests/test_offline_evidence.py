"""仅用临时库、合成文件头和虚构证据验证离线链接。"""

from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest

from dawn_papers import offline_evidence, reading, store


PDF = "files/测试 样本 #1/报告 100%.pdf"
PNG = "files/测试 样本 #1/第 12 页.png"
PNG_HEADER = b"\x89PNG\r\n\x1a\n"


class OfflineEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="dawn-offline-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / "临时库"
        self.folder.mkdir()
        store.create_library(self.folder, store.DEFAULTS)
        (self.folder / PDF).parent.mkdir(parents=True)
        (self.folder / PDF).write_bytes(b"%PDF-1.7\nfixture")
        (self.folder / PNG).write_bytes(PNG_HEADER + b"fixture")
        (self.folder / "other.png").write_bytes(PNG_HEADER + b"other")
        paper = dict(evidence_id="ev", event_id="p", source_id="arXiv",
                     url="https://arxiv.org/abs/0000.12345v1", version="v1",
                     asset_id="pdf", preview_id="img", page=12, section="表 1", excerpt="甲")
        other = paper | dict(evidence_id="ev2", preview_id="img2", page=2, excerpt="乙")
        web = dict(evidence_id="web", event_id="r", source_id="GitHub Releases",
                   url="https://example.org/release?a=1&b=2#changes", excerpt="更新")
        cards = [dict(card_id="paper", event_ids=["p"], source_id="arXiv",
                      evidence_ids=["ev", "ev2"]),
                 dict(card_id="release", event_ids=["r"], source_id="GitHub Releases",
                      evidence_ids=["web"])]
        self.issue = dict(day="2026-12-20", revision=1, cards=cards,
                          evidence=[paper, other, web], coverage=[])
        reading.install_issues(self.folder, [self.issue],
                               {"pdf": PDF, "img": PNG, "img2": "other.png"})

    def resolve(self):
        with store.open_library(self.folder) as (db, _):
            return offline_evidence.resolve(db, self.folder, self.issue)

    def test_public_fields_and_unencoded_posix_paths(self):
        paper, _, web = self.issue["evidence"]
        paper.update(feedback="私有", path=str(self.folder), token="会话")
        original = deepcopy(self.issue)
        resolved = self.resolve()
        self.assertEqual(self.issue, original)
        self.assertEqual(set(resolved), {"ev", "ev2", "web"})
        self.assertEqual(resolved["ev"], {
            "evidence_id": "ev", "event_id": "p", "source_id": "arXiv",
            "url": paper["url"], "excerpt": "甲", "version": "v1", "section": "表 1",
            "pdf": PDF, "preview": PNG, "page": 12, "warning": "",
        })
        self.assertEqual(resolved["web"], web | dict(pdf=None, preview=None, page=None, warning=""))
        self.assertEqual(resolved["ev2"]["page"], 2)

    def test_missing_preview_is_local_and_repair_is_visible(self):
        image = self.folder / PNG
        image.unlink()
        result = self.resolve()
        self.assertIsNone(result["ev"]["preview"])
        self.assertEqual(result["ev"]["pdf"], PDF)
        self.assertEqual(result["ev"]["page"], 12)
        self.assertTrue(result["ev"]["warning"])
        self.assertEqual(result["ev2"]["warning"], "")
        image.write_bytes(PNG_HEADER + b"repaired")
        self.assertEqual(self.resolve()["ev"]["warning"], "")

    def test_headers_and_independent_fallbacks(self):
        (self.folder / PDF).write_bytes(b"<html>login</html>")
        (self.folder / PNG).write_bytes(b"\x89PNG")
        result = self.resolve()
        self.assertIsNone(result["ev"]["preview"])
        self.assertIsNone(result["ev2"]["pdf"])
        self.assertIsNone(result["ev2"]["page"])
        self.assertEqual(result["ev2"]["preview"], "other.png")
        self.assertTrue(result["ev2"]["warning"])
        self.assertEqual(result["web"]["warning"], "")

    def test_unregistered_wrong_type_and_bad_page(self):
        paper = self.issue["evidence"][0]
        for key in ("unknown", "img", "../report", None):
            with self.subTest(asset_id=key):
                paper["asset_id"] = key
                item = self.resolve()["ev"]
                self.assertIsNone(item["pdf"])
                self.assertIsNone(item["page"])
                self.assertTrue(item["warning"])
        paper["asset_id"] = "pdf"
        for page in (None, 0, -2, True, "12", 1.5):
            with self.subTest(page=page):
                paper["page"] = page
                item = self.resolve()["ev"]
                self.assertIsNone(item["page"])
                self.assertEqual(item["pdf"], PDF)
                self.assertTrue(item["warning"])

    def test_unsafe_registration_and_hard_link(self):
        outside = self.root / "outside.pdf"
        outside.write_bytes(b"%PDF-1.7\noutside")
        for path in ("../outside.pdf", str(outside), "a/../outside.pdf", PDF):
            with self.subTest(path=path):
                if path == PDF:
                    (self.folder / PDF).unlink()
                    os.link(outside, self.folder / PDF)
                with store.open_library(self.folder, writable=True) as (db, _):
                    db.execute("UPDATE assets SET path=? WHERE asset_id='pdf'", (path,))
                item = self.resolve()["ev"]
                self.assertIsNone(item["pdf"])
                self.assertIsNone(item["page"])
                self.assertTrue(item["warning"])
                self.assertNotIn("outside", item["warning"])

    def test_conflicting_versions_do_not_override_primary(self):
        primary, second, web = self.issue["evidence"]
        self.issue["evidence"] = [second, web, primary]
        second["version"] = "v2"
        for url in (primary["url"], "https://arxiv.org/pdf/0000.12345v2.pdf"):
            with self.subTest(url=url):
                second["url"] = url
                result = self.resolve()
                self.assertEqual(result["ev"]["page"], 12)
                self.assertEqual(result["ev"]["warning"], "")
                self.assertIn("版本", result["ev2"]["warning"])
                for field in ("pdf", "preview", "page", "url"):
                    self.assertIsNone(result["ev2"][field])

    def test_paper_card_and_citations_must_agree_on_version(self):
        self.issue["cards"][0]["version"] = "v2"
        result = self.resolve()
        for key in ("ev", "ev2"):
            self.assertIn("版本", result[key]["warning"])
            self.assertTrue(all(result[key][k] is None for k in ("pdf", "preview", "page", "url")))
        self.assertEqual(result["web"]["warning"], "")
        self.issue["cards"][0]["version"] = "1"
        self.assertEqual(self.resolve()["ev"]["page"], 12)

    def test_shared_pdf_with_two_registered_ids(self):
        with store.open_library(self.folder, writable=True) as (db, _):
            db.execute("INSERT INTO assets VALUES (?, ?)", ("alias", PDF))
        second = self.issue["evidence"][1]
        second["asset_id"] = "alias"
        self.assertEqual(self.resolve()["ev2"]["page"], 2)
        second.update(version="v2", url="https://arxiv.org/abs/0000.12345v2")
        result = self.resolve()
        self.assertIsNone(result["ev2"]["pdf"])
        self.assertIn("版本", result["ev2"]["warning"])
        self.assertEqual(result["ev"]["page"], 12)

    def test_unsafe_url_does_not_hide_local_material(self):
        for url in (None, "javascript:alert(1)", "file:///C:/private", "//example.org",
                    "http://", "https://[", "https://a:99999/", "https://u:p@example.org",
                    "https://example.org/\nunsafe", "https://bad\\host/", 'https://a/"bad'):
            with self.subTest(url=url):
                self.issue["evidence"][0]["url"] = url
                item = self.resolve()["ev"]
                self.assertIsNone(item["url"])
                self.assertEqual(item["pdf"], PDF)
                self.assertTrue(item["warning"])
