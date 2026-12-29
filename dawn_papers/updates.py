"""匿名检查固定仓库的正式发布，用户确认后下载并校验 Windows 包。"""

from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic, time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, Request

from .service import SetupError

REPO = "ChengyuWang0807/DawnPapers"
RELEASES = f"https://github.com/{REPO}/releases"
_API = f"https://api.github.com/repos/{REPO}/releases?per_page=100"
_MAX_ZIP = 256 * 1024 * 1024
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


def _latest(rows, *, metadata=False):
    if not isinstance(rows, list):
        raise ValueError
    best, asset = "", None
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
        matches = [a for a in assets if isinstance(a, dict) and a.get("state") == "uploaded"
                   and a.get("name") == _package(tag)]
        if len(matches) > 1:
            raise ValueError
        if not best or (_version(tag), bool(matches)) > (_version(best), bool(asset)):
            best, asset = tag, matches[0] if matches else None
    return best, asset if metadata else bool(asset)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _open(url, deadline):
    left = deadline - monotonic()
    if left <= 0:
        raise TimeoutError
    request = Request(url, headers={"User-Agent": "DawnPapers-Version-Check"})
    if url == _API:
        request.add_header("Accept", "application/vnd.github+json")
    return build_opener(_NoRedirect()).open(request, timeout=min(left, 15))


def _asset(tag, name, deadline):
    # 不采用响应中的下载地址。只允许固定发布附件跳转一次到 GitHub 资产域。
    try:
        return _open(f"{RELEASES}/download/{tag}/{name}", deadline)
    except HTTPError as exc:
        with exc:
            url = (exc.headers or {}).get("Location", "")
            if exc.code != 302 or not re.fullmatch(r"https://release-assets\.githubusercontent\.com/[^\s\\#]+", url):
                raise
    return _open(url, deadline)


def _chunks(response, limit, deadline):
    with response:
        length = response.headers.get("Content-Length")
        if response.status != 200 or (length is not None and not 0 < int(length) <= limit):
            raise ValueError
        count = 0
        while True:
            chunk = response.read1(min(256 * 1024, limit - count + 1))
            if monotonic() >= deadline:
                raise TimeoutError
            if not chunk:
                break
            count += len(chunk)
            if count > limit:
                raise ValueError
            yield chunk
        if not count or (length is not None and count != int(length)):
            raise ValueError


def _web_tag(deadline):
    try:
        with _open(RELEASES + "/latest", deadline):
            raise ValueError
    except HTTPError as exc:
        with exc:
            prefix = RELEASES + "/tag/"
            url = (exc.headers or {}).get("Location", "")
            tag = url.removeprefix(prefix)
            if exc.code != 302 or not url.startswith(prefix) or not VERSION.fullmatch(tag.removeprefix("v")):
                raise ValueError
            return tag


def _release(deadline, target=None):
    try:
        response = _open(_API, deadline)
    except HTTPError as exc:
        with exc:
            if exc.code != 429 and not (exc.code == 403 and (exc.headers or {}).get("X-RateLimit-Remaining") == "0"):
                raise
    else:
        rows = json.loads(b"".join(_chunks(response, 4 * 1024 * 1024, deadline)))
        tag, asset = _latest(rows, metadata=True)
        if target is None or not asset:
            return tag, asset
        size = asset.get("size")
        if type(size) is not int or not 0 < size <= _MAX_ZIP:
            raise ValueError
        return tag, asset

    # 仅 API 限流时走网页。限定同仓正式标签和单行校验文件，不信任其他文件名。
    tag = _web_tag(deadline)
    if target is not None and tag.removeprefix("v") != target:
        return tag, None
    try:
        sums = _asset(tag, "SHA256SUMS.txt", deadline)
    except HTTPError as exc:
        with exc:
            if exc.code == 404:
                return tag, None
            raise
    text = b"".join(_chunks(sums, 1024, deadline)).decode("ascii")
    match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *]" + re.escape(_package(tag)) + r"(?:\r?\n)?", text)
    return tag, {"digest": "sha256:" + match[1]} if match else None


def _fetch():
    tag, asset = _release(monotonic() + 45)
    return tag, bool(asset)


def download(target: str, destination: Path, report) -> None:
    """只写新文件。版本由调用方从服务端状态选定，下载前重新核验正式发布。"""
    created = False
    try:
        if not isinstance(target, str) or not VERSION.fullmatch(target):
            raise ValueError
        deadline = monotonic() + 300
        tag, asset = _release(deadline, target)
        if tag.removeprefix("v") != target or not asset:
            raise ValueError
        digest = asset.get("digest")
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
            raise ValueError
        report("downloading")
        size = asset.get("size")
        check = sha256()
        with destination.open("xb") as out:
            created = True
            for chunk in _chunks(_asset(tag, _package(tag), deadline), size or _MAX_ZIP, deadline):
                out.write(chunk)
                check.update(chunk)
        report("verifying")
        if (size and destination.stat().st_size != size) or check.hexdigest() != digest[7:].lower():
            raise ValueError
    except Exception as exc:
        if isinstance(exc, HTTPError):
            exc.close()
        if created:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
        raise SetupError("unavailable", "无法下载或核实官方安装包，请重新检查版本后重试。") from None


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
