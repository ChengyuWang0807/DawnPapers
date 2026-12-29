"""Windows 桌面入口。父进程只负责启动、核实本机服务和打开浏览器。"""

import asyncio
from contextlib import closing, contextmanager
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from threading import Event, Thread
import time
from urllib.parse import urlencode
import webbrowser

from .store import write_lock

_HOST = "127.0.0.1"
_ROOT = Path(__file__).resolve().parents[1]
_HEALTH = "/_desktop/health"
_STOP = "/_desktop/stop"


def _runtime(config_dir, build):
    official = config_dir is None
    if official:
        if not os.environ.get("LOCALAPPDATA"):
            raise RuntimeError("找不到本机配置目录。")
        config_dir = Path(os.environ["LOCALAPPDATA"]) / "DawnPapers"
    config = Path(config_dir).resolve()
    # 使用不同路径、版本或演示配置的入口不互相接管。
    identity = hashlib.sha256(json.dumps([os.path.normcase(_ROOT), os.path.normcase(config),
                                          official, build], default=str).encode())
    if build is None:
        package = _ROOT / "dawn_papers"
        for pattern in ("*.py", "*.ps1", "*.json", "static/*.js", "static/*.css", "static/*.html"):
            for path in sorted(package.glob(pattern)):
                identity.update(path.name.encode())
                identity.update(hashlib.sha256(path.read_bytes()).digest())
        if (_ROOT / "版本.txt").is_file():
            identity.update((_ROOT / "版本.txt").read_bytes())
    return config / "desktop" / identity.hexdigest()


