"""离线日报测试只构造公开文本、合成卡片与已解析证据，不打开任何库。"""

from copy import deepcopy
from html.parser import HTMLParser
import unittest

from dawn_papers.offline_html import render_html


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.text = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)

    def attrs(self, tag):
        return [attrs for name, attrs in self.tags if name == tag]

    def links(self, cls=None):
        return [a["href"] for a in self.attrs("a") if cls is None or a.get("class") == cls]


class OfflineHTMLTests(unittest.TestCase):
    def setUp(self):
        self.card = {
            "card_id": "demo-a", "event_ids": ["e"], "kind": "regular",
            "direction": "模型推理", "source_id": "arXiv", "display_name": "Demo",
            "original_title": "Demo: A controlled study", "title": "内存占用下降了吗？",
            "event_at": "2026-12-17T17:00:00Z",
            "summary": "使用 24 GB 显存和 192 GB 内存。", "detail": "仅报告实验配置。\n不能推断最低需求。",
            "authors": ["甲", "乙"], "institutions": ["示例实验室"], "tags": ["推理"],
            "evidence_ids": ["a", "b"], "claims": [
                {"field": "summary", "text": "24 GB 显存", "evidence_id": "a"},
                {"field": "summary", "text": "192 GB 内存", "evidence_id": "b"},
            ],
        }
        self.issue = {
            "day": "2026-12-20", "cards": [self.card],
            "feedback": {"favorite": "PRIVATE_1"}, "library_epoch": "PRIVATE_2",
            "research_preference": "PRIVATE_3", "evidence": [{"url": "https://raw.example/PRIVATE_4"}],
        }
        ref = {"event_id": "e", "source_id": "arXiv", "version": "v1",
               "pdf": "files/文 章/a#1%.pdf", "preview": "files/文 章/page 1.png",
               "url": "https://example.org/article?a=1&b=2", "warning": ""}
        self.refs = {
            "a": dict(ref, evidence_id="a", page=1, excerpt="显存条件"),
            "b": dict(ref, evidence_id="b", page=12, section="§ 4.1",
                      preview="files/文 章/p12.png", excerpt="内存条件"),
        }
        self.paths = {"demo-a": "files/card-" + "a" * 24 + "/summary.md"}

    def render(self, prev=None, following=None):
        return render_html(self.issue, self.refs, self.paths, prev, following)

    def test_standalone_text_navigation_and_paths(self):
        before = deepcopy((self.issue, self.refs, self.paths))
        html = self.render("2026-12-18", "2026-12-24")
        self.assertEqual(before, (self.issue, self.refs, self.paths))
        self.assertEqual(html, self.render("2026-12-18", "2026-12-24"))
        page = Page(html)
        self.assertFalse(page.attrs("script") or page.attrs("link"))
        self.assertTrue(page.attrs("style") and page.attrs("details"))
        self.assertTrue(all(i["src"].startswith("data:image/png;base64,") for i in page.attrs("img")))
        self.assertNotIn("checked", page.attrs("input")[0])
        self.assertNotIn("PRIVATE_", html)
        for text in [self.card["original_title"], self.card["detail"], "示例实验室", "2026.12.18", "§ 4.1"]:
            self.assertIn(text, "".join(page.text))
        for url in ["2026-12-18.html", "2026-12-24.html", "../" + self.paths["demo-a"],
                    "../files/%E6%96%87%20%E7%AB%A0/page%201.png", self.refs["a"]["url"]]:
            self.assertIn(url, page.links())
        pdf = "../files/%E6%96%87%20%E7%AB%A0/a%231%25.pdf"
        self.assertEqual(page.links("claim"), [pdf + "#page=1", pdf + "#page=12"])
        self.assertNotIn("2026-12-18.html", Page(self.render()).links())

    def test_short_news_followup_and_shared_attachment(self):
        brief = dict(self.card, card_id="x", kind="brief", source_id="X", title="更新预告",
                     original_title=None, display_name=None, product="工具甲", publisher="发布方乙",
                     phase="预告", summary="发帖次日开放，仅限试用版", event_at=None, evidence_ids=["post"], claims=[])
        self.refs["post"] = {"event_id": "e", "source_id": "X", "url": "https://example.org/post",
                             "excerpt": "公开公告", "warning": ""}
        self.issue["cards"].extend([brief, dict(self.card, card_id="new", follow_up_to="demo-a",
                                               title="有了新的对照结果")])
        for key, letter in [("x", "b"), ("new", "c")]:
            self.paths[key] = f"files/card-{letter * 24}/summary.md"
        page = Page(self.render())
        text = "".join(page.text)
        self.assertLess(text.index("内存占用"), text.index("更新预告"))
        self.assertIn("请核对原文时区", text)
        self.assertLess(text.index("更新预告"), text.index("有了新的"))
        for token in ["预告", "后续进展", "工具甲", "发布方乙", "收录于 2026.12.20"]:
            self.assertIn(token, text)
        self.assertEqual(len(page.attrs("details")), 3)
        self.assertEqual([a for a in page.links() if a.endswith(".md")], ["../" + p for p in self.paths.values()])

    def test_web_claim_jumps_to_own_local_excerpt_even_when_two_cards_share_it(self):
        self.card.update(kind="brief", source_id="X", evidence_ids=["post"],
                         summary="预计 4pm PST 前进行。",
                         claims=[dict(field="summary", text="4pm PST", evidence_id="post")])
        self.refs["post"] = dict(event_id="e", source_id="X", url="https://example.org/post",
                                 excerpt="Lands by 4pm PST.")
        self.issue["cards"].append(dict(self.card, card_id="another"))
        page = Page(self.render())
        marks = [a for a in page.attrs("a") if a.get("class") == "claim"]
        self.assertEqual(len(marks), 2)
        self.assertEqual(len(set(page.links("claim"))), 2)
        for mark, ref in zip(marks, page.attrs("li"), strict=True):
            self.assertNotIn("target", mark)
            self.assertEqual(mark["href"], "#" + ref["id"])
        self.assertIn(self.refs["post"]["url"], page.links())
        self.refs["post"]["excerpt"] = ""
        self.assertFalse(Page(self.render()).links("claim"))

    def test_missing_pdf_is_visible_before_expanding_and_before_the_excerpt(self):
        self.refs["a"].update(pdf=None, page=None, warning="本地 PDF 缺失或无效")
        html = self.render()
        self.assertIn("本地 PDF 暂不可用", Page(html.split("<details>")[0]).text)
        self.assertLess(html.index("本地 PDF 缺失或无效"), html.index("显存条件"))
        self.assertEqual(len(Page(html).links("claim")), 1)

    def test_missing_and_ambiguous_locations(self):
        self.refs["a"].update(page=True, warning="未核实页码")
        self.refs["b"].update(pdf=None, preview=None, page=None, warning="原件缺失")
        page = Page(self.render())
        self.assertFalse(page.links("claim"))
        self.assertFalse(any("#page=" in url for url in page.links()))
        self.assertIn("原件缺失", page.text)
        self.assertIn(self.refs["a"]["url"], page.links())
        self.refs["a"]["page"] = 1
        self.card["summary"] += "再次使用 24 GB 显存。"
        self.assertFalse(Page(self.render()).links("claim"))
        self.card["summary"] = "使用 24 GB 显存。"
        self.card["claims"].append({"field": "summary", "text": "24 GB", "evidence_id": "a"})
        self.assertFalse(Page(self.render()).links("claim"))

    def test_release_version_and_brief_time(self):
        self.card.update(source_id="GitHub Releases", evidence_ids=["a"], claims=[])
        self.refs["a"].update(source_id="GitHub Releases", pdf=None, preview=None, page=None)
        self.assertIn("Demo v1", Page(self.render()).text)
        self.card.update(kind="brief", product="工具甲", publisher="发布方", phase="已兑现")
        text = "".join(Page(self.render()).text)
        for token in ["工具甲", "已兑现", "2026.12.18 01:00 北京时间"]:
            self.assertIn(token, text)

    def test_untrusted_text_and_paths(self):
        payload = '</summary><script>bad()</script><img src="https://example.org/bad">'
        self.card.update(title=payload, card_id="../../outside", detail=payload)
        self.paths["../../outside"] = "../leak.md"
        self.refs["a"].update(pdf="../outside.pdf", preview="C:/private.png", url="javascript:bad()")
        self.refs["b"].update(pdf="/outside.pdf", preview=r"\\example.org\file.png", url="file:///bad")
        page = Page(self.render())
        self.assertIn(payload, "".join(page.text))
        self.assertFalse(page.attrs("script"))
        self.assertTrue(all(i["src"].startswith("data:image/png;") for i in page.attrs("img")))
        self.assertEqual(page.links(), ["#top"])
        with self.assertRaises(ValueError):
            self.render("../bad")

    def test_private_paths_in_public_fields(self):
        self.card.update(detail=r"见 C:\Users\PRIVATE\notes.txt，接口 /v1/responses 不变。")
        self.refs["a"]["excerpt"] = "材料 /home/PRIVATE/notes"
        page = self.render()
        self.assertNotIn("PRIVATE", page)
        self.assertIn("/v1/responses", page)

    def test_unrelated_or_missing_evidence(self):
        self.refs["a"]["event_id"] = "another"
        del self.refs["b"]
        page = Page(self.render())
        self.assertFalse(page.links("claim"))
        self.assertNotIn(self.refs["a"]["url"], page.links())
        self.assertIn("缺少对应证据。", page.text)
