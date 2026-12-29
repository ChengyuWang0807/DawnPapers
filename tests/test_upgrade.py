"""用本机回环接口、隔离配置和受控假包验证更新编排，不启动真实更新助手。"""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from dawn_papers import jobs, store, updates, upgrader, web
from dawn_papers.service import SetupError
import test_backend
from test_update_package import files


INSTALL = {"action": "install", "target": "1.0.6"}


class UpdateEndpointTests(unittest.TestCase):
    start = test_backend.BackendTests.start
    stop = test_backend.BackendTests.stop
    read = test_backend.BackendTests.read
    request = test_backend.BackendTests.request
    send = test_backend.BackendTests.send

    def setUp(self):
        test_backend.BackendTests.setUp(self)
        self.config = self.base / "local" / "DawnPapers"
        self.config.mkdir(parents=True)
        created = store.create_library(self.folder, dict(store.DEFAULTS, auto_run=False))
        store.save_location(self.config, dict(library_id=created.library_id, path=str(self.folder),
                                              library_epoch="qa"))
        self.versions = updates.Updates(self.config, "1.0.5")
        self.versions.state.update(status="ok", tag="v1.0.6", package=True)
        self.root = self.base / "程序"
        self.root.mkdir()
        self.enterContext(patch.object(upgrader, "ROOT", self.root))
        self.fetch = self.enterContext(patch.object(updates, "_fetch", side_effect=AssertionError))
        self.download = self.enterContext(patch.object(updates, "download", side_effect=AssertionError))
        self.handoff = self.enterContext(patch.object(upgrader.Installer, "_handoff", side_effect=AssertionError))
        factory = web.create_app
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.config.parent)}), \
                patch.object(updates, "installed", return_value=self.versions), \
                patch.object(web, "create_app", side_effect=lambda **kw: factory()):
            self.start()
        self.state = self.server.config.app.state
        self.state.update_port = self.port

    def progress(self):
        return json.loads(self.request("GET", "/updates")[0])

    def test_only_official_desktop_bound_target_and_token(self):
        self.assertFalse(self.boot["updates"]["can_install"])
        self.state.update_port = None
        self.send("/updates", INSTALL, 403, "forbidden")
        self.state.update_port = self.port
        self.assertTrue(self.progress()["can_install"])
        self.send("/updates", INSTALL, 403, "forbidden", Origin="https://example.org")
        self.send("/updates", INSTALL, 403, "forbidden", **{"X-Session-Token": None})
        self.send("/updates?force=1", INSTALL, 422, "invalid_input")
        self.request("GET", "/updates?action=install", status=422)
        for change in ({"url": "https://example.org/"}, {"path": "elsewhere"}, {"target": "v1.0.6"},
                       {"target": True}, {"target": None}, {"target": "../1.0.6"}):
            self.send("/updates", INSTALL | change, 422, "invalid_input")
        for target in ("1.0.7", "1.0.4", "1.0.5"):
            self.send("/updates", INSTALL | {"target": target}, 409, "operation_conflict")
        for change in (dict(status="error"), dict(package=False), dict(tag="v1.0.5")):
            with patch.dict(self.versions.state, change):
                self.assertFalse(self.progress()["can_install"])
                self.send("/updates", INSTALL, 409, "operation_conflict")
        self.download.assert_not_called()
        self.fetch.assert_not_called()
        self.handoff.assert_not_called()

    def test_active_job_or_switch_does_not_start_download(self):
        with jobs._lease(self.folder, create=True):
            r = self.send("/updates", INSTALL, 409, "operation_conflict")
            self.assertIn("出刊", r["message"])
        with patch.object(upgrader, "is_switching", return_value=True):
            self.send("/updates", INSTALL, 409, "operation_conflict")
            self.send("/tasks", dict(action="generate", day=self.state.jobs.today(), library_epoch=self.epoch,
                                     request_id="busy", revision=0), 409, "operation_conflict")
        self.download.assert_not_called()
        self.handoff.assert_not_called()

    def test_accepted_once_and_failed_verification_keeps_existing_service(self):
        started, release = Event(), Event()
        def fetch(target, path, report):
            self.assertEqual(target, "1.0.6")
            report("downloading")
            started.set()
            release.wait(timeout=8)
            raise SetupError("unavailable", "测试包损坏。")
        self.download.side_effect = fetch
        with patch.object(upgrader.update_package, "preflight"):
            try:
                r = self.send("/updates", INSTALL, 202)
                self.assertEqual(r["install"]["stage"], "checking")
                self.assertTrue(started.wait(4))
                self.assertTrue(self.state.installer.preparing())
                self.assertFalse(self.progress()["can_install"])
                self.assertEqual(self.read()["updates"]["install"]["stage"], "downloading")
                self.send("/updates", INSTALL, 409, "operation_conflict")
            finally:
                release.set()
            limit = monotonic() + 5
            while self.state.installer.preparing() and monotonic() < limit:
                sleep(.02)
        r = self.read()
        self.assertEqual(r["updates"]["install"]["stage"], "failed")
        self.assertEqual(r["updates"]["install"]["failure_stage"], "downloading")
        self.assertTrue(r["updates"]["can_install"])
        self.assertEqual(r["library_epoch"], self.epoch)
        self.assertEqual(self.download.call_count, 1)
        self.handoff.assert_not_called()

    def test_startup_recovers_only_relevant_status(self):
        result = self.state.installer.result
        result.parent.mkdir(parents=True)
        for data, stage in [("rollback 1.0.5 1.0.6", "rolled_back"), ("restarting 1.0.5 1.0.6", "failed"),
                            ("done 1.0.5 1.0.6", "idle"), ("done 1.0.2 1.0.3", "idle"),
                            ("untrusted stuff", "idle")]:
            result.write_text(data)
            install = self.progress()["install"]
            self.assertEqual(install["stage"], stage)
            self.assertEqual(install.get("failure_stage"), "restarting" if stage in ("rolled_back", "failed") else None)
        with patch.object(upgrader, "is_switching", return_value=True):
            result.write_text("restarting 1.0.5 1.0.6")
            self.assertNotIn("failure_stage", self.progress()["install"])
        self.versions.current = "1.0.6"
        result.write_text("done 1.0.5 1.0.6")
        self.assertEqual(self.progress()["install"]["stage"], "done")
        self.assertFalse(self.read()["updates"]["can_install"])


class CleanupTests(unittest.TestCase):
    def test_rollback_cleanup_only_for_unmodified_disposable_package(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(upgrader, "ROOT", root / "应用"))
        work = root / ".dawn-update-y7y7y7y7"
        stage = work / "new"
        for name, raw in files().items():
            file = stage / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(raw)
        digest = sha256((stage / "程序清单.json").read_bytes()).hexdigest()
        upgrader._discard(root, digest)
        upgrader._discard(work, "0" * 64)
        self.assertTrue(stage.is_dir())
        extra = stage / "私人物品"
        extra.write_text("keep")
        with self.assertRaises(SetupError):
            upgrader._discard(work, digest)
        self.assertEqual(extra.read_text(), "keep")
        extra.unlink()
        upgrader._discard(work, digest)
        self.assertFalse(stage.exists())
