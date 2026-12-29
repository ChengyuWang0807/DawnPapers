"""真实 SQLite 与跨进程文件锁，模拟耗时工作和关机中断。"""

from datetime import datetime, timedelta
from pathlib import Path
import tempfile
from threading import Event
from time import monotonic, sleep
import unittest

from dawn_papers import catalog, jobs, publication, service, store


class TempLibrary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.config = self.base / "config"
        self.config.mkdir()
        self.location = self.create("库 A", "start")
        self.folder = Path(self.location["path"])
        self.service = service.SetupService(self.config, None)
        self.clock = datetime(2026, 7, 12, 8, 0, tzinfo=jobs.BEIJING)
        self.day = self.clock.date().isoformat()
        self.manager = jobs.Jobs(self.service, clock=lambda: self.clock, worker=self.work)
        self.epoch = self.location["library_epoch"]
        self.runs = []

    def create(self, name, epoch, **changes):
        directory = self.base / name
        directory.mkdir()
        lib = store.create_library(directory, dict(store.DEFAULTS, **changes))
        location = dict(path=str(directory), library_id=lib.library_id, library_epoch=epoch)
        store.save_location(self.config, location, replace=True)
        return location

    def work(self, task):
        self.runs.append(task.remaining)
        task.update(saved=task.job["target"])
        return "done", "完成"

    def request(self, request="request", action="generate", revision=0):
        return dict(library_epoch=self.epoch, action=action, revision=revision,
                    request_id=request, day=self.day)

    def control(self, key, op="retry", request="control", wait=True):
        return self.manager.control(key, op, {"library_epoch": self.epoch, "request_id": request}, wait=wait)

    def save(self, **changes):
        lib = store.inspect_library(self.folder)
        store.save_settings(self.folder, lib.library_id, changes, lib.field_revisions)

    def wait_unlock(self):
        timeout = monotonic() + 5
        while monotonic() < timeout:
            handle = jobs._lease(self.folder)
            if handle:
                handle.close()
                return
            sleep(0.02)
        self.fail("任务未退出")


