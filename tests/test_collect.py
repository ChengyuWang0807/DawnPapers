"""独立的公开来源样本，不连外网。"""

from datetime import datetime
import gzip
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from dawn_papers import _feeds as feeds, _public as net, _updates as updates, collect, evidence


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
    def test_offline_daily_scan_advances_only_earliest_contiguous_days(self):
        from dawn_papers.publication_cache import _advance

        daily = next(iter(collect._sources([])))
        cursor = {daily.channel: "2026-06-02T08:00:00+08:00"}
        with patch.object(collect, "_sources", return_value=[daily]), patch.object(net, "get", return_value=b"[]") as get:
            rows, coverage = fetch(cursors=cursor)
        self.assertEqual(rows, [])
        self.assertEqual(len(coverage), 2)
        days = sorted(call.args[0][-10:] for call in get.call_args_list)
        self.assertEqual(days, [f"2026-06-{d:02d}" for d in (1, 2, 3, 10, 11, 12)])
        self.assertEqual(coverage[1]["gaps"], [["2026-06-04T00:00:00+08:00",
                                                "2026-06-10T00:00:00+08:00"]])
        progress = {}
        for report in coverage:
            _advance(progress, report)
        self.assertEqual(progress[daily.channel]["end"], "2026-06-04T00:00:00+08:00")

    def test_bad_today_does_not_hide_older_boards_or_advance_cursor(self):
        from dawn_papers.publication_cache import _advance

        daily = next(iter(collect._sources([])))
        now = NOW.replace(hour=0, minute=1)
        with patch.object(net, "get", side_effect=[
            HTTPError(daily.url, 400, "bad request", {}, None),
            json.dumps([{"paper": PAPER}]), b"[]", b"[]",
        ]) as get:
            rows, report = collect._read(daily, now, {}, False, lambda: False)
        self.assertEqual([call.args[0][-2:] for call in get.call_args_list], ["12", "11", "10", "09"])
        self.assertEqual([r["list_day"] for r in rows], ["2026-06-11"])
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["count"], 1)
        self.assertIn("HTTP 400", report["message"])
        self.assertEqual(report["gaps"], [["2026-06-12T00:00:00+08:00", now.isoformat()]])
        self.assertIsNone(report["covered"])
        state = {}
        _advance(state, report)
        self.assertIsNone(state[daily.channel]["end"])

    def test_failed_dates_clip_to_window_and_valid_empty_days_still_count(self):
        daily = next(iter(collect._sources([])))
        with patch.object(net, "get", side_effect=[b"[]", b"bad json", b"[]", TimeoutError]):
            rows, report = collect._read(daily, NOW, {}, False, lambda: False)
        self.assertEqual(rows, [])
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["gaps"], [
            ["2026-06-09T08:00:00+08:00", "2026-06-10T00:00:00+08:00"],
            ["2026-06-11T00:00:00+08:00", "2026-06-12T00:00:00+08:00"],
        ])
        with patch.object(net, "get", side_effect=TimeoutError) as network:
            _, failed = collect._read(daily, NOW, {}, False, lambda: False)
        self.assertEqual(network.call_count, 4)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["gaps"], [failed["requested"]])
        self.assertIsNone(failed["covered"])

    def test_offline_skipped_days_and_failed_day_are_both_reported(self):
        daily = next(iter(collect._sources([])))
        start = datetime.fromisoformat("2026-06-04T00:00:00+08:00")
        with patch.object(net, "get", side_effect=[b"[]", TimeoutError, b"[]"]):
            _, report = collect._read(daily, NOW, {}, False, lambda: False, (start, NOW))
        self.assertEqual(report["status"], "partial")
        self.assertIsNone(report["covered"])
        self.assertEqual(report["gaps"], [
            [start.isoformat(), "2026-06-10T00:00:00+08:00"],
            ["2026-06-11T00:00:00+08:00", "2026-06-12T00:00:00+08:00"],
        ])

    def test_midnight_is_exclusive_and_future_listings_are_skipped(self):
        daily = next(iter(collect._sources([])))
        midnight = NOW.replace(hour=0)
        future = dict(PAPER, submittedOnDailyAt=midnight.isoformat())
        with patch.object(net, "get", return_value=json.dumps([{"paper": future}])) as get:
            rows, report = collect._read(daily, midnight, {}, False, lambda: False)
        self.assertEqual(get.call_count, 3)
        self.assertNotIn("2026-06-12", get.call_args_list[0].args[0])
        self.assertFalse(rows)
        self.assertEqual(report["status"], "empty")

    def test_revision_without_its_own_time_does_not_reuse_v1_time(self):
        data = ATOM.replace(b"<updated>2026-06-11T00:00:00Z</updated>", b"")
        row, = feeds.xml(data, "arXiv")
        self.assertEqual(row["version"], "v2")
        self.assertIsNone(row["event_at"])
        self.assertTrue(row["published_at"])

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

    def test_targeted_products_use_fixed_urls_only_and_respect_boundaries(self):
        data = {"entries": [
            dict(lang="zh-CN", type="event", title="重置公告", published="2026-06-11",
                 product="Codex", source=POST),
            dict(lang="zh-CN", type="event", title="重置公告", published="2026-06-11",
                 product="Other", source=POST.replace("0001", "0002")),
            dict(lang="zh-CN", type="event", title="重置公告", published="2026-04-01",
                 product="Codex", source=POST.replace("0001", "0003"))]}
        def get(url, stop, **kwargs):
            if "resetnow.ai" in url:
                return json.dumps(data).encode()
            raise TimeoutError

        with patch.dict(updates._CACHE, clear=True), patch.object(net, "get", side_effect=get) as network:
            rows, reports = fetch(["Codex额度重置", "Codex usage reset"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], POST)
        self.assertTrue(all(r["covered"] is None for r in reports))
        urls = [call.args[0] for call in network.call_args_list]
        self.assertEqual(len(urls), len(set(urls)))
        self.assertTrue(all("?" not in url and "github.com" not in url for url in urls))
        self.assertTrue(all("Antigravity" not in r["channel"] for r in reports))

    def test_safe_aliases_never_dispatch_settings_or_general_scan(self):
        with patch.object(net, "get") as network:
            self.assertEqual(fetch(["我喜欢搜广推", "优先模型训推", "我的账号 Codex额度重置"]), ([], []))
            network.assert_not_called()
        feeds = list(collect._sources(["搜广推"]))
        self.assertEqual(len([f for f in feeds if "HF Papers" in f.channel]), 3)
        self.assertTrue(all(f.snapshot and f.channel.startswith("定向") for f in feeds))

    def test_release_truncation_and_actual_publication_time(self):
        repo = "openai/codex"
        source = next(x for x in collect._sources([]) if repo in x.channel)
        cursor = "2026-05-30T08:00:00+08:00"
        xml = b"""<feed><entry><updated>2026-06-10T00:00:00Z</updated>
        <link href="https://github.com/openai/codex/releases/tag/v3.1.0-rc1"/>
        <title>Test</title><content>Enabled the new offline document parser.</content></entry></feed>"""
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


