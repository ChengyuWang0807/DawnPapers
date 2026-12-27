"""替身子进程只运行本树 Python，绝不启动真实推理。"""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from dawn_papers import ai_cli


class LocationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}, clear=True))
        self.which = self.enterContext(patch.object(ai_cli.shutil, "which", return_value=None))
        self.lookup = self.enterContext(patch.object(ai_cli, "_installed_package", return_value=[]))

    def stub(self, name):
        exe = self.root / name
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.touch(mode=0o700)
        return str(exe)

    def test_desktop_runtime_without_path_and_stale_runtime(self):
        runtime = self.stub("桌面 应用/app/resources/codex.exe")
        os.environ["CODEX_APP_RUNTIME_CLI_PATH"] = f'"{runtime}"'
        self.assertEqual(ai_cli.find_codex(windows=True), runtime)
        self.which.assert_not_called()
        os.environ["CODEX_APP_RUNTIME_CLI_PATH"] = str(self.root / "old/codex.exe")
        installed = self.stub("Programs/Codex/resources/codex.exe")
        self.assertEqual(ai_cli.find_codex(windows=True), installed)
        self.lookup.assert_not_called()

    def test_store_package_without_path_or_runtime(self):
        package = self.root / "WindowsApps/OpenAI.Codex_合成版本"
        installed = self.stub(package / "app/resources/codex.exe")
        self.lookup.return_value = [Path(installed)]
        self.assertEqual(ai_cli.find_codex(windows=True), installed)
        self.lookup.assert_called_once_with()

    def test_no_relative_paths_or_command_wrappers(self):
        self.which.return_value = "codex.exe"
        os.environ["CODEX_APP_RUNTIME_CLI_PATH"] = self.stub("codex.cmd")
        with self.assertRaises(FileNotFoundError):
            ai_cli.find_codex(windows=True)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        exe = patch.object(ai_cli, "find_codex", return_value=sys.executable)
        exe.start()
        self.addCleanup(exe.stop)
        self.workdirs = []
        self.argv = []
        original = ai_cli._command

        def command(exe, root):
            self.workdirs.append(root)
            self.argv.append(original(exe, root))
            self.assertFalse((root / "result.json").exists())
            return [sys.executable, "-E", "-X", "utf8", "-B", "-c", self.program]

        fake = patch.object(ai_cli, "_command", command)
        fake.start()
        self.addCleanup(fake.stop)

    def invoke(self, program, *, stopped=lambda: False, timeout=10):
        self.program = program
        return ai_cli.run("中文资料，不能拼进参数", {"type": "object"},
                          cancelled=stopped, timeout=timeout)

    def test_private_stdin_usage_and_cleanup(self):
        with patch.dict(os.environ, {"PRIVATE_TEST_KEY": "do-not-inherit"}):
            for _ in range(2):
                result, usage = self.invoke("""
import sys, json, os
from pathlib import Path
assert json.loads(Path('schema.json').read_text('utf-8')) == {'type':'object'}
assert 'PRIVATE_TEST_KEY' not in os.environ
assert sys.stdin.buffer.read().decode('utf-8') == '中文资料，不能拼进参数'
print(json.dumps({'type':'thread.started'}))
print(json.dumps({'type':'item.completed','item':{'type':'agent_message'}}))
print(json.dumps({'type':'turn.completed','usage':{'output_tokens':4,'secret':'hidden'}}))
Path('result.json').write_text('{"cards":[]}', encoding='utf-8')
""")
                self.assertEqual(result, {"cards": []})
                self.assertEqual(usage, {"output_tokens": 4})
        self.assertNotEqual(*self.workdirs)
        for root, args in zip(self.workdirs, self.argv):
            self.assertFalse(root.exists())
            self.assertNotIn("中文资料", " ".join(args))
            self.assertEqual(args[-1], "-")
            self.assertIn("suppress_unstable_features_warning=true", args)
            for key, value in (("--sandbox", "read-only"), ("--web-search", "disabled"),
                               ("--cd", str(root)), ("--ask-for-approval", "never")):
                self.assertEqual(args[args.index(key) + 1], value)
            for flag in ("--ignore-user-config", "--no-subagents", "--no-read-memories",
                         "--skip-git-repo-check", "--ephemeral", "--no-daemon"):
                self.assertIn(flag, args)
            disabled = {args[i + 1] for i, arg in enumerate(args) if arg == "--disable"}
            self.assertTrue({"plugins", "shell_tool", "apps", "computer_use", "hooks"} <= disabled)

    def test_empty_missing_duplicate_or_failed_result_is_not_success(self):
        done = 'print(\'{"type":"turn.completed"}\')\n'
        data = "from pathlib import Path\nPath('result.json').write_text('{}')\n"
        for code in (done, data, done + data + "raise SystemExit(1)",
                     done + data.replace("{}", ""), done + data.replace("{}", '{"x":1,"x":2}'),
                     "print('not-json')\n" + done + data):
            with self.subTest(program=code), self.assertRaises((ValueError, OSError)):
                self.invoke(code)
        self.assertTrue(all(not d.exists() for d in self.workdirs))

    def test_reject_tool_events_even_if_completed(self):
        for kind in ("command_execution", "mcp_tool_call", "web_search", "file_change"):
            with self.subTest(kind=kind), self.assertRaises(ai_cli.InvalidResult):
                ai_cli._usage((json.dumps({"type": "item.started", "item": {"type": kind}})
                               + '\n{"type":"turn.completed"}').encode())

    def test_cancel_and_timeout_reap_child(self):
        start = time.monotonic()
        with self.assertRaises(ai_cli.Cancelled):
            self.invoke("import time; time.sleep(15)", stopped=lambda: bool(self.workdirs))
        with self.assertRaises(TimeoutError):
            self.invoke("import time; time.sleep(15)", timeout=0.1)
        self.assertLess(time.monotonic() - start, 10)
        self.assertTrue(all(not d.exists() for d in self.workdirs))
