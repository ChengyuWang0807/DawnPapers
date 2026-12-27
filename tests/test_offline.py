"""离线导出从本机 HTTP、真实临时库到读者文件，不改原刊和反馈。"""

import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import unquote, urlsplit

from dawn_papers import offline, offline_store, publication, reading, store

if __package__:
    from . import test_backend, test_publication
else:
    import test_backend, test_publication


class PublishedOfflineTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.root = Path(temp).resolve() / "测试库"
        self.root.mkdir()
        store.create_library(self.root, store.DEFAULTS)

    def publish(self, day, entries, *, append=False):
        with store.open_library(self.root, writable=True) as (db, _):
            result = publication.publish(db, self.root, day, entries, [], append=append)
        self.assertEqual(result["saved"], len(entries))

    def export(self, day=None):
        with store.open_library(self.root) as (db, lib):
            result = offline.export_issues(db, self.root, lib.issue_days, day=day)
        self.assertEqual(result["failed"], [])
        return result

    def note(self, key):
        return (self.root / offline._note_path("c-" + key)).read_text("utf-8")

    def report(self, day):
        return (self.root / f"reports/{day}.html").read_text("utf-8")

    def test_technical_title_is_intact_without_exposing_token_fields(self):
        day = "2026-12-20"
        item = test_publication.entry("one")
        title = "The Small Token: Attending Directly to a Shared Cache"
        item["card"].update(original_title=title, display_name="Small Token",
                            summary="测试 Token: Example Text 已省略。", detail="access_token=PRIVATE")
        other = test_publication.entry("two")
        other["card"].update(original_title="Access Token: Hidden Field")
        self.publish(day, [item, other])
        self.export(day)
        for text in (self.report(day), self.note("one")):
            self.assertIn(title, text)
            self.assertNotIn("PRIVATE", text)
            self.assertNotIn("Example", text)
        for text in (self.report(day), self.note("two")):
            self.assertNotIn("Hidden", text)

    def test_generate_append_same_day_and_multiple_reports_after_move(self):
        day = "2026-12-20"
        first = test_publication.entry("one", "project")
        first["card"].update(version="v1", original_title="Project: First release")
        self.publish(day, [first])
        self.assertEqual(self.export(day)["updated"], 2)
        old = self.note("one")
        second = test_publication.entry("two", "project")
        second["card"].update(version="v2", original_title="Project: Two results",
                              publisher="小组甲", discovered_via=["定向 1 · GitHub", "GitHub", "HF Papers 日榜"],
                              title="发布 2 项结果", summary="首项 20 秒。", detail="另一项 30 秒。",
                              evidence_ids=["ev-two", "other"], claims=[
                                  dict(field="title", text="2 项", evidence_id="ev-two"),
                                  dict(field="summary", text="20 秒", evidence_id="ev-two"),
                                  dict(field="detail", text="30 秒", evidence_id="other")])
        ref = second["evidence"][0]
        ref.update(excerpt="2 项结果，首项 20 秒。")
        second["evidence"].append(dict(ref, evidence_id="other", url="https://example.org/report",
                                       source_id="实验室报告", excerpt="另一项 30 秒。"))
        self.publish(day, [second], append=True)
        self.assertEqual(self.export(day)["updated"], 2)
        self.assertEqual(old, self.note("one"))
        self.assertEqual(self.export()["updated"], 0)
        self.root = self.root.rename(self.root.with_name("已搬迁 # 示例"))
        report, note = self.report(day), self.note("two")
        for text in (report, note):
            for value in ("Project: Two results", "小组甲", "GitHub、HF Papers 日榜", "v2", "实验室报告",
                          "查看前文", "https://example.org/two", "https://example.org/report"):
                self.assertIn(value, text)
            self.assertNotIn("定向", text)
        self.assertIn("[2 项](https://example.org/two)", note)
        self.assertIn("[20 秒](https://example.org/two)", note)
        self.assertIn("[30 秒](https://example.org/report)", note)
        self.assertEqual(report.count('class="claim"'), 3)
        for output in [*self.root.glob("reports/*.html"), *self.root.glob("files/*/summary.md")]:
            for url in re.findall(r'href="([^"]+)"|\]\(([^)]+)\)', output.read_text("utf-8")):
                link = urlsplit("".join(url))
                if link.scheme or not link.path:
                    continue
                target = (output.parent / unquote(link.path)).resolve(strict=True)
                self.assertTrue(target.is_relative_to(self.root))
                if link.fragment:
                    self.assertIn(f'id="{link.fragment}"', target.read_text("utf-8"))

    def test_previous_legacy_export_upgrade_and_unrelated_title(self):
        first, middle, last = "2026-12-18", "2026-12-19", "2026-12-20"
        for day, key, work in [(first, "one", "same"), (middle, "other", "different"), (last, "two", "same")]:
            row = test_publication.entry(key, work)
            row["card"].update(original_title="Same title", version="v2" if key == "two" else "v1")
            self.publish(day, [row])
        # 旧版已有标记，但 HTML 没有定位锚点。
        name = offline._note_path("c-one")
        offline_store.write_issue(self.root, {name: "# 旧版总结", f"reports/{first}.html": "<!doctype html>旧版"})
        self.export(last)
        self.assertIn("../" + name, self.report(last))
        self.assertIn("# 旧版总结", self.note("one"))
        self.assertNotIn("查看前文", self.note("other"))
        self.assertNotIn("查看前文", self.report(middle))
        self.assertGreater(self.export()["updated"], 0)
        self.assertNotIn("旧版总结", self.note("one"))
        tag = Path(name).parent.name
        self.assertIn(f'id="{tag}"', self.report(first))
        self.assertIn(f'href="{first}.html#{tag}"', self.report(last))
        self.assertIn(f"../../reports/{first}.html#{tag}", self.note("two"))
        self.assertEqual(self.export(last)["updated"], 0)
        self.assertEqual(self.export()["updated"], 0)
        (self.root / f"reports/{first}.html").write_text("手动修改", encoding="utf-8")
        self.export(last)
        self.assertNotIn("查看前文", self.report(last))
        self.assertNotIn("查看前文", self.note("two"))
        self.assertEqual(self.report(first), "手动修改")

    def test_private_links_queries_and_missing_previous_never_exported(self):
        day = "2026-12-20"
        item = test_publication.entry("one")
        item["card"].update(
            detail="见 http://127.0.0.1:7777/PRIVATE 或 PRIVATE@example.org。q=0.3 保持不变。",
            discovered_via=["定向 1 · HF Papers", "回查 · HF Papers", "https://example.org/PRIVATE",
                            "定向检索词 PRIVATE", "PRIVATE@example.org", "ResetNow", "Tibo Radar"],
            follow_up_to="PRIVATE", follow_up_day="2026-12-19", feedback={"favorite": "PRIVATE"})
        for n, url in enumerate(("https://example.org/page?access_token=PRIVATE",
                                 "https://example.org/page#%61pi_key=PRIVATE",
                                 "https://example.org/search?q=PRIVATE", "http://localhost/PRIVATE",
                                 "http://[::1]/PRIVATE", "https://PRIVATE@example.org/")):
            ref = dict(item["evidence"][0], evidence_id=f"private-{n}", url=url)
            item["evidence"].append(ref)
            item["card"]["evidence_ids"].append(ref["evidence_id"])
        issue = dict(day=day, revision=1, cards=[item["card"]], evidence=item["evidence"], coverage=[])
        reading.install_issues(self.root, [issue], {})
        self.assertEqual(self.export(day)["warnings"], [day])
        for text in (self.report(day), self.note("one")):
            self.assertNotIn("PRIVATE", text)
            self.assertNotIn("查看前文", text)
            self.assertIn("HF Papers、ResetNow、Tibo Radar", text)
            self.assertIn("q=0.3", text)
            self.assertIn("https://example.org/one", text)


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
        paper = (self.root / offline._note_path("k-p")).read_text("utf-8")
        self.assertIn("[24 GB 显存](../espa/paper.pdf#page=1)", paper)
        self.assertIn("[192 GB 主机内存](../espa/paper.pdf#page=12)", paper)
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
