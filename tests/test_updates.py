"""安装版检查只连固定 GitHub 地址。以下使用虚构发布清单和本机回环服务。"""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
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
    version = "1.2.3"
    package = "DawnPapers-1.2.3-windows-x64.zip"
    root_url = updates.RELEASES + "/download/v1.2.3/"
    cdn = "https://release-assets.githubusercontent.com/assets/12?sig=private-string"
    payload = b"PK" + b"a" * 300000
    digest = sha256(payload).hexdigest()

    def setUp(self):
        self.dest = Path(self.enterContext(TemporaryDirectory())) / "update.zip"
        self.builder = self.enterContext(patch.object(updates, "build_opener"))
        self.connection = self.builder.return_value.open
        self.stages = []
        self.row = release("v1.2.3")
        self.asset = self.row["assets"][0]
        self.asset.update(size=len(self.payload), digest="sha256:" + self.digest)

    def response(self, body, **headers):
        data = io.BytesIO(body)
        data.status = 200
        data.headers = headers
        return data

    def api(self):
        return self.response(json.dumps([self.row, release("v2.0.0", pre=True)]).encode())

    def redirect(self, url):
        return HTTPError("ignored", 302, "private-string", {"Location": url}, io.BytesIO())

    def limited(self):
        return [HTTPError("ignored", 403, "limit", {"X-RateLimit-Remaining": "0"}, io.BytesIO()),
                self.redirect(updates.RELEASES + "/tag/v1.2.3")]

    def rejected(self, replies, target="1.2.3"):
        self.connection.reset_mock()
        self.connection.side_effect = replies
        with self.assertRaises(SetupError) as caught:
            updates.download(target, self.dest, self.stages.append)
        self.assertEqual(caught.exception.code, "unavailable")
        self.assertNotIn("private-string", str(caught.exception))
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.connection.call_count, len(replies))

    def test_fixed_address_without_auth_redirect_or_body_echo(self):
        self.connection.side_effect = [self.api(), self.api(), self.redirect(self.cdn), self.response(self.payload)]
        with patch("subprocess.run", side_effect=AssertionError("禁止探测凭据")):
            self.assertEqual(updates._fetch(), ("v1.2.3", True))
            self.assertIsNone(updates.download(self.version, self.dest, self.stages.append))
        requests = [c.args[0] for c in self.connection.call_args_list]
        api = f"https://api.github.com/repos/{updates.REPO}/releases?per_page=100"
        self.assertEqual([r.full_url for r in requests], [api, api, self.root_url + self.package, self.cdn])
        self.assertTrue(all(not r.has_header("Authorization") for r in requests))
        self.assertIsNone(self.builder.call_args.args[0].redirect_request(requests[0]))
        self.assertEqual(self.stages, ["downloading", "verifying"])
        self.assertEqual(self.dest.read_bytes(), self.payload)

    def test_limit_uses_only_exact_tag_and_single_official_checksum(self):
        def fallback():
            line = f"{self.digest}  {self.package}\r\n".encode()
            return self.limited() + [self.redirect(self.cdn), self.response(line)]
        self.connection.side_effect = fallback() + fallback() + [self.response(self.payload)]
        self.assertEqual(updates._fetch(), ("v1.2.3", True))
        updates.download(self.version, self.dest, self.stages.append)
        urls = [c.args[0].full_url for c in self.connection.call_args_list]
        self.assertEqual(urls[1:3], [updates.RELEASES + "/latest", self.root_url + "SHA256SUMS.txt"])
        self.assertEqual(urls[-1], self.root_url + self.package)
        self.assertEqual(self.dest.read_bytes(), self.payload)
        self.assertEqual(self.stages, ["downloading", "verifying"])

    def test_no_downgrade_to_fallback_on_missing_asset_or_bad_metadata(self):
        for target in ["v1.2.3", "01.2.3", "../1.2.3", "1.2.3rc1"]:
            self.rejected([], target)
        self.rejected([self.api()], "1.2.2")
        self.rejected(self.limited(), "1.2.2")
        for change in [dict(state="open"), dict(name="other.zip"), dict(digest=None),
                       dict(size=True), dict(size=0), dict(size=updates._MAX_ZIP + 1)]:
            with patch.dict(self.asset, change):
                self.rejected([self.api()])
        self.rejected([HTTPError("ignored", 403, "forbidden", {}, io.BytesIO())])
        self.rejected([self.redirect(self.cdn)])

    def test_no_external_redirect_or_ambiguous_checksum(self):
        for url in [self.cdn.replace("https:", "http:"), self.cdn.replace(".com/", ".com.evil/"),
                    self.cdn.replace(".com/", ".com@other/"), "https://github.com/another/repo"]:
            self.rejected([self.api(), self.redirect(url)])
        self.rejected([self.api(), self.redirect(self.cdn), self.redirect(self.cdn)])
        self.rejected([self.limited()[0], self.redirect(updates.RELEASES + "/tag/v1.2.3?foo")])
        self.rejected([self.limited()[0], self.redirect("https://github.com/other/repo/releases/tag/v1.2.3")])
        line = f"{self.digest}  {self.package}\n"
        for value in [line * 2, line.replace(self.package, "not-" + self.package), line[1:], "x" * 1025]:
            self.rejected(self.limited() + [self.response(value.encode())])

    def test_bad_content_timeout_and_existing_file(self):
        for body in [self.payload[:-1], self.payload + b"x", b"x" * len(self.payload)]:
            self.rejected([self.api(), self.response(body)])
        self.rejected([self.api(), self.response(self.payload, **{"Content-Length": "1"})])
        self.rejected([self.api(), TimeoutError("private-string")])
        self.rejected(self.limited() + [self.response(f"{self.digest}  {self.package}".encode()),
                                        self.response(b"wrong")])
        self.dest.write_bytes(b"keep")
        self.connection.side_effect = [self.api()]
        with self.assertRaises(SetupError):
            updates.download(self.version, self.dest, self.stages.append)
        self.assertEqual(self.dest.read_bytes(), b"keep")

    def test_total_deadline_covers_slow_stream_even_without_socket_timeout(self):
        body = self.response(self.payload)
        read = body.read1
        with patch.object(updates, "monotonic", return_value=10) as clock:
            def slow_read(limit):
                clock.return_value += 160
                return read(limit)
            body.read1 = slow_read
            self.rejected([self.api(), body])
        self.assertTrue(body.closed)
        self.assertEqual(self.stages, ["downloading"])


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
