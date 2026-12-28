"""仅使用临时库和合成论文，核对中断后的缓存、重验与入刊。"""

from unittest.mock import patch

from dawn_papers import artifacts, pipeline, publication, store
from test_jobs import TempLibrary
from test_pipeline import batch, model, report, verify
from test_publication import entry


class ArchiveTests(TempLibrary):
    def test_retry_rechecks_changed_files_without_replacing_old_paths(self):
        # 先备齐三个缓存，独立验证两处文件损坏和一处正常复用，不依赖正式写卡的批量。
        def prepare(task):
            editor = pipeline.Editor(task)
            editor.read()
            editor.scan([])
            for item in editor.pool:
                self.assertIsNotNone(editor.verify(item))
            return pipeline.generate(task)

        self.manager.worker = prepare
        self.enterContext(patch.object(pipeline.collect, "fetch",
                                       return_value=(batch(3, material="paper"), [report()])))
        checked = self.enterContext(patch.object(pipeline.evidence, "verify", side_effect=verify))

        def interrupted(prompt, schema, **kw):
            if schema is pipeline.ai.check.WRITE:
                raise TimeoutError
            return model(prompt, schema, **kw)

        runner = self.enterContext(patch.object(pipeline.ai.ai_cli, "run", side_effect=interrupted))
        failed = self.manager.submit(self.request(), batch=3, wait=True)
        self.assertEqual((failed["status"], failed["saved"]), ("failed", 0))
        self.manager.worker = None
        self.assertEqual(checked.call_count, 3)
        with store.open_library(self.folder) as (db, _):
            rows = publication.pool(db, self.day)
        self.assertEqual(len(rows), 3)
        changed = {}
        for row, suffix in zip(rows, (".pdf", ".png")):
            key, path = next((k, self.folder / p) for k, p in row["assets"].items() if p.endswith(suffix))
            original = path.read_bytes()
            damaged = original[:-1] + b"!"
            path.write_bytes(damaged)
            changed[key] = path, original, damaged
            self.assertFalse(artifacts.reusable(self.folder, row))

        checked.reset_mock()
        runner.side_effect = model
        saved = self.control(failed["job_id"])
        self.assertEqual((saved["status"], saved["saved"]), ("done", 3))
        self.assertEqual(checked.call_count, 2)
        with store.open_library(self.folder) as (db, _):
            published = dict(db.execute("SELECT asset_id,path FROM assets"))
        for key, (old, original, damaged) in changed.items():
            self.assertEqual(old.read_bytes(), damaged)
            self.assertEqual((self.folder / published[key]).read_bytes(), original)

    def test_publication_rechecks_archive_and_recovery_copy(self):
        item = entry("demo", paper=True)
        source = self.base / "original"
        source.mkdir()
        files = item["assets"]
        (source / "demo.pdf").write_bytes(b"%PDF-1.7 example")
        (source / "demo.png").write_bytes(b"\x89PNG\r\n\x1a\nexample")
        for key in ("pdf-demo", "img-demo"):
            with self.subTest(key=key):
                for _ in range(2):
                    item["assets"] = artifacts.archive(self.folder, source, {"event_id": "demo"}, files)
                    path = self.folder / item["assets"][key]
                    path.write_bytes(path.read_bytes()[:-1])
                    with self.assertRaises(ValueError), store.open_library(self.folder, writable=True) as (db, _):
                        publication.publish(db, self.folder, self.day, [item], [])
        self.assertEqual((source / "demo.pdf").read_bytes(), b"%PDF-1.7 example")
        self.assertEqual((source / "demo.png").read_bytes(), b"\x89PNG\r\n\x1a\nexample")