@contextmanager
def _ownership(folder):
    """子进程整个生命周期持锁，失联时不能另起第二个服务。关闭句柄自动解锁。"""
    with (folder / "running.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            yield False
        else:
            yield True


def _running(folder):
    with _ownership(folder) as acquired:
        return not acquired


def _proof(secret, identity, challenge):
    return hmac.new(secret, (identity + ":" + challenge).encode(), "sha256").hexdigest()


def _http(port, path, *, headers=None, post=False, timeout=1):
    with closing(HTTPConnection(_HOST, port, timeout=timeout)) as conn:
        conn.request("POST" if post else "GET", path, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.headers, response.read(2**20)


def _verified(folder):
    """不向尚未验证的监听者发送凭据、配置路径或任何写请求。"""
    try:
        record = json.loads((folder / "instance.json").read_text(encoding="utf-8"))
        port = record["port"]
        secret = bytes.fromhex(record["secret"])
        if type(port) is not int or not 0 < port <= 65535 or len(secret) != 32:
            return None
        nonce = secrets.token_hex(24)
        code, _, body = _http(port, _HEALTH, headers={"X-Dawn-Challenge": nonce})
        if code == 200 and hmac.compare_digest(body, _proof(secret, folder.name, nonce).encode()):
            return port, secret
    except (OSError, HTTPException, KeyError, ValueError, TypeError):
        pass
    return None


def _start(folder, port, official, *, strict=False):
    python = Path(sys.executable)
    if os.name == "nt":
        python = python.with_name("pythonw.exe")
        if not python.is_file():
            raise RuntimeError("未找到当前运行环境的 pythonw.exe。")
    mode = "restart" if strict else "official" if official else "local"
    command = [str(python), "-E", "-B", "-X", "utf8", "-m", "dawn_papers.desktop",
               "--serve", str(folder), str(port), mode]
    return subprocess.Popen(command, cwd=_ROOT, bufsize=0,
                            stdin=subprocess.PIPE if strict else subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            start_new_session=os.name != "nt")


def _wait_instance(folder, child):
    deadline = time.monotonic() + (20 if child else 3)
    while True:
        if child and child.poll() is not None:
            raise RuntimeError("朝闻道启动失败，请检查运行环境。")
        instance = _verified(folder)
        if instance:
            return instance
        if time.monotonic() >= deadline:
            raise RuntimeError("未能核实本机服务，请稍后重试。")
        time.sleep(.08)


def restart(port):
    """更新助手专用。仅放行本次启动、身份和版本均已核验的原端口服务。"""
    from . import updates

    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("更新重启需要原服务端口。")
    folder = _runtime(None, None)
    package = updates.installed(folder.parent.parent)
    if not package:
        raise RuntimeError("无法核对程序版本。")
    with write_lock(folder):
        if _running(folder):
            raise RuntimeError("原服务尚未退出。")
        secret = secrets.token_bytes(32)
        child = _start(folder, port, True, strict=True)
        try:
            # 通过子进程独享的管道传入身份，确认前断开即撤销，不依赖外部 PID。
            identity = secret.hex().encode() + b"\n"
            if child.stdin.write(identity) != len(identity):
                raise RuntimeError("无法传递重启服务身份。")
            if _wait_instance(folder, child) != (port, secret):
                raise RuntimeError("重启服务身份或端口不符。")
            headers = {"X-Dawn-Probe": _proof(secret, folder.name, "bootstrap")}
            status, response, data = _http(port, "/bootstrap", headers=headers, timeout=5)
            info = json.loads(data)
            if (status != 200 or not response.get("X-Session-Token")
                    or info["state"] not in ("ready", "unconfigured", "unavailable")
                    or info["updates"]["current"] != package.current or child.poll() is not None):
                raise RuntimeError("重启服务版本或状态不符。")
            if child.stdin.write(b"1") != 1:
                raise RuntimeError("无法放行重启服务。")
        except BaseException:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait()
            raise
        child.stdin.close()


def launch(config_dir: Path | None = None, *, open_browser=True, port=8765, build=None):
    """复用同配置同版本服务。首选端口不可用时让系统分配回环端口。"""
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("端口必须是 0 至 65535 的整数。")
    try:
        folder = _runtime(config_dir, build)
        with write_lock(folder):
            if config_dir is None:
                from .upgrader import is_switching
                if is_switching(folder.parent.parent):
                    raise RuntimeError("程序正在切换版本，请稍后再打开。")
            child = None if _running(folder) else _start(folder, port, config_dir is None)
            instance = _wait_instance(folder, child)
            url = f"http://{_HOST}:{instance[0]}/"
    except OSError as exc:
        raise RuntimeError("无法启动朝闻道，请检查配置目录权限和运行环境。") from exc
    if open_browser:
        try:
            opened = webbrowser.open(url)
        except (OSError, webbrowser.Error):
            opened = False
        if not opened:
            raise RuntimeError(f"未能打开浏览器，请访问 {url}")
    return url


def _wait_windows_exit(pid):
    """释放 running.lock 时解释器仍在退出，Windows 此时可能仍锁住整个程序目录。"""
    import _winapi

    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
    except OSError as exc:
        if exc.winerror == 87:  # 服务已退出，PID 不再存在。
            return
        raise
    try:
        if _winapi.WaitForSingleObject(handle, 10000) != _winapi.WAIT_OBJECT_0:
            raise RuntimeError("服务仍在收尾，未强制结束。")
    finally:
        _winapi.CloseHandle(handle)


def stop(config_dir=None, *, build=None):
    """只请求本入口启动的服务正常退出。未运行返回 False，忙碌时保留原服务。"""
    try:
        folder = _runtime(config_dir, build)
        if not folder.is_dir():
            return False
        with write_lock(folder):
            if not _running(folder):
                return False
            instance = _verified(folder)
            if not instance:
                raise RuntimeError("无法核实服务身份，未执行停止。")
            port, secret = instance
            status, headers, _ = _http(port, "/bootstrap", timeout=5)
            if status != 200 or not headers.get("X-Session-Token"):
                raise RuntimeError("本机服务未就绪，未执行停止。")
            auth = {"Origin": f"http://{_HOST}" + (f":{port}" if port != 80 else ""),
                    "X-Session-Token": headers["X-Session-Token"],
                    "X-Dawn-Stop": _proof(secret, folder.name, "stop")}
            status, stopped, _ = _http(port, _STOP, headers=auth, post=True, timeout=8)
            if status == 409:
                raise RuntimeError("出刊或写入尚未结束，请稍后重试。")
            if status != 204:
                raise RuntimeError("服务未接受停止请求。")
            if os.name == "nt" and stopped.get("X-Dawn-Pid"):
                _wait_windows_exit(int(stopped["X-Dawn-Pid"]))
            deadline = time.monotonic() + 10
            while _running(folder):
                if time.monotonic() >= deadline:
                    raise RuntimeError("服务仍在收尾，未强制结束。")
                time.sleep(.08)
            return True
    except (OSError, HTTPException) as exc:
        raise RuntimeError("未能确认服务已停止。") from exc


def _busy(port):
    # 只读查询当前库任务，无法确认时保留服务。
    status, _, body = _http(port, "/bootstrap", timeout=2)
    if status != 200:
        return True
    state = json.loads(body)
    if state["state"] in ("unconfigured", "unavailable"):
        return False
    if state["state"] != "ready":
        return True
    path = "/tasks?" + urlencode({"epoch": state["library_epoch"]})
    status, _, body = _http(port, path, timeout=2)
    if status != 200:
        return True
    job = json.loads(body)["job"]
    return job is not None and job["status"] not in ("done", "cancelled", "failed", "retry_wait")


def _controls(app, server, folder, secret, port, ready=None):
    from fastapi import Request, Response

    active = 0
    stopping = False
    has_tasks = any(route.path == "/tasks" for route in app.routes)

    @app.middleware("http")
    async def drain(request, call_next):
        nonlocal active
        path = request.url.path
        if request.method == "GET" and path == _HEALTH:
            return await call_next(request)
        if ready is not None and not ready.is_set():
            probe = request.headers.get("x-dawn-probe", "").encode()
            if (request.method != "GET" or path != "/bootstrap"
                    or not hmac.compare_digest(probe, _proof(secret, folder.name, "bootstrap").encode())):
                return Response(status_code=503)
        # 停服自查、进度轮询只读。日报和检索 GET 可能转正草稿，须和写入一起排空。
        if path == _STOP or (request.method == "GET" and path in ("/bootstrap", "/tasks", "/updates")):
            return await call_next(request)
        if stopping:
            return Response(status_code=409)
        active += 1
        try:
            return await call_next(request)
        finally:
            active -= 1

    @app.get(_HEALTH)
    async def health(request: Request):
        nonce = request.headers.get("x-dawn-challenge", "")
        if len(nonce) != 48:
            return Response(status_code=400)
        return Response(_proof(secret, folder.name, nonce))

    @app.post(_STOP)
    async def shutdown(request: Request):
        nonlocal stopping
        # web.create_app 已校验 Host、Origin、会话。另要求本机实例凭据。
        expected = _proof(secret, folder.name, "stop")
        if not hmac.compare_digest(request.headers.get("x-dawn-stop", "").encode(), expected.encode()):
            return Response(status_code=403)
        if active or stopping:
            return Response(status_code=409)
        installer = getattr(app.state, "installer", None)
        if installer and installer.preparing():
            return Response(status_code=409)
        stopping = True
        try:
            if has_tasks and await asyncio.to_thread(_busy, port):
                return Response(status_code=409)
            server.should_exit = True
            return Response(status_code=204, headers={"X-Dawn-Pid": str(os.getpid())})
        except (OSError, HTTPException, KeyError, TypeError, ValueError):
            return Response(status_code=409)
        finally:
            stopping = server.should_exit


def _serve(folder, port, official, *, strict=False):
    import uvicorn
    from .web import create_app

    with _ownership(folder) as acquired, socket.socket() as listener:
        if not acquired:
            return
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((_HOST, port))
        except OSError:
            if strict or not port:
                raise
            listener.bind((_HOST, 0))
        port = listener.getsockname()[1]
        app = create_app(None if official else folder.parent.parent)
        if official:
            app.state.update_port = port
        server = uvicorn.Server(uvicorn.Config(app, host=_HOST, port=port, proxy_headers=False,
                                              access_log=False, log_config=None))
        ready = Event() if strict else None
        secret = bytes.fromhex(sys.stdin.readline(65).strip()) if strict else secrets.token_bytes(32)
        if len(secret) != 32:
            return
        _controls(app, server, folder, secret, port, ready)
        record = folder / "instance.json"
        temp = folder / (secrets.token_hex(12) + ".tmp")
        try:
            with temp.open("x", encoding="utf-8") as stream:
                json.dump({"port": port, "secret": secret.hex()}, stream)
            os.replace(temp, record)
            listener.listen()
            if strict:
                def wait_for_release():
                    try:
                        if sys.stdin.read(1) == "1":
                            ready.set()
                            return
                    except OSError:
                        pass
                    server.should_exit = True

                Thread(target=wait_for_release, daemon=True).start()
            elif official:
                from .scheduled import on_start
                Thread(target=on_start, args=(app.state.jobs,), daemon=True).start()
            server.run(sockets=[listener])
        finally:
            temp.unlink(missing_ok=True)
            record.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--restart":
        restart(int(sys.argv[2]))
    elif len(sys.argv) == 5 and sys.argv[1] == "--serve":
        _serve(Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4] in ("official", "restart"),
               strict=sys.argv[4] == "restart")
    else:
        sys.exit(2)
