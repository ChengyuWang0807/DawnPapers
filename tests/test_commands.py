"""真实参数解析、内置 SQLite 和独立配置，不访问正式库、定时任务或模型。"""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from dawn_papers import ai_cli, cli, collect, jobs, publication, store
from test_jobs import TempLibrary
from test_publication import DAY, entry


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/dawn-papers/scripts/dawn.ps1"


class CommandLibrary(TempLibrary):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.base / "空白配置")}))
        self.enterContext(patch.object(ai_cli, "run", side_effect=AssertionError("禁止模型调用")))
        self.fetch = self.enterContext(patch.object(collect, "fetch", side_effect=AssertionError("禁止联网")))
        self.database = self.folder / store.DATABASE

    def publish(self):
        (self.folder / "paper.pdf").write_bytes(b"%PDF-1.7\nsynthetic")
        (self.folder / "paper.png").write_bytes(b"\x89PNG\r\n\x1a\nsynthetic")
        with store.open_library(self.folder, writable=True) as (db, _):
            publication.publish(db, self.folder, DAY, [entry("paper", paper=True), entry("blog")], [])

    def command(self, *args, code=0, stdin=""):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(sys, "stdin", StringIO(stdin)):
            try:
                actual = cli.main(["--config", str(self.config), *args])
            except SystemExit as exc:
                actual = exc.code
        self.assertEqual(actual, code, (out.getvalue(), err.getvalue()))
        if code == 2:
            return
        return json.loads((err if code else out).getvalue())


class CommandTests(CommandLibrary):
    def test_read_card_pdf_and_search_only_local(self):
        self.publish()
        self.assertEqual(self.command("status")["days"], [DAY])
        self.assertEqual(len(self.command("read", "--day", DAY)["cards"]), 2)
        result = self.command("search", "合成", "--pdf", "--direction", "模型训练")
        self.assertEqual(result["total"], 1)
        item = result["items"][0]
        self.assertNotIn("feedback", item)
        detail = self.command("read", "--card", item["card_id"])
        ref = detail["evidence"][0]
        self.assertEqual(ref["page"], 1)
        self.assertEqual(Path(ref["pdf"]), self.folder / "paper.pdf")
        self.assertEqual(Path(ref["preview"]), self.folder / "paper.png")
        self.assertIsNone(detail["summary_path"])
        self.command("export")
        self.assertTrue(Path(self.command("read", "--card", "c-paper")["summary_path"]).is_file())
        self.fetch.assert_not_called()

    def test_preference_stdin_clear_and_independent_config(self):
        value = "优先看显存优化\n少看语音合成"
        self.command("preference", "--set", "-", stdin=value)
        self.command("preference", "--set", "  ", code=1)
        self.assertEqual(self.command("preference")["research_preference"], value)
        self.assertEqual(self.command("preference", "--clear")["research_preference"], "")
        self.assertFalse(Path(os.environ["LOCALAPPDATA"]).exists())
        self.assertEqual(self.command("search")["items"], [])

    def test_bad_inputs_and_abbreviated_writes_rejected(self):
        for args in (("read", "--day", "2026-02-30"), ("read", "--card", "../paper"),
                     ("search", "--page", "0"), ("lookup", "我的内部账号"),
                     ("append", "--topic", "   ")):
            with self.subTest(args=args):
                self.assertIn("error", self.command(*args, code=1))
        for args in (("lookup", "Agent", "--count", "0"), ("append", "--count", "51"),
                     ("preference", "--set", "x", "--clear"), ("preference", "--cl")):
            with self.subTest(args=args):
                self.command(*args, code=2)
        self.fetch.assert_not_called()

    def test_append_fifty_passes_requested_count(self):
        with patch.object(jobs.Jobs, "submit", return_value={"target": 50}) as submit:
            self.command("append", "--count", "50")
        self.assertEqual(submit.call_args.kwargs["batch"], 50)
        self.fetch.assert_not_called()

    def test_bad_append_cannot_release_an_existing_draft(self):
        with patch.object(jobs.Jobs, "release") as release:
            for topic in ("", "我的内部账号", "https://example.org"):
                self.command("append", "--topic", topic, code=1)
            release.assert_not_called()

    def test_lookup_does_not_open_library(self):
        self.fetch.side_effect = None
        self.fetch.return_value = ([], [{"status": "empty"}])
        with patch.object(store, "open_library", side_effect=AssertionError("只查公开资料")):
            result = self.command("lookup", "生成式推荐论文")
        self.assertEqual(result, {"items": [], "coverage": [{"status": "empty"}]})
        self.assertIn("generative recommendation", self.fetch.call_args.kwargs["queries"])

    @unittest.skipUnless(os.name == "nt", "仅 Windows 入口")
    def test_skill_from_unrelated_directory_with_relative_config(self):
        config = self.base / "验证 配置"
        self.config.rename(config)
        self.config = config
        self.publish()
        source = self.base / "旧 反馈.json"
        source.write_text('{"version":1,"items":{"c-paper":{"saved":true}}}', "utf-8")
        shell = shutil.which("powershell.exe")
        linked = self.base / "独立 入口" / "scripts" / "dawn.ps1"
        linked.parent.mkdir(parents=True)
        shutil.copyfile(SCRIPT, linked)
        (linked.parent.parent / "application.txt").write_text(str(ROOT), encoding="utf-8-sig")
        # 调用目录里即便有同名包也不能替换产品入口。
        (self.base / "dawn_papers.py").write_text("raise RuntimeError", encoding="utf-8")
        for script, args, expected in (
            (SCRIPT, ["preference", "--set", "关注 Agent 工具"], "关注 Agent 工具"),
            (linked, ["import-feedback", source.name], 1),
        ):
            run = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                  "-File", str(script), "--config", config.name, *args],
                                 cwd=self.base, capture_output=True, timeout=20, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            output = json.loads(run.stdout)
            self.assertEqual(output.get("research_preference", output.get("changed")), expected)
        self.assertEqual(self.command("preference")["research_preference"], "关注 Agent 工具")
        self.assertEqual(self.command("search", "--view", "favorite")["total"], 0)
