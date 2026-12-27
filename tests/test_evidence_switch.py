"""同日期、同编号的两个临时库不可通过旧阅读链接串读。"""

from contextlib import closing
from http.client import HTTPConnection
import json
from urllib.parse import urlencode
import unittest

from dawn_papers import reading, store

if __package__:
    from . import test_backend
else:
    import test_backend


class EvidenceSwitchTests(unittest.TestCase):
    def setUp(self):
        # 只复用临时服务、模拟选择器和写请求，不继承后端测试用例。
        self.client = test_backend.BackendTests()
        self.addCleanup(self.client.doCleanups)
        self.client.setUp()
        self.a = self.client.folder
        self.b = self.client.base / "第二个库"
        self.b.mkdir()
        self.expected = {}
        for folder, marker in ((self.a, "A"), (self.b, "BBB")):
            store.create_library(folder, store.DEFAULTS)
            self.client.folder = folder
            issues, assets = self.client.sample_issues()
            issues[0]["cards"][0]["detail"] = f"仅属于 {marker} 的正文"
            # 同相对路径、同附件编号，字节和长度均不同，HEAD 也可区分。
            contents = {}
            for key, relative in assets.items():
                contents[key] = f"{marker}-{key}".encode()
                (folder / relative).write_bytes(contents[key])
            reading.install_issues(folder, issues, assets)
            self.expected[folder] = (issues[0], contents)
        self.first = self.associate(self.a, "first-a")

    def associate(self, folder, operation):
        client = self.client
        client.picker.return_value = folder
        preview = client.pick()
        self.assertEqual(preview["result"], "existing")
        ready = client.send("/setup/confirm", {
            "operation_id": operation, "library_epoch": client.epoch,
            "pick_id": preview["pick_id"],
        })
        self.assertNotEqual(ready["library_epoch"], client.epoch)
        self.assertEqual(ready["display_path"], str(folder))
        client.epoch = ready["library_epoch"]
        return client.epoch

    def fetch(self, method, path, status=200):
        # 原样发送查询串，避免通用客户端代填 epoch 或折叠重复参数。
        with closing(HTTPConnection(self.client.host, self.client.port, timeout=10)) as conn:
            conn.request(method, path)
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(response.status, status, (method, path))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            if method == "HEAD":
                self.assertEqual(body, b"")
            return body, response.headers

    def check_current(self, folder, epoch):
        issue, contents = self.expected[folder]
        query = "?" + urlencode({"epoch": epoch})
        body, _ = self.fetch("GET", "/issues/" + issue["day"] + query)
        self.assertEqual(json.loads(body), issue)
        for key, payload in contents.items():
            for method in ("GET", "HEAD"):
                body, headers = self.fetch(method, "/assets/" + key + query)
                self.assertEqual(int(headers["Content-Length"]), len(payload))
                self.assertEqual(headers.get_content_type(),
                                 "application/pdf" if key == "pdf-espa" else "image/png")
                if method == "GET":
                    self.assertEqual(body, payload)

    def check_rejected(self, query, status, code):
        issue, contents = self.expected[self.a]
        endpoints = [("GET", "/issues/" + issue["day"])]
        for key in contents:
            endpoints.extend((method, "/assets/" + key) for method in ("GET", "HEAD"))
        for method, path in endpoints:
            with self.subTest(method=method, path=path, query=query):
                body, headers = self.fetch(method, path + query, status)
                self.assertEqual(headers.get_content_type(), "application/json")
                if method == "GET":
                    self.assertEqual(json.loads(body)["code"], code)

    def test_exactly_one_nonempty_epoch(self):
        valid = urlencode({"epoch": self.first})
        for query in ("", "?epoch=", f"?{valid}&{valid}", f"?epoch=&{valid}"):
            self.check_rejected(query, 422, "invalid_input")

    def test_stale_epoch_before_first_association(self):
        old = self.client.boot["library_epoch"]
        self.check_rejected("?" + urlencode({"epoch": old}), 409, "stale_library")

    def test_same_day_and_asset_ids_after_round_trip(self):
        self.check_current(self.a, self.first)
        second = self.associate(self.b, "to-b")
        self.check_current(self.b, second)
        self.check_rejected("?" + urlencode({"epoch": self.first}), 409, "stale_library")

        third = self.associate(self.a, "back-a")
        self.assertNotEqual(third, self.first)
        self.check_current(self.a, third)
        for expired in (self.first, second):
            self.check_rejected("?" + urlencode({"epoch": expired}), 409, "stale_library")
