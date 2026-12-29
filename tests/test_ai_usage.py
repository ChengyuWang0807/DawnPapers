"""用合成回报和临时资料库核对每次调用，禁止真实模型或采集。"""

from contextlib import contextmanager
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dawn_papers import ai, ai_cli, jobs, pipeline, run_stats
from test_ai_recommendation import candidate, context
from test_jobs import TempLibrary
from test_pipeline import batch, model, report, verify


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.job = {"usage": dict(calls=0, write_calls=0, missing_calls=0,
                                  total_tokens=0, select_tokens=0, write_tokens=0)}
        self.task = SimpleNamespace(job=self.job, update=self.job.update, warning=Mock())
        self.options = dict(progress=lambda _: None, cancelled=lambda: False)
        self.enterContext(patch.object(ai_cli, "find_codex", return_value="mock"))
        self.launch = self.enterContext(patch.object(ai_cli.subprocess, "Popen"))
        self.process = self.launch.return_value.__enter__.return_value
        self.process.returncode = 0
        self.communicate = self.enterContext(patch.object(ai_cli, "_communicate"))

    def test_total_only_timeout_and_partial_are_counted_per_call(self):
        pipeline._record(self.task, dict(usage=dict(input_tokens=100, output_tokens=20,
                         cached_input_tokens=60, reasoning_output_tokens=10, total_tokens=120)), "select")
        pipeline._record(self.task, dict(usage={"total_tokens": 30}), "write")
        self.communicate.side_effect = TimeoutError
        pipeline._record(self.task, ai.select([], context(), **self.options), "select")
        self.assertEqual(self.job["usage"], dict(calls=3, write_calls=1, missing_calls=1,
                         total_tokens=150, select_tokens=120, write_tokens=30,
                         select_reported=1, write_reported=1, input_tokens=100, output_tokens=20,
                         cached_input_tokens=60, reasoning_output_tokens=10))
        pipeline._record(self.task, dict(usage=dict(input_tokens=8, output_tokens=False,
                         total_tokens=-1, secret_tokens=99)), "write")
        pipeline._record(self.task, dict(usage=dict(input_tokens=4, total_tokens=12)), "select")
        usage = self.job["usage"]
        self.assertEqual((usage["total_tokens"], usage["missing_calls"]), (170, 2))
        self.assertEqual(usage["select_tokens"] + usage["write_tokens"], 170)
        self.assertNotIn("secret_tokens", usage)

    def test_zero_and_unreported_are_different(self):
        pipeline._record(self.task, {"usage": {}}, "write")
        pipeline._record(self.task, {"usage": {"total_tokens": 0}}, "select")
        usage = self.job["usage"]
        self.assertEqual((usage["calls"], usage["missing_calls"]), (2, 1))
        self.assertEqual((usage["select_reported"], usage["write_reported"]), (1, 0))

    def test_cache_preflight_failure_and_early_cancel_are_not_calls(self):
        cached = ai.write_cards([candidate("x", ready=True)], context(), **self.options)
        self.assertEqual(len(cached["cards"]), 1)
        pipeline._record(self.task, cached, "write")
        with patch.object(ai_cli, "find_codex", side_effect=FileNotFoundError):
            pipeline._record(self.task, ai.select([], context(), **self.options), "select")
        self.options["cancelled"] = lambda: True
        pipeline._record(self.task, ai.select([], context(), **self.options), "select")
        self.launch.assert_not_called()
        self.assertEqual(self.job["usage"]["calls"], 0)

    def test_completed_usage_survives_missing_body_or_failed_process(self):
        self.communicate.return_value = b'{"type":"turn.completed","usage":{"total_tokens":19,"secret":42}}'
        for status in (0, 1):
            self.process.returncode = status
            result = ai.select([], context(), **self.options)
            self.assertEqual(result["outcome"], "fallback")
            self.assertEqual(result["usage"], {"total_tokens": 19})
            pipeline._record(self.task, result, "select")
        self.assertEqual(self.job["usage"]["total_tokens"], 38)
        self.assertEqual(self.job["usage"]["missing_calls"], 0)

    def test_reconnect_counts_once_and_untrusted_stream_supplies_no_tokens(self):
        done = dict(type="turn.completed", usage={"total_tokens": 15})
        stream = [dict(type="turn.started"), dict(type="error", message="Reconnecting... 1/5"),
                  dict(type="item.completed", item=dict(type="agent_message", text="{}")), done]

        def run(*args, **kwargs):
            usage = ai_cli._usage(b"\n".join(json.dumps(e).encode() for e in stream), final=b"{}")
            return {}, usage

        pipeline._record(self.task, ai.select([], context(), runner=run, **self.options), "select")
        self.communicate.return_value = (b'{"type":"item.started","item":{"type":"command_execution"}}\n'
                                         + json.dumps(done).encode())
        pipeline._record(self.task, ai.select([], context(), **self.options), "select")
        usage = self.job["usage"]
        self.assertEqual((usage["calls"], usage["missing_calls"], usage["total_tokens"]), (2, 1, 15))

    def test_legacy_retry_keeps_known_total_without_inventing_history(self):
        self.job["usage"] = dict(input_tokens=12, output_tokens=8)
        pipeline._record(self.task, dict(usage={"total_tokens": 7}), "write")
        self.assertEqual(self.job["usage"], dict(input_tokens=12, output_tokens=8, total_tokens=27))
        row = run_stats._row("2026-12-29", dict(self.job, status="done", incomplete=True))
        self.assertEqual((row["total_tokens"], row["usage_state"]), (27, "partial"))
        self.assertIsNone(row["write_calls"])
        self.job["usage"]["write_calls"] = 2
        pipeline._record(self.task, dict(usage={"total_tokens": 12}), "write")
        self.assertEqual(self.job["usage"]["write_calls"], 3)


class UsageFlowTests(TempLibrary):
    def test_query_selection_and_retried_write_have_separate_timing(self):
        stages = []

        @contextmanager
        def measure(task, stage):
            if stage in ("select", "write"):
                stages.append(stage)
            yield

        def run(prompt, schema, **kwargs):
            if len(stages) == 3:
                raise TimeoutError
            return model(prompt, schema)

        self.manager.worker = None
        self.enterContext(patch.object(jobs.Task, "measure", measure))
        self.enterContext(patch.object(pipeline.collect, "fetch",
                                      side_effect=[([], [report("empty")]), (batch(1), [report()])]))
        self.enterContext(patch.object(pipeline.evidence, "verify", side_effect=verify))
        self.enterContext(patch.object(ai_cli, "run", side_effect=run))
        failed = self.manager.submit(self.request(), batch=1, wait=True)
        self.assertEqual(failed["status"], "failed")
        resumed = self.control(failed["job_id"])
        self.assertEqual(resumed["status"], "done")
        self.assertEqual(stages, ["select", "select", "write", "write"])
        usage = resumed["usage"]
        self.assertEqual((usage["calls"], usage["write_calls"], usage["missing_calls"]), (4, 2, 1))
        self.assertEqual((usage["total_tokens"], usage["select_tokens"], usage["write_tokens"]), (90, 60, 30))