class BackfillTests(unittest.TestCase):
    def test_independent_paging_filters_versions_without_claiming_coverage(self):
        cursor = "2026-06-11T20:00:00+08:00"
        latest = b"""<meta property="og:url" content="/openai/codex/releases/tag/rust-v1.0">
        released this <relative-time datetime="2026-05-26T01:00:00Z"></relative-time>
        <div class="markdown-body">Added selective cancellation of local tasks.</div>"""
        page = b"""<section data-release-anchor="release-v0.9">
        <a href="/openai/codex/releases/tag/v0.9">v0.9</a>
        released this <relative-time datetime="2026-05-18T12:00:00Z"></relative-time>
        <div class="markdown-body">Release 0.9</div></section>"""
        calls = []

        def get(url, stop, **kwargs):
            calls.append(url)
            if "daily_papers?month=" in url:
                return json.dumps([{"paper": PAPER}]).encode()
            if "export.arxiv.org" in url:
                return ATOM
            if "openai/codex/releases" in url:
                return page if "?page=2" in url else latest
            raise TimeoutError

        with patch.dict(updates._CACHE, clear=True), patch.object(net, "get", side_effect=get):
            rows, reports = collect.backfill(now=NOW, cursors={"回查 · Gemini API 更新日志": cursor},
                                             progress=lambda _: None, cancelled=lambda: False)
        self.assertTrue(any("start=60" in url for url in calls))
        self.assertTrue(any("month=2026-05" in url for url in calls))
        self.assertFalse(any("aistudio.google.com" in url or ".atom" in url for url in calls))
        self.assertTrue(all(r["channel"].startswith("回查 · ") for r in reports))
        self.assertTrue(all(r["covered"] is None and r["gaps"] for r in reports))
        self.assertEqual({r["status"] for r in reports}, {"failed", "partial"})
        release, = [r for r in rows if r["material"] == "release"]
        self.assertEqual(release["version"], "rust-v1.0")
        self.assertEqual(release["event_at"], "2026-05-26T01:00:00+00:00")
        self.assertEqual(len(rows), 2)

    def test_failed_first_page_keeps_other_page_and_gap(self):
        source = collect.Feed("回查 · HF Papers 月榜", "arXiv", collect.HF, feeds.hf_papers,
                              30, pages=("first", "second"), limited="有限回看")
        with patch.object(net, "get", side_effect=[TimeoutError, json.dumps([{"paper": PAPER}])]):
            rows, report = collect._read(source, NOW, {}, False, lambda: False)
        self.assertEqual(len(rows), 1)
        self.assertEqual(report["status"], "partial")
        self.assertIsNone(report["covered"])
        self.assertTrue(report["gaps"])

    def test_day_only_blog_and_public_path_examples(self):
        from dawn_papers.publication_cache import check_public

        rss = b"""<rss><channel><item><title>Plugin update</title>
        <link>https://deepmind.google/blog/demo/</link>
        <description>Example reads /tmp/demo/notes from the command.</description>
        <pubDate>2026-06-11</pubDate></item></channel></rss>"""
        blog, = feeds.xml(rss, "Google DeepMind")
        self.assertEqual(blog["date_precision"], "day")
        self.assertEqual(blog["event_at"], "2026-06-11T00:00:00+00:00")
        self.assertNotIn("/tmp/", blog["excerpt"])
        check_public(blog)

    def test_cancelled_scan_and_recent_cursors_skip_network(self):
        with patch.object(net, "get") as get:
            self.assertEqual(collect.backfill(now=NOW, cursors={}, progress=None, cancelled=lambda: True),
                             ([], []))
            get.assert_not_called()


