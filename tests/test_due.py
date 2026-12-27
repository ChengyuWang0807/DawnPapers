"""通过注入模拟时钟和任务计划适配，永不访问本机 Windows 计划任务。"""

from datetime import timedelta
import unittest
from unittest.mock import patch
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
