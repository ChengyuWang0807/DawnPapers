"""DEV-001 本机 HTTP 验收。只用临时配置、模拟选择器和本树样本。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

import uvicorn

from dawn_papers import reading, service, store, web


FIXTURE = Path(__file__).parent / "fixtures" / "setup.json"


@unittest.skipUnless(os.name == "nt", "Windows 原生目录窗口")
class PickerTests(unittest.TestCase):
    def test_native_picker_inherits_topmost_and_closes_on_cancel(self):
        with patch("tkinter.Tk") as root, patch("tkinter.filedialog.askdirectory") as ask:
            owner = root.return_value

            def cancel(*, parent, **options):
                self.assertIs(parent, owner)
                owner.attributes.assert_called_once_with("-topmost", True)
                owner.withdraw.assert_called_once_with()
                owner.update_idletasks.assert_called_once_with()
                owner.destroy.assert_not_called()
                return ""

            ask.side_effect = cancel
            self.assertEqual(web.choose_directory(), "")
            ask.assert_called_once()
            owner.destroy.assert_called_once_with()


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        temp = tempfile.TemporaryDirectory(prefix="dawn-test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.config = self.base / "config"
        self.folder = self.base / "中文 资料 #1"
        self.folder.mkdir()
        self.picker = Mock(return_value=self.folder)
        self.opener = Mock()
        self.start()

    def start(self):
        app = web.create_app(config_dir=self.config, picker=self.picker, opener=self.opener)
        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        self.host, self.port = sock.getsockname()
        self.origin = f"http://{self.host}:{self.port}"
        config = uvicorn.Config(app, log_config=None, access_log=False, lifespan="off",
                                proxy_headers=False, ws="none")
        self.server = uvicorn.Server(config)
        thread = Thread(target=self.server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        self.addCleanup(self.stop, self.server, thread)
        deadline = time.monotonic() + 10
        while not self.server.started:
            if not thread.is_alive() or time.monotonic() >= deadline:
                self.fail("本机测试服务未启动")
            time.sleep(0.01)
        self.token = ""
        self.boot = self.read()
        self.epoch = self.boot["library_epoch"]

    def stop(self, server, thread):
        server.should_exit = True
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def request(self, method, path, data=None, status=200, **headers):
        with closing(HTTPConnection(self.host, self.port, timeout=10)) as conn:
            conn.request(method, path, body=data, headers=headers)
            res = conn.getresponse()
            raw = res.read()
            self.assertEqual(res.status, status, raw)
            self.assertEqual(res.getheader("Cache-Control"), "no-store")
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
            return raw, res.headers

    def read(self):
        data, headers = self.request("GET", "/bootstrap")
        token = headers["X-Session-Token"]
        self.assertTrue(token)
        if self.token:
            self.assertEqual(self.token, token)
        self.token = token
        return json.loads(data)

    def send(self, path, body, status=200, code=None, **override):
        headers = {"Origin": self.origin, "Content-Type": "application/json",
                   "X-Session-Token": self.token} | override
        method = "PATCH" if path == "/settings" else "POST"
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        raw, response = self.request(method, path, data, status, **{
            k: v for k, v in headers.items() if v is not None
        })
        self.assertIsNone(response.get("X-Session-Token"))
        if status == 204:
            self.assertEqual(raw, b"")
            return
        result = json.loads(raw)
        if code:
            self.assertEqual(set(result), {"code", "message"})
            self.assertEqual(result["code"], code)
            self.assertTrue(result["message"])
        return result

    def pick(self, status=200):
        return self.send("/setup/pick", {"library_epoch": self.epoch}, status)

    def creation(self):
        preview = self.pick()
        self.assertEqual(preview["result"], "empty")
        self.assertEqual(set(preview), {"result", "display_path", "pick_id", "settings"})
        self.assertEqual(preview["settings"], self.data["boot"]["defaults"])
        return self.data["create"] | {"pick_id": preview["pick_id"], "library_epoch": self.epoch}

    def create(self):
        self.original = self.creation()
        ready = self.send("/setup/confirm", self.original)
        self.assertNotEqual(self.epoch, ready["library_epoch"])
        self.epoch = ready["library_epoch"]
        self.assertEqual(ready, self.data["ready"] | {
            "display_path": str(self.folder), "library_epoch": self.epoch,
        })
        return ready

    def edit(self, case="edit", **kwargs):
        return self.send("/settings", self.data[case] | {"library_epoch": self.epoch}, **kwargs)

    def select_target(self, path, op="switch"):
        self.picker.return_value = path
        preview = self.pick()
        return preview, {"pick_id": preview["pick_id"], "library_epoch": self.epoch,
                         "operation_id": op}

    def test_switch_edit_restart_and_return(self):
        original = self.create()
        target = self.base / "B"
        target.mkdir()
        other = store.create_library(target, store.DEFAULTS | {"auto_run": False})
        preview, body = self.select_target(target)
        self.assertEqual(preview["settings"], other.settings)
        self.assertEqual(self.read(), original)
        self.send("/setup/open", {"library_epoch": self.epoch}, 204)
        self.opener.assert_called_once_with(str(self.folder))
        body["changes"] = {"directions": [], "research_preference": "B 的偏好"}
        switched = self.send("/setup/confirm", body)
        self.assertNotEqual(switched["library_epoch"], self.epoch)
        self.assertEqual(switched["settings"], other.settings | body["changes"])
        self.assertEqual(switched["field_revisions"]["directions"], 2)
        self.assertEqual(self.send("/setup/confirm", body), switched)
        self.edit(status=409, code="stale_library")
        self.send("/setup/open", {"library_epoch": self.epoch}, 409, "stale_library")
        self.opener.assert_called_once()
        self.start()
        self.assertEqual(self.boot, switched)
        _, back = self.select_target(self.folder, "back")
        restored = self.send("/setup/confirm", back)
        self.assertNotEqual(restored["library_epoch"], original["library_epoch"])
        self.assertEqual(restored, original | {"library_epoch": restored["library_epoch"]})
        self.assertEqual(store.inspect_library(target).settings, switched["settings"])

    def test_switch_empty_current_cancel_and_busy(self):
        original = self.create()
        self.assertEqual(self.pick()["result"], "current")
        target = self.base / "B"
        target.mkdir()
        preview, body = self.select_target(target)
        self.assertEqual(preview["settings"], store.DEFAULTS)
        self.assertFalse(any(target.iterdir()))
        entered, release = Event(), Event()

        def dialog():
            entered.set()
            release.wait(5)

        self.picker.side_effect = dialog
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.pick, 204)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.pick(409)["code"], "picker_busy")
            finally:
                release.set()
                first.result()
        self.assertEqual(self.read(), original)
        self.picker.side_effect = None
        self.picker.return_value = self.folder
        self.assertEqual(self.pick()["result"], "current")
        self.picker.return_value = self.base
        self.assertEqual(self.pick()["result"], "blocked")
        switched = self.send("/setup/confirm", body | {"settings": {"append_count": 7}})
        self.assertEqual(switched["settings"], store.DEFAULTS | {"append_count": 7})
        self.assertEqual(self.read(), switched)

    def test_switch_recheck_and_open_protection(self):
        original = self.create()
        target = self.base / "B"
        target.mkdir()
        other = store.create_library(target, store.DEFAULTS)
        _, body = self.select_target(target)
        store.save_settings(target, other.library_id, {"notify": False}, {"notify": 1})
        self.send("/setup/confirm", body | {"changes": {"append_count": 8}}, 409, "pick_invalid")
        self.assertEqual(self.read(), original)
        self.assertEqual(store.inspect_library(target).settings, store.DEFAULTS | {"notify": False})
        request = {"library_epoch": self.epoch}
        self.send("/setup/open", request | {"path": str(target)}, 422, "invalid_input")
        self.send("/setup/open", request, 403, "forbidden", **{"X-Session-Token": None})
        self.folder.rename(self.base / "missing")
        self.send("/setup/open", request, 503, "unavailable")
        self.opener.assert_not_called()

    def test_switch_new_location_failure_preserves_both_libraries(self):
        original = self.create()
        target = self.base / "empty"
        target.mkdir()
        _, body = self.select_target(target)
        with patch.object(store.os, "replace", side_effect=PermissionError):
            failure = self.send("/setup/confirm", body | {"settings": {"notify": False}},
                                503, "unavailable")
        self.assertIn("重新选择", failure["message"])
        self.assertEqual(self.read(), original)
        self.assertFalse(store.inspect_library(target).settings["notify"])
        preview, retry = self.select_target(target)
        self.assertEqual(preview["result"], "existing")
        linked = self.send("/setup/confirm", retry)
        self.assertFalse(linked["settings"]["notify"])
        self.assertEqual(self.read(), linked)

    def test_read_epoch_required_once(self):
        self.create()
        for method, path in (("GET", "/issues/2026-12-19"), ("GET", "/assets/pdf-espa"),
                             ("HEAD", "/assets/pdf-espa")):
            for query in ("", "?epoch=", "?epoch=%20", f"?epoch={self.epoch}&epoch={self.epoch}"):
                raw, _ = self.request(method, path + query, status=422)
                if method == "GET":
                    self.assertEqual(json.loads(raw)["code"], "invalid_input")
            raw, _ = self.request(method, path + "?epoch=obsolete", status=409)
            if method == "GET":
                self.assertEqual(json.loads(raw)["code"], "stale_library")

    def test_switch_rolls_back_on_location_or_commit_failure(self):
        original = self.create()
        target = self.base / "B"
        target.mkdir()
        other = store.create_library(target, store.DEFAULTS)
        _, body = self.select_target(target)
        body["changes"] = {"initial_limit": 4}
        with patch.object(store.os, "replace", side_effect=PermissionError):
            self.send("/setup/confirm", body, 503, "unavailable")
        self.assertEqual(self.read(), original)
        self.assertEqual(store.inspect_library(target), other)
        connect = sqlite3.connect

        def deny_commit(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_authorizer(lambda op, name, *_: sqlite3.SQLITE_DENY
                              if op == sqlite3.SQLITE_TRANSACTION and name == "COMMIT"
                              else sqlite3.SQLITE_OK)
            return db

        with patch.object(store.sqlite3, "connect", deny_commit):
            self.send("/setup/confirm", body, 503, "unavailable")
        self.assertEqual(self.read(), original)
        self.assertEqual(store.inspect_library(target), other)

        save = store.save_location

        def fail_restore(config, location, **kwargs):
            if location["library_epoch"] == self.epoch:
                raise PermissionError
            save(config, location, **kwargs)

        _, body = self.select_target(target)
        with patch.object(store.sqlite3, "connect", deny_commit), patch.object(
                store, "save_location", fail_restore):
            error = self.send("/setup/confirm", body | {"changes": {"notify": False}},
                              503, "unavailable")
        self.assertIn("已关联目标库", error["message"])
        self.assertEqual(self.read()["display_path"], str(target))
        self.assertEqual(store.inspect_library(target), other)

    def read_request(self, method, path, status=200):
        return self.request(method, path + "?epoch=" + self.epoch, status=status)

    def sample_issues(self):
        issue = json.loads(FIXTURE.with_name("reading.json").read_text(encoding="utf-8"))["issue"]
        paper = issue | {"day": "2026-12-19", "cards": issue["cards"][:1],
                         "evidence": issue["evidence"][:2]}
        other = issue | {"day": "2026-12-20", "cards": issue["cards"][1:],
                         "evidence": issue["evidence"][2:]}
        assets = {"pdf-espa": "files/espa/paper.pdf", "img-1": "files/espa/proof.png",
                  "img-12": "files/espa/proof-12.png"}
        (self.folder / "files/espa").mkdir(parents=True)
        for key, relative in assets.items():
            (self.folder / relative).write_bytes(key.encode())
        return [paper, other], assets

    def test_read_issues_assets_and_ready_responses(self):
        ready = self.create()
        self.assertEqual(ready["issue_days"], [])
        issues, assets = self.sample_issues()
        reading.install_issues(self.folder, issues, assets)
        days = ["2026-12-20", "2026-12-19"]
        self.assertEqual(self.read(), ready | {"issue_days": days})
        self.assertEqual(self.send("/setup/confirm", self.original)["issue_days"], days)
        updated = self.edit()
        self.assertEqual(updated["issue_days"], days)
        self.assertEqual(self.edit(), updated)
        self.start()
        self.assertEqual(self.boot, updated)
        for issue in issues:
            raw, _ = self.read_request("GET", "/issues/" + issue["day"])
            self.assertEqual(json.loads(raw), issue)
        for key in assets:
            body, metadata = self.read_request("HEAD", "/assets/" + key)
            self.assertEqual(body, b"")
            raw, headers = self.read_request("GET", "/assets/" + key)
            for field in ("Content-Length", "Content-Type"):
                self.assertEqual(metadata[field], headers[field])
            self.assertEqual(raw, key.encode())
            self.assertEqual(int(headers["Content-Length"]), len(raw))
            self.assertEqual(headers["Content-Type"],
                             "application/pdf" if key == "pdf-espa" else "image/png")
        self.config = self.base / "new-config"
        self.start()
        preview = self.pick()
        linked = self.send("/setup/confirm", self.data["attach"] | {
            "library_epoch": self.epoch, "pick_id": preview["pick_id"],
        })
        self.assertEqual(linked["issue_days"], days)

    def test_read_only_empty_unknown_and_wrong_library(self):
        paths = ("/issues/2026-12-19", "/assets/pdf-espa")
        for path in paths:
            self.read_request("GET", path, status=503)
        self.create()
        db = self.folder / store.DATABASE
        original = db.read_bytes()
        for path in paths:
            self.read_request("GET", path, status=404)
        self.assertEqual(db.read_bytes(), original)
        reading.install_issues(self.folder, *self.sample_issues())
        for path in ("/issues/20261219", "/issues/2026-02-29", "/issues/2026-12-18",
                     "/assets/unknown", "/assets/..%2Fpaper.pdf", "/assets/files/espa/paper.pdf"):
            raw, _ = self.read_request("GET", path, status=404)
            self.assertEqual(set(json.loads(raw)), {"code", "message"})
            self.assertNotIn(str(self.base).encode(), raw)
        self.folder.rename(self.base / "removed")
        for path in paths:
            self.read_request("GET", path, status=503)
        self.assertFalse(self.folder.exists())
        self.folder.mkdir()
        store.create_library(self.folder, store.DEFAULTS)
        reading.install_issues(self.folder, *self.sample_issues())
        for path in paths:
            self.read_request("GET", path, status=503)

    def test_install_rollback_and_duplicate_protection(self):
        ready = self.create()
        issues, assets = self.sample_issues()
        for change in ({"event_ids": ["wrong"]}, {"evidence_ids": ["ev1"]},
                       {"claims": [{"evidence_id": "ev1"}]}, {"card_id": "k-p"}):
            with self.subTest(change=change):
                invalid = deepcopy(issues)
                invalid[1]["cards"][0].update(change)
                with self.assertRaises(ValueError):
                    reading.install_issues(self.folder, invalid, assets)
                self.assertEqual(self.read(), ready)
        with self.assertRaises(ValueError):
            reading.install_issues(self.folder, issues, {"img-1": assets["img-1"]})
        reading.install_issues(self.folder, issues, assets)
        with self.assertRaises(ValueError):
            reading.install_issues(self.folder, issues, assets)
        self.assertEqual(json.loads(self.read_request("GET", "/issues/2026-12-19")[0]), issues[0])

    def test_install_and_read_refuse_unsafe_assets(self):
        self.create()
        issues, assets = self.sample_issues()
        outside = self.base / "outside.pdf"
        outside.write_bytes(b"private")
        for path in ("../outside.pdf", str(outside), "files/../outside.pdf",
                     "files\\espa\\paper.pdf", "files/espa/paper.pdf:stream.pdf", store.DATABASE):
            with self.subTest(path=path), self.assertRaises(ValueError):
                reading.install_issues(self.folder, issues, assets | {"pdf-espa": path})
        reading.install_issues(self.folder, issues, assets)
        pdf = self.folder / assets["pdf-espa"]
        pdf.unlink()
        self.read_request("HEAD", "/assets/pdf-espa", status=404)
        self.read_request("GET", "/assets/pdf-espa", status=404)
        os.link(outside, pdf)
        self.read_request("GET", "/assets/pdf-espa", status=404)
        with closing(sqlite3.connect(self.folder / store.DATABASE)) as db, db:
            db.execute("UPDATE assets SET path='../outside.pdf' WHERE asset_id='pdf-espa'")
        self.read_request("GET", "/assets/pdf-espa", status=404)
        self.assertEqual(outside.read_bytes(), b"private")

    def test_asset_directory_link_rejected_even_inside_library(self):
        self.create()
        issues, assets = self.sample_issues()
        reading.install_issues(self.folder, issues, assets)
        original = self.folder / "files/espa"
        moved = original.rename(self.folder / "moved")
        if os.name == "nt":
            from _winapi import CreateJunction
            CreateJunction(str(moved), str(original))
        else:
            original.symlink_to(moved, target_is_directory=True)
        self.read_request("GET", "/assets/pdf-espa", status=404)
        self.read_request("GET", "/assets/img-1", status=404)

    def test_s1_new_restart_and_clear_preference(self):
        self.assertEqual(self.boot, self.data["boot"] | {"library_epoch": self.epoch})
        self.picker.assert_not_called()
        self.assertFalse(self.config.exists())
        self.create()
        updated = self.edit()
        old_token = self.token
        self.start()
        self.assertNotEqual(old_token, self.token)
        self.assertEqual(self.boot, updated)
        self.assertEqual(self.boot["settings"]["directions"], [])
        self.assertTrue(self.boot["settings"]["auto_run"])
        self.edit("other", status=403, code="forbidden", **{"X-Session-Token": old_token})
        cleared = self.send("/settings", {
            "library_epoch": self.epoch, "operation_id": "clear",
            "changes": {"research_preference": "", "append_count": 12, "reading_time": "00:00"},
            "field_revisions": {"research_preference": 2, "append_count": 1, "reading_time": 1},
        })
        self.assertEqual(cleared["settings"]["research_preference"], "")
        self.start()
        self.assertEqual(self.boot, cleared)

    def test_s2_cancel_and_blocked_preserve_previous_selection(self):
        first = self.creation()
        self.picker.return_value = None
        self.pick(204)
        self.assertEqual(list(self.folder.iterdir()), [])
        other = self.base / "其他"
        other.mkdir()
        file = other / "note.txt"
        file.write_bytes(b"keep")
        self.picker.return_value = other
        blocked = self.pick()
        self.assertEqual(blocked["result"], "blocked")
        self.assertNotIn("pick_id", blocked)
        self.assertEqual(file.read_bytes(), b"keep")
        self.assertFalse(self.config.exists())
        self.assertEqual(self.send("/setup/confirm", first)["display_path"], str(self.folder))

    def test_new_valid_pick_replaces_previous_preview(self):
        self.create()
        target = self.base / "B"
        target.mkdir()
        store.create_library(target, store.DEFAULTS)
        _, old = self.select_target(target, "old")
        _, fresh = self.select_target(target, "fresh")
        self.send("/setup/confirm", old, 409, "pick_invalid")
        self.picker.return_value = None
        self.pick(204)
        result = self.send("/setup/confirm", fresh | {"changes": {"append_count": 6}})
        self.assertEqual(result["settings"]["append_count"], 6)

    def advanced(self):
        raw, _ = self.request("GET", "/schedule?epoch=" + self.epoch)
        return json.loads(raw)["advanced"]

    def test_atomic_advanced_settings_and_conflict(self):
        original = self.create()
        prefs = dict(evening="21:30", morning="08:45", retries=2, retry_minutes=15)
        body = dict(library_epoch=self.epoch, operation_id="both", advanced=prefs,
                    expected_advanced=None, changes={"reading_time": "09:00"},
                    field_revisions={"reading_time": 1})
        saved = self.send("/settings", body)
        self.assertEqual(saved["field_revisions"], original["field_revisions"] | {"reading_time": 2})
        self.assertEqual(self.send("/settings", body), saved)
        self.start()
        self.assertEqual(self.advanced(), prefs)
        self.send("/settings", body | dict(operation_id="stale", advanced=None,
                  changes={"notify": False}, field_revisions={"notify": 1}), 409, "field_conflict")
        self.send("/settings", body | dict(operation_id="stale-time", advanced=None,
                  expected_advanced=prefs), 409, "field_conflict")
        self.assertEqual(self.read(), saved)
        self.assertEqual(self.advanced(), prefs)
        self.edit()
        self.assertEqual(self.advanced(), prefs)
        before = self.read()
        clear = body | dict(operation_id="clear", changes={}, field_revisions={},
                            expected_advanced=prefs, advanced=None)
        self.assertEqual(self.send("/settings", clear), before)
        self.assertIsNone(self.advanced())

    def test_advanced_validation_and_early_default(self):
        ready = self.create()
        prefs = dict(evening="21:30", morning="07:30", retries=2, retry_minutes=15)
        basic = dict(library_epoch=self.epoch, operation_id="adv", changes={}, field_revisions={})
        for fields in ({}, {"advanced": None}, {"expected_advanced": None},
                       dict(advanced=prefs, expected_advanced=dict(prefs, retries=True)),
                       *(dict(advanced=dict(prefs, morning=m), expected_advanced=None)
                         for m in ("08:30", "08:31", "abc"))):
            self.send("/settings", basic | fields, 422, "invalid_input")
        self.assertEqual(self.send("/settings", basic | dict(advanced=prefs, expected_advanced=None)), ready)
        change = basic | dict(operation_id="early", changes={"reading_time": "00:30"},
                              field_revisions={"reading_time": 1})
        self.send("/settings", change, 422, "invalid_input")
        self.assertEqual(self.read(), ready)
        saved = self.send("/settings", change | dict(advanced=None, expected_advanced=prefs))
        self.assertEqual(saved["settings"]["reading_time"], "00:30")
        self.assertIsNone(self.advanced())

    def test_advanced_failure_rolls_back_both_writes(self):
        before = self.create()
        from dawn_papers import timing
        original = timing._save

        def fail(db, prefs):
            original(db, prefs)
            raise sqlite3.OperationalError("模拟磁盘错误")

        body = self.data["edit"] | dict(library_epoch=self.epoch, expected_advanced=None,
            advanced=dict(evening="21:30", morning="07:30", retries=2, retry_minutes=15))
        with patch.object(timing, "_save", fail):
            self.send("/settings", body, 503, "unavailable")
        self.assertEqual(self.read(), before)
        self.assertIsNone(self.advanced())

    def test_existing_conflicting_morning_can_be_read_repaired_or_cleared(self):
        from dawn_papers import timing

        self.create()
        old = dict(evening="22:00", morning="09:00", retries=2, retry_minutes=15)
        fixed = dict(old, morning="08:00")
        for op, value in (("repair", fixed), ("clear", None)):
            with store.open_library(self.folder, writable=True) as (db, _):
                timing._save(db, old)
            self.assertEqual(self.advanced(), old)
            self.send("/settings", dict(library_epoch=self.epoch, operation_id=op,
                      changes={}, field_revisions={}, expected_advanced=old, advanced=value))
            self.assertEqual(self.advanced(), value)

        self.send("/schedule", dict(library_epoch=self.epoch, action="save", advanced=old),
                  422, "invalid_input")
        self.assertIsNone(self.advanced())

    def test_switch_cannot_move_reading_before_target_morning(self):
        from dawn_papers import timing

        original = self.create()
        target = self.base / "B"
        target.mkdir()
        other = store.create_library(target, store.DEFAULTS)
        with store.open_library(target, writable=True) as (db, _):
            timing._save(db, dict(evening="22:00", morning="07:00", retries=2, retry_minutes=15))
        _, body = self.select_target(target)
        self.send("/setup/confirm", body | {"changes": {"reading_time": "06:30"}}, 422, "invalid_input")
        self.assertEqual(self.read(), original)
        self.assertEqual(store.inspect_library(target), other)
        self.send("/setup/confirm", body | {"changes": {"reading_time": "07:01"}})

    def test_s3_directory_changed(self):
        confirm = self.creation()
        file = self.folder / "note.txt"
        file.write_bytes(b"keep")
        self.send("/setup/confirm", confirm, 409, "pick_invalid")
        self.assertEqual(list(self.folder.iterdir()), [file])
        self.assertEqual(file.read_bytes(), b"keep")
        self.assertEqual(self.read(), self.boot)

    def test_s3_empty_directory_replaced(self):
        confirm = self.creation()
        self.folder.rename(self.base / "old")
        self.folder.mkdir()
        self.send("/setup/confirm", confirm, 409, "pick_invalid")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_s4_attach_without_changing_old_settings(self):
        saved = self.create()
        db = self.folder / store.DATABASE
        original = db.read_bytes()
        self.config = self.base / "second"
        self.start()
        preview = self.pick()
        self.assertEqual(preview["result"], "existing")
        self.assertEqual(preview["settings"], saved["settings"])
        attach = self.data["attach"] | {"library_epoch": self.epoch, "pick_id": preview["pick_id"]}
        bad = attach | {"operation_id": "op-bad", "settings": self.boot["defaults"]}
        self.send("/setup/confirm", bad, 422, "invalid_input")
        self.assertEqual(self.read(), self.boot)
        linked = self.send("/setup/confirm", attach)
        self.assertEqual(linked["settings"], saved["settings"])
        self.assertEqual(db.read_bytes(), original)
        self.assertEqual(self.read(), linked)

    def test_s5_replay_latest_and_concurrent_confirm(self):
        body = self.creation()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.send("/setup/confirm", body), range(2)))
        self.assertEqual(results[0], results[1])
        self.epoch = results[0]["library_epoch"]
        updated = self.edit()
        self.assertEqual(updated["field_revisions"]["research_preference"], 2)
        self.assertEqual(self.send("/setup/confirm", body), updated)
        self.send("/setup/confirm", body | {"settings": {}}, 409, "operation_conflict")
        self.assertEqual(list(self.folder.iterdir()), [self.folder / store.DATABASE])

    def test_s6_concurrent_fields_and_conflict(self):
        self.create()
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.edit, ["edit", "other"]))
        self.edit("stale", status=409, code="field_conflict")
        latest = self.read()
        self.assertEqual(self.edit(), latest)
        self.assertEqual(latest["settings"]["research_preference"], "关注推理效率")
        self.assertFalse(latest["settings"]["notify"])
        self.assertEqual(latest["field_revisions"], self.data["ready"]["field_revisions"] |
                         {"research_preference": 2, "notify": 2})
        self.send("/settings", {
            "library_epoch": self.epoch, "operation_id": "mixed",
            "changes": {"auto_run": False, "notify": True},
            "field_revisions": {"auto_run": 1, "notify": 1},
        }, 409, "field_conflict")
        self.assertEqual(self.read(), latest)

    def test_s7_input_epoch_and_token(self):
        ready = self.create()
        self.edit("invalid", status=422, code="invalid_input")
        self.send("/settings", self.data["edit"] | {"library_epoch": "old"}, 409, "stale_library")
        self.edit(status=403, code="forbidden", **{"X-Session-Token": None})
        self.assertEqual(self.read(), ready)

    def test_s8_missing_and_replaced_library(self):
        self.create()
        self.folder.rename(self.base / "unplugged")
        self.assertEqual(self.read()["state"], "unavailable")
        self.edit(status=503, code="unavailable")
        self.assertFalse(self.folder.exists())
        self.folder.mkdir()
        store.create_library(self.folder, self.boot["defaults"])
        db = self.folder / store.DATABASE
        original = db.read_bytes()
        self.start()
        self.assertEqual(self.boot["state"], "unavailable")
        self.edit(status=503, code="unavailable")
        self.assertEqual(db.read_bytes(), original)

    def test_s9_enable_and_unchanged_revision(self):
        ready = self.create()
        result = self.edit("enable")
        self.assertEqual(result["settings"], ready["settings"] | {"directions": ["Agent"]})
        self.assertEqual(result["field_revisions"], ready["field_revisions"] | {"directions": 2})
        same = self.data["enable"] | {"library_epoch": self.epoch, "operation_id": "same",
                                      "field_revisions": {"directions": 2}}
        self.assertEqual(self.send("/settings", same), result)

    def test_host_origin_and_token_checked_before_picker(self):
        for headers in ({"Host": "example.org"}, {"Origin": None}, {"Origin": "https://example.org"},
                        {"X-Session-Token": "wrong"}):
            self.send("/setup/pick", {"library_epoch": self.epoch}, 403, "forbidden", **headers)
        self.request("GET", "/bootstrap", status=403, Host="localhost")
        self.picker.assert_not_called()
        self.assertFalse(self.config.exists())

    def test_untrusted_inputs_are_atomic(self):
        request = self.creation()
        for values in ({"notify": 1}, {"append_count": True}, {"auto_run": None}, {"write_one_by_one": 1},
                       {"initial_limit": 0}, {"initial_limit": 51}, {"append_count": 51},
                       {"research_preference": []}, {"reading_time": "24:00"},
                       {"directions": ["Agent", "Agent"]}, {"directions": ["unknown"]},
                       {"directions": [{}]}, {"path": "xyz"}):
            with self.subTest(values=values):
                self.send("/setup/confirm", request | {"settings": values}, 422, "invalid_input")
        self.send("/setup/confirm", request | {"path": "xyz"}, 422, "invalid_input")
        for raw in (b"null", b"{", b'{"a":1,"a":2}'):
            self.send("/setup/confirm", raw, 422, "invalid_input")
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertFalse(self.config.exists())

    def test_block_nested_unknown_and_newer_library(self):
        for path in (self.config.parent, Path(web.__file__).parent):
            self.picker.return_value = path
            self.assertEqual(self.pick()["result"], "blocked")
        self.picker.return_value = self.folder
        db = self.folder / store.DATABASE
        db.write_bytes(b"unknown")
        self.assertEqual(self.pick()["result"], "blocked")
        self.assertEqual(db.read_bytes(), b"unknown")
        db.unlink()
        store.create_library(self.folder, self.boot["defaults"])
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA user_version=999")
        self.assertEqual(self.pick()["result"], "blocked")
        self.assertFalse(self.config.exists())

    def test_existing_preview_must_match_at_confirmation(self):
        library = store.create_library(self.folder, self.boot["defaults"])
        preview = self.pick()
        store.save_settings(self.folder, library.library_id, {"notify": False}, {"notify": 1})
        self.send("/setup/confirm", self.data["attach"] | {
            "library_epoch": self.epoch, "pick_id": preview["pick_id"],
        }, 409, "pick_invalid")
        self.assertEqual(self.read(), self.boot)

    def test_existing_preview_rejects_replaced_database_even_with_same_id(self):
        ready = self.create()
        target = self.base / "待关联"
        target.mkdir()
        store.create_library(target, store.DEFAULTS)
        db = target / store.DATABASE
        original = db.read_bytes()
        for n, edit in enumerate(({}, {"changes": {"append_count": 8}})):
            _, body = self.select_target(target, f"select-{n}")
            db.rename(self.base / f"old-{n}")
            db.write_bytes(original)
            self.send("/setup/confirm", body | edit, 409, "pick_invalid")
            self.assertEqual(db.read_bytes(), original)
            self.assertEqual(self.read(), ready)

    def test_restored_copy_rejects_old_windows_until_restart_or_original_returns(self):
        self.create()
        issues, assets = self.sample_issues()
        reading.install_issues(self.folder, issues, assets)
        ready = self.read()
        second = service.SetupService(self.config, None)
        self.assertEqual(second.bootstrap(), ready)
        database = self.folder / store.DATABASE
        original = database.rename(self.base / "原件")
        shutil.copyfile(original, database)
        before = database.read_bytes()
        self.edit(status=503, code="unavailable")
        self.assertEqual(self.read()["state"], "unavailable")
        self.send("/exports", {"library_epoch": self.epoch}, 503, "unavailable")
        self.send("/setup/confirm", self.original, 503, "unavailable")
        mark = dict(operation_id="save", library_epoch=self.epoch, favorite=True, field_revisions={"favorite": 0})
        with self.assertRaises(service.SetupError) as error:
            second.write("feedback", mark, "k-p")
        self.assertEqual(error.exception.code, "unavailable")
        self.assertEqual(database.read_bytes(), before)
        # 新服务从有效的位置文件及逻辑库编号重新识别副本；旧服务仍只接受原文件。
        restarted = service.SetupService(self.config, None)
        self.assertEqual(restarted.bootstrap(), ready)
        self.assertNotEqual(restarted.token, second.token)
        database.rename(self.base / "副本")
        original.rename(database)
        self.assertEqual(self.read(), ready)
        self.assertEqual(second.bootstrap(), ready)
        self.assertEqual(restarted.bootstrap()["state"], "unavailable")
        self.assertTrue(second.write("feedback", mark, "k-p")["favorite"])

    def test_file_replaced_between_settings_check_and_write_transaction(self):
        self.create()
        database = self.folder / store.DATABASE
        before = database.read_bytes()
        save = store.save_settings

        def replace_then_save(*args, **kwargs):
            database.rename(self.base / "原件")
            database.write_bytes(before)
            return save(*args, **kwargs)

        with patch.object(store, "save_settings", replace_then_save):
            self.edit(status=503, code="unavailable")
        self.assertEqual(database.read_bytes(), before)
        self.assertEqual((self.base / "原件").read_bytes(), before)

    def test_static_files_only(self):
        static = self.base / "static"
        static.mkdir()
        (static / "index.html").write_bytes(b"local page")
        (static / "main.js").write_bytes(b"local script")
        with patch.object(web, "STATIC", static):
            self.start()
            self.assertEqual(self.request("GET", "/")[0], b"local page")
            self.assertEqual(self.request("GET", "/static/main.js")[0], b"local script")
            self.request("GET", "/tests/fixtures/setup.json", status=404)
            self.request("GET", "/openapi.json", status=404)
        self.picker.assert_not_called()

    def test_two_sessions_cannot_reassign_one_config(self):
        first = self.creation()
        other = self.base / "second library"
        other.mkdir()
        second = service.SetupService(self.config, lambda: other)
        epoch = second.bootstrap()["library_epoch"]
        chosen = second.pick({"library_epoch": epoch})
        self.send("/setup/confirm", first)
        with self.assertRaises(service.SetupError) as error:
            second.write("confirm", first | {"library_epoch": epoch, "pick_id": chosen["pick_id"]})
        self.assertEqual(error.exception.code, "stale_library")
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual(second.bootstrap(), self.read())

    def test_creation_failure_never_links_partial_database(self):
        body = self.creation()
        with patch.object(store, "publish", side_effect=OSError("disk full")):
            self.send("/setup/confirm", body, 503, "unavailable")
        self.assertEqual(self.read(), self.boot)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertFalse((self.config / "location.json").exists())
        with patch.object(store, "save_location", side_effect=OSError("disk full")):
            self.send("/setup/confirm", body, 503, "unavailable")
        self.assertEqual(self.read(), self.boot)
        # 数据库已完整发布，定位失败时保留原件，可重新选择并关联。
        preview = self.pick()
        self.assertEqual(preview["result"], "existing")
        result = self.send("/setup/confirm", self.data["attach"] | {
            "library_epoch": self.epoch, "pick_id": preview["pick_id"],
        })
        self.assertEqual(result["settings"], self.data["ready"]["settings"])

    def test_replay_after_disconnect_and_switch(self):
        ready = self.create()
        self.folder.rename(self.base / "removed")
        self.send("/setup/confirm", self.original, 503, "unavailable")
        (self.base / "removed").rename(self.folder)
        config = self.config / "location.json"
        location = json.loads(config.read_text(encoding="utf-8"))
        location["library_epoch"] = "new-epoch"
        config.write_text(json.dumps(location), encoding="utf-8")
        self.send("/setup/confirm", self.original, 409, "stale_library")
        self.assertEqual(self.read(), ready | {"library_epoch": "new-epoch"})

    def test_picker_failure_and_no_side_effects(self):
        self.picker.side_effect = OSError("dialog failed")
        self.send("/setup/pick", {"library_epoch": self.epoch}, 503, "unavailable")
        self.assertFalse(self.config.exists())
        self.assertEqual(self.read(), self.boot)