class ChangelogTests(unittest.TestCase):
    def setUp(self):
        cache = patch.dict(updates._CACHE, clear=True)
        cache.start()
        self.addCleanup(cache.stop)

    def test_google_logs_use_real_dated_sections_and_reuse_original(self):
        md = b"""# Release notes
No date for this prediction.
## June 10, 2026 {#06-10-2026}
* **Example launch**: The new model is available on the free tier.
## May 10, 2026 {#05-10-2026}
* Earlier change."""
        feed = next(x for x in collect._sources([]) if x.url == updates.GEMINI)
        with patch.object(net, "get", return_value=md) as get:
            rows, report = collect._read(feed, NOW, {}, False, lambda: False)
            self.assertEqual(report["status"], "complete")
            self.assertEqual(len(rows), 1)
            row = dict(rows[0], event_id="g", excerpt="untrusted", original_title="wrong")
            refs, _ = evidence.verify(row, None, cancelled=lambda: False)
            self.assertEqual(row["event_at"], "2026-06-10T00:00:00+00:00")
            self.assertEqual(row["date_precision"], "day")
            self.assertEqual(row["phase"], "更新公告")
            self.assertIn("free tier", refs[0]["excerpt"])
            self.assertTrue(refs[0]["url"].endswith("#06-10-2026"))
            self.assertEqual(evidence.verify(dict(row, external_id="fake"), None, cancelled=lambda: False),
                             ([], {}))
            get.assert_called_once()
        with patch.object(net, "get", return_value=b"<h1>Updated today</h1>"):
            with self.assertRaises(ValueError):
                updates.read(updates.CHATGPT, lambda: False)

    def test_openai_logs_keep_only_dated_updates_and_skip_cli_mirror(self):
        xml = b"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
        <item><link>https://developers.openai.com/codex/changelog/#github-release-123</link></item>
        <item><title>New support</title><link>https://developers.openai.com/codex/changelog/#codex-new</link>
        <pubDate>Wed, 10 Jun 2026 00:00:00 GMT</pubDate>
        <content:encoded>Additional plugin support in the new desktop app.</content:encoded></item>
        </channel></rss>"""
        chat = (b"<h1>Unknown</h1><h2>Not dated</h2>Ignore."
                b"<h1>June 10, 2026</h1><h2>New price</h2><p>Only for eligible accounts.</p>")
        api = b"### June, 2026\n#### Jun 10\nFeature: model X is available for select users."
        for url, response in ((updates.CODEX, xml), (updates.CHATGPT, chat), (updates.OPENAI, api)):
            with patch.object(net, "get", return_value=response):
                row, = updates.read(url, lambda: False)
            self.assertEqual(row["published_at"], "2026-06-10T00:00:00+00:00")
            self.assertEqual(row["verification"], "pending")
            self.assertEqual(row["publisher"], "OpenAI")

    def test_mirrored_openai_log_keeps_anchored_id_and_both_sources(self):
        def pair(body, other, date="June 10, 2026"):
            xml = f"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
            <item><title>New support</title><link>{updates.CODEX}#codex-new</link>
            <pubDate>Wed, 10 Jun 2026 08:00:00 GMT</pubDate>
            <content:encoded>{body}</content:encoded></item></channel></rss>"""
            html = f"<h1>{date}</h1><h2>New support</h2><p>{other}</p>"
            rss, = updates._codex(xml.encode())
            help_row, = updates._chatgpt(html.encode())
            return dict(rss, discovered_via=["RSS"]), dict(help_row, discovered_via=["Help"])

        body = "The new desktop app supports additional plugins."
        for reverse in (False, True):
            rows = pair(body, body)
            row, = collect._merge(reversed(rows) if reverse else rows)
            self.assertEqual(row["external_id"], "ChatGPT 与 Codex/codex-new")
            self.assertEqual(row["url"], updates.CODEX)
            self.assertCountEqual(row["discovered_via"], ["RSS", "Help"])
        self.assertEqual(len(collect._merge(pair(body, body, "June 11, 2026"))), 2)
        rss, help_row = pair(body, body)
        help_row["related_external_id"] = "prior-id"
        merged, = collect._merge([rss, help_row])
        self.assertEqual(merged["related_external_id"], "prior-id")
        self.assertEqual(merged["external_id"], help_row["external_id"])
        self.assertEqual(len(collect._merge([dict(rss, related_external_id="another-id"), help_row])), 2)
        prefix = "Example " * 250
        self.assertEqual(len(collect._merge(pair(prefix + "Pro", prefix + "Plus"))), 2)

    def test_reset_index_is_only_a_lead(self):
        html = (b'<time id="archive-time-1900000000000000001" datetime="2025-03-13T01:44:34Z"></time>'
                b'<blockquote cite="https://x.com/_mohansolo/status/1900000000000000001">'
                b'<p>Everyone received all quota</p></blockquote>')
        row, = feeds.antigravity_leads(html)
        row["event_id"] = "q"
        self.assertIsNone(row["event_at"])
        with patch.object(net, "get", side_effect=TimeoutError):
            self.assertEqual(evidence.verify(row, None, cancelled=lambda: False), ([], {}))
        self.assertEqual(row["verification"], "pending")
        self.assertNotIn("phase", row)
        article = (b'<article id="rel-ide-2.0" data-release-time="1798070400000">'
                   b'New settings available for all users.</article>')
        with patch.object(net, "get", return_value=article):
            version, = updates.read(updates.ANTIGRAVITY, lambda: False)
        self.assertEqual(version["version"], "2.0")
        self.assertEqual(version["source_id"], "产品更新日志")

    def test_targeted_plugin_search_matches_public_repo_without_backdating(self):
        hn = {"hits": [{"url": "https://github.com/Test/demo/", "title": "Example skill",
                        "created_at": "2026-06-08T01:00:00Z"}]}
        with patch.object(net, "get", return_value=json.dumps(hn).encode()):
            results, coverage = fetch(["agent skills"])
        self.assertEqual(len(coverage), 5)
        item, = results
        self.assertEqual(item["source_id"], "GitHub")
        self.assertIsNone(item["published_at"])
        self.assertIsNone(item["event_at"])
        self.assertIn("Hacker News", item["discovered_via"][0])
        repo, = feeds.projects(b'{"items":[{"id":42,"full_name":"test/Demo","description":"skill"}]}')
        repo["discovered_via"] = ["GitHub"]
        self.assertEqual(repo["external_id"], item["external_id"])
        merged, = collect._merge([repo, item])
        self.assertEqual(merged["repository_id"], "42")
        self.assertEqual(len(merged["discovered_via"]), 2)

    def test_deadline_does_not_advance_any_channel(self):
        with patch.object(collect, "monotonic", side_effect=[0] + [66] * 100), patch.object(net, "get") as get:
            rows, coverage = fetch()
        get.assert_not_called()
        self.assertFalse(rows)
        self.assertTrue(coverage)
        self.assertTrue(all(c["status"] == "failed" and not c["covered"] for c in coverage))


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
