"""独立的公开来源样本，不连外网。"""

from datetime import datetime
import gzip
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from dawn_papers import _feeds as feeds, _public as net, collect


NOW = datetime.fromisoformat("2026-06-12T08:00:00+08:00")
PAPER = {"id": "2606.11001", "title": "An Example", "summary": "Synthetic data",
         "publishedAt": "2026-06-10T00:00:00Z", "upvotes": 11}
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>http://arxiv.org/abs/2606.11001v2</id><title>An Example</title>
<author><name>Test Author</name></author><summary>Original abstract</summary>
<published>2026-06-08T10:00:00Z</published><updated>2026-06-11T00:00:00Z</updated>
</entry></feed>"""
POST = "https://x.com/thsottiaux/status/1900000000000000001"


def fetch(queries=None, cursors=None, cancelled=lambda: False):
    return collect.fetch(now=NOW, cursors=cursors or {}, queries=queries or [],
                         progress=lambda message: None, cancelled=cancelled)


class CollectTests(unittest.TestCase):
    def test_failure_empty_partial_and_dedup(self):
        def get(url, stop):
            if "daily_papers?date=" in url:
                return b"[]"
            if "daily_papers?sort=" in url:
                return json.dumps([{"paper": PAPER}]).encode()
            if "export.arxiv.org" in url:
                return ATOM
            if "resetnow.ai" in url:
                return json.dumps({"entries": [dict(lang="zh-CN", type="event", title="Test",
                                                   product="Codex", published="2026-06-11",
                                                   source=POST, summary="聚合站线索")]}).encode()
            if "codex-reset.com" in url:
                return json.dumps({"events": [dict(summary="Test", url=POST,
                                                  announced_at="2026-06-11T01:23:45Z")]}).encode()
            if "deepmind.google" in url:
                return b"<html>challenge</html>"
            raise TimeoutError("private detail")

        with patch.object(net, "get", side_effect=get):
            rows, coverage = fetch()
        self.assertEqual(len(rows), 2)
        paper, post = rows
        self.assertEqual(paper["external_id"], PAPER["id"])
        self.assertEqual(paper["version"], "v2")
        self.assertEqual(paper["heat"], 11)
        self.assertEqual(paper["authors"], ["Test Author"])
        self.assertEqual(paper["discovered_via"], ["arXiv", "HF Papers 热榜"])
        self.assertEqual(post["discovered_via"], ["ResetNow", "Tibo Radar"])
        self.assertEqual(post["verification"], "pending")
        self.assertEqual(post["source_id"], "X")
        self.assertNotIn("phase", post)
        states = {x["channel"]: x for x in coverage}
        self.assertEqual(states["HF Papers 日榜"]["status"], "empty")
        self.assertEqual(states["arXiv"]["status"], "partial")
        for channel in ("Google DeepMind", "OpenAI 官方博客"):
            self.assertEqual(states[channel]["status"], "failed")
            self.assertIsNone(states[channel]["covered"])
            self.assertTrue(states[channel]["gaps"])
        self.assertNotIn("private detail", json.dumps(coverage))

    def test_two_explicit_revisions_are_not_one_event(self):
        rows = [feeds.paper(PAPER["id"] + v, PAPER["title"], "text", [], discovered_via=[source])
                for v, source in (("", "HF"), ("v1", "arXiv"), ("v2", "arXiv"))]
        found = {r["version"]: r["discovered_via"] for r in collect._merge(rows)}
        self.assertEqual(found, {"v1": ["arXiv"], "v2": ["arXiv", "HF"]})

    def test_targeted_search_protects_terms_and_cursors(self):
        def get(url, stop):
            self.assertIn("attention", url)
            if "papers/search" in url:
                return json.dumps([{"paper": PAPER}]).encode()
            if "export.arxiv" in url:
                return ATOM
            return b'{"items":[]}' if "repositories" in url else b"[]"

        with patch.object(net, "get", side_effect=get) as network:
            rows, coverage = fetch(["attention", "attention", "https://invalid.invalid", "extra"])
            self.assertEqual(network.call_count, 4)
            self.assertEqual(len(rows), 1)
            self.assertTrue(all(row["covered"] is None for row in coverage))
            network.reset_mock()
            self.assertEqual(fetch(["me@example.org", r"C:\private", "sk-example"]), ([], []))
            self.assertEqual(fetch(cancelled=lambda: True), ([], []))
            network.assert_not_called()

    def test_release_truncation_and_actual_publication_time(self):
        repo = "openai/codex"
        source = next(x for x in collect._sources([]) if repo in x.channel)
        cursor = "2026-05-30T08:00:00+08:00"
        xml = b"""<feed><entry><updated>2026-06-10T00:00:00Z</updated>
        <link href="https://github.com/openai/codex/releases/tag/v3.1.0-rc1"/>
        <title>Test</title><content>Changes</content></entry></feed>"""
        with patch.object(net, "get", return_value=xml):
            rows, cov = collect._read(source, NOW, {source.channel: cursor}, False, lambda: False)
        self.assertEqual(rows[0]["version"], "v3.1.0-rc1")
        self.assertIsNone(rows[0]["event_at"])
        self.assertEqual(cov["requested"][0], "2026-05-29T08:00:00+08:00")
        self.assertEqual(cov["status"], "partial")
        self.assertIsNone(cov["covered"])

    def test_rss_complete_and_unsafe_xml(self):
        source = next(x for x in collect._sources([]) if x.channel == "Google DeepMind")
        rss = b"""<rss><channel><item><title>Example</title><link>https://deepmind.google/blog/a/</link>
        <pubDate>Thu, 11 Jun 2026 03:00:00 GMT</pubDate><description>Text</description></item>
        <item><title>Old</title><link>https://deepmind.google/blog/b/</link>
        <pubDate>Thu, 28 May 2026 03:00:00 GMT</pubDate></item></channel></rss>"""
        with patch.object(net, "get", return_value=rss):
            rows, cov = collect._read(source, NOW, {}, False, lambda: False)
        self.assertEqual(len(rows), 1)
        self.assertEqual(cov["covered"], cov["requested"])
        with self.assertRaises(ValueError):
            list(feeds.xml(b"<!DOCTYPE feed><feed/>", "arXiv"))


class PublicTests(unittest.TestCase):
    def test_gzip_rss_is_bounded_even_when_identity_requested(self):
        url = "https://deepmind.google/blog/rss.xml"
        with patch.object(net, "_pace"), patch.object(net, "build_opener") as factory:
            def read(raw):
                response = BytesIO(raw)
                response.status = 200
                response.headers = {"Content-Encoding": "gzip"}
                factory.return_value.open.return_value = response
                return net.get(url, lambda: False, limit=128)

            xml = b"<rss><channel></channel></rss>"
            self.assertEqual(read(gzip.compress(xml)), xml)
            for payload in (gzip.compress(b"x"*129), gzip.compress(xml)[:-1], b"invalid"):
                with self.assertRaises(ValueError):
                    read(payload)

    def test_host_allowlist_and_redirect(self):
        with patch.object(net, "_pace"), patch.object(net, "build_opener") as factory:
            url = "https://arxiv.org/abs/2401.12345"
            fetcher = factory.return_value.open
            for bad in ("file:///test", "https://arxiv.org.example.org/", "http://arxiv.org/",
                        "https://arxiv.org@127.0.0.1/", "https://github.com:99/path"):
                with self.assertRaises(ValueError):
                    net.get(bad, lambda: False)
            fetcher.assert_not_called()
            fetcher.side_effect = HTTPError(url, 301, "", {"Location": "https://example.org/"}, None)
            with self.assertRaises(ValueError):
                net.get(url, lambda: False)
            self.assertEqual(fetcher.call_count, 1)

    def test_stream_limits_short_response_and_cancel(self):
        with patch.object(net, "_pace"), patch.object(net, "build_opener") as factory:
            for length in (None, "6", "60"):
                response = BytesIO(b"short")
                response.status = 200
                response.headers = {"Content-Length": length}
                factory.return_value.open.return_value = response
                with self.assertRaises(ValueError):
                    net.get("https://arxiv.org/", lambda: False, limit=10 if length else 4)
                self.assertTrue(response.closed)
            response = BytesIO(b"partial")
            response.status = 200
            response.headers = {}
            factory.return_value.open.return_value = response
            with self.assertRaises(InterruptedError):
                net.get("https://arxiv.org/", Mock(side_effect=[False, True]))
