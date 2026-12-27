"""三期独立副本上的检索、反馈筛选和附件统计。"""

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dawn_papers import feedback, library, reading, store


FIXTURE = Path(__file__).parent / "fixtures" / "reading.json"


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="dawn-search-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / "测试库"
        self.folder.mkdir()
        store.create_library(self.folder, store.DEFAULTS)

    def search(self, **params):
        with store.open_library(self.folder) as (db, _):
            return library.search(db, self.folder, params)

    def install(self):
        sample = json.loads(FIXTURE.read_text(encoding="utf-8"))["issue"]
        paper, release, brief = sample["cards"]
        first, second, web, post = sample["evidence"]
        old = deepcopy(paper)
        old.update(card_id="old", authors=["Ada Lee"], institutions=["北方实验室"],
                   tags=["离线推理"], display_name="DemoPaper")
        new = paper | {"card_id": "new", "follow_up_to": "old"}
        releases = [release | {"card_id": f"r{i}", "event_ids": [f"r{i}"],
                               "evidence_ids": [f"web{i}"]} for i in range(9)]
        refs = [web | {"event_id": f"r{i}", "evidence_id": f"web{i}"} for i in range(9)]

        def issue(day, cards, evidence):
            return sample | {"day": f"2026-12-{day}", "cards": cards, "evidence": evidence}

        issues = [
            issue(19, [old], [first | {"asset_id": "alias", "preview_id": "old-img"}, second]),
            issue(20, releases, refs),
            issue(21, [new, brief], [first | {"asset_id": "latest"}, second, post]),
        ]
        assets = {"alias": "shared.pdf", "pdf-espa": "shared.pdf", "latest": "latest.pdf",
                  "img-1": "one.png", "img-12": "two.png", "old-img": "old.png"}
        for filename in set(assets.values()):
            (self.folder / filename).write_bytes(filename.encode())
        reading.install_issues(self.folder, issues, assets)

    def size(self, *names):
        return sum((self.folder / name).stat().st_size for name in names)

    def test_empty_library_is_read_only(self):
        path = self.folder / store.DATABASE
        before = path.read_bytes()
        self.assertEqual(self.search(page=99), {
            "items": [], "total": 0, "page": 1, "page_size": 10,
            "sources": [], "pdf_count": 0, "attachment_bytes": 0,
        })
        self.assertEqual(path.read_bytes(), before)

    def test_search_across_fields_and_filter_by_issue_day(self):
        self.install()
        result = self.search(q=" demoPAPER   ada 北方  离线 显存  最低配置 ESPA arXiv ",
                             day="2026-12-19", direction="AI Infra", source_id="arXiv", pdf=True)
        self.assertEqual(result["total"], 1)
        item, = result["items"]
        self.assertEqual(item["card"]["card_id"], "old")
        self.assertEqual(item["feedback"], feedback.empty_feedback("old"))
        self.assertEqual(item["asset_id"], "alias")
        self.assertEqual(set(result["sources"]), {"arXiv", "GitHub Releases", "X"})
        empty = self.search(q="ada 不存在", page=2)
        self.assertEqual((empty["page"], empty["items"]), (1, []))
        self.assertEqual(self.search(q="TIBO codex", day="2026-12-21")["total"], 1)
        self.assertEqual(self.search(q="TIBO", day="2026-12-26")["total"], 0)
        self.assertEqual(self.search(direction="AI 产品", source_id="arXiv")["total"], 0)

    def test_pagination_and_physical_file_totals(self):
        self.install()
        first, last = self.search(), self.search(page=99, pdf=False)
        self.assertEqual((first["page"], last["page"]), (1, 2))
        self.assertEqual((len(first["items"]), len(last["items"])), (10, 2))
        ids = [item["card"]["card_id"] for item in first["items"] + last["items"]]
        self.assertEqual(ids, ["new", "k-x", *(f"r{i}" for i in range(9)), "old"])
        for page in (first, last):
            self.assertEqual(page["total"], 12)
            self.assertEqual(page["pdf_count"], 2)
            self.assertEqual(page["attachment_bytes"],
                             self.size("shared.pdf", "latest.pdf", "one.png", "two.png", "old.png"))
            self.assertNotIn(json.dumps(str(self.folder))[1:-1], json.dumps(page))
            for item in page["items"]:
                self.assertEqual(set(item), {"day", "card", "feedback", "asset_id", "url"})
        self.assertEqual(self.search(pdf=True)["total"], 2)
        self.assertEqual(self.search(day="2026-12-19")["attachment_bytes"],
                         self.size("shared.pdf", "old.png", "two.png"))

    def test_missing_or_unsafe_assets_and_fallback(self):
        self.install()
        (self.folder / "latest.pdf").unlink()
        item = self.search(pdf=True)["items"][0]
        self.assertEqual(item["asset_id"], "pdf-espa")
        self.assertEqual(item["url"], "https://arxiv.org/abs/2612.29160v1")
        outside = self.root / "outside.pdf"
        outside.write_bytes(b"private")
        os.link(outside, self.folder / "latest.pdf")
        with store.open_library(self.folder, writable=True) as (db, _):
            db.execute("UPDATE assets SET path='../outside.pdf' WHERE path='shared.pdf'")
        self.assertEqual(self.search(pdf=True)["attachment_bytes"], 0)
        result = self.search()
        self.assertEqual(result["pdf_count"], 0)
        self.assertTrue(all(item["asset_id"] is None for item in result["items"]))
        self.assertEqual(result["attachment_bytes"], self.size("one.png", "two.png", "old.png"))

    def test_feedback_intersection_does_not_reorder_cards(self):
        self.install()
        state = feedback.empty_feedback("new") | {"favorite": True, "interest": "dismissed"}

        def read_states(db, card_ids):
            return {"new": state} if "new" in card_ids else {}

        with patch.object(feedback, "read_feedback", side_effect=read_states):
            self.assertEqual(self.search()["items"][0]["feedback"], state)
            for view in ("favorite", "dismissed"):
                self.assertEqual(self.search(view=view, pdf=True)["total"], 1)
                self.assertEqual(self.search(view=view, day="2026-12-19")["total"], 0)
            self.assertEqual(self.search(view="interested")["total"], 0)
