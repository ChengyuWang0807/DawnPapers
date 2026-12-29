"""用临时库和可控的单调时钟检查采集、核验边界。"""

from unittest.mock import patch

from dawn_papers import jobs, pipeline
from test_jobs import TempLibrary
from test_pipeline import batch, report, verify


class SourceTimingTests(TempLibrary):
    def setUp(self):
        super().setUp()
        self.ms = 0
        self.enterContext(patch.object(jobs, "monotonic_ns", lambda: self.ms * 1_000_000))

    def stages(self):
        with self.manager.library(self.epoch) as (db, _, _):
            return jobs._load(db)["stage_ms"]

    def test_daily_backfill_search_and_product_check(self):
        def fetch(*, queries, progress, **kwargs):
            progress("读取模拟来源")
            self.ms += 7 if queries else 11
            return [], [dict(report(), channel="HF Papers 日榜")]

        def backfill(**kwargs):
            self.ms += 13
            notice = dict(batch(1, "状态", "product", "brief")[0], source_id="OpenAI Status",
                          external_id="demo", url="https://status.openai.com/incidents/demo",
                          original_title="API requests delayed")
            return [notice], []

        def status_page(*args, **kwargs):
            self.ms += 17
            return (b'<meta property="og:title" content="API requests delayed">'
                    b'<body>API requests delayed. Resolved after maintenance.</body>')

        def run(task):
            editor = pipeline.Editor(task)
            editor.read()
            editor.scan([])
            editor.scan(["Agent"])
            editor.briefs()
            self.ms += 100
            notice = editor.pool[0]
            if not notice.get("evidence") or editor.verify(notice) is not notice:
                return "failed", "未能复用已核验短讯"
            return "done", "完成"

        self.manager.worker = run
        with (
            patch.object(pipeline.collect, "fetch", fetch),
            patch.object(pipeline.collect, "backfill", backfill),
            patch.object(pipeline.evidence.net, "get", status_page),
        ):
            result = self.manager.submit(self.request(), wait=True)
        self.assertEqual((result["status"], result["checked"]), ("done", 1))
        self.assertEqual(self.stages(), dict(collect=31, verify=17, select=0, write=0))

    def test_failed_verification_and_retry_exclude_idle_time(self):
        def check(row, folder, **kwargs):
            self.ms += 23
            if verification.call_count == 1:
                raise TimeoutError
            return verify(row, folder)

        def run(task):
            editor = pipeline.Editor(task)
            editor.read()
            editor.scan([])
            if not editor.verify(editor.pool[0]):
                return "failed", "核验超时"
            return "done", "完成"

        self.manager.worker = run
        with (
            patch.object(pipeline.collect, "fetch", return_value=(batch(1), [report()])),
            patch.object(pipeline.evidence, "verify", side_effect=check) as verification,
        ):
            first = self.manager.submit(self.request(), wait=True)
            self.assertEqual(first["status"], "failed")
            self.assertEqual(self.stages()["verify"], 23)
            self.ms += 900_000
            retry = self.control(first["job_id"])
        self.assertEqual(retry["status"], "done")
        self.assertEqual(self.stages()["verify"], 46)