class JobTests(TempLibrary):
    def test_replay_revision_and_library_checks(self):
        initial = self.manager.status(self.epoch)
        self.assertIsNone(initial["job"])
        self.assertFalse((self.folder / "work").exists())
        request = self.request()
        result = self.manager.submit(request, wait=True)
        self.assertEqual(self.manager.submit(request, wait=True), result)
        self.assertEqual(result["status"], "done")
        self.assertEqual(self.runs, [10])
        for bad in (dict(request, action="append"), self.request("x", revision=2),
                    dict(request, library_epoch="alien"), dict(request, revision=True),
                    self.request("extra", action="append"), dict(request, day="2026-07-13")):
            with self.assertRaises(service.SetupError):
                self.manager.submit(bad, wait=True)
        self.assertNotIn("runner", result)
        self.assertNotIn("epoch", result)
        self.assertNotIn("topic", result)

    def test_failure_and_resume_only_request_deficit(self):
        def partial(task):
            task.update(saved=2, first_new_card_id="a")
            raise RuntimeError("不要泄漏资料路径或令牌")
        self.manager.worker = partial
        first = self.manager.submit(self.request(), topic="", batch=5, wait=True)
        self.assertNotIn("泄漏", str(first))
        self.assertEqual(first["status"], "failed")
        self.assertNotIn("retryable", first)
        self.assertNotIn("failure_stage", first)
        self.manager.worker = self.work
        again = self.control(first["job_id"])
        self.assertEqual(again["job_id"], first["job_id"])
        self.assertEqual(self.runs, [3])
        self.assertEqual(again["saved"], 5)
        self.assertEqual(self.control(first["job_id"]), again)
        self.assertEqual(again["first_new_card_id"], "a")

    def test_failure_stage_rejects_free_text_and_invalid_saved_values(self):
        def fail(task):
            task.update(stage="示例来源 · 根据原文写卡")
            task.failure_stage = task.job["stage"]
            return "failed", "仅供页面显示"

        self.manager.worker = fail
        result = self.manager.submit(self.request(), wait=True)
        self.assertNotIn("failure_stage", result)
        with self.manager.library(self.epoch, writable=True) as (db, _, _):
            self.assertNotIn("failure_stage", jobs._load(db))
            db.execute("UPDATE jobs SET body=json_set(body,'$.failure_stage',json_array('write'))")
        self.assertNotIn("failure_stage", self.manager.status(self.epoch)["job"])

    def test_failure_stage_only_during_retry_wait(self):
        from dawn_papers import timing
        self.service.official = True
        timing._remember(self.config, {"enabled": True})

        def fail(task):
            task.failure_stage = "select"
            return "failed", "稍后重试"

        self.manager.worker = fail
        first = self.manager.submit(self.request(), wait=True, automatic_key="morning")
        self.assertEqual((first["status"], first["stage"], first["failure_stage"]),
                         ("retry_wait", "等待重试", "select"))
        key = first["job_id"]
        self.clock += timedelta(days=1)
        expired = self.manager.status(self.epoch, key)
        self.assertEqual(expired["status"], "cancelled")
        self.assertNotIn("failure_stage", expired)
        self.clock -= timedelta(days=1)
        self.assertNotIn("failure_stage", self.control(key, op="cancel"))
        with self.manager.library(self.epoch) as (db, _, _):
            self.assertNotIn("failure_stage", jobs._load(db))

    def test_two_tabs_cancel_preserves_committed_progress_before_retry(self):
        start, end = Event(), Event()
        def blocked(task):
            task.update(saved=1)
            start.set()
            end.wait(4)
            task.update(saved=4)
            return "done", "不应走到这里"
        self.manager.worker = blocked
        first = self.manager.submit(self.request())
        self.addCleanup(end.set)
        self.assertTrue(start.wait(3))
        second = jobs.Jobs(service.SetupService(self.config, None), clock=lambda: self.clock)
        self.assertEqual(second.status(self.epoch)["job"]["status"], "running")
        second_job = second.submit(self.request("different"))
        self.assertEqual(second_job["job_id"], first["job_id"])
        with self.assertRaises(service.SetupError):
            second.submit(self.request("another", action="append"))
        cancel = self.control(first["job_id"], op="cancel")
        end.set()
        self.wait_unlock()
        self.assertEqual(cancel["status"], "cancelled")
        self.assertEqual(cancel["saved"], 1)
        self.assertEqual(cancel, self.manager.status(self.epoch, first["job_id"]))
        self.manager.worker = self.work
        self.control(first["job_id"], request="resume")
        self.assertEqual(self.runs, [9])

    def test_killed_process_recovers_with_same_id_and_without_heartbeat(self):
        result = self.manager.submit(self.request(), wait=True)
        key = result["job_id"]
        with self.manager.library(self.epoch, writable=True) as (db, _, _):
            job = jobs._load(db)
            job.update(status="running", saved=3)
            jobs._save(db, job, self.manager.clock)
        status = self.manager.status(self.epoch)
        self.assertEqual(status["job"]["status"], "failed")
        self.assertEqual(status["job"]["failure_stage"], "interrupted")
        self.assertEqual(self.control(key)["status"], "done")
        self.assertEqual(self.runs, [10, 7])

    def test_switch_away_and_back_never_writes_old_worker_results(self):
        def stale(task):
            self.create("库 B", "other")
            self.assertTrue(task.cancelled())
            task.update(saved=10)
        self.manager.worker = stale
        with self.assertRaises(service.SetupError):
            self.manager.submit(self.request(), wait=True)
        self.assertIsNone(self.manager.status("other")["job"])
        store.save_location(self.config, dict(self.location, library_epoch="back"), replace=True)
        job = self.manager.status("back")["job"]
        self.assertEqual((job["status"], job["saved"]), ("cancelled", 0))
        self.assertIs(job["retryable"], False)
        self.assertEqual(job, self.manager.status("back", job["job_id"]))

    def test_retry_disabled_for_superseded_or_switched_job_only(self):
        self.manager.worker = lambda task: ("failed", "断网")
        first = self.manager.submit(self.request(), wait=True)
        last = self.manager.submit(self.request("new"), wait=True)
        self.assertIs(self.manager.status(self.epoch, first["job_id"])["retryable"], False)
        self.assertNotIn("retryable", self.manager.status(self.epoch)["job"])
        self.create("库 B", "other")
        store.save_location(self.config, dict(self.location, library_epoch="back"), replace=True)
        job = self.manager.status("back")["job"]
        self.assertEqual(job, dict(last, retryable=False))
        self.assertFalse(jobs._PRIVATE.intersection(job))

    def test_disabled_directions_and_transient_topic(self):
        self.save(directions=[])
        with self.assertRaises(service.SetupError):
            self.manager.submit(self.request(), wait=True)
        job = self.manager.submit(self.request(action="append"), wait=True, topic="模型推理")
        self.assertEqual(job["target"], 5)
        self.assertNotIn("模型推理", str(job))
        self.assertEqual(store.inspect_library(self.folder).settings["directions"], [])

    def test_automatic_requires_official_and_same_settings(self):
        with self.assertRaises(service.SetupError):
            self.manager.submit(self.request(), wait=True, automatic_key="morning")
        self.service.official = True
        with self.assertRaises(service.SetupError):
            self.manager.submit(self.request(), wait=True, automatic_key="morning")
        from dawn_papers import timing
        timing._remember(self.config, {"enabled": True})
        def change(task):
            self.save(auto_run=False)
            task.update(saved=5)
        self.manager.worker = change
        result = self.manager.submit(self.request(), wait=True, automatic_key="morning")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["saved"], 0)

    def test_empty_library_catalog_survives_restart(self):
        self.assertFalse(self.service.read(catalog.sources, self.day, self.epoch,
                                          allow_empty=True)["sources"])
        storage = self.service.read(catalog.storage, None, self.epoch, allow_empty=True)
        self.assertGreater(storage["database_bytes"], 0)
        self.assertEqual(storage["files_bytes"], 0)
        self.assertEqual(self.manager.bootstrap()["issue_days"], [])
        self.assertIsNone(self.manager.release(self.epoch))
