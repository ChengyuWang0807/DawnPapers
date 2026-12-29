"""用真实出刊和离线文件流程覆盖常见分支，不访问互联网或调用模型。"""

from datetime import timedelta
import json
from threading import Event
from unittest.mock import patch

from dawn_papers import artifacts, catalog, feedback, jobs, pipeline, publication, reading, store
from dawn_papers.evidence import verify as verify_original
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

    def test_selection_window_reserves_variety_without_a_per_category_minimum(self):
        briefs = [dict(work_id=f"b{n}", direction="AI 产品", kind="brief", material="product")
                  for n in range(10)]
        models = [dict(work_id=f"m{n}", direction="模型架构", kind="regular", material="model")
                  for n in range(24)]
        papers = [dict(work_id=f"p{n}", direction=d, kind="regular", material="paper")
                  for n, d in enumerate(("模型训练", "模型推理", "Agent", "具身智能"))]
        rows = pipeline._shortlist(briefs + models + models + papers, 20)
        self.assertEqual(len({r["work_id"] for r in rows}), 20)
        self.assertEqual([r for r in rows if r["material"] == "paper"], papers)
        self.assertEqual([r for r in rows if r["kind"] == "brief"], briefs[:4])
        self.assertEqual(pipeline._shortlist(briefs, 20), briefs)
        self.assertEqual(pipeline._shortlist(models, 20), models[:20])

    def test_older_reset_preview_does_not_return_after_a_later_post(self):
        notice = dict(batch(1, "旧消息", "product", "brief")[0], source_id="X",
                      event_at="2026-07-10T15:00:00+00:00", phase="预告")
        self.assertFalse(pipeline._eligible(notice, self.clock))
        self.assertTrue(pipeline._eligible(dict(notice, phase="已发券"), self.clock))
        self.assertTrue(pipeline._eligible(dict(notice, event_at="2026-07-11T23:30:00+00:00"), self.clock))

    def test_first_card_visible_before_second_verification_finishes(self):
        self.save(write_one_by_one=True)
        second, resume = Event(), Event()

        def hold(row, folder, **kwargs):
            if self.verify.call_count == 2:
                second.set()
                if not resume.wait(10):
                    raise TimeoutError
            return verify(row, folder)

        self.verify.side_effect = hold
        self.fetcher.return_value = (batch(2), [report()])
        with patch.object(self.manager, "export", wraps=self.manager.export) as export:
            job = self.manager.submit(self.request(), batch=2)
            try:
                self.assertTrue(second.wait(10))
                live = self.manager.status(self.epoch, job["job_id"])
                self.assertEqual((live["status"], live["saved"]), ("running", 1))
                issue = self.issue()
                self.assertEqual(live["published_revision"], issue["revision"])
                self.assertEqual([c["card_id"] for c in issue["cards"]], [live["first_new_card_id"]])
                self.assertTrue(issue["cards"][0]["detail"])
                self.assertEqual(self.model.call_count, 2)  # 一次精排、一次写卡。
            finally:
                resume.set()
                self.wait_unlock()
            export.assert_called_once()
        final = self.manager.status(self.epoch, job["job_id"])
        self.assertEqual((final["status"], final["saved"]), ("done", 2))
        self.assertEqual(final["published_revision"], live["published_revision"] + 1)
        self.assertEqual(self.model.call_count, 3)

    def test_cancel_after_first_card_exports_only_committed_content(self):
        self.save(write_one_by_one=True)
        def stop_on_second(row, folder, **kwargs):
            if self.verify.call_count == 2:
                with self.manager.library(self.epoch) as (db, _, _):
                    key = jobs._load(db)["job_id"]
                self.control(key, op="cancel")
            return verify(row, folder)

        self.verify.side_effect = stop_on_second
        result = self.generate(batch(10))
        self.assertEqual((result["status"], result["saved"]), ("cancelled", 1))
        self.assertEqual(result["published_revision"], self.issue()["revision"])
        self.assertEqual(len(self.issue()["cards"]), 1)
        self.assertEqual(len(list(self.folder.rglob("summary.md"))), 1)

    def test_hidden_draft_still_writes_in_batches_without_public_revision(self):
        self.save(write_one_by_one=True)
        self.fetcher.return_value = (batch(3), [report()])
        tomorrow = (self.clock.date() + timedelta(days=1)).isoformat()
        with patch.object(self.manager, "_eligible"), patch.object(self.manager, "export") as export:
            draft = self.manager.submit(dict(self.request(), day=tomorrow), batch=3, draft=True,
                                        automatic_key="mock-evening", wait=True)
            export.assert_not_called()
        self.assertEqual((draft["status"], draft["saved"]), ("done", 3))
        self.assertNotIn("published_revision", draft)
        self.assertEqual(self.model.call_count, 2)
        self.assertFalse(self.manager.bootstrap()["issue_days"])

    def test_one_write_per_original_source_even_when_selection_interleaves(self):
        calls = []
        ranked = []

        def interleaved(prompt, schema, **kw):
            result, usage = model(prompt, schema)
            data = json.loads(prompt.splitlines()[-1])
            if "target" in data:
                source = {c["event_id"]: c["source_id"] for c in data["candidates"]}
                papers = [s for s in result["selected"] if source[s["event_id"]] == "arXiv"]
                others = [s for s in result["selected"] if source[s["event_id"]] != "arXiv"]
                result["selected"] = [s for pair in zip(papers, others) for s in pair] + papers[4:]
                ranked.extend(s["event_id"] for s in result["selected"])
            else:
                calls.append([c["source_id"] for c in data["candidates"]])
                if len(calls) == 2:
                    current = self.issue()["cards"]
                    self.assertEqual(len(current), 6)
                    self.assertTrue(all(c["unread"] for c in current))
            return result, usage

        self.model.side_effect = interleaved
        papers = batch(6, "论文", "paper")
        papers[0]["discovered_via"] = ["甲榜单", "乙榜单"]
        job = self.generate(papers + [dict(c, source_id="GitHub Releases") for c in batch(4, "发布")])
        self.assertEqual(calls, [["arXiv"] * 6, ["GitHub Releases"] * 4])
        self.assertEqual((job["status"], job["saved"], job["published_revision"]), ("done", 10, 2))
        self.assertEqual((job["usage"]["write_calls"], self.model.call_count), (2, 3))
        self.assertEqual([c["event_ids"][0] for c in self.issue()["cards"]], ranked)
        self.assertNotIn("resume_order", job)

    def test_source_retry_keeps_completed_group_without_reselecting(self):
        calls = []
        ranked = []

        def fail_second_source(prompt, schema, **kw):
            data = json.loads(prompt.splitlines()[-1])
            if "target" in data:
                result, usage = model(prompt, schema)
                by_source = {c["event_id"]: c["source_id"] for c in data["candidates"]}
                result["selected"].sort(key=lambda c: by_source[c["event_id"]] != "乙")
                result["selected"].insert(1, result["selected"].pop())
                ranked.extend(s["event_id"] for s in result["selected"])
                return result, usage
            calls.append([c["event_id"] for c in data["candidates"]])
            if len(calls) == 2:
                raise TimeoutError
            return model(prompt, schema)

        self.model.side_effect = fail_second_source
        result = self.generate(batch(6, "甲") + [dict(c, source_id="乙") for c in batch(4, "乙")])
        first = {c["card_id"] for c in self.issue()["cards"]}
        self.assertEqual((result["status"], len(first)), ("failed", len(calls[0])))
        self.assertEqual(result["usage"]["write_calls"], 2)
        resumed = self.control(result["job_id"])
        self.assertEqual((resumed["status"], resumed["saved"]), ("done", 10))
        self.assertEqual((resumed["usage"]["write_calls"], self.model.call_count), (3, 4))
        self.assertEqual(calls[1], calls[2])
        self.assertTrue(first.issubset(c["card_id"] for c in self.issue()["cards"]))
        self.assertEqual([c["event_ids"][0] for c in self.issue()["cards"]], ranked)
        self.assertNotIn("resume_order", result)

    def test_older_library_defaults_to_source_groups_without_writing_until_save(self):
        with store.open_library(self.folder, writable=True) as (db, lib):
            settings, revisions = dict(lib.settings), dict(lib.field_revisions)
            del settings["write_one_by_one"], revisions["write_one_by_one"]
            old = (json.dumps(settings), json.dumps(revisions))
            db.execute("UPDATE library SET settings=?, revisions=?", old)
        self.assertFalse(store.inspect_library(self.folder).settings["write_one_by_one"])
        with store.open_library(self.folder) as (db, _):
            self.assertEqual(tuple(db.execute("SELECT settings,revisions FROM library").fetchone()), old)
        self.save(write_one_by_one=True)
        self.assertEqual(store.inspect_library(self.folder).settings, dict(settings, write_one_by_one=True))
        job = self.generate(batch(10))
        self.assertEqual((job["usage"]["write_calls"], self.model.call_count), (10, 11))

    def test_fifty_initial_and_fifty_more_in_one_issue(self):
        self.save(initial_limit=50, append_count=50)
        first = self.generate(batch(100))
        self.assertEqual((first["target"], first["saved"], first["status"]), (50, 50, "done"))
        self.assertEqual(first["usage"]["write_calls"], 1)
        self.assertEqual(self.model.call_args.kwargs["timeout"], 180 + 47 * 30)
        original = [c["card_id"] for c in self.issue()["cards"]]
        more = self.append()
        self.assertEqual((more["target"], more["saved"], more["status"]), (50, 50, "done"))
        self.assertEqual((first["published_revision"], more["published_revision"]), (1, 2))
        self.assertEqual(self.model.call_count, 4)  # 两次精排，两次同源写作。
        ids = [c["card_id"] for c in self.issue()["cards"]]
        self.assertEqual(ids[:50], original)
        self.assertEqual(len(set(ids)), 100)
        self.assertEqual(len(list(self.folder.rglob("summary.md"))), 100)
        self.assertEqual(self.fetcher.call_count, 1)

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
        self.assertEqual(job["failure_stage"], "collect")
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

    def test_pending_product_leads_use_newest_index_dates_before_truncation(self):
        candidates = [artifacts.identify(dict(row, source_id="X", listed_day=f"2026-06-{n:02d}"))
                      for n, row in enumerate(batch(27, "线索", "product", "brief"), 1)]
        with store.open_library(self.folder, writable=True) as (db, _):
            publication.remember(db, self.day, candidates, [])
        info = self.service.read(catalog.sources, self.day, self.epoch, allow_empty=True)
        self.assertEqual(len(info["leads"]), 24)
        self.assertEqual(info["leads"][0]["listed_day"], "2026-06-27")
        self.assertEqual(info["leads"][-1]["listed_day"], "2026-06-04")
        self.assertEqual(info["leads"][0]["phase"], "原文待核")
        self.assertEqual(info["leads"][0]["product"], "示例助手")

    def test_check_updates_does_not_reset_append_or_fill_again(self):
        self.generate(batch(18))
        self.append()
        self.fetcher.return_value = (batch(8, "新进展"), [report()])
        revision = self.issue()["revision"]
        updated = self.manager.submit(self.request("check", revision=revision), wait=True)
        self.assertEqual(updated["target"], 0)
        self.assertIn("已检查今日日报", updated["reason"])
        self.assertNotIn("published_revision", updated)
        self.assertEqual(len(self.issue()["cards"]), 15)

    def test_failed_write_does_not_mark_checked_items_as_rejected(self):
        self.save(write_one_by_one=True)
        written_batches = []
        def small(prompt, schema, **kw):
            data = json.loads(prompt.splitlines()[-1])
            if "target" not in data:
                written_batches.append(len(data["candidates"]))
                if len(written_batches) == 2:
                    raise TimeoutError
            return model(prompt, schema)
        self.model.side_effect = small
        result = self.generate(batch(13, material="paper"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual((result["stage"], result["failure_stage"]), ("未全部完成", "write"))
        self.assertEqual(result["saved"], written_batches[0])
        self.assertEqual(written_batches, [1, 1])
        self.assertEqual(result["published_revision"], self.issue()["revision"])
        self.assertTrue(any("超时" in w for w in result["warnings"]))
        self.assertFalse(any("未通过核验" in w for w in result["warnings"]))
        earlier = self.issue()["cards"]
        self.assertNotIn("resume_items", result)
        self.model.side_effect = model
        self.model.reset_mock()
        self.fetcher.reset_mock()
        saved = self.control(result["job_id"])
        self.fetcher.assert_not_called()
        self.assertTrue(all("target" not in json.loads(c.args[0].splitlines()[-1])
                            for c in self.model.call_args_list))
        self.assertNotIn("failure_stage", saved)
        self.assertEqual((saved["saved"], saved["pdf_count"]), (10, 10))
        self.assertEqual(saved["published_revision"], result["published_revision"] + 9)
        self.assertEqual(self.model.call_count, 9)
        self.assertEqual(len(self.issue()["cards"]), 10)
        self.assertEqual(self.issue()["cards"][:len(earlier)], earlier)

    def test_unverified_batch_is_skipped_without_losing_valid_candidates(self):
        self.save(write_one_by_one=True)
        rejected = []
        def first_bad(prompt, schema, **kwargs):
            result, usage = model(prompt, schema)
            if "cards" in result and not rejected:
                for c in result["cards"]:
                    rejected.extend(c["event_ids"])
                    c["evidence_ids"] = ["invented"]
            return result, usage
        self.model.side_effect = first_bad
        result = self.generate(batch(30))
        self.assertEqual((result["status"], result["saved"]), ("done", 10))
        self.assertTrue(rejected)
        self.assertNotIn("failure_stage", result)
        self.assertTrue(any("输出不合格" in text for text in result["warnings"]))
        for card in self.issue()["cards"]:
            self.assertNotIn(card["event_ids"][0], rejected)

    def test_rejected_cards_with_source_outage_report_write(self):
        self.fetcher.return_value = (batch(3), [report("failed")])
        with patch.object(pipeline.ai, "write_cards", return_value={"cards": []}):
            result = self.manager.submit(self.request(), wait=True)
        self.assertEqual((result["status"], result["failure_stage"]), ("failed", "write"))

    def test_interrupted_verification_keeps_next_batch_without_reselection(self):
        self.save(write_one_by_one=True)
        calls = []
        def interrupt(row, folder, **options):
            calls.append(row["event_id"])
            if len(calls) == 4:
                raise jobs.Stopped
            return verify(row, folder)
        self.verify.side_effect = interrupt
        partial = self.generate(batch(13, material="paper"))
        self.assertEqual((partial["status"], partial["saved"]), ("cancelled", 3))
        self.fetcher.reset_mock()
        self.model.reset_mock()
        self.verify.side_effect = verify
        finished = self.control(partial["job_id"])
        self.assertEqual((finished["status"], finished["saved"]), ("done", 10))
        self.fetcher.assert_not_called()
        self.assertTrue(all("target" not in json.loads(call.args[0].splitlines()[-1])
                            for call in self.model.call_args_list))
        self.assertEqual(len(self.issue()["cards"]), 10)

    def test_settings_change_on_retry_filters_previous_choices(self):
        def interrupted(prompt, schema, **kw):
            if "target" in json.loads(prompt.splitlines()[-1]):
                return model(prompt, schema)
            raise TimeoutError

        self.model.side_effect = interrupted
        result = self.generate(batch(12))
        self.assertEqual(result["status"], "failed")
        self.save(research_preference="不看 Agent")
        self.fetcher.return_value = ([], [report()])
        self.model.side_effect = model
        updated = self.control(result["job_id"])
        self.assertEqual(updated["saved"], 0)
        self.assertFalse(self.manager.bootstrap()["issue_days"])

    def test_no_model_no_empty_issue_no_fake_result(self):
        self.model.side_effect = FileNotFoundError
        result = self.generate(batch(22))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["saved"], 0)
        self.assertEqual(result["failure_stage"], "select")
        self.assertTrue(any("找不到 Codex CLI" in w for w in result["warnings"]))
        self.assertNotIn("登录", result["reason"])
        self.assertFalse(self.manager.bootstrap()["issue_days"])
        self.assertFalse((self.folder / "reports").exists())

    def test_explicit_reset_request_checks_only_matched_posts_with_separate_count(self):
        self.generate(batch(12))
        self.save(directions=[])
        rows = []
        for n, (product, handle) in enumerate([("Antigravity", "_mohansolo"), ("Codex", "thsottiaux"),
                                                ("Codex", "thsottiaux")]):
            key = str(1900000000000000000 + n)
            rows.append(dict(batch(1, "公告", "product", "brief")[0], source_id="X", product=product,
                             publisher=handle, original_title="额度重置线索", external_id=key,
                             url=f"https://x.com/{handle}/status/{key}"))
        self.fetcher.return_value = (rows + batch(2, "重置"), [report()])
        self.verify.reset_mock()

        def verified(row, folder, **options):
            row.update(original_title="We will reset Codex usage tomorrow.", excerpt="Codex reset tomorrow.")
            return verify(row, folder)
        self.verify.side_effect = verified
        result = self.append(count=1, topic="Codex 额度重置")
        self.assertEqual((result["status"], result["target"], result["saved"], result["briefs"]),
                         ("done", 0, 0, 1))
        self.assertEqual(self.fetcher.call_args.kwargs["queries"], ["Codex 额度重置"])
        self.assertEqual(self.verify.call_count, 2)
        self.assertTrue(all(call.args[0]["product"] == "Codex" for call in self.verify.call_args_list))
        self.assertEqual(len(self.issue()["cards"]), 11)
        self.assertEqual(self.issue()["cards"][-1]["kind"], "brief")
        self.assertEqual(self.manager.bootstrap()["settings"]["directions"], [])

    def test_resetting_original_passes_the_same_topic_filter_as_discovery(self):
        self.generate(batch(10))
        self.save(directions=[])
        row = dict(batch(1, "预告", "product", "brief")[0], source_id="X", product="Antigravity",
                   publisher="_mohansolo", original_title="Resetting Gemini quota for everyone!",
                   external_id="1900000000000000000", url="https://x.com/_mohansolo/status/1900000000000000000")
        self.fetcher.return_value = ([row], [report()])
        result = self.append(topic="Antigravity 额度重置")
        self.assertEqual((result["saved"], result["briefs"]), (0, 1))

    def test_no_reset_leads_never_falls_back_to_unrelated_search_or_model(self):
        self.generate(batch(10))
        self.model.reset_mock()
        self.fetcher.reset_mock()
        self.fetcher.return_value = ([], [report()])
        result = self.append(topic="Gemini额度重置")
        self.model.assert_not_called()
        self.assertEqual(self.fetcher.call_count, 1)
        self.assertEqual(result["saved"] + result["briefs"], 0)
        self.assertIn("已查渠道中未发现", result["reason"])
        self.assertEqual(len(self.issue()["cards"]), 10)

    def test_reset_channel_gaps_are_not_absence_of_announcements(self):
        self.generate(batch(10))
        self.model.reset_mock()
        first = report("failed")
        span = ["2026-07-12T07:00:00+08:00", "2026-07-12T08:00:00+08:00"]
        second = dict(first, requested=span, gaps=[span])
        self.fetcher.return_value = ([], [first, second])
        result = self.append(topic="Gemini额度重置")
        self.assertEqual((result["status"], result["failure_stage"]), ("failed", "collect"))
        self.assertIn("暂时无法核实", result["reason"])
        self.assertIn("本次有 1 个渠道未查完，详情见来源进度。", result["warnings"])
        self.fetcher.return_value = ([], [dict(first, status="partial"), dict(report(), channel="其他")])
        retry = self.control(result["job_id"])
        self.assertIn("暂时无法核实", retry["reason"])
        self.assertEqual(retry["status"], "done")
        self.model.assert_not_called()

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
        self.assertEqual(result["failure_stage"], "verify")
        self.assertFalse(list(self.folder.rglob("*.pdf")))

    def test_bad_candidate_does_not_poison_the_batch(self):
        rows = batch(10)
        rows.append(dict(rows[0], url="file:///private/path"))
        rows.append(dict(rows[0], discovered_via=["B"]))
        old = dict(rows[1], external_id="history", event_at="2010-03-02T11:11:00+08:00")
        valid, n = artifacts.prepare(rows + [old], self.clock)
        self.assertEqual((len(valid), n), (10, 1))
        self.assertIn("B", valid[0]["discovered_via"])

    def test_unknown_paper_locks_real_version_and_all_links(self):
        self.save(initial_limit=1)
        item = dict(batch(1, "原稿", "paper")[0], version=None)
        provisional = artifacts.identify(item)["event_id"]
        revised = artifacts.identify(dict(item, version="v2"))["event_id"]

        def lock_revision(row, folder, **options):
            refs, files = verify(row, folder)
            row["version"] = refs[0]["version"] = "v2"
            refs[0]["url"] = row["url"] = row["url"] + "v2"
            return refs, files

        self.verify.side_effect = lock_revision
        result = self.generate([item])
        self.assertEqual((result["status"], result["saved"]), ("done", 1))
        issue = self.issue()
        self.assertNotEqual(provisional, revised)
        self.assertEqual(issue["cards"][0]["event_ids"], [revised])
        self.assertEqual(issue["cards"][0]["version"], "v2")
        for ref in issue["evidence"]:
            for field in ("event_id", "evidence_id", "asset_id", "preview_id"):
                self.assertIn(revised, ref[field])
            self.assertEqual(ref["version"], "v2")
        with store.open_library(self.folder) as (db, _):
            self.assertFalse(publication.pool(db, self.day))
        self.assertEqual(len(list(self.folder.rglob("*.pdf"))), 1)
        # 版本明确或榜单再次出现同一论文，不重发，也不另存第二份原文。
        self.clock += timedelta(days=1)
        self.day = self.clock.date().isoformat()
        self.fetcher.return_value = ([item, dict(item, version="v2")], [report()])
        new = self.manager.submit(self.request("today"), wait=True)
        self.assertEqual(new["saved"], 0)
        self.assertEqual(len(list(self.folder.rglob("*.pdf"))), 1)

    def test_relisted_paper_checks_version_before_downloading_again(self):
        from test_evidence_live import sample_pdf

        self.save(initial_limit=1)
        # 让真实的 arXiv 版本解析、下载和渲染路径读取固定响应。
        self.verify.side_effect = verify_original
        paper = dict(batch(1, material="paper")[0], original_title="Synthetic Study",
                     external_id="2401.12345", url="https://arxiv.org/abs/2401.12345", version=None)

        def version(number):
            return (f'<meta property="og:url" content="{paper["url"]}v{number}">'
                    '<meta name="citation_title" content="Synthetic Study">'
                    '<strong>[v1]</strong> Sat, 11 Jul 2026 12:30:00 UTC '
                    + ('<strong>[v2]</strong> Sun, 12 Jul 2026 23:30:00 UTC' if number == 2 else '')).encode()

        with patch.object(pipeline.evidence.net, "get") as get:
            get.side_effect = [version(1), sample_pdf("v1")]
            self.assertEqual(self.generate([paper])["saved"], 1)
            self.assertEqual(get.call_count, 2)
            first = self.issue()["cards"][0]["card_id"]
            self.clock += timedelta(days=1)
            self.day = self.clock.date().isoformat()
            get.reset_mock()
            get.side_effect = [version(1), sample_pdf("v1")]
            # 当日仍上榜。定向补查返回空，不额外造一条新的无版本候选。
            self.fetcher.side_effect = lambda **kw: ([] if kw["queries"] else [paper], [report()])
            repeated = self.manager.submit(self.request("same"), wait=True)
            self.assertEqual(repeated["saved"], 0)
            self.assertEqual(get.call_count, 1)
            self.assertFalse(repeated["warnings"])
            with store.open_library(self.folder) as (db, _):
                self.assertFalse(publication.pool(db, self.day))
            get.reset_mock()
            get.side_effect = [version(2), sample_pdf("v2", pages=[
                ["Synthetic Study", "Abstract", "We compare a revised benchmark and new baseline. " * 4,
                 "arXiv:2401.12345v2"]])]
            updated = self.manager.submit(self.request("update"), wait=True)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(updated["saved"], 1)
            card = self.issue()["cards"][0]
            self.assertEqual((card["version"], card["follow_up_to"]), ("v2", first))
            self.assertEqual(len(list(self.folder.rglob("*.pdf"))), 2)

    def test_prior_release_skipped_before_prompt_and_newer_links_back(self):
        self.save(initial_limit=1)
        first = dict(batch(1)[0], material="release", version="2.2.0")
        self.assertEqual(self.generate([first])["saved"], 1)
        card = self.issue()["cards"][0]
        self.clock += timedelta(days=1)
        previous, self.day = self.day, self.clock.date().isoformat()
        self.fetcher.return_value = ([
            dict(first, version="2.1.0", event_at="2026-07-11T00:00:00Z", original_title="Agent 旧版"),
            dict(first, version="2.3.0", event_at="2026-07-12T23:00:00Z", original_title="Agent 新版"),
        ], [report()])

        def changed(row, folder, **options):
            refs, files = verify(row, folder)
            refs[0]["excerpt"] = "新增跨任务检索。"
            return refs, files

        self.verify.side_effect = changed
        self.model.reset_mock()
        result = self.manager.submit(self.request("tomorrow"), wait=True)
        self.assertEqual(result["saved"], 1)
        self.assertNotIn("旧版", self.model.call_args_list[0].args[0])
        card2 = self.issue()["cards"][0]
        self.assertEqual(card2["follow_up_to"], card["card_id"])
        self.assertEqual(card2["follow_up_day"], previous)

    def test_local_alias_from_chinese_request_including_papers_only(self):
        self.save(directions=[])
        title = "Retrieval Augmented Generation"
        paper = dict(batch(1, material="paper")[0], original_title=title)
        blog = dict(batch(1)[0], original_title=title)
        self.fetcher.return_value = ([blog, paper], [report()])
        result = self.manager.submit(self.request("topic", "append"), topic="查一下检索增强生成论文",
                                     batch=1, wait=True)
        self.assertEqual(result["saved"], 1)
        self.assertEqual(self.issue()["cards"][0]["source_id"], "arXiv")
        self.assertTrue(self.fetcher.call_args.kwargs["paper_only"])
        self.assertEqual(self.fetcher.call_args.kwargs["queries"],
                         ["检索增强生成", "retrieval augmented generation"])

    def test_optional_paper_topic_matches_third_english_alias(self):
        self.save(directions=[])
        paper = dict(batch(1, material="paper")[0], original_title="Neural ad ranking")
        self.fetcher.return_value = ([paper], [report()])
        result = self.manager.submit(self.request("topic", "append"), topic="搜广推论文",
                                     batch=1, wait=True)
        self.assertEqual(result["saved"], 1)
        self.assertEqual(self.issue()["cards"][0]["source_id"], "arXiv")
        self.assertLessEqual(len(self.fetcher.call_args.kwargs["queries"]), 3)

    def test_two_valid_alternates_published_individually_without_reselection(self):
        self.save(initial_limit=2, write_one_by_one=True)

        def select(prompt, schema, **options):
            result, usage = model(prompt, schema)
            if "selected" in result:
                data = json.loads(next(s for s in prompt.splitlines() if s.startswith('{"')))
                keys = [x["event_id"] for x in data["candidates"]]
                result["alternates"] = keys[2:4]
            return result, usage

        self.model.side_effect = select
        def two_good(row, folder, **options):
            if self.verify.call_count < 3:
                raise ValueError("无原文")
            return verify(row, folder)
        self.verify.side_effect = two_good
        result = self.generate(batch(4))
        self.assertEqual(result["saved"], 2)
        self.assertEqual(result["published_revision"], 2)
        self.assertEqual(self.model.call_count, 3)

    def test_old_paper_requires_a_new_verified_revision(self):
        self.save(initial_limit=1)
        recent = (self.clock - timedelta(hours=3)).isoformat()
        old = (self.clock - timedelta(days=65)).isoformat()
        paper = dict(batch(1, material="paper")[0], event_at=None, published_at=old,
                     listed_at=recent, version=None)
        for version in ("v1", "v2"):
            def revision(row, folder, **options):
                refs, files = verify(row, folder)
                row["version"] = refs[0]["version"] = version
                row["event_at"] = recent if version == "v2" else old
                return refs, files
            self.verify.side_effect = revision
            self.fetcher.return_value = ([paper], [report()])
            result = self.manager.submit(self.request("paper-" + version), wait=True)
            self.assertEqual(result["saved"], int(version == "v2"))
        self.assertEqual(self.issue()["cards"][0]["version"], "v2")

    def test_save_exception_and_retry_clear_old_failure_stage(self):
        with patch.object(publication, "publish", side_effect=RuntimeError("详情不外传")):
            failed = self.generate(batch(10))
        self.assertEqual(failed["failure_stage"], "save")

        before_retry = []
        def check_retry(task):
            before_retry.append("failure_stage" in task.job)
            return pipeline.generate(task)

        self.manager.worker = check_retry
        with patch.object(publication, "snapshot", side_effect=RuntimeError):
            retried = self.control(failed["job_id"])
        self.assertEqual(before_retry, [False])
        self.assertEqual(retried["failure_stage"], "library")

    def test_retry_after_commit_before_export_has_no_extra_model_or_fetch(self):
        self.save(initial_limit=1)
        self.generate(batch(10))
        path = self.folder / "reports" / (self.day + ".html")
        old = path.read_bytes()
        with patch.object(self.manager, "export", side_effect=RuntimeError("意外中断")):
            failed = self.append(count=2)
        self.assertEqual((failed["status"], failed["saved"]), ("failed", 2))
        self.assertEqual(failed["failure_stage"], "export")
        self.assertEqual(path.read_bytes(), old)
        calls = (self.model.call_count, self.fetcher.call_count)
        result = self.control(failed["job_id"])
        self.assertEqual((result["status"], result["saved"]), ("done", 2))
        self.assertEqual((self.model.call_count, self.fetcher.call_count), calls)
        self.assertEqual(len(list(self.folder.rglob("summary.md"))), 3)
        self.assertEqual(path.read_text("utf-8").count("<article "), 3)

    def test_first_scan_and_weekly_recheck_keep_partial_window(self):
        self.save(initial_limit=1)
        self.fetcher.return_value = (batch(7), [dict(report(), channel="HF Papers 日榜")])
        with patch.object(pipeline.collect, "backfill", return_value=([], [
                dict(report("partial"), channel="回查 · HF Papers 月榜")])) as check:
            for n in (0, 1, 6, 7):
                self.clock = self.clock.replace(day=12 + n)
                self.day = self.clock.date().isoformat()
                result = self.manager.submit(self.request(f"run{n}"), wait=True)
                self.assertEqual(result["saved"], 1)
                with store.open_library(self.folder) as (db, _):
                    self.assertNotIn("回查 · HF Papers 月榜", publication.snapshot(db, self.day)["cursors"])
            self.assertEqual(check.call_count, 2)
