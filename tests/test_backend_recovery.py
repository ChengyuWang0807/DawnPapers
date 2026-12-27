"""仅在独立临时库中制造进程中止，不接触本机正式配置。"""

from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dawn_papers import service, store


_CRASH = """
from dawn_papers import store
from pathlib import Path
import os, sys
with store.open_library(Path(sys.argv[1]), writable=True) as (db, _):
    assert db.execute('PRAGMA journal_mode').fetchone() == ('delete',)
    db.execute('PRAGMA cache_size=5')
    db.execute("UPDATE library SET settings=settings || ' '")
    db.execute("UPDATE sample SET body=replace(body, 'a', 'x')")
    print('spilled', flush=True)
    sys.stdin.readline()
    os._exit(17)
"""


@unittest.skipUnless(os.name == "nt", "Windows 独占写入保护")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.library, self.config, self.output = [self.root / name for name in ("库", "配置", "核对")]
        for folder in (self.library, self.config, self.output):
            folder.mkdir()
        self.path = self.library / store.DATABASE
        self.journal = self.library / (store.DATABASE + "-journal")
        self.svc = service.SetupService(self.config, None, official=True)
        lib = store.create_library(self.library, store.DEFAULTS)
        with store.open_library(self.library, writable=True) as (db, _):
            db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY, body TEXT)")
            db.executemany("INSERT INTO sample VALUES (?,?)", [(i, "a" * 3000) for i in range(20)])
        self.location = dict(path=str(self.library), library_id=lib.library_id, library_epoch="current")
        with store.write_lock(self.config):
            store.save_location(self.config, self.location)
        self.assertEqual(self.svc.bootstrap()["state"], "ready")

    def crash(self, *, check_busy=False, folder=None):
        folder = folder or self.library
        with subprocess.Popen(
                [sys.executable, "-E", "-B", "-X", "utf8", "-c", _CRASH, str(folder)],
                cwd=service.ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), b"spilled")
                if check_busy:
                    self.rejected()
            finally:
                child.communicate(b"stop\n", timeout=10)
            self.assertEqual(child.returncode, 17)
        self.assertIn(b"x" * 100, (folder / store.DATABASE).read_bytes())
        self.assertGreater((folder / (store.DATABASE + "-journal")).stat().st_size, 512)

    def pair(self):
        return self.path.read_bytes(), self.journal.read_bytes()

    def rejected(self):
        with self.assertRaises(service.SetupError):
            self.svc.verify_recovery("current", self.output)
        self.assertFalse(any(self.output.iterdir()))

    def test_active_writer_refused_then_verify_real_interruption_on_copy_only(self):
        self.crash(check_busy=True)
        before = self.pair()
        state = self.svc.bootstrap()
        self.assertEqual(state["state"], "unavailable")
        self.assertIn("日志", state["message"])
        self.assertFalse(any(self.output.iterdir()))
        with self.assertRaises(ValueError):
            store.inspect_library(self.library)
        result = self.svc.verify_recovery("current", self.output)
        self.assertEqual((result / "database.raw").read_bytes(), before[0])
        self.assertEqual((result / "journal.raw").read_bytes(), before[1])
        with closing(sqlite3.connect((result / "checked.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT count(*) FROM sample WHERE body=?", ("a" * 3000,)).fetchone(), (20,))
            self.assertEqual(db.execute("SELECT library_id FROM library").fetchone(), (self.location["library_id"],))
        self.assertEqual(self.pair(), before)
        self.assertEqual(self.svc._location(), self.location)
        self.assertEqual(self.svc.bootstrap()["state"], "unavailable")

    def test_wrong_id_stale_epoch_preview_or_unofficial_cannot_replay(self):
        self.crash()
        before = self.pair()
        with self.assertRaises(service.SetupError) as caught:
            self.svc.verify_recovery("stale", self.output)
        self.assertEqual(caught.exception.code, "stale_library")
        with self.assertRaises(service.SetupError):
            service.SetupService(self.config, None).verify_recovery("current", self.output)
        with self.assertRaises(ValueError):
            self.svc._preview(self.library)
        with self.assertRaises(service.SetupError):
            self.svc.verify_recovery("current", self.library)
        store.save_location(self.config, self.location | {"library_id": "another"}, replace=True)
        self.rejected()
        self.assertEqual(self.pair(), before)

    def test_wal_shm_and_hard_links_block_copy(self):
        self.crash()
        before = self.pair()
        for suffix in ("-wal", "-shm"):
            side = self.library / (store.DATABASE + suffix)
            side.write_bytes(b"not ours")
            self.rejected()
            self.assertEqual(side.read_bytes(), b"not ours")
            side.unlink()
        for item in (self.path, self.journal, self.config / "location.json", self.config / "write.lock"):
            link = self.root / "alias"
            os.link(item, link)
            self.rejected()
            link.unlink()
        self.assertEqual(self.pair(), before)

    def test_non_hot_corrupt_truncated_and_super_journal_never_open_for_rollback(self):
        self.crash()
        main, log = self.pair()
        bad = bytearray(log)
        bad[512 + 4 + 4096 - 200] ^= 1
        with patch.object(store.sqlite3, "connect", side_effect=AssertionError("异常日志不能连接")):
            for content in (b"", bytes(len(log)), log[:200], log[:1024], log[:-1], bad,
                            log + b"referenced-file" + log[:8]):
                self.journal.write_bytes(content)
                self.rejected()
                self.assertEqual(self.pair(), (main, content))

    def test_foreign_header_and_wal_header_are_not_recovered(self):
        self.crash()
        main, log = self.pair()
        for offset, replacement in ((0, b"not sqlite"), (18, b"\x02\x02"), (68, bytes(4))):
            changed = main[:offset] + replacement + main[offset + len(replacement):]
            self.path.write_bytes(changed)
            self.rejected()
            self.assertEqual(self.pair(), (changed, log))

    def test_mismatched_pair_changing_identity_cannot_publish_result(self):
        other = self.root / "另一临时库"
        other.mkdir()
        shutil.copyfile(self.path, other / store.DATABASE)
        with store.open_library(other, writable=True) as (db, _):
            db.execute("UPDATE library SET library_id=?", ("b" * 32,))
        self.crash(folder=other)
        self.crash()
        self.journal.write_bytes((other / self.journal.name).read_bytes())
        before = self.pair()
        self.rejected()
        self.assertEqual(self.pair(), before)

    def test_junctions_block_input_and_output(self):
        import _winapi

        self.crash()
        before = self.pair()
        link = self.root / "联接"
        _winapi.CreateJunction(str(self.library), str(link))
        with self.assertRaises(service.SetupError):
            self.svc.verify_recovery("current", link)
        store.save_location(self.config, self.location | {"path": str(link)}, replace=True)
        self.rejected()
        self.assertEqual(self.pair(), before)

    def test_failed_copy_leaves_original_untouched(self):
        self.crash()
        before = self.pair()
        with patch.object(store.shutil, "copyfile", side_effect=OSError("模拟空间不足")):
            self.rejected()
        self.assertEqual(self.pair(), before)

    def test_changed_association_blocks_publication_after_check(self):
        self.crash()
        before = self.pair()
        with patch.object(self.svc, "_active_location",
                          side_effect=[self.location, service.SetupError("stale_library")]):
            self.rejected()
        self.assertEqual(self.pair(), before)
