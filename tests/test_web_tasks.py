"""通过回环 HTTP 调用真实网页入口。仅替换公开来源、模型和选择器。"""

from datetime import datetime
import json
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from dawn_papers import jobs, pipeline
import test_backend
from test_pipeline import batch, model, report, verify


class WebTaskTests(unittest.TestCase):
    setUpServer = test_backend.BackendTests.setUp
    start = test_backend.BackendTests.start
    stop = test_backend.BackendTests.stop
    read = test_backend.BackendTests.read
    send = test_backend.BackendTests.send
    request = test_backend.BackendTests.request
    pick = test_backend.BackendTests.pick
    creation = test_backend.BackendTests.creation

    def setUp(self):
        self.when = datetime(2026, 7, 12, 8, 0, tzinfo=jobs.BEIJING)
        factory = jobs.Jobs
        self.enterContext(patch.object(jobs, "Jobs", side_effect=lambda svc: factory(svc, clock=lambda: self.when)))
        self.fetch = self.enterContext(patch.object(pipeline.collect, "fetch", return_value=(batch(20), [report()])))
        self.enterContext(patch.object(pipeline.collect, "backfill", side_effect=AssertionError("禁止外网")))
        self.enterContext(patch.object(pipeline.evidence, "verify", side_effect=verify))
        self.enterContext(patch.object(pipeline.ai.ai_cli, "run", side_effect=model))
        self.setUpServer()
        first = self.creation()
        first["settings"] = {"initial_limit": 10, "append_count": 5}
        self.epoch = self.send("/setup/confirm", first)["library_epoch"]
        self.query = "?epoch=" + self.epoch
        self.day = self.when.date().isoformat()

    def get(self, path):
        return json.loads(self.request("GET", path + self.query)[0])

    def payload(self, name, action="generate", **extra):
        return dict(request_id=name, action=action, day=self.day, library_epoch=self.epoch,
                    revision=self.get("/tasks")["revision"], **extra)

    def wait(self, job):
        until = monotonic() + 25
        while monotonic() < until:
            state = self.get("/tasks/" + job["job_id"])
            if state["status"] != "running":
                return state
            sleep(.04)
        self.fail("任务超时")

    def test_generate_repeat_append_read_and_credential_scope(self):
        self.assertEqual(self.get("/tasks")["revision"], 0)
        first = self.payload("first")
        result = self.send("/tasks", first)
        duplicate = self.send("/tasks", first)
        self.assertEqual(result["job_id"], duplicate["job_id"])
        published = self.wait(result)
        self.assertEqual((published["status"], published["saved"]), ("done", 10))
        self.assertFalse({"runner", "epoch", "topic", "settings_version"} & published.keys())
        more = self.payload("more", "append")
        self.send("/tasks", more, 403, "forbidden", Origin="https://example.org")
        for bad in (True, None, 0, 51, 1.5, "5"):
            self.send("/tasks", dict(more, count=bad), 422, "invalid_input")
        self.send("/tasks", dict(more, topic="我的私人资料"), 422, "invalid_input")
        newer = self.wait(self.send("/tasks", more))
        self.assertEqual(newer["saved"], 5)
        self.assertEqual(self.fetch.call_count, 1)
        new_id = newer["first_new_card_id"]
        cards = self.get("/issues/" + self.day)["cards"]
        self.assertEqual(len(cards), 15)
        self.assertEqual(cards[10]["card_id"], new_id)
        self.assertEqual(len(list(self.folder.rglob("summary.md"))), 15)
        self.assertEqual(sum(s["count"] for s in self.get("/sources")["sources"]), 15)
        self.assertGreater(self.get("/storage")["reports_bytes"], 0)
        self.send("/tasks", self.payload("stale", "append") | {"revision": 1}, 409)
        self.send("/tasks", more | {"count": 2}, 409)
        self.assertEqual(self.send("/tasks", more)["job_id"], newer["job_id"])

    def test_once_fifty_keeps_default_and_does_not_pad(self):
        self.wait(self.send("/tasks", self.payload("first")))
        self.fetch.return_value = ([], [report("empty")])
        one = self.payload("once", "append", count=50)
        result = self.wait(self.send("/tasks", one))
        self.assertEqual((result["target"], result["saved"]), (50, 10))
        self.assertEqual(len(self.get("/issues/" + self.day)["cards"]), 20)
        self.assertEqual(self.read()["settings"]["append_count"], 5)

    def test_cancel_while_fetching_and_retry_original(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def blocked(**kwargs):
            entered.set()
            release.wait(10)
            return batch(11), [report()]

        self.fetch.side_effect = blocked
        task = self.send("/tasks", self.payload("new"))
        self.assertTrue(entered.wait(5))
        path = "/tasks/" + task["job_id"]
        self.assertEqual(self.get(path)["status"], "running")
        body = {"request_id": "end", "library_epoch": self.epoch}
        self.assertEqual(self.send(path + "/cancel", body)["status"], "cancelled")
        self.assertEqual(self.send(path + "/cancel", body)["status"], "cancelled")
        release.set()
        until = monotonic() + 10
        while monotonic() < until:
            lock = jobs._lease(self.folder)
            if lock:
                lock.close()
                break
            sleep(.05)
        self.assertEqual(self.read()["issue_days"], [])
        self.fetch.side_effect = None
        retried = self.wait(self.send(path + "/retry", body | {"request_id": "again"}))
        self.assertEqual((retried["attempt"], retried["status"], retried["saved"]), (2, "done", 10))

    def test_independent_schedule_can_never_register(self):
        with patch("dawn_papers.windows_tasks._execute", side_effect=AssertionError("不能访问系统计划")):
            self.assertFalse(self.get("/schedule")["official"])
            body = dict(library_epoch=self.epoch, action="install")
            for op in ("install", "remove"):
                self.send("/schedule", dict(body, action=op), 403, "forbidden")
            advanced = {"evening": "22:00", "morning": "07:15", "retries": 2, "retry_minutes": 20}
            self.send("/schedule", dict(body, action="save", advanced=advanced))
            self.assertEqual(self.get("/schedule")["advanced"], advanced)
            self.assertFalse(self.get("/schedule")["enabled"])

    def test_coverage_retains_distinct_periods_per_channel(self):
        a = report()
        b = dict(report("partial"), requested=["2026-07-12T07:00:00+08:00", "2026-07-12T08:00:00+08:00"])
        b["gaps"] = [b["requested"]]
        self.fetch.return_value = (batch(15), [a, b])
        self.assertEqual(self.wait(self.send("/tasks", self.payload("scan")))["saved"], 10)
        self.assertEqual(self.get("/sources")["coverage"], [a, b])
        self.assertEqual(self.get("/issues/" + self.day)["coverage"], [a, b])
        self.assertEqual(self.get("/sources")["sources"][0]["status"], "partial")
