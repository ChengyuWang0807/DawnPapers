"""开发骨架的离线自检，不启动正式服务。"""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

from dawn_papers import cli


ROOT = Path(__file__).resolve().parents[1]


def fixture(name):
    return json.loads((ROOT / "tests" / "fixtures" / name).read_text(encoding="utf-8"))


class SmokeTests(unittest.TestCase):
    def run_cli(self, command):
        return subprocess.run(
            [sys.executable, "-E", "-X", "utf8", "-m", "dawn_papers.cli", command],
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=15,
        )

    def test_help(self):
        result = self.run_cli("help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("朝闻道", result.stdout)

    def test_check(self):
        result = self.run_cli("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DawnPapers OK", result.stdout)

    def test_unknown_command(self):
        result = self.run_cli("unknown")
        self.assertEqual(result.returncode, 2)
        self.assertTrue(result.stderr)

    def test_sqlite_failure(self):
        error = io.StringIO()
        with patch.object(sqlite3, "connect", side_effect=sqlite3.Error("probe failed")) as connect:
            with redirect_stderr(error):
                self.assertEqual(cli.main(["check"]), 1)
            connect.assert_called_once_with(":memory:")
        self.assertIn("probe failed", error.getvalue())

    def test_wrong_environment(self):
        with patch.object(sys, "prefix", sys.base_prefix), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["check"]), 1)

    def test_setup_fixture(self):
        sample = fixture("setup.json")
        defaults = sample["boot"]["defaults"]
        self.assertEqual(len(set(defaults["directions"])), 9)
        settings = sample["ready"]["settings"]
        self.assertEqual(defaults | sample["create"]["settings"], settings)
        self.assertEqual(settings["directions"], [])
        self.assertEqual(settings, sample["existing"]["settings"])

    def test_reading_fixture(self):
        issue = fixture("reading.json")["issue"]
        evidence = {item["evidence_id"]: item for item in issue["evidence"]}
        self.assertEqual(len(evidence), len(issue["evidence"]))
        self.assertEqual({c["kind"] for c in issue["cards"]}, {"regular", "brief"})
        for card in issue["cards"]:
            self.assertTrue(card["evidence_ids"])
            for ref in card["evidence_ids"]:
                self.assertIn(evidence[ref]["event_id"], card["event_ids"])
            for claim in card.get("claims", []):
                self.assertIn(claim["evidence_id"], card["evidence_ids"])
                self.assertEqual(card[claim["field"]].count(claim["text"]), 1)
