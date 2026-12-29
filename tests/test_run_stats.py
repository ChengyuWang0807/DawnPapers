"""DEV-011 统计只读查询。只用临时资料库与合成任务。"""

import json
import unittest
from unittest.mock import patch

from dawn_papers import jobs, run_stats, store

if __package__:
    from . import test_backend
else:
    import test_backend


DAY = "2026-12-29"
START = "2026-12-28T23:11:00Z"
END = "2026-12-29T07:16:22+08:00"
EMPTY = dict(calls=0, write_calls=0, missing_calls=0, total_tokens=0, select_tokens=0, write_tokens=0)


class HistoryTests(unittest.TestCase):
    def test_old_kinds_duration_and_retry_boundaries(self):
        old = dict(action="generate", draft=False, target=5, published_revision=1, status="done",
                   started_at=START, updated_at=END, automatic=True, attempt=3,
                   usage=dict(input_tokens=100, output_tokens=20, total_tokens=999, cached_input_tokens=70))
        row = run_stats._row(DAY, old)
        self.assertEqual((row["kind"], row["seconds"], row["usage_state"], row["total_tokens"]),
                         ("generate", 322, "legacy", 120))
        resumed = run_stats._row(DAY, old | dict(incomplete=True, usage=dict(
            input_tokens=100, output_tokens=20, total_tokens=150)))
        self.assertEqual((resumed["usage_state"], resumed["total_tokens"]), ("partial", 150))
        for key in ("retries", "calls", "write_calls", "write_tokens", "model"):
            self.assertIsNone(row[key])
        for changes, kind in [({"target": 0}, "update"), ({"target": 0, "draft": True}, "draft"),
                              ({"action": "append"}, "append"), ({"action": "append", "brief_target": 3}, "brief")]:
            self.assertEqual(run_stats._row(DAY, old | changes)["kind"], kind)
        for changes in (dict(stage="任务中断", status="failed"), dict(status="running"), dict(status="retry_wait"),
                        dict(finished_at=None), dict(started_at=END, finished_at=START)):
            self.assertIsNone(run_stats._row(DAY, old | changes)["seconds"])

    def test_missing_zero_total_only_and_partial_usage(self):
        called = dict(EMPTY, calls=1)
        for usage, state, total in [
            ({}, "unknown", None), (EMPTY, "none", 0),
            (dict(total_tokens=42), "legacy", 42), (dict(input_tokens=30), "partial", 30),
            (dict(called, missing_calls=1), "unknown", None),
            (dict(called, select_reported=1), "full", 0),
            (dict(called, total_tokens=17, select_tokens=17, select_reported=1), "full", 17),
            (dict(called, missing_calls=1, output_tokens=7, select_reported=1), "partial", 7),
            (dict(called, input_tokens=8, output_tokens=2, total_tokens=14, cached_input_tokens=3, reasoning_output_tokens=1),
             "full", 10),
        ]:
            with self.subTest(usage=usage):
                row = run_stats._row(DAY, dict(status="done", usage=usage))
                self.assertEqual((row["usage_state"], row["total_tokens"]), (state, total))
        row = run_stats._row(DAY, dict(status="failed", incomplete=True, usage=EMPTY))
        self.assertEqual((row["usage_state"], row["total_tokens"], row["calls"]), ("unknown", None, None))
        mixed = dict(called, calls=2, input_tokens=8, output_tokens=2, total_tokens=31, select_reported=2)
        row = run_stats._row(DAY, dict(status="done", usage=mixed))
        self.assertEqual((row["usage_state"], row["total_tokens"]), ("full", 31))
        missing = dict(called, calls=2, missing_calls=1, write_calls=1, select_reported=1,
                       write_reported=0, total_tokens=30, select_tokens=30)
        row = run_stats._row(DAY, dict(status="failed", usage=missing))
        self.assertEqual((row["usage_state"], row["select_tokens"], row["write_tokens"]), ("partial", 30, None))


