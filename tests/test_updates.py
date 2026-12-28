"""安装版检查只连固定 GitHub 地址。以下使用虚构发布清单和本机回环服务。"""

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import test_backend
from dawn_papers import updates, web
from dawn_papers.service import SetupError


def release(tag, *, ready=True, draft=False, pre=False):
    name = "DawnPapers-" + tag.removeprefix("v") + "-windows-x64.zip"
    asset = dict(name=name, state="uploaded" if ready else "open",
                 browser_download_url="https://untrusted.invalid/other.zip")
    return dict(tag_name=tag, draft=draft, prerelease=pre, assets=[asset],
                html_url="https://untrusted.invalid/", body="<script>document.write(1)</script>")


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.app = updates.Updates(self.root, "1.0.9")
        self.fetch = self.enterContext(patch.object(updates, "_fetch", return_value=("v1.0.10", True)))
        self.now = self.enterContext(patch.object(updates, "time", return_value=1800000000))
        self.check = {"action": "check"}
        self.due = {"action": "due"}

    def test_only_packaged_build(self):
        self.assertIsNone(updates.installed(self.root, self.root))
        (self.root / "runtime").mkdir()
        (self.root / "runtime/python.exe").touch()
        label = self.root / "版本.txt"
        label.write_text("DawnPapers 1.0.9rc3\n", "utf-8-sig")
        self.assertIsNone(updates.installed(self.root, self.root))
        label.write_text("DawnPapers 1.0.9\n", "utf-8-sig")
        self.assertEqual(updates.installed(self.root, self.root).view()["current"], "1.0.9")
        self.fetch.assert_not_called()

    def test_stable_numeric_order_and_known_asset_only(self):
        rows = [release("1.0.9"), release("v1.0.10"), release("v2.0.0", pre=True),
                release("v3.0.0", draft=True), release("v3.1.0-alpha"), release("v1.1.0/../../../x")]
        self.fetch.return_value = updates._latest(rows)
        result = self.app.apply(self.due)
        self.assertEqual(result["available"], "1.0.10")
        self.assertEqual(result["notes"], f"{updates.RELEASES}/tag/v1.0.10")
        self.assertEqual(result["download"], f"{updates.RELEASES}/download/v1.0.10/DawnPapers-1.0.10-windows-x64.zip")
        self.assertNotIn("untrusted", self.app.path.read_text())
        self.assertFalse(updates.Updates(self.root, "1.0.10").view()["available"])
        self.assertFalse(updates.Updates(self.root, "2.0.0").view()["download"])
        wrong = release("1.2.0")
        wrong["assets"][0]["name"] = "other.zip"
        for row in [wrong, release("1.2.0", ready=False)]:
            self.fetch.return_value = updates._latest(rows + [row])
            result = self.app.apply(self.check)
            self.assertEqual((result["available"], result["download"]), ("1.2.0", ""))
        self.fetch.return_value = updates._latest(rows[2:])
        result = self.app.apply(self.check)
        self.assertEqual((result["status"], result["notes"]), ("empty", updates.RELEASES))
        self.assertFalse(result["download"])

    def test_automatic_once_per_day_across_tabs_and_restarts(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            views = list(pool.map(self.app.apply, [self.due] * 3))
        self.assertTrue(all(view["wait"] == 86400 for view in views))
        self.fetch.assert_called_once()
        app = updates.Updates(self.root, "1.0.9")
        self.now.return_value += 86399
        self.assertEqual(app.apply(self.due)["wait"], 1)
        self.fetch.assert_called_once()
        self.now.return_value += 1
        app.apply(self.due)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertFalse(app.apply({"enabled": False})["enabled"])
        self.now.return_value += 86400
        restored = updates.Updates(self.root, "1.0.9")
        self.assertFalse(restored.apply(self.due)["enabled"])
        self.assertEqual(self.fetch.call_count, 2)
        self.assertFalse(restored.apply(self.check)["enabled"])
        self.assertEqual(self.fetch.call_count, 3)

    def test_network_failure_keeps_last_result_and_observes_cooldown(self):
        self.app.apply(self.due)
        self.fetch.side_effect = TimeoutError("private-string")
        result = self.app.apply(self.check)
        self.assertEqual((result["status"], result["wait"], result["available"]), ("error", 21600, "1.0.10"))
        self.assertNotIn("private-string", self.app.path.read_text())
        self.now.return_value += 21599
        self.app.apply(self.due)
        self.assertEqual(self.fetch.call_count, 2)
        self.now.return_value += 1
        self.fetch.side_effect = None
        self.fetch.return_value = ("", False)
        self.assertEqual(self.app.apply(self.due)["status"], "empty")
        self.assertFalse(self.app.view()["available"])

    def test_bad_request_does_not_trigger_network_or_overwrite_settings(self):
        for body in ({"enabled": 1}, {"action": "install"}, {"action": "due", "tag": "v1.0.1"}, {}):
            with self.assertRaises(SetupError):
                self.app.apply(body)
        self.fetch.assert_not_called()
        self.assertFalse(self.app.path.exists())
        self.app.path.write_text('invalid', "utf-8")
        restored = updates.Updates(self.root, "1.0.9")
        self.assertFalse(restored.apply(self.due)["enabled"])
        self.fetch.assert_not_called()

    def test_access_error_distinct_from_empty_and_retry(self):
        for code, expected in ((404, "access"), (403, "access"), (429, "limit"), (500, "error")):
            self.fetch.side_effect = HTTPError("ignored", code, "private", {}, io.BytesIO())
            self.assertEqual(self.app.apply(self.check)["status"], expected)


class WireTests(unittest.TestCase):
    def test_fixed_address_without_auth_redirect_or_body_echo(self):
        with patch.object(updates, "_credential", return_value="sample-secret"), \
                patch.object(updates, "build_opener") as builder:
            connection = builder.return_value.open
            connection.return_value.__enter__.return_value.read.return_value = json.dumps([release("v1.2.3")]).encode()
            self.assertEqual(updates._fetch(), ("v1.2.3", True))
            request = connection.call_args.args[0]
            self.assertEqual(request.full_url, f"https://api.github.com/repos/{updates.REPO}/releases?per_page=100")
            self.assertNotIn("Authorization", request.headers)
            self.assertEqual(request.unredirected_hdrs["Authorization"], "Bearer sample-secret")
            self.assertIsNone(builder.call_args.args[0].redirect_request(request))


class HttpTests(unittest.TestCase):
    setUp = test_backend.BackendTests.setUp
    start = test_backend.BackendTests.start
    stop = test_backend.BackendTests.stop
    read = test_backend.BackendTests.read
    request = test_backend.BackendTests.request
    send = test_backend.BackendTests.send

    def test_development_server_does_not_enable_updates(self):
        self.assertNotIn("updates", self.boot)
        self.send("/updates", {"action": "check"}, 404, "not_found")

    def test_official_local_post_independent_of_library(self):
        app = updates.Updates(self.base / "program", "1.0.3")
        factory = web.create_app
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.base / "isolated")}), \
                patch.object(updates, "installed", return_value=app), \
                patch.object(web, "create_app", side_effect=lambda **kw: factory()), \
                patch.object(updates, "_fetch", return_value=("", False)) as fetch:
            self.start()
            self.assertEqual(self.boot["updates"]["current"], "1.0.3")
            self.send("/updates", {"action": "check"}, 403, "forbidden", Origin="https://example.org")
            self.send("/updates", {"action": "check"}, 403, "forbidden", **{"X-Session-Token": None})
            self.send("/updates", {"action": "install"}, 422, "invalid_input")
            self.send("/updates?url=foo", {"action": "check"}, 422, "invalid_input")
            fetch.assert_not_called()
            self.assertFalse(self.send("/updates", {"enabled": False})["enabled"])
            self.assertEqual(self.send("/updates", {"action": "check"})["status"], "empty")
            self.assertEqual(self.read()["library_epoch"], self.epoch)
            self.assertFalse(self.read()["updates"]["enabled"])
            fetch.assert_called_once()
