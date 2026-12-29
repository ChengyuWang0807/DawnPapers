"""合成安装包与隔离程序目录，只读结构和摘要，不启动解包后的文件。"""

from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from dawn_papers import update_package as package
from dawn_papers.service import SetupError


def files():
    data = dict.fromkeys(package._REQUIRED, b"demo")
    data["版本.txt"] = "DawnPapers 1.0.6\r\n".encode("utf-8-sig")
    data["runtime/python311._pth"] = b".\nLib\nDLLs\nLib/site-packages\n..\n"
    for name in data:
        if name.endswith((".exe", ".dll")):
            machine = b"\x64\x86" if name.startswith("runtime/") else b"\x4c\x01"
            data[name] = b"MZ" + bytes(58) + b"\x40\0\0\0PE\0\0" + machine
    manifest = {k: sha256(v).hexdigest() for k, v in data.items()}
    data["程序清单.json"] = json.dumps(manifest, ensure_ascii=False).encode()
    return data


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.archive = self.root / "demo.zip"
        self.dest = self.root / "独立 程序"

    def bundle(self, data, extra=None):
        with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_DEFLATED) as z:
            for k, v in data.items():
                z.writestr("朝闻道/" + k, v)
            if extra is not None:
                z.writestr(extra, b"x")

    def rejected(self, fn, *args):
        with self.assertRaises(SetupError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, "unavailable")
        self.assertNotIn(str(self.root), str(caught.exception))

    def extract(self, version="1.0.6"):
        package.extract(self.archive, self.dest, version)

    def test_package_and_preflight_leave_files_in_place(self):
        data = files()
        self.bundle(data)
        self.extract()
        package.preflight(self.dest)
        self.assertEqual({f.relative_to(self.dest).as_posix(): f.read_bytes()
                          for f in self.dest.rglob("*") if f.is_file()}, data)
        self.rejected(self.extract)
        manifest = self.dest / "程序清单.json"
        raw = manifest.read_text("utf-8")
        manifest.write_text('{"版本.txt":"duplicate",' + raw[1:], "utf-8")
        self.rejected(package.preflight, self.dest)
        manifest.write_text(raw, "utf-8")
        extra = self.dest / "runtime/用户笔记"
        extra.mkdir()
        self.rejected(package.preflight, self.dest)
        note = extra / "资料.md"
        note.write_bytes(b"keep")
        self.rejected(package.preflight, self.dest)
        self.assertEqual(note.read_bytes(), b"keep")

    def test_edited_missing_or_linked_program_is_not_switched(self):
        self.bundle(files())
        self.extract()
        target = self.dest / "dawn_papers/cli.py"
        os.link(target, self.root / "other")
        self.rejected(package.preflight, self.dest)
        target.unlink()
        self.rejected(package.preflight, self.dest)
        target.write_bytes(b"my changes")
        self.rejected(package.preflight, self.dest)
        self.assertEqual(target.read_bytes(), b"my changes")

    def test_bad_member_rejected_before_writing(self):
        for path in ("../escape", "runtime/../../escape", "/absolute", "C:/escape", "runtime/a:b",
                     "runtime/CON.txt", "runtime/x. ", "runtime/a\\b", "runtime//x", "runtime/./x",
                     "runtime/Python.exe", "runtime/python.exe/sub", "Runtime/y", "user/private"):
            with self.subTest(path=path):
                # Windows 写 ZIP 时会转换反斜杠，直接修改测试包中等长的占位名称。
                self.bundle(files(), "朝闻道/" + path.replace("\\", "@"))
                if "\\" in path:
                    raw = self.archive.read_bytes().replace(b"runtime/a@b", b"runtime/a\\b")
                    self.archive.write_bytes(raw)
                self.rejected(self.extract)
                self.assertFalse(self.dest.exists())
        self.bundle(files(), "wrong/file")
        self.rejected(self.extract)
        self.assertFalse((self.root / "escape").exists())

    def test_zip_link_and_limits(self):
        for attributes in (stat.S_IFLNK << 16, stat.FILE_ATTRIBUTE_REPARSE_POINT):
            entry = zipfile.ZipInfo("朝闻道/runtime/link")
            entry.external_attr = attributes
            self.bundle(files(), entry)
            self.rejected(self.extract)
            self.assertFalse(self.dest.exists())
        self.bundle(files())
        for key in ("_SINGLE", "_TOTAL", "_FILES"):
            with patch.object(package, key, 2):
                self.rejected(self.extract)
                self.assertFalse(self.dest.exists())

    def test_bad_version_manifest_and_entry(self):
        for i, change in enumerate(({"版本.txt": b"DawnPapers 1.0.7"},
                                    {"runtime/pythonw.exe": b"wrong"},
                                    {"runtime/python311._pth": b"..\nimport site\n"},
                                    {"程序清单.json": b"{}"}, {"dawn_papers/cli.py": b"changed"})):
            with self.subTest(i=i):
                data = files()
                data.update(change)
                if i < 3:
                    manifest = json.loads(data["程序清单.json"])
                    manifest.update({k: sha256(v).hexdigest() for k, v in change.items()})
                    data["程序清单.json"] = json.dumps(manifest).encode()
                self.bundle(data)
                self.dest = self.root / str(i)
                self.rejected(self.extract)
        self.dest = self.root / "missing"
        data = files()
        del data["程序清单.json"]
        self.bundle(data)
        self.rejected(self.extract)
        del data["runtime/python.exe"]
        self.bundle(data)
        self.rejected(self.extract, "1.0.4")
        self.archive.write_bytes(b"invalid zip")
        self.rejected(self.extract)
