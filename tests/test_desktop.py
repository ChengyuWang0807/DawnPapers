"""只启动临时配置的回环服务。绝不打开浏览器、文件夹或计划任务。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from dawn_papers import desktop


class DesktopTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "临时 配置"
        browser = patch.object(desktop.webbrowser, "open", return_value=True)
        self.open = browser.start()
        self.addCleanup(browser.stop)

    def test_concurrent_launch_occupied_port_reuse_and_stop(self):
        children = []
        start = desktop._start

        def spawn(*args):
            child = start(*args)
            children.append(child)
            return child

        def cleanup():
            desktop.stop(self.config)
            for child in children:
                child.wait(timeout=15)

        self.addCleanup(cleanup)
        requests = []

        class Other(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, list(self.headers)))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"not DawnPapers")

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Other) as other:
            thread = Thread(target=other.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(desktop, "_start", side_effect=spawn), ThreadPoolExecutor(2) as pool:
                    def launch():
                        return desktop.launch(self.config, open_browser=False, port=other.server_port)
                    a, b = pool.submit(launch), pool.submit(launch)
                    url = a.result()
                    self.assertEqual(url, b.result())
                    self.assertEqual(len(children), 1)
                self.assertFalse(requests)
                self.open.assert_not_called()
                address = urlsplit(url)
                self.assertEqual(address.hostname, "127.0.0.1")
                self.assertNotEqual(address.port, other.server_port)
                self.assertEqual(desktop.launch(self.config, port=0), url)
                self.open.assert_called_once_with(url)
                self.assertFalse(desktop.stop(self.config, build="另一版"))
                self.assertFalse(desktop.stop(self.config.parent / "另一个配置"))

                with closing(HTTPConnection(address.hostname, address.port, timeout=5)) as conn:
                    conn.request("GET", "/bootstrap")
                    response = conn.getresponse()
                    self.assertEqual(json.loads(response.read())["state"], "unconfigured")
                    headers = {"Origin":url.rstrip("/"), "X-Session-Token":response.headers["X-Session-Token"]}
                    for method, path, status in [("POST", desktop._STOP, 403),
                                                 ("POST", desktop._HEALTH, 405), ("GET", "/", 200)]:
                        conn.request(method, path, headers=headers)
                        response = conn.getresponse()
                        self.assertEqual(response.status, status)
                        response.read()

                # 即使本地记录失真，也不把会话、停止凭据交给占用者。
                folder = desktop._runtime(self.config, None)
                record = folder / "instance.json"
                before = record.read_bytes()
                try:
                    record.write_text(json.dumps({"port": other.server_port, "secret": "00" * 32}))
                    with self.assertRaisesRegex(RuntimeError, "身份"):
                        desktop.stop(self.config)
                    self.assertEqual(len(requests), 1)
                    self.assertEqual(requests[0][0], desktop._HEALTH)
                    self.assertFalse({"X-Dawn-Stop", "X-Session-Token"}.intersection(requests[0][1]))
                finally:
                    record.write_bytes(before)
            finally:
                other.shutdown()
                thread.join(timeout=5)

        self.assertTrue(desktop.stop(self.config))
        self.assertFalse(desktop.stop(self.config))
        self.assertFalse(record.exists())
        self.assertFalse((self.config / "location.json").exists())

    def test_service_survives_parent_and_reuses_explicit_build(self):
        self.addCleanup(desktop.stop, self.config, build="test-build")
        command = ("from pathlib import Path; import sys; from dawn_papers.desktop import launch; "
                   "print(launch(Path(sys.argv[1]), open_browser=False, port=0, build='test-build'))")
        parent = subprocess.run([sys.executable, "-E", "-B", "-X", "utf8", "-c", command, str(self.config)],
                                cwd=desktop._ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                capture_output=True, text=True, timeout=35, check=True)
        with patch.object(desktop, "_start", side_effect=AssertionError("不应重复启动")):
            url = desktop.launch(self.config, open_browser=False, port=0, build="test-build")
            self.assertEqual(url, parent.stdout.strip())
        self.assertFalse(desktop.stop(self.config))
        self.assertTrue(desktop.stop(self.config, build="test-build"))

    def test_hidden_interpreter_and_program_identity(self):
        with patch.object(subprocess, "Popen") as spawn:
            folder = desktop._runtime(self.config, "v1")
            self.assertNotEqual(folder, desktop._runtime(self.config, "v2"))
            with patch.dict(os.environ, {"LOCALAPPDATA":str(self.config.parent)}):
                self.assertNotEqual(desktop._runtime(None, "v1"),
                                    desktop._runtime(self.config.parent / "DawnPapers", "v1"))
            desktop._start(folder, 0, False)
            args, opts = spawn.call_args
            self.assertEqual(args[0][1:7], ["-E", "-B", "-X", "utf8", "-m", "dawn_papers.desktop"])
            if os.name == "nt":
                self.assertEqual(Path(args[0][0]).name, "pythonw.exe")
                self.assertTrue(opts["creationflags"] & subprocess.CREATE_NO_WINDOW)
            for port in (True, -1, 65536):
                with self.assertRaises(ValueError):
                    desktop.launch(self.config, port=port)
            self.assertEqual(spawn.call_count, 1)

    def test_switch_blocks_official_launch(self):
        check = Mock(return_value=True)
        with patch.dict(os.environ, LOCALAPPDATA=str(self.config)), patch.dict(
                sys.modules, {"dawn_papers.upgrader": SimpleNamespace(is_switching=check)}), \
                patch.object(desktop, "_start") as start:
            with self.assertRaisesRegex(RuntimeError, "切换版本"):
                desktop.launch()
            check.assert_called_once_with((self.config / "DawnPapers").resolve())
            start.assert_not_called()
            self.open.assert_not_called()

    def test_restart_on_strict_port_checks_before_release_and_stops_failed_child(self):
        # 使用真实无控制台子进程和回环 HTTP，配置及版本信息完全隔离。
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.config)))
        package = self.enterContext(patch("dawn_papers.updates.installed",
                                          return_value=SimpleNamespace(current="1.0.5")))
        folder = desktop._runtime(None, None)
        children = []
        popen = subprocess.Popen
        code = """
