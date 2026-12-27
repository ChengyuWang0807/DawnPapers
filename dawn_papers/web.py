"""朝闻道本机网页。由 CLI 选定 127.0.0.1 的端口。"""

from functools import partial
import json
import os
from pathlib import Path
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import reading, store
from .service import SetupError, SetupService, STORAGE_ERRORS


STATIC = Path(__file__).with_name("static")


def choose_directory():
    """Windows 上 Tk 调用系统的文件夹选择窗口。仅显式选择时加载。"""
    from tkinter import Tk, filedialog

    window = Tk()
    try:
        # 浏览器与本机服务属于不同进程。让系统对话框继承置顶属性，
        # 避免隐藏的 Tk 父窗口使选择器弹到浏览器背后。
        if os.name == "nt":
            window.attributes("-topmost", True)
        window.withdraw()
        window.update_idletasks()
        return filedialog.askdirectory(parent=window, mustexist=True, title="选择朝闻道资料库")
    finally:
        window.destroy()


def _error(error):
    return JSONResponse({"code": error.code, "message": error.message}, status_code=error.status)


def _allowed(request, token):
    server = request.scope.get("server")
    if not server or server[0] != "127.0.0.1":
        return False
    host = "127.0.0.1" if server[1] == 80 else f"127.0.0.1:{server[1]}"
    headers = request.headers
    if headers.getlist("host") != [host]:
        return False
    if request.method in ("GET", "HEAD"):
        return True
    supplied = headers.getlist("x-session-token")
    return (headers.getlist("origin") == ["http://" + host] and len(supplied) == 1
            and secrets.compare_digest(supplied[0].encode(), token.encode()))


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("重复字段")
    return obj


async def _body(request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise SetupError("invalid_input")
    try:
        body = json.loads((await request.body()).decode("utf-8"), object_pairs_hook=_object)
        if not isinstance(body, dict):
            raise SetupError("invalid_input")
        json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return body
    except (ValueError, RecursionError) as exc:
        raise SetupError("invalid_input") from exc


def _epoch(request):
    values = request.query_params.getlist("epoch")
    if len(values) != 1 or not values[0].strip():
        raise SetupError("invalid_input")
    return values[0]


def _library_params(request):
    query = request.query_params
    allowed = {"epoch", "q", "direction", "source_id", "day", "view", "pdf", "page"}
    if set(query) - allowed or len(query.multi_items()) != len(query):
        raise SetupError("invalid_input")
    params = {k: v for k, v in query.items() if k != "epoch" and v.strip()}
    if (("direction" in params and params["direction"] not in store.DEFAULTS["directions"])
            or ("day" in params and not reading._valid_day(params["day"]))
            or params.get("view", "all") not in ("all", "favorite", "interested", "dismissed")
            or params.get("pdf", "0") not in ("0", "1")):
        raise SetupError("invalid_input")
    if "pdf" in params:
        params["pdf"] = params["pdf"] == "1"
    if "page" in params:
        page = params["page"]
        if not page.isascii() or not page.isdigit():
            raise SetupError("invalid_input")
        try:
            params["page"] = int(page)
        except ValueError as exc:
            raise SetupError("invalid_input") from exc
        if params["page"] < 1:
            raise SetupError("invalid_input")
    return params


def create_app(config_dir=None, picker=None, opener=None):
    """测试显式传入独立配置目录与无参选择器，取消返回 None 或空字符串。"""
    if config_dir is None:
        config_dir = Path(os.environ["LOCALAPPDATA"]) / "DawnPapers"
    service = SetupService(config_dir, choose_directory if picker is None else picker, opener)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)

    @app.middleware("http")
    async def same_origin(request, call_next):
        if _allowed(request, service.token):
            response = await call_next(request)
        else:
            response = _error(SetupError("forbidden"))
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(SetupError)
    async def handle_error(request, exc):
        return _error(exc)

    @app.get("/bootstrap")
    def bootstrap():
        return JSONResponse(service.bootstrap(), headers={"X-Session-Token": service.token})

    @app.get("/issues/{day:path}")
    def issue(day: str, request: Request):
        return JSONResponse(service.issue(day, _epoch(request)))

    @app.get("/library")
    def search(request: Request):
        return JSONResponse(service.search(_library_params(request), _epoch(request)))

    @app.api_route("/assets/{asset_id:path}", methods=["GET", "HEAD"])
    def asset(asset_id: str, request: Request):
        stream, media_type, size = service.read(reading.read_asset, asset_id, _epoch(request))
        headers = {"Content-Length": str(size)}
        if request.method == "HEAD":
            stream.close()
            return Response(media_type=media_type, headers=headers)
        return StreamingResponse(iter(partial(stream.read, 65536), b""), media_type=media_type,
                                 headers=headers,
                                 background=BackgroundTask(stream.close))

    async def execute(action, request, card_id=None):
        body = await _body(request)
        try:
            if action == "pick":
                result = await run_in_threadpool(service.pick, body)
                return Response(status_code=204) if result is None else result
            if action == "export":
                return await run_in_threadpool(service.export_reports, body)
            if action == "open":
                await run_in_threadpool(service.open_folder, body)
                return Response(status_code=204)
            return await run_in_threadpool(service.write, action, body, card_id)
        except STORAGE_ERRORS as exc:
            raise SetupError("unavailable", "资料库或本机配置不可用，请检查后重试。") from exc

    @app.post("/setup/pick")
    async def pick(request: Request):
        return await execute("pick", request)

    @app.post("/setup/confirm")
    async def confirm(request: Request):
        return await execute("confirm", request)

    @app.post("/setup/open")
    async def open_folder(request: Request):
        return await execute("open", request)

    @app.post("/exports")
    async def export_reports(request: Request):
        if request.query_params:
            raise SetupError("invalid_input")
        return await execute("export", request)

    @app.patch("/settings")
    async def settings(request: Request):
        return await execute("settings", request)

    @app.patch("/feedback/{card_id:path}")
    async def update_feedback(card_id: str, request: Request):
        if request.query_params:
            raise SetupError("invalid_input")
        return await execute("feedback", request, card_id)

    @app.get("/")
    def index():
        page = STATIC / "index.html"
        return FileResponse(page) if page.is_file() else Response(status_code=404)

    if STATIC.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
