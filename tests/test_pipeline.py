"""用真实出刊和离线文件流程覆盖常见分支，不访问互联网或调用模型。"""

from datetime import timedelta
import json
from unittest.mock import patch

from dawn_papers import artifacts, catalog, feedback, jobs, pipeline, publication, reading, store
from test_jobs import TempLibrary


def batch(n, prefix="普通", material="blog", kind="regular"):
    return [dict(material=material, source_id="arXiv" if material == "paper" else "示例",
                 external_id=f"{prefix}{i}", original_title=f"Agent harness {prefix}{i}",
                 kind=kind, url=f"https://example.org/{prefix}/{i}", product="示例助手",
                 excerpt="支持独立记忆模块。", publisher="示例公司", verification="pending",
                 discovered_via=["测试来源"], event_at="2026-07-12T01:00:00+08:00",
                 version="v1" if material == "paper" else None) for i in range(n)]


def report(status="complete"):
    span = ["2026-07-11T00:00:00+08:00", "2026-07-12T07:00:00+08:00"]
    return dict(channel="测试来源", count=10, status=status, requested=span, gaps=[],
                covered=span if status == "complete" else None, source_id="示例")


def verify(row, folder, **kwargs):
    key = row["event_id"]
    ref = dict(event_id=key, evidence_id="ref-" + key, url=row["url"], excerpt="独立记忆模块。",
               source_id=row["source_id"])
    if row["kind"] == "brief":
        row["phase"] = "预告"
    if row["material"] != "paper":
        return [ref], {}
    ref.update(page=3, preview_id="preview-" + key, asset_id="pdf-" + key, version="v1")
    (folder / "paper.pdf").write_bytes(b"%PDF-1.7\nexample")
    (folder / "image.png").write_bytes(b"\x89PNG\r\n\x1a\nexample")
    return [ref], {ref["asset_id"]: "paper.pdf", ref["preview_id"]: "image.png"}


def model(prompt, schema, **kwargs):
    data = json.loads(next(s for s in prompt.splitlines() if s.startswith('{"')))
    result = {}
    if "target" in data:
        selected, count, briefs = [], 0, 0
        for c in data["candidates"]:
            brief = c["kind"] == "brief"
            if (brief and briefs == 3) or (not brief and count >= data["target"]):
                continue
            count += int(not brief)
            briefs += int(brief)
            selected.append(dict(event_id=c["event_id"], direction=c["direction"], reason="有验证"))
        result.update(outcome="selected" if selected else "no_match", selected=selected, alternates=[],
                      reason="可用信息不足", queries=[] if count >= data["target"] else ["Agent"])
    else:
        result["cards"] = [
            dict(event_ids=[row["event_id"]], direction=row["direction"], title="智能体的新记忆方式",
                 summary="预告示例助手即将测试。", detail="用独立模块管理记忆，适用范围还需确认。",
                 tags=["记忆"], claims=[], evidence_ids=[row["evidence"][0]["evidence_id"]])
            for row in data["candidates"]]
    return result, {"input_tokens": 25, "output_tokens": 5}


