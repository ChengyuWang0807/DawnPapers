"""离线总结只接收合成卡片和经核验的证据。"""

from copy import deepcopy
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import unquote, urlsplit

from dawn_papers.offline_notes import render_note


NOTE = "files/card-" + "a" * 24 + "/summary.md"


class OfflineNotesTests(unittest.TestCase):
    def setUp(self):
        self.card = {
            "card_id": "card-a", "event_ids": ["e"], "kind": "regular",
            "direction": "模型推理", "source_id": "arXiv",
            "event_at": "2026-12-18T18:00:00Z", "original_title": "TestNet: A C++ Model",
            "authors": ["Wen Li", "Yu Jin"], "institutions": ["Example Lab"],
            "title": "缓存能省多少时间？", "summary": "TestNet 在本机耗时 1.25 秒。",
            "detail": "使用相同硬件和模型。\n\n仅测单路请求，不能推断并发性能。",
            "evidence_ids": ["paper", "web"],
        }
        self.web = {
            "evidence_id": "web", "event_id": "e", "source_id": "GitHub Releases",
            "version": "v2.1.0", "url": "https://example.org/tag/v2.1.0",
            "excerpt": "更新缓存策略。", "pdf": None, "preview": None, "page": None, "warning": "",
        }
        self.paper = {
            "evidence_id": "paper", "event_id": "e", "source_id": "arXiv", "version": "v1",
            "section": "表 3", "excerpt": "单路请求耗时 1.25 秒。",
            "url": "https://example.org/abs/paper", "pdf": "files/论文 #1/a(1).pdf",
            "preview": "files/论文 #1/50% 图.png", "page": 12, "warning": "",
        }
        self.evidence = {"web": self.web, "paper": self.paper}

    def render(self):
        return render_note("2026-12-20", self.card, self.evidence, NOTE)

    def test_text_order_dates_and_determinism(self):
        before = deepcopy((self.card, self.evidence))
        text = self.render()
        for part in ("title", "summary", "detail", "original_title"):
            self.assertIn(self.card[part], text)
        for value in ("2026-12-19", "2026-12-20", "Wen Li", "Yu Jin", "Example Lab", "表 3",
                      "第 12 页", "v2.1.0", self.paper["excerpt"], self.web["excerpt"]):
            self.assertIn(value, text)
        self.assertLess(text.index(self.paper["url"]), text.index(self.web["url"]))
        self.assertEqual(text, self.render())
        self.assertEqual(before, (self.card, self.evidence))

    def test_relative_links_after_moving_library(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / "原库"
            note = root / NOTE
            note.parent.mkdir(parents=True)
            note.write_text(self.render(), encoding="utf-8")
            for target in ("pdf", "preview"):
                path = root / self.paper[target]
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"sample")
            moved = root.rename(root.with_name("新位置"))
            body = (moved / NOTE).read_text(encoding="utf-8")
            self.assertIn("%20%231/a%281%29.pdf#page=12", body)
            self.assertIn("50%25%20", body)
            links = re.findall(r"\]\(([^)]+)\)", body)
            local = {(moved / NOTE).parent.joinpath(unquote(urlsplit(x).path)).resolve()
                     for x in links if not urlsplit(x).scheme}
            self.assertEqual(local, {moved / self.paper["pdf"], moved / self.paper["preview"]})
            self.assertTrue(all(p.is_file() for p in local))

    def test_later_report_of_same_work_keeps_its_own_evidence(self):
        original = self.render()
        later = dict(self.card, card_id="new", event_ids=["new"], follow_up_to="card-a",
                     evidence_ids=["new-paper"], detail="新版本修订了实验条件。")
        updated = dict(self.paper, evidence_id="new-paper", event_id="new", version="v3",
                       pdf="files/revision/new.pdf", preview=None, page=9)
        text = render_note("2026-12-21", later, {**self.evidence, "new-paper": updated},
                           NOTE.replace("a" * 24, "b" * 24))
        self.assertIn(later["original_title"], text)
        self.assertIn("后续进展", text)
        self.assertIn("v3", text)
        self.assertIn("../revision/new.pdf#page=9", text)
        self.assertNotIn("#page=12", text)
        self.assertNotIn(self.web["url"], text)
        self.assertEqual(original, self.render())

    def test_brief_and_follow_up_keep_separate_text(self):
        self.card.update(kind="brief", original_title=None, event_at=None, publisher="示例团队",
                         source_id="GitHub Releases", product="TestNet", phase="预告",
                         evidence_ids=["web"], title="维护通知", summary="仅限测试用户。",
                         detail="具体恢复时间未定。")
        first = self.render()
        for part in ("短讯", "预告", "示例团队", "TestNet", "2026-12-20", "仅限测试用户。"):
            self.assertIn(part, first)
        self.assertNotIn("None", first)
        self.assertNotIn("PDF", first)
        self.card.update(card_id="card-b", follow_up_to="card-a", phase="兑现",
                         title="维护结束", detail="测试服务已恢复。")
        second = render_note("2026-12-21", self.card, self.evidence, NOTE.replace("a" * 24, "b" * 24))
        self.assertIn("后续进展", second)
        self.assertIn("测试服务已恢复。", second)
        self.assertNotIn("维护通知", second)
        self.assertNotIn("维护结束", first)

    def test_missing_evidence_and_invalid_pages(self):
        self.card["evidence_ids"].append("missing")
        self.paper.update(warning="证据图缺失", preview=None)
        for page in (True, 0, -1, "12", None):
            with self.subTest(page=page):
                self.paper["page"] = page
                text = self.render()
                self.assertIn("证据图缺失", text)
                self.assertIn(self.web["url"], text)
                self.assertNotIn("#page=", text)
                self.assertNotIn(".png", text)
        self.paper.update(pdf=None, page=None, warning="版本不符")
        self.assertIn("版本不符", self.render())
        self.assertNotIn(".pdf", self.render())

    def test_claims_with_ambiguous_target_or_missing_page_stay_plain(self):
        claim = dict(field="summary", text="1.25 秒", evidence_id="paper")
        self.card["claims"] = [claim, dict(claim, evidence_id="web")]
        self.assertIn(self.card["summary"], self.render())
        self.card["claims"] = [claim]
        self.paper.update(pdf=None, page=None, warning="原件缺失")
        self.assertIn(self.card["summary"], self.render())
        self.assertNotIn("[1.25 秒]", self.render())

    def test_untrusted_text_and_private_fields(self):
        self.card.update(title="# 伪标题\n<script>bad()</script>", feedback={"secret": "PRIVATE"},
                         detail="![诱导](https://evil.invalid/pixel)\n\n# 伪章节\n\n~~~html",
                         research_preference="PRIVATE", library_epoch="PRIVATE")
        self.paper.update(excerpt="<img src=x> [链接](javascript:bad)", path="C:/PRIVATE")
        self.web["url"] = "https://example.org/a(b)?n=1&mode=2"
        text = self.render()
        for part in ("PRIVATE", "<script", "<img", "![诱导]", "[链接](", "\n# 伪章节", "\n~~~"):
            self.assertNotIn(part, text)
        self.assertIn("https://example.org/a%28b%29?n=1&mode=2", text)

    def test_paths_are_withheld_without_changing_numbers_or_product_names(self):
        self.card["detail"] = (
            r"检查 C:\Users\PRIVATE\data.pdf，另见 file:///D:/PRIVATE/one.md。"
            r"备份在 \\server\PRIVATE\dir 和 /home/PRIVATE/p.pdf。"
            "\n\nUD-Q4_K_XL 的范围为 −0.042 至 +0.061，样本数为 12/24。"
        )
        self.paper["warning"] = "预览缺失 D:/PRIVATE/img.png"
        text = self.render()
        self.assertNotIn("PRIVATE", text)
        self.assertIn("预览缺失", text)
        self.assertIn("UD-Q4_K_XL 的范围为 −0.042 至 +0.061，样本数为 12/24。", text)

    def test_preview_without_pdf_keeps_page_but_no_jump(self):
        self.paper.update(pdf=None, warning="本地 PDF 缺失")
        text = self.render()
        self.assertIn("第 12 页", text)
        self.assertIn("证据图", text)
        self.assertNotIn("#page=", text)
        self.assertIn("本地 PDF 缺失", text)

    def test_reject_unsafe_or_unrelated_links(self):
        self.paper.update(url="javascript:alert(1)", pdf="../other.pdf", preview="C:/dir/x.png")
        self.web["event_id"] = "unrelated"
        text = self.render()
        for value in ("javascript:", "other.pdf", "C:/", self.web["url"], self.web["excerpt"], "#page="):
            self.assertNotIn(value, text)
        self.assertIn(self.card["summary"], text)
