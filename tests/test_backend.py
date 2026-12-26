"""DEV-001 本机 HTTP 验收。只用临时配置、模拟选择器和本树样本。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch

import uvicorn

from dawn_papers import service, store, web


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
        self.start()

    def start(self):
        app = web.create_app(config_dir=self.config, picker=self.picker)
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
        self.assertEqual(set(preview), {"result", "display_path", "pick_id"})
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

    def test_s2_cancel_and_blocked_invalidate_previous_selection(self):
        first = self.creation()
        self.picker.return_value = None
        self.pick(204)
        self.send("/setup/confirm", first, 409, "pick_invalid")
        self.assertEqual(list(self.folder.iterdir()), [])
        file = self.folder / "note.txt"
        file.write_bytes(b"keep")
        self.picker.return_value = self.folder
        blocked = self.pick()
        self.assertEqual(blocked["result"], "blocked")
        self.assertNotIn("pick_id", blocked)
        self.assertEqual(file.read_bytes(), b"keep")
        self.assertFalse(self.config.exists())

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

    def test_issue_limit_save_conflict_and_clear(self):
        ready = self.create()
        self.assertIsNone(ready["settings"]["issue_limit"])
        change = {
            "library_epoch": self.epoch, "operation_id": "limit",
            "changes": {"issue_limit": 1}, "field_revisions": {"issue_limit": 1},
        }
        saved = self.send("/settings", change)
        self.assertEqual(saved["settings"], ready["settings"] | {"issue_limit": 1})
        self.assertEqual(saved["field_revisions"], ready["field_revisions"] | {"issue_limit": 2})
        self.start()
        self.assertEqual(self.boot, saved)
        clear = change | {"operation_id": "clear-limit", "changes": {"issue_limit": None}}
        self.send("/settings", clear, 409, "field_conflict")
        self.assertEqual(self.read(), saved)
        cleared = self.send("/settings", clear | {"field_revisions": {"issue_limit": 2}})
        self.assertEqual(cleared["settings"], ready["settings"])
        self.assertEqual(cleared["field_revisions"]["issue_limit"], 3)
        self.start()
        self.assertEqual(self.boot, cleared)

    def test_issue_limit_validation_is_atomic(self):
        ready = self.create()
        for value in (0, -1, True, False, 1.0, "15", 9007199254740992):
            with self.subTest(value=value):
                self.send("/settings", {
                    "library_epoch": self.epoch, "operation_id": "invalid-limit",
                    "changes": {"issue_limit": value, "notify": False},
                    "field_revisions": {"issue_limit": 1, "notify": 1},
                }, 422, "invalid_input")
        self.assertEqual(self.read(), ready)

    def test_legacy_counts_preview_attach_and_save(self):
        settings = self.boot["defaults"] | {"initial_limit": 10, "append_count": 10}
        legacy = settings.copy()
        del legacy["issue_limit"]
        store.create_library(self.folder, legacy)
        db = self.folder / store.DATABASE
        original = db.read_bytes()
        preview = self.pick()
        self.assertEqual(preview["settings"], settings)
        linked = self.send("/setup/confirm", self.data["attach"] | {
            "library_epoch": self.epoch, "pick_id": preview["pick_id"],
        })
        self.assertEqual(linked["settings"], settings)
        self.assertEqual(linked["field_revisions"]["issue_limit"], 1)
        self.assertEqual(db.read_bytes(), original)
        saved = self.send("/settings", {
            "library_epoch": linked["library_epoch"], "operation_id": "max-limit",
            "changes": {"issue_limit": 9007199254740991}, "field_revisions": {"issue_limit": 1},
        })
        self.assertEqual(saved["settings"], settings | {"issue_limit": 9007199254740991})
        self.assertEqual(saved["field_revisions"]["issue_limit"], 2)
        self.assertEqual(self.read(), saved)

    def test_one_sided_issue_limit_is_not_a_legacy_library(self):
        library = store.create_library(self.folder, self.boot["defaults"])
        db = self.folder / store.DATABASE
        for missing in ("settings", "revisions"):
            with self.subTest(missing=missing):
                settings, revisions = library.settings.copy(), library.field_revisions.copy()
                incomplete = settings if missing == "settings" else revisions
                del incomplete["issue_limit"]
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("UPDATE library SET settings=?, revisions=?",
                                 (json.dumps(settings), json.dumps(revisions)))
                original = db.read_bytes()
                self.assertEqual(self.pick()["result"], "blocked")
                self.assertEqual(db.read_bytes(), original)

    def test_host_origin_and_token_checked_before_picker(self):
        for headers in ({"Host": "example.org"}, {"Origin": None}, {"Origin": "https://example.org"},
                        {"X-Session-Token": "wrong"}):
            self.send("/setup/pick", {"library_epoch": self.epoch}, 403, "forbidden", **headers)
        self.request("GET", "/bootstrap", status=403, Host="localhost")
        self.picker.assert_not_called()
        self.assertFalse(self.config.exists())

    def test_untrusted_inputs_are_atomic(self):
        request = self.creation()
        for values in ({"notify": 1}, {"append_count": True}, {"auto_run": None},
                       {"issue_limit": 10},
                       {"initial_limit": 0}, {"research_preference": []}, {"reading_time": "24:00"},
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
