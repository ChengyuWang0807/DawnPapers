"""运行 -m tests.test_library_scale 测量一年合成库的跨期分页。"""

from datetime import date, timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest
from unittest.mock import patch

from dawn_papers import feedback, library, publication, reading, store

if __package__:
    from .test_publication import entry
else:
    from test_publication import entry


def seed(root, days):
    store.create_library(root, store.DEFAULTS)
    with store.open_library(root, writable=True) as (db, _):
        for i in range(days):
            day = (date(2026, 1, 1) + timedelta(days=i)).isoformat()
            stamp = day + "T10:00:00Z"
            cards, refs, assets, log = [], [], {}, []
            for n in range(10):
                key = f"{i}-{n}"
                item = entry(key, paper=True)
                card = item["card"]
                card["detail"] += "实验设置和局限等示例内容。" * 60
                cards.append(card)
                refs.extend(item["evidence"])
                log.append((day, card["card_id"], item["work_id"], "initial", stamp, None))
                folder = root / "files" / key
                folder.mkdir(parents=True)
                for asset, name in item["assets"].items():
                    (folder / name).write_bytes(b"pdf" if name.endswith(".pdf") else b"png")
                    assets[asset] = (folder / name).relative_to(root).as_posix()
            publication._save(db, dict(day=day, revision=1, cards=cards, evidence=refs,
                                       coverage=[]), assets, log)
            if not i:
                feedback.update_feedback(db, "c-0-0", {"favorite": True}, {"favorite": 0}, "seed")
            db.executemany("INSERT INTO feedback_changes VALUES (?,'interest',1,'interested',?,?)",
                           [(card["card_id"], stamp, card["card_id"]) for card in cards])


class SearchTests(unittest.TestCase):
    def test_only_final_page_opens_pdfs_and_no_preview_streams(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            seed(root, 3)
            with store.open_library(root) as (db, _):
                for params, day in (({}, 2), ({"page": 2}, 1), ({"page": 999, "pdf": True}, 0)):
                    with patch.object(reading, "read_asset", wraps=reading.read_asset) as opened:
                        result = library.search(db, root, params)
                        self.assertEqual((result["total"], result["pdf_count"]), (30, 30))
                        self.assertEqual(opened.call_count, 10)
                        self.assertEqual({call.args[2] for call in opened.call_args_list},
                                         {f"pdf-{day}-{n}" for n in range(10)})

    def test_page_replenished_on_failed_pdf_open_and_rechecked_next_request(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            seed(root, 2)
            original = reading.read_asset

            def unreadable(db, folder, key):
                return None if key == "pdf-1-0" else original(db, folder, key)

            with store.open_library(root) as (db, _):
                with patch.object(reading, "read_asset", side_effect=unreadable):
                    regular = library.search(db, root, {})
                    self.assertIsNone(regular["items"][0]["asset_id"])
                    self.assertEqual((regular["total"], regular["pdf_count"]), (20, 19))
                    filtered = library.search(db, root, {"pdf": True})
                    self.assertEqual((filtered["total"], filtered["attachment_bytes"]), (19, 114))
                    self.assertEqual(filtered["items"][-1]["asset_id"], "pdf-0-0")
                self.assertEqual(library.search(db, root, {})["pdf_count"], 20)

    def test_unreadable_directory_does_not_rescan_every_page(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            seed(root, 4)
            with store.open_library(root) as (db, _), patch.object(
                    reading, "read_asset", return_value=None) as opened, patch.object(
                    library, "_issues", wraps=library._issues) as scans:
                result = library.search(db, root, {"pdf": True})
                self.assertEqual((result["total"], result["page"], result["items"]), (0, 1, []))
                self.assertEqual(opened.call_count, 40)
                self.assertLessEqual(scans.call_count, 3)

    def test_page_feedback_and_immediate_removal(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            seed(root, 3)
            with store.open_library(root, writable=True) as (db, _):
                first = library.search(db, root, {})
                self.assertEqual(first["total"], 30)
                self.assertEqual(first["pdf_count"], 30)
                self.assertEqual(first["attachment_bytes"], 180)
                feedback.update_feedback(db, "c-0-0", {"interest": None}, {"interest": 1}, "undo")
                (root / "files" / "0-0" / "0-0.pdf").unlink()
                (root / "files" / "2-0" / "2-0.png").write_bytes(b"modified")
                last = library.search(db, root, {"page": 999})
                self.assertEqual((last["page"], last["pdf_count"], last["attachment_bytes"]), (3, 29, 182))
                self.assertIsNone(last["items"][0]["asset_id"])
                self.assertIsNone(last["items"][0]["feedback"]["interest"])
                self.assertTrue(last["items"][0]["feedback"]["favorite"])
                for params in ({"pdf": True}, {"view": "interested"}):
                    self.assertEqual(library.search(db, root, params)["total"], 29)
                self.assertEqual(library.search(db, root, {"view": "favorite"})["total"], 1)
                self.assertEqual(library.search(db, root, {"view": "favorite", "pdf": True})["total"], 0)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        root = Path(folder)
        seed(root, 365)
        with store.open_library(root) as (db, _):
            for params in ({}, {"pdf": True}, {"view": "favorite"}, {"page": 365}):
                runs = []
                for _ in range(3):
                    start = perf_counter()
                    result = library.search(db, root, params)
                    runs.append((perf_counter() - start) * 1000)
                print(params, result["total"], result["pdf_count"], "median ms", round(median(runs), 1),
                      flush=True)
