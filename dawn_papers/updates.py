"""便携版只检查正式发布。安装包由用户通过 GitHub 下载，不在后台运行。"""

from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile
from threading import Lock
from time import time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, Request

from .service import SetupError

REPO = "ChengyuWang0807/DawnPapers"
RELEASES = f"https://github.com/{REPO}/releases"
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


def installed(config, root=Path(__file__).resolve().parents[1]):
    if not (root / "runtime/python.exe").is_file():
        return None
    try:
        label = (root / "版本.txt").read_text("utf-8-sig").strip()
    except (OSError, UnicodeError):
        return None
    name, _, version = label.partition(" ")
    if name == "DawnPapers" and VERSION.fullmatch(version):
        return Updates(config, version)


def _version(tag):
    return tuple(map(int, tag.removeprefix("v").split(".")))


def _package(tag):
    return f"DawnPapers-{tag.removeprefix('v')}-windows-x64.zip"


def _latest(rows):
    if not isinstance(rows, list):
        raise ValueError
    best, ready = "", False
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("tag_name"), str):
            raise ValueError
        tag = row["tag_name"]
        if (row.get("draft") is not False or row.get("prerelease") is not False
                or not VERSION.fullmatch(tag.removeprefix("v"))):
            continue
        assets = row.get("assets")
        if not isinstance(assets, list):
            raise ValueError
        package = any(isinstance(a, dict) and a.get("state") == "uploaded"
                      and a.get("name") == _package(tag) for a in assets)
        if not best or (_version(tag), package) > (_version(best), ready):
            best, ready = tag, package
    return best, ready


def _credential():
    # 专用仓库的现有 Git 登录。无凭据时仅匿名请求，绝不弹登录框。
    git = shutil.which("git")
    if not git:
        return ""
    query = f"protocol=https\nhost=github.com\npath={REPO}.git\n\n"
    try:
        result = subprocess.run(
            [git, "-c", "credential.interactive=false", "credential", "fill"],
            cwd=Path.home(), input=query.encode("ascii"), capture_output=True, timeout=12,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            if line.startswith(b"password="):
                return line.partition(b"=")[2].decode("ascii")
    return ""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _fetch():
    request = Request(f"https://api.github.com/repos/{REPO}/releases?per_page=100",
                      headers={"Accept": "application/vnd.github+json",
                               "User-Agent": "DawnPapers-Version-Check"})
    if token := _credential():
        request.add_unredirected_header("Authorization", "Bearer " + token)
    with build_opener(_NoRedirect()).open(request, timeout=15) as response:
        return _latest(json.loads(response.read(4 * 1024 * 1024)))


class Updates:
    def __init__(self, config, current):
        self.path = Path(config) / "updates.json"
        self.current = current
        self.lock = Lock()
        self.state = self._load()

    def _load(self):
        default = dict(enabled=True, checked=0, status="idle", tag="", package=False)
        try:
            data = json.loads(self.path.read_text("utf-8"))
            if (isinstance(data, dict) and data.keys() == default.keys()
                    and all(type(data[k]) is type(v) for k, v in default.items())
                    and data["status"] in ("idle", "ok", "empty", "error", "access", "limit")
                    and (not data["tag"] or VERSION.fullmatch(data["tag"].removeprefix("v")))):
                return data
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            pass
        # 读取偏好失败时，等用户手动重新开启联网。
        return dict(default, enabled=False, status="error")

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as handle:
            temp = Path(handle.name)
        try:
            temp.write_text(json.dumps(data), "utf-8")
            os.replace(temp, self.path)
            self.state = data
        finally:
            temp.unlink(missing_ok=True)

    def view(self):
        # 只读内存快照。联网中的另一个标签不会拖慢首屏或占用资料库写锁。
        state = self.state
        tag = state["tag"]
        newer = bool(tag and _version(tag) > _version(self.current))
        hours = 24 if state["status"] in ("ok", "empty") else 6
        age = int(time()) - state["checked"]
        wait = max(0, hours * 3600 - age) if state["checked"] and age >= 0 else 0
        return dict(current=self.current, enabled=state["enabled"], status=state["status"],
                    checked=state["checked"], wait=wait, available=tag.removeprefix("v") if newer else "",
                    notes=f"{RELEASES}/tag/{tag}" if newer else RELEASES,
                    download=f"{RELEASES}/download/{tag}/{_package(tag)}" if newer and state["package"] else "")

    def apply(self, body):
        with self.lock:
            if set(body) == {"enabled"} and type(body["enabled"]) is bool:
                data = dict(self.state, enabled=body["enabled"])
            elif body == {"action": "check"} or body == {"action": "due"}:
                if body["action"] == "due" and (not self.state["enabled"] or self.view()["wait"]):
                    return self.view()
                data = dict(self.state)
                try:
                    tag, package = _fetch()
                    data.update(tag=tag, package=package, status="ok" if tag else "empty")
                except HTTPError as exc:
                    with exc:
                        limited = exc.code == 429 or (exc.headers or {}).get("X-RateLimit-Remaining") == "0"
                        data["status"] = ("limit" if limited else "access" if exc.code in (401, 403, 404)
                                          else "error")
                except (OSError, ValueError, HTTPException, RecursionError):
                    data["status"] = "error"
                data["checked"] = int(time())
            else:
                raise SetupError("invalid_input")
            try:
                self._save(data)
            except OSError as exc:
                raise SetupError("unavailable", "未能保存程序更新设置。请检查本机存储空间。") from exc
            return self.view()
