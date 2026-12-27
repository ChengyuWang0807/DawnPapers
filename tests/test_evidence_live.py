"""公开核验的离线回归。仅用合成 PDF 和内存响应。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from dawn_papers import evidence


def sample_pdf(version="v2", title="Synthetic Study", pages=None):
    """用标准 PDF 文本指令造样本，不借用任何论文文件。"""
    pages = pages or [
        [title, "Abstract", "We evaluate a limited artificial benchmark. " * 4, "arXiv:2401.12345" + version],
        ["Table 1. Main results", "Dataset accuracy baseline 2.5% versus 7.1%. " * 6],
    ]
    kids = " ".join(f"{4 + 2*i} 0 R" for i in range(len(pages)))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Count {len(pages)} /Kids [{kids}] >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for lines in pages:
        commands = "BT /F1 10 Tf 20 750 Td 16 TL\n"
        for line in lines:
            commands += "".join(f"({line[i:i+70]}) Tj T*\n" for i in range(0, len(line), 70))
        commands += "ET\n"
        objects.extend([
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)+2} 0 R >>",
            f"<< /Length {len(commands)} >>\nstream\n{commands}endstream",
        ])
    out = "%PDF-1.5\n"
    offsets = []
    for index, value in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n{value}\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n"
    out += "".join(f"{off:010} 00000 n \n" for off in offsets)
    out += f"trailer << /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF"
    return out.encode()


class VerifyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="dp-evidence-")
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.paper = dict(material="paper", source_id="arXiv", external_id="2401.12345",
                          event_id="e1", work_id="w1", original_title="Synthetic Study",
                          published_at="2024-01-01T00:00:00+00:00", event_at="2024-01-07T00:00:00Z",
                          url="https://arxiv.org/abs/2401.12345", verification="pending")
        self.release = dict(material="release", event_id="r1", work_id="w2", version="v2.0",
                            source_id="GitHub Releases",
                            url="https://github.com/openai/codex/releases/tag/v2.0",
                            verification="pending", excerpt="Do not rely on the feed alone")
        mock = patch.object(evidence.net, "get")
        self.get = mock.start()
        self.addCleanup(mock.stop)

    def verify(self, row, cancelled=lambda: False):
        return evidence.verify(row, self.folder, cancelled=cancelled)

    def test_pdf_line_end_hyphen_stays_readable(self):
        import pypdfium2 as pdfium
        from contextlib import closing
        with closing(pdfium.PdfDocument(sample_pdf(pages=[["We test on Example-", "Hard."]]))) as doc:
            self.assertEqual(evidence._text(doc, 0), "We test on Example-Hard.")

    def check_selected_page(self, tables, expected, label):
        self.paper["version"] = "v2"
        first = ["Synthetic Study", "Abstract", "We evaluate the complete system on two public benchmarks.",
                 "Our system improves success rates on DemoBench and SYNTH.",
                 "Accuracy reaches 76.5% with the same evaluation budget.", "arXiv:2401.12345v2"]
        self.get.return_value = sample_pdf(pages=[first, *tables])
        refs, assets = self.verify(self.paper)
        self.assertEqual([r["page"] for r in refs], [1, expected])
        self.assertIn(label, refs[1]["excerpt"])
        self.assertEqual(len(assets), 3)

    def test_main_benchmarks_beat_dense_training_ablation_and_appendix_tables(self):
        dense = "Dataset training baseline accuracy 90.1% 92.3% 95.8% " * 14
        self.check_selected_page([
            ["Table 1. Training set composition: DemoBench and SYNTH.", dense],
            ["Table 2. Ablation study on DemoBench and SYNTH.", dense],
            ["Main results", "Table 3. Success rates on DemoBench and SYNTH.",
             "Our method achieves 76.5% accuracy. See Appendix A for details.",
             "Both methods use the same budget and the same test split. " * 3],
            ["Appendix A. Extra results", "Table 4. DemoBench and SYNTH.", dense],
        ], 4, "Table 3")

    def test_component_removal_is_not_the_primary_comparison(self):
        self.check_selected_page([
            ["Table 1. Comparison on DemoBench.", "Accuracy 71.2% for each system. " * 7],
            ["Table 2. Progressive removal of individual components.",
             "DemoBench and SYNTH accuracy 76.5% 72.1% 75.3% 77.5%. " * 7],
        ], 2, "Comparison")

    def test_page_with_matching_metric_and_benchmark_wins(self):
        self.check_selected_page([
            ["Table 1. Latency on AnotherSet.", "Inference benchmark, 18.5 ms and 30.2 ms. " * 10],
            ["Table 2. Accuracy on DemoBench.", "The success rates are 76.5% and 71.2%. " * 6],
        ], 3, "76.5%")

    def test_verified_revision_physical_pages_and_render(self):
        self.get.side_effect = [
            b'<meta property="og:url" content="https://arxiv.org/abs/2401.12345v2">'
            b'<meta name="citation_title" content="Synthetic Study">'
            b'<strong><a href="/abs/2401.12345v1">[v1]</a></strong> Tue, 2 Jan 2024 12:30:00 UTC (20 KB)'
            b'<strong>[v2]</strong> Mon, 8 Jan 2024 01:02:03 UTC',
            sample_pdf(),
        ]
        refs, assets = self.verify(self.paper)
        self.assertEqual(self.get.call_args.args[0], "https://arxiv.org/pdf/2401.12345v2")
        self.assertEqual(self.paper["published_at"], "2024-01-02T12:30:00+00:00")
        self.assertEqual(self.paper["event_at"], "2024-01-08T01:02:03+00:00")
        self.assertEqual(self.paper["updated_at"], self.paper["event_at"])
        self.assertEqual(self.paper["url"], "https://arxiv.org/abs/2401.12345v2")
        self.assertTrue(all(ref["version"] == "v2" and ref["event_id"] == "e1" for ref in refs))
        self.assertEqual(self.paper["verification"], "verified")
        self.assertEqual(self.paper["version"], "v2")
        self.assertEqual([r["page"] for r in refs], [1, 2])
        self.assertIn("7.1%", refs[1]["excerpt"])
        self.assertEqual(len(assets), 3)
        for ref in refs:
            self.assertEqual((self.folder / assets[ref["asset_id"]]).read_bytes(), sample_pdf())
            with Image.open(self.folder / assets[ref["preview_id"]]) as image:
                self.assertEqual(image.format, "PNG")
                image.verify()

    def test_unknown_revision_date_does_not_fall_back_to_first_publication(self):
        self.get.return_value = (
            b'<meta property="og:url" content="https://arxiv.org/abs/2401.12345v2">'
            b'<meta name="citation_title" content="Synthetic Study">'
            b'<strong>[v1]</strong> Tue, 2 Jan 2024 12:30:00 UTC')
        for row in (self.paper, dict(self.paper, version="v2", event_at=None)):
            self.assertEqual(self.verify(row), ([], {}))
            self.assertEqual(row["verification"], "pending")
        self.assertTrue(all("/abs/" in call.args[0] for call in self.get.call_args_list))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_disagreeing_revision_sources_do_not_download(self):
        self.get.return_value = (
            b'<meta property="og:url" content="https://arxiv.org/abs/2401.12345v1">'
            b'<meta name="citation_title" content="Synthetic Study">'
            b'<strong>[v1]</strong> Tue, 2 Jan 2024 12:30:00 UTC'
            b'<strong>[v2]</strong> Mon, 8 Jan 2024 01:02:03 UTC')
        self.assertEqual(self.verify(self.paper), ([], {}))
        self.assertEqual(self.get.call_count, 1)

    def test_versionless_metadata_pins_revision_and_rejects_stale_pdf(self):
        self.get.side_effect = [
            b'<meta property="og:url" content="https://arxiv.org/abs/2401.12345">'
            b'<meta name="citation_title" content="Synthetic Study">'
            b'<strong>[v3]</strong> Mon, 8 Jan 2024 01:02:03 UTC', sample_pdf("v2")]
        self.assertEqual(self.verify(self.paper), ([], {}))
        self.assertTrue(self.get.call_args.args[0].endswith("/pdf/2401.12345v3"))
        self.assertNotIn("version", self.paper)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_blog_headline_and_publication_take_priority_over_share_metadata(self):
        row = dict(event_id="g1", material="blog", source_id="Google DeepMind",
                   original_title="Synthetic article", url="https://deepmind.google/blog/example/",
                   published_at="2024-01-08T01:02:03+00:00")
        self.get.return_value = (
            b'<meta property="og:title" content="A different share title">'
            b'<meta property="article:published_time" content="2024-01-06T12:00:00Z">'
            b'<meta property="article:modified_time" content="2024-01-08T01:02:03Z">'
            b'<main><h1>Synthetic article</h1>Original article text for testing.</main>')
        refs, _ = self.verify(row)
        self.assertEqual(refs[0]["evidence_id"], "ev-g1-1")
        self.assertEqual(row["event_at"], "2024-01-06T12:00:00+00:00")
        self.assertEqual(row["published_at"], row["event_at"])
        self.assertEqual(row["updated_at"], "2024-01-08T01:02:03+00:00")
        self.assertEqual(self.verify(dict(row, original_title="Unrelated")), ([], {}))

    def test_blog_modified_time_is_not_publication(self):
        row = dict(event_id="b1", material="blog", source_id="Google DeepMind",
                   original_title="Example post", url="https://deepmind.google/blog/sample/",
                   published_at=None, event_at="2024-01-15T00:00:00+00:00")
        self.get.return_value = (
            b'<meta property="article:modified_time" content="2024-01-15T00:00:00Z">'
            b'<main><h1>Example post</h1>Version details without a public release date.</main>')
        for date in (None, "2024-01-15T00:00:00+00:00", "2024-01-15T08:00:00+08:00"):
            row["published_at"] = date
            self.assertTrue(self.verify(row)[0])
            self.assertIsNone(row["event_at"])
            self.assertIsNone(row["published_at"])
            self.assertTrue(row["updated_at"])

    def test_invalid_paper_does_not_write(self):
        self.paper["version"] = "v2"
        for content in (b"<html>no</html>", b"%PDF-invalid", sample_pdf("v3"),
                        sample_pdf(title="Different Study")):
            self.get.return_value = content
            self.assertEqual(self.verify(self.paper), ([], {}))
            self.assertEqual(list(self.folder.iterdir()), [])
            self.assertEqual(self.paper["verification"], "pending")

    def test_cancel_during_staging_removes_only_new_files(self):
        self.paper["version"] = "v2"
        self.get.return_value = sample_pdf()
        self.assertEqual(self.verify(self.paper, lambda: any(self.folder.iterdir())), ([], {}))
        self.assertEqual(list(self.folder.iterdir()), [])
        existing = self.folder / "paper.pdf"
        existing.write_bytes(b"keep")
        self.assertEqual(self.verify(self.paper), ([], {}))
        self.assertEqual(existing.read_bytes(), b"keep")

    def test_release_date_and_static_body_only(self):
        html = (b'<meta property="og:title" content="Release v2.0">'
                b'released this <relative-time datetime="2024-01-08T12:00:00Z"></relative-time>'
                b'<div class="markdown-body"><script>fake</script>Improved cache use in long prompts.</div>')
        self.get.return_value = html.replace(b"released this", b"tagged this")
        self.assertEqual(self.verify(self.release), ([], {}))
        self.get.return_value = html
        refs, assets = self.verify(self.release)
        self.assertFalse(assets)
        self.assertEqual(self.release["event_at"], "2024-01-08T12:00:00+00:00")
        self.assertEqual(refs[0]["excerpt"], "Improved cache use in long prompts.")
        self.assertEqual(self.verify(self.release)[0], refs)

    def test_no_evidence_for_version_only_or_documentation_changes(self):
        page = ('<meta property="og:url" content="/openai/codex/releases/tag/v2.0">'
                'released this <relative-time datetime="2024-01-08T12:00:00Z"></relative-time>'
                '<div class="markdown-body">{}</div>')
        for text in ("", "Release 2.0 Release 2.0 Release 2.0", "Update README and release notes only",
                     "Fix documentation on memory support", "Website: https://example.org/releases"):
            self.get.return_value = page.format(text).encode()
            self.assertEqual(self.verify(self.release), ([], {}), text)
        self.get.return_value = page.format("Updated docs. Fixed a crash during loading.").encode()
        self.assertTrue(self.verify(self.release)[0])

    def test_untrusted_address_and_cancellation_do_not_fetch(self):
        self.assertEqual(self.verify(self.release, lambda: True), ([], {}))
        self.release["url"] = "https://github.com.invalid/openai/codex/releases/tag/v2.0"
        self.assertEqual(self.verify(self.release), ([], {}))
        self.get.assert_not_called()

    def test_original_post_required_for_product_phase(self):
        row = dict(material="product", kind="brief", source_id="X", event_id="p1",
                   external_id="1900000000000000001", verification="pending",
                   url="https://x.com/thsottiaux/status/1900000000000000001", excerpt="already reset")
        self.get.side_effect = TimeoutError
        self.assertEqual(self.verify(row), ([], {}))
        self.assertEqual(row["verification"], "pending")
        self.get.side_effect = None
        self.get.return_value = json.dumps({
            "url": row["url"], "author_url": "https://x.com/thsottiaux",
            "html": '<p>We will reset Codex usage tomorrow.</p><a href="' + row["url"] + '">date</a>',
        }).encode()
        refs, _ = self.verify(row)
        self.assertEqual(row["phase"], "预告")
        self.assertEqual(row["verification"], "verified")
        self.assertTrue(row["event_at"])
        self.assertNotIn("already reset", refs[0]["excerpt"])

    def test_post_batch_reserves_both_products_without_promoting_index_dates(self):
        def lead(seq, product="Codex", author="thsottiaux"):
            key = str(1900000000000000000 + seq * (1 << 22))
            return dict(source_id="X", product=product, verification="pending", external_id=key,
                        url=f"https://x.com/{author}/status/{key}", listed_day=f"2026-12-{28-seq:02d}")

        older, second, third, newest = [lead(i) for i in (1, 3, 4, 6)]
        google = lead(2, "Antigravity", "_mohansolo")
        claude = lead(5, "Claude", "ClaudeDevs")
        rows = [older, google, second, third, claude, newest, dict(newest),
                lead(7, author="unmonitored"), dict(newest, external_id=lead(8)["external_id"]),
                dict(google, url="https://x.com.invalid/t/status/123"),
                dict(google, url="https://x.com/antigravity/status/123", external_id="123"), {}]
        before = json.dumps(rows)
        self.assertEqual(evidence.post_batch(rows), [newest, google, claude, third])
        self.assertEqual(evidence.post_batch([older, second, newest, third]), [newest, third, second, older])
        self.assertEqual(evidence.post_batch([google, dict(google)]), [google])
        self.assertEqual(evidence.post_batch(rows[-5:]), [])
        self.assertEqual(json.dumps(rows), before)
        self.get.assert_not_called()

    def test_post_requires_exact_author_and_permalink(self):
        url = "https://x.com/thsottiaux/status/1900000000000000001"
        row = dict(material="product", source_id="X", event_id="p3", url=url,
                   external_id=url.split("/")[-1], verification="pending")
        for link in (url + "9", url.replace("thsottiaux", "other"), "https://x.com/"):
            self.get.return_value = json.dumps({
                "url": url, "author_url": "https://x.com/thsottiaux",
                "html": f'<p>We have reset the Plus plan usage limit.</p><a href="{link}">link</a>',
            }).encode()
            self.assertEqual(self.verify(row), ([], {}))
            self.assertNotIn("phase", row)
            self.assertEqual(row["verification"], "pending")

    def test_reset_scope_and_tense_require_the_original_action(self):
        for post, phase in (
            ("We have reset the countdown timer. The quota reset will land tomorrow.", "预告"),
            ("We reset the timer, and will reset Codex usage tomorrow.", "预告"),
            ("We reset passwords for Plus users.", None),
            ("Your quota reset timer is live.", None),
            ("We just reset the quota reset time.", None),
            ("We will reset your password tomorrow.", None),
            ("We just reset the Codex editor settings.", None),
            ("We have reset our internal test usage limits.", None),
            ("We haven't reset your usage limits.", None),
            ("If we reset the quota, it would help.", None),
            ("Reset lands before 1pm PST today.", "预告"),
            ("Reset landing tomorrow by 4pm PST.", "预告"),
            ("The quota reset will be completed tomorrow.", "预告"),
            ("We just reset!", "兑现"),
            ("We just reset Codex!", "兑现"),
            ("We’ll reset Codex limits soon.", "预告"),
            ("Reset is live.", "兑现"),
            ("We’ve just reset Codex usage limits.", "兑现"),
            ("Your quota has been reset.", "兑现"),
            ("We just reset usage limits. Expect another reset tomorrow.", "兑现及预告"),
            ("We just reset usage limits. Another reset is expected tomorrow.", "兑现及预告"),
            ("We just reset usage limits, and the next reset is expected tomorrow.", "兑现及预告"),
            ("Plus reset got a bit stuck, but done now. Tomorrow there is another one.", "兑现及预告"),
            ("We just reset usage limits, and another reset will land tomorrow.", "兑现及预告"),
            ("We have issued one banked reset credit for Plus users.", "已发券"),
            ("We just reset usage limits, and next one tomorrow.", "兑现及预告"),
        ):
            with self.subTest(post=post):
                self.assert_post_phase(post, phase)
        self.assert_post_phase("We just reset!", None, author="openai")
        self.assert_post_phase("We just reset our usage limits.", "兑现", author="openai")
        self.assert_post_phase("Resetting Gemini quota for everyone!", "进行中", author="_mohansolo")

    def test_recurring_policy_is_not_a_temporary_reset(self):
        for post in ("We reset usage limits every Monday.", "We reset quotas daily.",
                     "Each week we reset the quota.", "We reset limits on Fridays.",
                     "We will reset usage limits every 5 hours.", "We reset quotas once a month."):
            with self.subTest(post=post):
                self.assert_post_phase(post, None)
        self.assert_post_phase("We reset usage limits every Monday. We will reset limits tomorrow.", "预告")
        self.assert_post_phase("We just reset everyone's weekly usage limits.", "兑现")

    def assert_post_phase(self, post, phase, author="thsottiaux"):
        url = f"https://x.com/{author}/status/1900000000000000001"
        row = dict(material="product", source_id="X", event_id="p4", verification="pending",
                   url=url, external_id=url.split("/")[-1], excerpt="Aggregator claims quota was reset")
        self.get.return_value = json.dumps({
            "url": url, "author_url": f"https://x.com/{author}",
            "html": f'<p>{post}</p><a href="{url}">date</a>',
        }).encode()
        refs, assets = self.verify(row)
        self.assertEqual(row.get("phase"), phase)
        self.assertFalse(assets)
        if phase is None:
            self.assertEqual(refs, [])
            self.assertEqual(row["verification"], "pending")
        else:
            self.assertEqual(row["verification"], "verified")
            self.assertEqual(refs[0]["excerpt"], post)

    def test_completed_plus_future_reset_replaces_aggregator_scope_and_time(self):
        url = "https://x.com/thsottiaux/status/1900000000000000001"
        row = dict(material="product", kind="brief", source_id="X", event_id="p2",
                   external_id=url.split("/")[-1], verification="pending", url=url,
                   published_at="2025-03-12T00:00:00Z",
                   original_title="All subscribers have received both resets", excerpt="All subscribers")
        post = "A Plus reset was delayed but is done now. Tomorrow there is another one."
        self.get.return_value = json.dumps({
            "url": url, "author_url": "https://x.com/thsottiaux",
            "html": f'<p>{post}</p><a href="{url}">date</a>',
        }).encode()
        refs, _ = self.verify(row)
        self.assertEqual(row["phase"], "兑现及预告")
        self.assertEqual(row["event_at"], "2025-03-13T01:44:34.949000+00:00")
        self.assertEqual(row["published_at"], row["event_at"])
        for text in (row["original_title"], row["excerpt"], refs[0]["excerpt"]):
            self.assertEqual(text, post)

    def test_model_requires_matching_revision_and_public_card(self):
        row = dict(event_id="m1", material="model", source_id="Hugging Face", version="0"*40,
                   external_id="test/demo", url="https://huggingface.co/test/demo",
                   updated_at="2024-01-08T12:00:00Z")
        self.get.return_value = b"---\nlicense: test\n---\n# This is a small synthetic demonstration model."
        refs, _ = self.verify(row)
        self.assertIn(row["version"], self.get.call_args.args[0])
        self.assertIn(row["version"], refs[0]["url"])
        self.assertIsNone(row["event_at"])
        self.assertIsNone(row.get("published_at"))
        self.assertEqual(row["updated_at"], "2024-01-08T12:00:00Z")
        row["published_at"] = "2024-01-06T12:00:00+00:00"
        self.assertTrue(self.verify(row)[0])
        self.assertEqual(row["event_at"], row["published_at"])
