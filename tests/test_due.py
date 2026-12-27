"""通过注入模拟时钟和任务计划适配，永不访问本机 Windows 计划任务。"""

from datetime import timedelta
import unittest
from unittest.mock import DEFAULT, patch
from uuid import uuid4

from dawn_papers import jobs, publication, scheduled, service, store, timing
from test_jobs import TempLibrary
from test_publication import entry


CONFIG = dict(evening="22:10", morning="06:35", retry_minutes=15, retries=2)


class DueTests(TempLibrary):
    def setUp(self):
        super().setUp()
        self.notices, self.calls = [], []
        self.service.official = True
        self.system = self.enterContext(patch.object(timing, "windows_tasks"))

        def persist(*args, commit, **kwargs):
            commit()
            return DEFAULT

        self.system.install.side_effect = self.system.remove.side_effect = persist
        self.state = dict(ok=True, enabled=True, status="installed", message="可用")
        self.system.install.return_value = self.state
        self.system.status.return_value = self.state
        self.system.remove.return_value = self.state | {"enabled": False, "status": "missing"}
        self.manager.worker = self.issue
        self.apply("install")

    def apply(self, action, **fields):
        return timing.change(self.manager, dict(library_epoch=self.epoch, action=action, **fields))

    def due(self):
        return scheduled.check_due(self.manager, notify=lambda: self.notices.append(self.clock))

    def issue(self, task):
        self.calls.append((task.day, task.job["draft"], task.remaining))
        with task.transaction(write=True) as (db, directory, lib):
            result = publication.publish(db, directory, task.day, [entry(uuid4().hex)], [],
                                         draft=task.job["draft"], limit=task.remaining)
            task.job["saved"] += result["saved"]
        return "done", "准备好"

    def test_lost_draft_files_show_a_notice_without_blocking_regeneration(self):
        item = entry("missing", paper=True)
        pdf = self.folder / "missing.pdf"
        pdf.write_bytes(b"%PDF-1.7")
        (self.folder / "missing.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        with self.manager.library(self.epoch, writable=True) as (db, folder, lib):
            publication.publish(db, folder, self.day, [item], [], draft=True)
        pdf.unlink()
        self.assertEqual(self.manager.release(self.epoch)["skipped"], 1)
        self.assertFalse(self.manager.bootstrap()["issue_days"])
        self.assertIn("1 条", self.manager.status(self.epoch)["notice"])
        self.assertTrue(self.due())
        self.assertEqual(self.manager.bootstrap()["issue_days"], [self.day])
        self.clock += timedelta(days=1)
        self.assertNotIn("notice", self.manager.status(self.epoch))

    def test_startup_only_checks_active_registered_program(self):
        with patch.object(scheduled, "check_due") as due:
            scheduled.on_start(self.manager)
            due.assert_called_once_with(self.manager)
            due.reset_mock()
            self.system.status.return_value = dict(ok=True, enabled=False)
            scheduled.on_start(self.manager)
            self.system.status.return_value = dict(ok=False, enabled=True)
            scheduled.on_start(self.manager)
            self.system.status.return_value = self.state
            with patch.object(timing, "_program", return_value="另一解压目录"):
                self.assertFalse(timing.get(self.manager, self.epoch)["synced"])
                scheduled.on_start(self.manager)
                self.assertFalse(timing.authorized(self.config))
            self.service.official = False
            scheduled.on_start(self.manager)
            self.service.official = True
            self.apply("remove")
            scheduled.on_start(self.manager)
            due.assert_not_called()

    def test_night_prep_and_morning_no_duplicate_notification(self):
        self.save(initial_limit=1)
        self.clock = self.clock.replace(hour=22)
        next_day = (self.clock + timedelta(days=1)).date().isoformat()
        self.due()
        self.assertEqual(self.calls, [(self.day, False, 1), (next_day, True, 1)])
        self.assertEqual(self.manager.bootstrap()["issue_days"], [self.day])
        self.assertEqual(len(self.notices), 1)
        self.due()
        self.assertEqual(len(self.calls), 2)
        self.clock += timedelta(hours=3)
        self.assertEqual(self.manager.status(self.epoch)["prepared"], 1)
        self.assertEqual(self.manager.bootstrap()["prepared_day"], next_day)
        self.assertEqual(self.manager.bootstrap()["issue_days"], [self.day])
        self.manager.release(self.epoch)
        self.assertEqual(self.manager.bootstrap()["issue_days"], [next_day, self.day])
        self.assertTrue((self.folder / "reports" / (next_day + ".html")).exists())
        self.clock += timedelta(hours=7)
        self.due()
        self.due()
        self.assertEqual(self.calls[-1], (next_day, False, 0))
        self.assertEqual(len(self.notices), 2)
        self.assertEqual(len(self.calls), 3)

    def test_snoozed_and_unconfigured_do_not_touch_any_library(self):
        self.apply("remove")
        self.assertEqual(self.due(), [])
        self.apply("install")
        self.save(auto_run=False)
        self.assertEqual(self.due(), [])
        self.save(auto_run=True, directions=[])
        self.assertEqual(self.due(), [])
        self.save(directions=["Agent"])
        self.service.official = False
        self.assertEqual(self.due(), [])
        self.assertFalse(self.manager.bootstrap()["issue_days"])
        for action in ("install", "remove"):
            with self.assertRaises(service.SetupError):
                self.apply(action)
        self.assertFalse(timing.get(self.manager, self.epoch)["official"])
        self.system.status.assert_not_called()

    def test_return_to_library_skips_completed_stages_but_still_updates_in_morning(self):
        self.clock = self.clock.replace(hour=22)
        self.assertEqual(len(self.due()), 2)
        self.create("库 B", "other")
        self.assertEqual(len(self.due()), 2)
        store.save_location(self.config, dict(self.location, library_epoch="back"), replace=True)
        self.assertEqual(self.due(), [])
        self.clock += timedelta(hours=10)
        self.assertEqual(len(self.due()), 1)
        self.assertEqual(self.calls[-1][:2], (self.manager.today(), False))
        self.assertEqual(self.due(), [])
        self.assertEqual(len(self.notices), 3)

    def test_failed_stage_on_return_starts_fresh_without_retrying_old_job(self):
        self.manager.worker = lambda task: ("failed", "断网")
        failed = self.due()[0]
        self.create("库 B", "other")
        store.save_location(self.config, dict(self.location, library_epoch="back"), replace=True)
        old = self.manager.status("back")["job"]
        self.assertEqual(old["status"], "cancelled")
        self.assertIs(old["retryable"], False)
        self.manager.worker = self.issue
        fresh = self.due()[0]
        self.assertNotEqual(fresh["job_id"], failed["job_id"])
        self.assertEqual(fresh["attempt"], 1)
        self.assertEqual(self.due(), [])

    def test_different_library_at_same_path_has_independent_stage_history(self):
        self.assertEqual(len(self.due()), 1)
        self.create("库 B", "other")
        self.folder.rename(self.base / "旧库")
        self.create("库 A", "new")
        self.assertEqual(len(self.due()), 1)
        self.assertEqual(self.due(), [])

    def test_advanced_settings_are_local_independent_and_validate(self):
        state = self.apply("save", advanced=CONFIG)
        self.assertEqual(state["advanced"], CONFIG)
        self.assertFalse(state["synced"])
        self.assertTrue(self.apply("install")["synced"])
        for invalid in (dict(CONFIG, retries=-1), dict(CONFIG, evening="09:20"),
                        dict(CONFIG, retry_minutes=True), dict(CONFIG, morning="05:xx"), {}):
            with self.assertRaises(service.SetupError):
                self.apply("save", advanced=invalid)
        other = self.create("B", "other")
        self.assertIsNone(timing.get(self.manager, other["library_epoch"])["advanced"])
        with self.assertRaises(service.SetupError):
            self.apply("save", advanced=None)
        store.save_location(self.config, self.location, replace=True)
        self.assertEqual(timing.get(self.manager, self.epoch)["advanced"], CONFIG)

    def test_transient_failure_retries_once_per_due_time(self):
        def fail(task):
            self.calls.append(task.job["attempt"])
            return "failed", "稍后重试"
        self.manager.worker = fail
        self.due()
        self.due()
        self.clock += timedelta(minutes=14)
        self.due()
        self.assertEqual(self.calls, [1])
        self.clock += timedelta(minutes=1)
        self.due()
        self.clock += timedelta(minutes=15)
        self.due()
        self.clock += timedelta(minutes=20)
        self.due()
        self.assertEqual(self.calls, [1, 2, 3])
        self.assertFalse(self.notices)

    def test_manual_retry_wins_and_no_notification_when_disabled(self):
        self.save(notify=False)
        self.manager.worker = lambda task: ("failed", "断网")
        job = self.due()[0]
        self.manager.worker = self.issue
        self.control(job["job_id"])
        self.clock += timedelta(minutes=30)
        self.assertFalse(self.due())
        self.assertFalse(self.notices)
        self.assertEqual(len(self.calls), 1)

    def test_stop_an_automatic_task_and_miss_a_week(self):
        self.manager.worker = lambda task: ("cancelled", "停止")
        self.due()
        self.manager.worker = self.issue
        self.clock += timedelta(minutes=30)
        self.assertFalse(self.due())
        self.clock += timedelta(days=7)
        self.assertEqual(len(self.due()), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], self.manager.today())

    def test_pending_has_actual_retry_time_and_can_be_cancelled(self):
        self.manager.worker = lambda task: ("failed", "服务暂不可用")
        first = self.due()[0]
        self.assertEqual(first["status"], "retry_wait")
        self.assertEqual(first["next_retry_at"], (self.clock + timedelta(minutes=15)).isoformat())
        self.assertEqual(self.manager.status(self.epoch)["job"]["next_retry_at"], first["next_retry_at"])
        cancelled = self.control(first["job_id"], op="cancel")
        self.assertNotIn("next_retry_at", cancelled)
        self.clock += timedelta(minutes=40)
        self.assertFalse(self.due())
        self.assertEqual(self.manager.status(self.epoch)["job"]["status"], "cancelled")

    def test_disable_plan_while_worker_is_busy_prevents_publication(self):
        def withdraw(task):
            self.apply("remove")
            return self.issue(task)
        self.manager.worker = withdraw
        result = self.due()
        self.assertEqual(result[0]["status"], "cancelled")
        self.assertFalse(self.manager.bootstrap()["issue_days"])
        self.assertEqual(self.notices, [])

    def test_fast_retry_and_final_failure_get_finite_status(self):
        self.apply("save", advanced=dict(CONFIG, retries=1, retry_minutes=6))
        self.manager.worker = lambda task: ("failed", "服务暂不可用")
        first = self.due()[0]
        self.assertEqual(first["next_retry_at"], (self.clock + timedelta(minutes=6)).isoformat())
        second = self.control(first["job_id"])
        self.assertEqual(second["status"], "failed")
        self.assertNotIn("next_retry_at", second)
        self.clock += timedelta(hours=1)
        self.assertFalse(self.due())

    def test_night_retry_does_not_stay_busy_after_midnight(self):
        self.manager.worker = lambda task: ("failed", "暂时无法完成")
        self.clock = self.clock.replace(hour=23, minute=55)
        self.due()
        self.assertEqual(self.manager.status(self.epoch)["job"]["status"], "retry_wait")
        self.clock += timedelta(minutes=6)
        self.assertEqual(self.manager.status(self.epoch)["job"]["status"], "cancelled")
        self.assertFalse(self.due())
        self.manager.worker = self.issue
        self.clock += timedelta(minutes=11)
        result = self.due()
        self.assertEqual(result[0]["status"], "done")
        self.assertEqual(result[0]["saved"], 1)
