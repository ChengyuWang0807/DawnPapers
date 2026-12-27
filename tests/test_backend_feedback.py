"""在临时配置与临时库上验证资料库查询及反馈 HTTP 契约。"""

from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from dawn_papers import reading, store

if __package__:
    from . import test_backend
else:
    import test_backend


class FeedbackHTTPTests(unittest.TestCase):
    def setUp(self):
        self.client = test_backend.BackendTests()
        self.addCleanup(self.client.doCleanups)
        self.client.setUp()

    def install(self):
        self.client.create()
        issues, assets = self.client.sample_issues()
        reading.install_issues(self.client.folder, issues, assets)
        return issues[0]

    def get(self, path="/library", status=200, **params):
        query = {"epoch": self.client.epoch} | params
        raw, _ = self.client.request("GET", path + "?" + urlencode(query), status=status)
        return json.loads(raw)

    def change(self, op, **values):
        return {"operation_id": op, "library_epoch": self.client.epoch,
                "field_revisions": dict.fromkeys(values, 0), **values}

    def submit(self, body, status=200, card="k-p", **headers):
        values = {"Origin": self.client.origin, "Content-Type": "application/json",
                  "X-Session-Token": self.client.token} | headers
        raw, _ = self.client.request("PATCH", "/feedback/" + card,
                                     json.dumps(body).encode(), status, **values)
        return json.loads(raw)

    def test_unconfigured_empty_and_lost(self):
        self.get(status=503)
        self.submit(self.change("op", favorite=True), 503)
        self.assertFalse(self.client.config.exists())
        self.client.create()
        db = self.client.folder / store.DATABASE
        original = db.read_bytes()
        self.assertEqual(self.get(page=20), {
            "items": [], "total": 0, "page": 1, "page_size": 10, "sources": [],
            "pdf_count": 0, "attachment_bytes": 0,
        })
        self.submit(self.change("missing", favorite=True), 404)
        self.assertEqual(db.read_bytes(), original)
        self.client.folder.rename(self.client.base / "offline")
        self.get(status=503)
        self.submit(self.change("offline", favorite=True), 503)
        self.assertFalse(self.client.folder.exists())

    def test_search_parameters(self):
        self.install()
        for query in ("", "epoch=", "epoch=x&epoch=y", "epoch=x&page=1&page=2",
                      "epoch=x&unknown=", "epoch=x&day=20261219", "epoch=x&day=2026-02-29",
                      "epoch=x&view=bad", "epoch=x&direction=none", "epoch=x&pdf=true",
                      "epoch=x&page=0", "epoch=x&page=1.0", "epoch=x&page=-1"):
            with self.subTest(query=query):
                raw, _ = self.client.request("GET", "/library?" + query, status=422)
                self.assertEqual(json.loads(raw)["code"], "invalid_input")
        result = self.get(q="espa", source_id="arXiv", day="2026-12-19", direction="AI Infra",
                          view="all", pdf=1, page=20)
        self.assertEqual((result["total"], result["page"]), (1, 1))
        self.assertEqual(result["items"][0]["card"]["card_id"], "k-p")
        self.assertEqual(self.get(q="", source_id="", day="", pdf=0)["total"], 3)

    def test_invalid_feedback_and_origin(self):
        self.install()
        body = self.change("op", favorite=True)
        self.submit(body, 403, Origin="https://example.org")
        self.submit(body, 403, **{"X-Session-Token": "wrong"})
        for bad in (self.change("empty"), self.change("type", favorite=1),
                    self.change("null", favorite=None), self.change("list", interest=[]),
                    self.change("bad", interest="favorite"), body | {"card_id": "k-r"},
                    body | {"field_revisions": {"interest": 0}},
                    body | {"field_revisions": {"favorite": True}},
                    body | {"field_revisions": {"favorite": -1}}):
            with self.subTest(bad=bad):
                self.assertEqual(self.submit(bad, 422)["code"], "invalid_input")
        self.submit(body, 404, card="unknown")
        self.assertNotIn("feedback", self.get("/issues/2026-12-19"))

    def test_concurrent_changes_replay_and_restart(self):
        paper = self.install()
        self.assertEqual(self.get("/issues/2026-12-19"), paper)
        favorite = self.change("fav", favorite=True)
        interest = self.change("hide", interest="dismissed")
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.submit, [favorite, interest]))
        latest = self.submit(favorite)
        self.assertEqual(latest, {"card_id": "k-p", "favorite": True, "interest": "dismissed",
                                  "field_revisions": {"favorite": 1, "interest": 1}})
        self.assertEqual(self.get(view="favorite")["items"][0]["feedback"], latest)
        self.assertEqual(self.submit(favorite, 409, "k-r")["code"], "operation_conflict")
        self.assertEqual(self.submit(favorite | {"favorite": False}, 409)["code"], "operation_conflict")
        self.client.send("/settings", self.client.data["edit"] | {
            "operation_id": "fav", "library_epoch": self.client.epoch,
        }, 409, "operation_conflict")
        self.assertEqual(self.submit(self.change("op1", favorite=False), 409)["code"],
                         "operation_conflict")
        clear = self.change("undo", interest=None)
        self.assertEqual(self.submit(clear, 409)["code"], "field_conflict")
        clear["field_revisions"]["interest"] = 1
        saved = self.submit(clear)
        self.assertTrue(saved["favorite"])
        self.assertIsNone(saved["interest"])
        self.assertEqual(saved["field_revisions"], {"favorite": 1, "interest": 2})
        self.client.start()
        self.assertEqual(self.get("/issues/2026-12-19"), paper | {"feedback": {"k-p": saved}})
        self.assertNotIn("feedback", self.get("/issues/2026-12-20"))

    def test_multiple_feedback_results_across_issues(self):
        self.install()
        ids = ["k-r", "k-x", "k-p"]
        for card in ids:
            self.submit(self.change("fav-" + card, favorite=True), card=card)
            self.submit(self.change("like-" + card, interest="interested"), card=card)
        self.client.start()
        for view in ("favorite", "interested"):
            rows = self.get(view=view)["items"]
            self.assertEqual([r["card"]["card_id"] for r in rows], ids)
            self.assertEqual(self.get(view=view, pdf=1)["total"], 1)
        for card in ids[:2]:
            change = self.change("less-" + card, interest="dismissed")
            change["field_revisions"]["interest"] = 1
            self.submit(change, card=card)
        self.assertEqual(self.get(view="dismissed")["total"], 2)
        self.assertEqual(self.get(view="interested")["total"], 1)
        self.assertEqual(self.get(view="favorite")["total"], 3)

    def test_rollback_retry_and_switch(self):
        from dawn_papers import feedback

        self.install()
        body = self.change("retry", favorite=True)
        update = feedback.update_feedback

        def fail(*args):
            update(*args)
            raise sqlite3.OperationalError("simulated failure")

        with patch.object(feedback, "update_feedback", fail):
            self.submit(body, 503)
        self.assertNotIn("feedback", self.get("/issues/2026-12-19"))
        self.assertEqual(self.submit(body)["field_revisions"]["favorite"], 1)
        target = self.client.base / "B"
        target.mkdir()
        _, confirm = self.client.select_target(target)
        current = self.client.send("/setup/confirm", confirm | {"settings": {}})
        self.assertEqual(self.get(status=409)["code"], "stale_library")
        self.assertEqual(self.submit(body, 409)["code"], "stale_library")
        self.submit(self.change("fresh", favorite=True), 409)
        self.assertEqual(self.get(epoch=current["library_epoch"])["total"], 0)
