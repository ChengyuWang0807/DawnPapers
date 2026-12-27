"""独立验收：临时资料库运行真实任务与出刊流程，采集、核验、模型全部用替身。"""

from datetime import timedelta
import json
from unittest.mock import patch

from dawn_papers import jobs, pipeline, service
from test_jobs import TempLibrary
from test_pipeline import batch, model, report, verify


class RecommendationFlowTests(TempLibrary):
    def setUp(self):
        super().setUp()
        self.manager.worker = None
        self.fetch = self.enterContext(patch.object(pipeline.collect, "fetch", return_value=([], [])))
        self.verify = self.enterContext(patch.object(pipeline.evidence, "verify", side_effect=verify))
        self.model = self.enterContext(patch.object(pipeline.ai.ai_cli, "run", side_effect=model))

    def generate(self, name="start"):
        return self.manager.submit(self.request(name), batch=1, wait=True)

    def prompts(self):
        return [json.loads(call.args[0].splitlines()[-1]) for call in self.model.call_args_list]

    def test_empty_pool_uses_one_targeted_scan_and_counts_usage(self):
        self.fetch.side_effect = [([], [report("empty")]), (batch(1), [report()])]
        job = self.generate()
        self.assertEqual((job["status"], job["saved"]), ("done", 1))
        self.assertEqual([c.kwargs["queries"] for c in self.fetch.call_args_list], [[], ["Agent"]])
        self.assertEqual([len(p["candidates"]) for p in self.prompts()], [0, 1, 1])
        self.assertEqual(job["usage"], {"input_tokens": 75, "output_tokens": 15})

    def test_previous_issue_not_selected_and_only_interest_reaches_model(self):
        self.fetch.return_value = (batch(1), [report()])
        self.assertEqual(self.generate()["saved"], 1)
        first = self.service.issue(self.day, self.epoch)["cards"][0]
        for field, value in (("favorite", True), ("interest", "interested")):
            self.service.write("feedback", dict(library_epoch=self.epoch, operation_id=field,
                                               field_revisions={field: 0}, **{field: value}), first["card_id"])
        self.clock += timedelta(days=1)
        self.day = self.clock.date().isoformat()
        self.fetch.return_value = (batch(2), [report()])
        self.model.reset_mock()
        self.assertEqual(self.generate("tomorrow")["saved"], 1)
        selection, writing = self.prompts()
        self.assertEqual(len(selection["candidates"]), 1)
        self.assertNotIn(selection["candidates"][0]["event_id"], first["event_ids"])
        self.assertEqual([row["interest"] for row in selection["feedback"]], ["interested"])
        self.assertNotIn("favorite", selection["feedback"][0])
        self.assertNotIn("feedback", writing)

    @staticmethod
    def with_alternates(prompt, schema, **kwargs):
        response, usage = model(prompt, schema, **kwargs)
        if "selected" in response:
            data = json.loads(prompt.splitlines()[-1])
            response["alternates"] = [c["event_id"] for c in data["candidates"][1:]]
        return response, usage

    def test_missing_original_promotes_alternate_without_writing_unverified_paper(self):
        self.fetch.return_value = (batch(1, material="paper") + batch(1, "替补"), [report()])
        self.model.side_effect = self.with_alternates
        self.verify.side_effect = lambda row, folder, **kw: (
            ([], {}) if row["material"] == "paper" else verify(row, folder, **kw))
        job = self.generate()
        self.assertEqual((job["status"], job["saved"], job["pdf_count"]), ("done", 1, 0))
        self.assertEqual([c["material"] for c in self.prompts()[-1]["candidates"]], ["blog"])
        self.assertEqual(self.fetch.call_count, 1)
        self.assertFalse(list(self.folder.rglob("*.pdf")))

    def test_cancel_during_writing_restart_reuses_evidence_only(self):
        def stop_before_return(prompt, schema, **kwargs):
            result = model(prompt, schema, **kwargs)
            if "cards" in result[0]:
                job = self.manager.status(self.epoch)["job"]
                self.control(job["job_id"], "cancel", "stop")
            return result

        self.fetch.return_value = (batch(1), [report()])
        self.model.side_effect = stop_before_return
        job = self.manager.submit(self.request("first", "append"), topic="Agent", batch=1, wait=True)
        self.assertEqual((job["status"], job["saved"]), ("cancelled", 0))
        self.assertFalse(self.manager.bootstrap()["issue_days"])
        self.manager = jobs.Jobs(self.service, clock=lambda: self.clock)
        self.model.side_effect = model
        retry = self.control(job["job_id"], request="resume")
        self.assertEqual((retry["status"], retry["saved"], retry["attempt"]), ("done", 1, 2))
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.verify.call_count, 1)
        self.assertEqual(len(self.service.issue(self.day, self.epoch)["cards"]), 1)
