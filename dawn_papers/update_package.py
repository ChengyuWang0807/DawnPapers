"""只检查本机程序目录和已由上层核实来源、长度及摘要的正式 ZIP，不执行包内代码。"""

from hashlib import file_digest
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import zipfile

from .service import SetupError


_MANIFEST = "程序清单.json"
_FILES = 10_000
_SINGLE = 64 << 20
_TOTAL = 256 << 20
_REQUIRED = {
    "朝闻道.exe", "连接桌面和 Codex.exe", "版本.txt", "使用说明.md",
    "runtime/python.exe", "runtime/pythonw.exe", "runtime/python311.dll", "runtime/python311._pth",
    "runtime/Lib/encodings/__init__.py", "runtime/Lib/site-packages/uvicorn/__init__.py",
    "runtime/Lib/site-packages/fastapi/__init__.py", "dawn_papers/__init__.py",
    "dawn_papers/launcher.py", "dawn_papers/desktop.py", "dawn_papers/web.py", "dawn_papers/cli.py",
    "dawn_papers/defaults.json", "dawn_papers/static/index.html", "skills/dawn-papers/SKILL.md",
    "dawn_papers/updates.py", "dawn_papers/upgrader.py", "dawn_papers/switch.ps1",
    "skills/dawn-papers/scripts/dawn.ps1",
}


def _require(ok):
    if not ok:
        raise ValueError


def _plain(path, *, directory=False):
    info = path.lstat()
    _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    _require(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return info


def _parent(path):
    parent = path.parent
    _require(path.name not in ("", "..") and not path.drive.startswith("\\\\"))
    _plain(parent, directory=True)
    _require(parent.resolve(strict=True) == parent.absolute() and os.access(parent, os.W_OK))


def _layout(names):
    """程序包仅含文件条目。按 Windows 规则在落盘前排除歧义、别名及文件/目录冲突。"""
    _require(_REQUIRED <= names and len(names) <= _FILES)
    folders = set()
    for name in names:
        _require(len(name) <= 240 and not re.search(r'[\\<>:"|?*~\x00-\x1f]', name))
        _require(name in _REQUIRED or name == _MANIFEST or
                 name.startswith(("runtime/", "dawn_papers/", "skills/dawn-papers/")))
        parts = name.split("/")
        _require(len(parts) <= 32)
        for part in parts:
            _require(part and not part.endswith((" ", ".")) and not PureWindowsPath(part).is_reserved())
        folders.update("/".join(parts[:i]) for i in range(1, len(parts)))
        _require(len(folders) <= _FILES)
    _require(len({p.casefold() for p in names | folders}) == len(names) + len(folders))
    return folders


def _check_entries(root, target=None):
    _require((root / "版本.txt").stat().st_size <= 128)
    _require((root / "runtime/python311._pth").stat().st_size <= 256)
    label = (root / "版本.txt").read_text("utf-8-sig").strip()
    match = re.fullmatch(r"DawnPapers ((?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2})", label)
    _require(match and (target is None or match[1] == target))
    _require((root / "runtime/python311._pth").read_text("ascii").splitlines() ==
             [".", "Lib", "DLLs", "Lib/site-packages", ".."])
    # 桌面启动器为 .NET AnyCPU，实际 Python 运行时必须是 Windows x64。
    for name in _REQUIRED:
        path = root / name
        _require(path.stat().st_size > 0)
        if name.endswith((".exe", ".dll")):
            with path.open("rb") as f:
                header = f.read(64)
                _require(len(header) == 64 and header.startswith(b"MZ"))
                f.seek(int.from_bytes(header[60:64], "little"))
                magic = f.read(6)
                _require(magic.startswith(b"PE\0\0") and magic[4:] in (b"\x64\x86", b"\x4c\x01"))
                if name.startswith("runtime/"):
                    _require(magic[4:] == b"\x64\x86")


def _check_tree(root, target=None, report=None):
    _plain(root, directory=True)
    manifest = root / _MANIFEST
    _require(_plain(manifest).st_size <= 4 << 20)
    pairs = json.loads(manifest.read_text("utf-8-sig"), object_pairs_hook=tuple)
    _require(isinstance(pairs, tuple))
    files = dict(pairs)
    _require(len(files) == len(pairs) and _MANIFEST not in files)
    folders = _layout(files.keys())
    remaining = set(files) | folders | {_MANIFEST}
    total = 0
    count = 0
    for folder in ["", *sorted(folders)]:
        for path in (root / folder).iterdir():
            name = path.relative_to(root).as_posix()
            remaining.remove(name)
            if name in folders:
                _plain(path, directory=True)
            elif name != _MANIFEST:
                info = _plain(path)
                total += info.st_size
                _require(info.st_size <= _SINGLE and total <= _TOTAL)
                with path.open("rb") as f:
                    _require(os.path.samestat(info, os.fstat(f.fileno())))
                    _require(file_digest(f, "sha256").hexdigest() == files[name])
                count += 1
                if report and (count == 1 or count % 50 == 0 or count == len(files)):
                    report(f"正在核对{('新版' if target else '本机')}文件 · {count} / {len(files)}")
    _require(not remaining)
    _check_entries(root, target)


def preflight(root: Path, report=None):
    """不修改旧目录。没有正式清单、夹带额外文件或链接时保留原状。"""
    try:
        _parent(root)
        _check_tree(root, report=report)
    except Exception:
        raise SetupError("unavailable", "无法确认是完整、独立的程序目录。请检查文件、链接及权限，或手动更新。") from None


def extract(archive: Path, destination: Path, target: str, report=None):
    """解包到新的同级暂存目录，调用方负责清理失败的暂存目录。"""
    try:
        _require(isinstance(target, str) and _plain(archive).st_size <= _TOTAL)
        _parent(destination)
        with zipfile.ZipFile(archive) as bundle:
            entries = bundle.infolist()
            _require(len(entries) <= _FILES and sum(i.file_size for i in entries) <= _TOTAL)
            names = {}
            for info in entries:
                _require(info.orig_filename == info.filename and info.filename.startswith("朝闻道/"))
                _require(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
                _require(not info.flag_bits & 1 and info.file_size <= _SINGLE)
                _require(stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG))
                _require(not info.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY))
                name = info.filename.removeprefix("朝闻道/")
                _require(name not in names)
                names[name] = info
            folders = _layout(names.keys())
            _require(_MANIFEST in names)
            destination.mkdir()
            for folder in sorted(folders):
                (destination / folder).mkdir()
            for i, (name, info) in enumerate(names.items(), 1):
                if report and (i == 1 or i % 50 == 0):
                    report(f"正在解压更新包 · {i} / {len(names)}")
                with bundle.open(info) as src, (destination / name).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                    _require(dst.tell() == info.file_size)
        _check_tree(destination, target, report)
    except Exception:
        raise SetupError("unavailable", "无法安全解压更新包。请检查版本、安装包完整性和目录权限。") from None
