"""联合验收本机入口、实际页面与 API。使用临时配置，禁止触发目录窗口。"""

from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest


class LaunchTests(unittest.TestCase):
    def test_serve_page_and_bootstrap(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "local"
            log = Path(temp) / "startup.log"
            with log.open("wb") as stream, subprocess.Popen(
                [sys.executable, "-E", "-X", "utf8", "-m", "dawn_papers.cli",
                 "serve", "--port", "0"],
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "LOCALAPPDATA": str(config)},
                stdout=stream, stderr=subprocess.STDOUT,
            ) as process:
                try:
                    deadline = time.monotonic() + 20
                    while True:
                        output = log.read_text(encoding="utf-8", errors="replace")
                        match = re.search(r"http://127\.0\.0\.1:(\d+)/", output)
                        if match:
                            break
                        if process.poll() is not None or time.monotonic() >= deadline:
                            self.fail(output or "本机入口没有就绪")
                        time.sleep(0.05)
                    with closing(HTTPConnection("127.0.0.1", int(match[1]), timeout=10)) as conn:
                        def get(path):
                            conn.request("GET", path)
                            response = conn.getresponse()
                            self.assertEqual(response.status, 200, path)
                            return response.read()

                        page = get("/").decode("utf-8")
                        self.assertIn("朝闻道", page)
                        assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', page)
                        self.assertIn("/static/setup.js", assets)
                        for asset in assets:
                            self.assertTrue(get(asset))
                        self.assertEqual(json.loads(get("/bootstrap"))["state"], "unconfigured")
                        self.assertFalse((config / "DawnPapers").exists())
                finally:
                    if process.poll() is None:
                        process.terminate()
            # Windows 的 venv 启动器可能先于持有日志句柄的解释器退出。
            if os.name == "nt":
                deadline = time.monotonic() + 3
                while True:
                    try:
                        log.unlink()
                        break
                    except PermissionError as exc:
                        if exc.winerror != 32 or time.monotonic() >= deadline:
                            raise
                        time.sleep(0.05)
