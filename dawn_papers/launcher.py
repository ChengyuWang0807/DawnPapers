"""Windows 双击入口。仅在主动连接时安装轻量对话入口，不读取用户资料库。"""

import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

from . import cli, desktop

ROOT = Path(__file__).resolve().parents[1]
FILES = ("SKILL.md", "scripts/dawn.ps1", "agents/openai.yaml")
MARK = "application.txt"
MANIFEST = ".dawn-files.json"


def _dialog(message, *, confirm=False):
    flags = 0x10000 | (0x24 if confirm else 0x40)
    return ctypes.windll.user32.MessageBoxW(None, message, "朝闻道 · DawnPapers", flags) == 6


def _manifest(folder):
    return {name: sha256((folder / name).read_bytes()).hexdigest() for name in (*FILES, MARK)}


def _owned(folder):
    # 只更新由此入口写入且未经改动的普通文件。逐层核对，不跟随目录联接。
    try:
        for name, children in (("", {"SKILL.md", MARK, MANIFEST, "agents", "scripts"}),
                               ("agents", {"openai.yaml"}), ("scripts", {"dawn.ps1"})):
            path = folder / name
            info = path.lstat()
            if (not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT or {p.name for p in path.iterdir()} != children):
                return False
        for name in (*FILES, MARK, MANIFEST):
            info = (folder / name).lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024 * 1024
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return False
        return json.loads((folder / MANIFEST).read_text("utf-8")) == _manifest(folder)
    except (OSError, ValueError):
        return False


def _shortcut(root, link, config=None, previous=None):
    # 固定的脚本，路径均作为数据经标准输入传入。
    script = r"""
$ErrorActionPreference = 'Stop'
$p = [Console]::In.ReadToEnd() | ConvertFrom-Json
$s = New-Object -ComObject WScript.Shell
$file = if ($p.link) { $p.link } else { Join-Path $s.SpecialFolders.Item('Desktop') 'DawnPapers.lnk' }
$exists = Test-Path -LiteralPath $file
$link = $s.CreateShortcut($file)
if ($exists -and (($link.TargetPath -ne $p.exe -and
                   (-not $p.previous -or $link.TargetPath -ne $p.previous)) -or
                  $link.Description -ne 'DawnPapers' -or $link.Arguments -ne $p.args)) { exit 5 }
$link.TargetPath = $p.exe
$link.WorkingDirectory = $p.cwd
$link.Arguments = $p.args
$link.IconLocation = $p.exe + ',0'
$link.Description = 'DawnPapers'
$link.Save()
"""
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    params = dict(link=str(link) if link else "", cwd=str(root), exe=str(root / "朝闻道.exe"),
                  previous=str(previous / "朝闻道.exe") if previous else "",
                  args='--config "' + str(config) + '"' if config else "")
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                            input=json.dumps(params).encode("ascii"), capture_output=True,
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
    if result.returncode:
        raise RuntimeError("无法创建桌面快捷方式，请检查权限及同名文件。也可以直接双击朝闻道.exe。")


def connect(root, folder, link=None):
    """首次安装或并排升级。保留异名文件和原程序，不覆盖用户维护的同名目录。"""
    if not (root / "朝闻道.exe").is_file():
        raise RuntimeError("请先完整解压程序。")
    source = root / "skills/dawn-papers"
    folder.parent.mkdir(parents=True, exist_ok=True)
    previous = None
    if os.path.lexists(folder):
        if not _owned(folder):
            raise RuntimeError("现有同名对话入口无法确认，已保留。请先检查 Codex 的技能目录。")
        previous = Path((folder / MARK).read_text(encoding="utf-8").strip())
        if not previous.is_absolute():
            raise RuntimeError("无法确认对话入口原本指向的位置，未更新。")
    with tempfile.TemporaryDirectory(prefix=".dawn-link-", dir=folder.parent) as tmp:
        stage = Path(tmp) / "new"
        # 旧入口在自动清理的临时目录外。回退时如遇占用，仍能从旁边找回。
        old = folder.parent / (Path(tmp).name + ".previous")
        for name in FILES:
            (stage / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, stage / name)
        (stage / MARK).write_text(str(root), encoding="utf-8")
        (stage / MANIFEST).write_text(json.dumps(_manifest(stage)), encoding="utf-8")
        if previous:
            folder.rename(old)
        try:
            stage.rename(folder)
            try:
                _shortcut(root, link, previous=previous)
            except BaseException:
                folder.rename(stage)
                raise
        except BaseException:
            if previous:
                old.rename(folder)
            raise
        if previous and _owned(old):
            # 不递归删除。只移除上次部署的已核对副本，原版程序目录独立保留。
            for name in (*FILES, MARK, MANIFEST):
                (old / name).unlink()
            for name in ("agents", "scripts", ""):
                (old / name).rmdir()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("open", "stop", "connect"))
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    try:
        cli.check()
        if args.action == "connect":
            home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            if not home.is_absolute() or args.config:
                raise RuntimeError("请使用正式程序目录和有效的本机配置。")
            if _dialog("在桌面创建 DawnPapers 快捷方式，并把朝闻道的对话入口连接到本机 Codex？\n\n"
                       "请将程序保留在当前目录。不会创建系统计划，也不会导入或移动资料。", confirm=True):
                connect(ROOT, home / "skills/dawn-papers")
                _dialog("连接完成。请重新打开 Codex 后使用朝闻道。")
        elif args.action == "stop":
            if not desktop.stop(args.config):
                _dialog("这个版本的服务没有运行。")
        else:
            desktop.launch(args.config)
    except (OSError, ValueError, ImportError, RuntimeError, subprocess.SubprocessError) as exc:
        _dialog(str(exc) if isinstance(exc, RuntimeError) else "操作未完成，请检查程序是否完整解压、目录是否可写。")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
