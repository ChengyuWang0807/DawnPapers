"""从已同步的 Windows 3.11 环境构建可移动的独立程序。输出目录必须不存在。"""

import argparse
from hashlib import file_digest
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ("python.exe", "pythonw.exe", "python311.dll", "python3.dll", "vcruntime140.dll",
           "vcruntime140_1.dll", "LICENSE.txt")
SKILL = ("SKILL.md", "agents/openai.yaml", "scripts/dawn.ps1")


def copy(source, dest):
    if not source.is_file() or source.is_symlink():
        raise ValueError("程序清单不完整。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)


def runtime(target):
    base = Path(sys.base_prefix)
    if (os.name != "nt" or sys.version_info[:2] != (3, 11) or sys.maxsize <= 2**32
            or Path(sys.prefix).resolve() != ROOT / ".venv"):
        raise RuntimeError("请在 Windows 使用项目 .venv 的 Python 3.11 打包。")
    for name in RUNTIME:
        copy(base / name, target / name)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "site-packages", "test", "tests",
                                    "idlelib", "ensurepip", "turtledemo", "venv", "_test*.pyd")
    for name in ("Lib", "DLLs", "tcl"):
        shutil.copytree(base / name, target / name, ignore=ignore)
    # 只拷贝锁文件对应的运行依赖和许可。不带开发环境激活器、命令启动器、本机设置。
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    packages = Path(sys.prefix) / "Lib/site-packages"
    for req in lock["package"]:
        if req["name"] == "dawn-papers":
            continue
        dist = metadata.distribution(req["name"])
        if dist.version != req["version"] or not dist.files:
            raise RuntimeError("运行依赖和锁文件不一致，请先同步项目环境。")
        for path in dist.files:
            if (".." in path.parts or path.is_absolute() or "__pycache__" in path.parts
                    or path.suffix == ".pyc" or path.name in ("direct_url.json", "uv_cache.json")):
                continue
            src = Path(path.locate()).resolve()
            if not src.is_relative_to(packages):
                raise ValueError("依赖不在项目环境中。")
            copy(src, target / "Lib/site-packages" / path)
    (target / "python311._pth").write_text(".\nLib\nDLLs\nLib/site-packages\n..\n", "ascii")


def application(output):
    package = ROOT / "dawn_papers"
    for pattern in ("*.py", "switch.ps1", "defaults.json", "static/*.js", "static/*.html", "static/*.css",
                    "static/*.png", "static/art/*.png"):
        for path in package.glob(pattern):
            copy(path, output / path.relative_to(ROOT))
    skill = Path("skills/dawn-papers")
    for name in SKILL:
        copy(ROOT / skill / name, output / skill / name)
    copy(ROOT / "docs/使用说明.md", output / "使用说明.md")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    (output / "版本.txt").write_text("DawnPapers " + version + "\n", "utf-8-sig")


def compile_windows(output):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(prefix="dawn-compile-") as temp:
        builder = Path(temp, "draw.exe")
        options = [str(compiler), "/nologo", "/optimize+", "/codepage:65001"]
        subprocess.run([*options, "/out:" + str(builder), "/r:System.Drawing.dll",
                        str(ROOT / "tools/icon.cs")], check=True)
        icon = output / "dawn_papers/static/dawn.ico"
        subprocess.run([str(builder), str(icon)], check=True)
        for name, key in (("朝闻道", "OPEN"), ("连接桌面和 Codex", "INSTALL")):
            subprocess.run([*options, "/target:winexe", "/r:System.Windows.Forms.dll",
                            "/out:" + str(output / (name + ".exe")), "/win32icon:" + str(icon),
                            "/define:" + key, str(ROOT / "tools/launcher.cs")], check=True)


def verify(output):
    python = str(output / "runtime/python.exe")
    subprocess.run([python, "-E", "-B", "-X", "utf8", "-m", "dawn_papers.cli", "check"],
                   check=True, cwd=output, timeout=30)
    code = ("from dawn_papers import launcher, pipeline, web; import tkinter, ssl, pypdfium2; "
            "from PIL import Image; print('Tcl', tkinter.Tcl().eval('info patchlevel')); "
            "from pathlib import Path; import sys; "
            "assert Path(sys.prefix).resolve() == Path(launcher.__file__).resolve().parents[1] / 'runtime'")
    subprocess.run([python, "-E", "-B", "-X", "utf8", "-c", code], check=True, timeout=60)


def manifest(output):
    entries = {}
    for path in sorted(output.rglob("*")):
        if path.is_file() and path != output / "程序清单.json":
            with path.open("rb") as stream:
                entries[path.relative_to(output).as_posix()] = file_digest(stream, "sha256").hexdigest()
    (output / "程序清单.json").write_text(json.dumps(entries, ensure_ascii=False, indent=1), "utf-8")


def archive(output, dest):
    with zipfile.ZipFile(dest, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for path in sorted(output.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(output)
            if (path.suffix.lower() in (".sqlite3", ".db", ".pdf", ".pyc", ".pem", ".log")
                    or path.name in ("application.txt", "location.json", "instance.json", "schedule.json")
                    or ".git" in relative.parts or "__pycache__" in relative.parts):
                raise ValueError("包含未允许的文件 " + str(relative))
            bundle.write(path, Path("朝闻道") / relative)
    with zipfile.ZipFile(dest) as bundle:
        if bundle.testzip() is not None:
            raise ValueError("压缩文件校验失败。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if (args.zip and (args.zip.exists() or args.zip.resolve().is_relative_to(output))
            or output.exists() or output.is_relative_to(ROOT) and not output.is_relative_to(ROOT / "dist")):
        parser.error("请为程序和压缩包分别指定新位置，项目内仅允许在 dist 下构建程序。")
    output.mkdir(parents=True)
    runtime(output / "runtime")
    application(output)
    compile_windows(output)
    verify(output)
    manifest(output)
    if args.zip:
        archive(output, args.zip)
        with args.zip.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        line = digest + "  " + args.zip.name
        print(line)
        checksum = args.zip.with_name("SHA256SUMS.txt")
        if not checksum.exists():
            with checksum.open("x", encoding="ascii", newline="\n") as stream:
                stream.write(line + "\n")
        else:
            print("保留现有 SHA256SUMS.txt，发布前请核对上方新摘要。")
    print("已验证", output)


if __name__ == "__main__":
    main()