class PipelineTests(TempLibrary):
    def setUp(self):
        super().setUp()
        self.manager.worker = None
        self.fetcher = self.enterContext(patch.object(pipeline.collect, "fetch", return_value=([], [])))
        self.verify = self.enterContext(patch.object(pipeline.evidence, "verify", side_effect=verify))
        self.model = self.enterContext(patch.object(pipeline.ai.ai_cli, "run", side_effect=model))

    def generate(self, rows):
        self.fetcher.return_value = (rows, [report()])
        return self.manager.submit(self.request(), wait=True)

    def issue(self):
        return self.service.issue(self.day, self.epoch)

    def append(self, name="more", count=None, topic=""):
        return self.manager.submit(self.request(name, "append", self.issue()["revision"]),
                                   topic=topic, batch=count, wait=True)

    def test_no_regular_cap_append_twice_without_rescan(self):
        self.assertEqual(self.generate(batch(40))["saved"], 10)
        first_ids = [c["card_id"] for c in self.issue()["cards"]]
        self.service.write("feedback", dict(library_epoch=self.epoch, favorite=True,
                                            operation_id="mark", field_revisions={"favorite": 0}), first_ids[0])
        self.assertEqual(self.append()["saved"], 5)
        self.assertEqual(self.append("again")["saved"], 5)
        issue = self.issue()
        self.assertEqual(len(issue["cards"]), 20)
        self.assertEqual([c["card_id"] for c in issue["cards"][:10]], first_ids)
        self.assertTrue(issue["feedback"][first_ids[0]]["favorite"])
        self.assertEqual(self.fetcher.call_count, 1)
        self.assertEqual(len(list(self.folder.rglob("summary.md"))), 20)
        html = (self.folder / "reports" / (self.day + ".html")).read_text("utf-8")
        self.assertNotIn("favorite", html)
        self.assertIn("智能体的新记忆方式", html)

    def test_two_local_then_three_targeted_then_zero_local(self):
        self.generate(batch(12))
        self.fetcher.return_value = (batch(3, "补充"), [report()])
        r = self.append()
        self.assertEqual((r["saved"], r["status"]), (5, "done"))
        self.assertEqual(self.fetcher.call_args.kwargs["queries"], ["Agent"])
        self.fetcher.return_value = (batch(5, "再补"), [report()])
        self.assertEqual(self.append("empty")["saved"], 5)
        self.assertEqual(self.fetcher.call_count, 3)
        self.assertTrue(self.fetcher.call_args.kwargs["queries"])
        self.assertEqual(len(self.issue()["cards"]), 20)

    def test_partial_failure_keeps_local_two_and_only_retries_three(self):
        self.generate(batch(12))
        self.fetcher.return_value = ([], [report("failed")])
        job = self.append()
        self.assertEqual((job["saved"], job["target"], job["status"]), (2, 5, "failed"))
        self.fetcher.return_value = (batch(9, "补充"), [report()])
        result = self.control(job["job_id"])
        self.assertEqual((result["saved"], result["target"], result["status"]), (5, 5, "done"))
        self.assertEqual(len(self.issue()["cards"]), 15)

    def test_count_separates_product_and_local_pdf(self):
        job = self.generate(batch(12, material="paper") + batch(5, "公告", "product", "brief"))
        self.assertEqual((job["saved"], job["briefs"], job["pdf_count"]), (10, 3, 10))
        self.assertEqual(len(self.issue()["cards"]), 13)
        report_path = self.folder / "reports" / f"{self.day}.html"
        self.assertIn("paper-", report_path.read_text("utf-8"))
        metadata = self.service.read(catalog.sources, self.day, self.epoch, allow_empty=True)
        self.assertEqual(sum(s["count"] for s in metadata["sources"]), 13)
        self.assertEqual(len(metadata["leads"]), 0)  # 本组公告原文全部可核验
        pending = artifacts.identify(dict(batch(1, "线索", "product", "brief")[0], source_id="X"))
        with store.open_library(self.folder, writable=True) as (db, _):
            publication.remember(db, self.day, [pending], [])
        directory = self.service.read(catalog.sources, self.day, self.epoch, allow_empty=True)
        self.assertEqual([c["phase"] for c in directory["leads"]], ["原文待核"])
        self.assertEqual(len(list(self.folder.rglob("*.pdf"))), 10)

    def test_check_updates_does_not_reset_append_or_fill_again(self):
        self.generate(batch(18))
        self.append()
        self.fetcher.return_value = (batch(8, "新进展"), [report()])
        revision = self.issue()["revision"]
        updated = self.manager.submit(self.request("check", revision=revision), wait=True)
        self.assertEqual(updated["target"], 0)
        self.assertEqual(len(self.issue()["cards"]), 15)

    def test_no_model_no_empty_issue_no_fake_result(self):
        self.model.side_effect = FileNotFoundError
        result = self.generate(batch(22))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["saved"], 0)
        self.assertFalse(self.manager.bootstrap()["issue_days"])
        self.assertFalse((self.folder / "reports").exists())

    def test_one_off_topic_crosses_switch_and_does_not_persist(self):
        self.generate(batch(12))
        self.save(directions=[], research_preference="平时关注智能体")
        result = self.append(count=1, topic="Agent")
        self.assertEqual((result["saved"], result["status"]), (1, "done"))
        settings = self.manager.bootstrap()["settings"]
        self.assertEqual(settings["directions"], [])
        self.assertEqual(settings["research_preference"], "平时关注智能体")

    def test_no_verified_source_no_publication(self):
        self.verify.side_effect = lambda *a, **kwargs: ([], {})
        result = self.generate(batch(3, material="paper"))
        self.assertFalse(self.manager.bootstrap()["issue_days"])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(list(self.folder.rglob("*.pdf")))

    def test_bad_candidate_does_not_poison_the_batch(self):
        rows = batch(10)
        rows.append(dict(rows[0], url="file:///private/path"))
        rows.append(dict(rows[0], discovered_via=["B"]))
        old = dict(rows[1], external_id="history", event_at="2010-03-02T11:11:00+08:00")
        valid, n = artifacts.prepare(rows + [old], self.clock)
        self.assertEqual((len(valid), n), (10, 1))
        self.assertIn("B", valid[0]["discovered_via"])
