"""统计复用已有任务行。单调时钟模拟阶段，日历时钟模拟跨日和重试。"""

from datetime import timedelta
from unittest.mock import patch

from dawn_papers import jobs, run_stats, timing
from test_jobs import TempLibrary


class StatsLifecycleTests(TempLibrary):
    def row(self):
        with self.manager.library(self.epoch) as (db, _, _):
            return jobs._load(db)

    def test_retries_keep_measured_segments_without_counting_waits_twice(self):
        def work(task):
            self.assertNotIn("finished_at", task.job)
            with task.measure("collect"):
                task.progress("仅保存现有进度")
                task.warning("中途刷新")
            self.clock += timedelta(seconds=3)
            if task.job["attempt"] == 1:
                with task.measure("verify"):
                    raise OSError
            task.update(saved=5)
            return "done", "完成"

        self.manager.worker = work
        stamps = [0, 1_050_000_000, 1_050_000_000, 1_850_000_000, 3_000_000_000, 5_000_000_000]
        with patch.object(jobs, "monotonic_ns", side_effect=stamps):
            result = self.manager.submit(self.request(), wait=True)
            self.assertEqual(result["status"], "failed")
            row = self.row()
            self.assertEqual(row["kind"], "initial")
            self.assertEqual(row["stage_ms"], dict(collect=1050, verify=800, select=0, write=0))
            self.clock += timedelta(minutes=15)
            repeat = self.control(result["job_id"])
            self.assertEqual(self.control(result["job_id"]), repeat)
        job = self.row()
        self.assertEqual(job["job_id"], row["job_id"])
        self.assertEqual((job["retries"], job["saved"], job["status"]), (1, 5, "done"))
        self.assertEqual(job["stage_ms"], dict(collect=3050, verify=800, select=0, write=0))
        self.assertEqual(job["started_at"], row["started_at"])
        self.assertEqual(job["finished_at"], self.clock.isoformat(timespec="seconds"))

    def test_new_automatic_row_does_not_inherit_retry_count(self):
        self.service.official = True
        timing._remember(self.config, {"enabled": True})
        tomorrow = (self.clock.date() + timedelta(days=1)).isoformat()
        self.manager.submit(dict(self.request(), day=tomorrow), draft=True,
                            automatic_key="evening", attempt=2, wait=True)
        row = self.row()
        self.assertEqual((row["kind"], row["day"], row["attempt"], row["retries"]),
                         ("draft", tomorrow, 2, 0))
        self.assertEqual(row["usage"]["calls"], 0)

    def test_recovery_cannot_report_the_discovery_time_as_the_finish_time(self):
        request = self.request()
        self.manager.submit(request, wait=True)
        with self.manager.library(self.epoch, writable=True) as (db, _, _):
            row = jobs._load(db)
            row.update(status="running")
            jobs._save(db, row, self.manager.clock)
        self.clock += timedelta(hours=4)
        result = self.manager.submit(request, wait=True)
        self.assertEqual(result["failure_stage"], "interrupted")
        recovered = self.row()
        self.assertTrue(recovered["incomplete"])
        self.assertIsNone(recovered["finished_at"])
        self.assertEqual(recovered["retries"], 0)

    def test_category_uses_the_initial_revision_and_never_a_mutable_stage(self):
        with self.manager.library(self.epoch) as (db, _, lib):
            def category(action, topic=""):
                return self.manager._create(db, self.request(action=action, revision=3),
                                            lib, topic, None, "", False)["kind"]
            with patch("dawn_papers.publication.snapshot",
                       return_value={"issue": {"revision": 3}, "initial_saved": 4}):
                self.assertEqual(category("generate"), "update")
                self.assertEqual(category("append"), "append")
                self.assertEqual(category("append", "Codex 额度重置"), "brief")

    def test_repeated_zero_model_jobs_do_not_become_unknown(self):
        first = self.request()
        self.manager.submit(first, wait=True)
        self.manager.submit(first, wait=True)
        with self.manager.library(self.epoch) as (db, directory, _):
            row, = run_stats.statistics(db, directory, (self.day, self.epoch))["rows"]
        self.assertEqual((row["kind"], row["calls"], row["total_tokens"], row["usage_state"]),
                         ("initial", 0, 0, "none"))
        self.assertEqual(row["seconds"], 0)
        self.assertEqual((row["input_tokens"], row["output_tokens"], row["cached_input_tokens"]), (0, 0, 0))
        self.assertIsNone(row["cli"])