class StatisticsHTTPTests(unittest.TestCase):
    def setUp(self):
        self.client = test_backend.BackendTests()
        self.addCleanup(self.client.doCleanups)
        self.enterContext(patch.object(jobs.Jobs, "today", return_value=DAY))
        self.client.setUp()
        self.client.create()
        self.path = "/statistics?epoch=" + self.client.epoch

    def get(self, path=None, status=200):
        return json.loads(self.client.request("GET", path or self.path, status=status)[0])

    def install(self, records):
        with store.open_library(self.client.folder, writable=True) as (db, _):
            db.execute("CREATE TABLE jobs(seq INTEGER PRIMARY KEY, id TEXT UNIQUE, day TEXT, body TEXT)")
            for key, (day, job) in enumerate(records):
                body = job if isinstance(job, str) else json.dumps(job)
                db.execute("INSERT INTO jobs(id,day,body) VALUES(?,?,?)", (key, day, body))

    def test_empty_epoch_and_switch(self):
        self.assertEqual(self.get(), dict(today=DAY, rows=[]))
        for path in ("/statistics", "/statistics?epoch=", self.path + "&epoch=old", self.path + "&extra=1"):
            self.assertEqual(self.get(path, 422)["code"], "invalid_input")
        self.install([(DAY, dict(status="done", kind="append"))])
        self.assertEqual(len(self.get()["rows"]), 1)
        target = self.client.base / "other"
        target.mkdir()
        store.create_library(target, store.DEFAULTS)
        _, body = self.client.select_target(target)
        fresh = self.client.send("/setup/confirm", body)["library_epoch"]
        self.assertEqual(self.get(self.path, 409)["code"], "stale_library")
        self.assertEqual(self.get("/statistics?epoch=" + fresh)["rows"], [])

    def test_order_read_only_and_whitelist(self):
        stages = dict(collect=1432, verify=721, select=533, write=3250)
        usage = dict(calls=3, write_calls=2, missing_calls=1, input_tokens=100, output_tokens=20,
                     cached_input_tokens=60, total_tokens=150, select_tokens=120, write_tokens=30,
                     write_reported=1, select_reported=1)
        task = dict(kind="initial", status="done", automatic=False, retries=1, attempt=4, usage=usage,
                    started_at=START, finished_at=END, saved=10, briefs=2, pdf_count=6, found=300, checked=20,
                    stage_ms=stages, job_id="secret", topic="secret", model="secret")
        bad = dict(started_at="secret", status=["secret"], saved=True, checked=-1, found=2**53,
                   usage={"total_tokens": "secret"}, stage_ms={"write": "secret"}, kind="secret", automatic=1)
        self.install([("2026-12-30", dict(draft=True)), (DAY, task), (DAY, bad), (DAY, "{"), ("secret", {})])
        path = self.client.folder / store.DATABASE
        before = path.read_bytes()
        result = self.get()
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn("secret", json.dumps(result))
        corrupt, row, draft = result["rows"]
        self.assertEqual((draft["day"], draft["kind"]), ("2026-12-30", "draft"))
        for key in ("status", "saved", "checked", "found", "kind", "automatic", "started_at", "total_tokens"):
            self.assertIsNone(corrupt[key])
        self.assertIsNone(corrupt["stage_ms"]["write"])
        self.assertEqual(row, dict(day=DAY, kind="initial", status="done", started_at="2026-12-29T07:11:00+08:00",
                                   seconds=322, saved=10, briefs=2, pdf_count=6, found=300, checked=20, retries=1,
                                   automatic=False, cli="Codex CLI", model=None, calls=3, write_calls=2,
                                   input_tokens=100, output_tokens=20, cached_input_tokens=60, total_tokens=150,
                                   usage_state="partial", select_tokens=120, write_tokens=30, stage_ms=stages))

    def test_expired_wait_does_not_stay_active_forever(self):
        self.install([("2026-12-28", dict(status="retry_wait", epoch=self.client.epoch, draft=False))])
        row, = self.get()["rows"]
        self.assertEqual(row["status"], "cancelled")
        self.assertIsNone(row["seconds"])
        self.assertIsNone(row["total_tokens"])

    def test_interrupted_task_never_uses_recovery_time(self):
        job = dict(status="running", runner="private", epoch=self.client.epoch, usage=EMPTY,
                   started_at=START, updated_at=END, kind="initial")
        self.install([(DAY, job)])
        with patch.object(jobs, "_lease", return_value=False):
            self.assertEqual(self.get()["rows"][0]["status"], "running")
        row = self.get()["rows"][0]
        self.assertEqual((row["status"], row["seconds"], row["usage_state"]), ("failed", None, "unknown"))
        with store.open_library(self.client.folder) as (db, _):
            self.assertEqual(jobs._load(db), job)