import os, sys, runpy
from dawn_papers import updates, scheduled
updates.installed = lambda config: updates.Updates(config, '1.0.5')
scheduled.on_start = lambda *args: os._exit(11)
sys.argv = ['desktop', *sys.argv[1:]]
runpy.run_module('dawn_papers.desktop', run_name='__main__')
"""

        def spawn(command, **options):
            self.assertEqual(command[7], "--serve")
            child = popen([*command[:5], "-c", code, *command[7:]], **options)
            children.append(child)
            return child

        self.enterContext(patch.object(desktop.subprocess, "Popen", side_effect=spawn))
        for port in (0, -1, 65536, True):
            with self.assertRaises(ValueError):
                desktop.restart(port)
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            port = other.getsockname()[1]
            with self.assertRaises(RuntimeError):
                desktop.restart(port)
            self.assertIsNotNone(children[-1].poll())
            self.assertEqual(other.getsockname()[1], port)

        http = desktop._http
        probes = []

        def inspect(port, path, **options):
            if path == "/bootstrap":
                probes.append((http(port, "/library")[0], http(port, "/tasks", post=True)[0]))
            return http(port, path, **options)

        package.return_value.current = "1.0.6"
        with patch.object(desktop, "_http", side_effect=inspect), self.assertRaisesRegex(RuntimeError, "版本"):
            desktop.restart(port)
        self.assertEqual(probes, [(503, 503)])
        self.assertIsNotNone(children[-1].poll())
        self.assertFalse(desktop._running(folder))
        self.assertFalse((folder / "instance.json").exists())

        package.return_value.current = "1.0.5"
        desktop.restart(port)
        self.addCleanup(children[-1].wait, timeout=15)
        self.addCleanup(desktop.stop)
        self.assertEqual(desktop._verified(folder)[0], port)
        with self.assertRaisesRegex(RuntimeError, "尚未退出"):
            desktop.restart(port)
        self.assertEqual(len(children), 3)
        self.assertIsNone(children[-1].poll())
        self.assertEqual(json.loads(http(port, "/bootstrap")[2])["state"], "unconfigured")
        self.assertTrue(desktop.stop())
        self.assertEqual(children[-1].wait(timeout=15), 0)

    def test_update_port_is_only_exposed_by_official_desktop(self):
        folder = desktop._runtime(self.config, None)
        folder.mkdir(parents=True)
        for official in (False, True):
            app = SimpleNamespace(state=SimpleNamespace(jobs=None))
            with patch("dawn_papers.web.create_app", return_value=app), patch("uvicorn.Server"), \
                    patch.object(desktop, "_controls"), patch.object(desktop, "Thread"):
                desktop._serve(folder, 0, official)
            self.assertEqual(hasattr(app.state, "update_port"), official)
            if official:
                self.assertGreater(app.state.update_port, 0)

    def test_business_get_blocks_stop_and_busy_probe_can_read(self):
        from fastapi import FastAPI, Request, Response

        folder, key = desktop._runtime(self.config, None), secrets.token_bytes(32)
        proof = desktop._proof(key, folder.name, "stop").encode()
        stop = Request({"type":"http", "headers":[(b"x-dawn-stop", proof)]})
        app, server = FastAPI(), SimpleNamespace(should_exit=False)
        app.get("/tasks")(lambda: None)
        desktop._controls(app, server, folder, key, 1234)
        shutdown = next(r.endpoint for r in app.routes if r.path == desktop._STOP)
        drain = app.user_middleware[0].kwargs["dispatch"]

        async def check(request):
            self.assertEqual((await shutdown(stop)).status_code, 409)
            self.assertFalse(server.should_exit)
            return Response(status_code=200)

        for path in ("/library", "/issues/2026-12-27"):
            request = Request({"type":"http", "method":"GET", "path":path, "headers":[]})
            self.assertEqual(asyncio.run(drain(request, check)).status_code, 200)
        with patch.object(desktop, "_busy", return_value=False):
            self.assertEqual(asyncio.run(shutdown(stop)).status_code, 204)

    def test_stop_keeps_active_job_and_refuses_uncertain_status(self):
        from fastapi import FastAPI, Request

        folder, key = desktop._runtime(self.config, None), secrets.token_bytes(32)
        proof = desktop._proof(key, folder.name, "stop").encode()
        request = Request({"type":"http", "headers":[(b"x-dawn-stop",proof)]})
        for state, status in [("running",409), ("unknown",409), ("done",204), ("retry_wait",204)]:
            server = SimpleNamespace(should_exit=False)
            app = FastAPI()
            app.get("/tasks")(lambda: None)
            desktop._controls(app, server, folder, key, 1234)
            route = next(r for r in app.routes if r.path == desktop._STOP)
            replies = [(200, {}, b'{"state":"ready","library_epoch":"a/1"}'),
                       (200, {}, json.dumps({"job":{"status":state}}).encode())]
            with patch.object(desktop, "_http", side_effect=replies) as http:
                response = asyncio.run(route.endpoint(request))
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.headers.get("X-Dawn-Pid"), str(os.getpid()) if status == 204 else None)
                self.assertEqual(server.should_exit, status == 204)
                self.assertEqual(http.call_args.args[1], "/tasks?epoch=a%2F1")
