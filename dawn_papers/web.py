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

from . import catalog, feedback, jobs, reading, run_stats, store, timing, updates, upgrader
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
    body = {"code": error.code, "message": error.message}
    if error.diagnostic:
        body["diagnostic"] = error.diagnostic
    return JSONResponse(body, status_code=error.status)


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
    official = config_dir is None
    if config_dir is None:
        config_dir = Path(os.environ["LOCALAPPDATA"]) / "DawnPapers"
    service = SetupService(config_dir, choose_directory if picker is None else picker, opener, official=official)
    tasks = jobs.Jobs(service)
    versions = updates.installed(config_dir) if official else None
    installer = upgrader.Installer(versions, tasks) if versions else None
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)

    app.state.jobs = tasks
    app.state.installer = installer

    def version_info():
        return installer.view(getattr(app.state, "update_port", None))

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
        result = tasks.bootstrap()
        if versions:
            result["updates"] = version_info()
        return JSONResponse(result, headers={"X-Session-Token": service.token})

    @app.get("/updates")
    def update_progress(request: Request):
        if not versions:
            raise SetupError("not_found")
        if request.query_params:
            raise SetupError("invalid_input")
        return version_info()

    @app.post("/updates")
    async def check_program(request: Request):
        if not versions:
            raise SetupError("not_found", "仅正式安装包提供版本检查。")
        if request.query_params:
            raise SetupError("invalid_input")
        body = await _body(request)
        if body.get("action") == "install":
            result = await run_in_threadpool(installer.start, body, getattr(app.state, "update_port", None))
            return JSONResponse(result, status_code=202)
        await run_in_threadpool(versions.apply, body)
        return version_info()

    @app.get("/schedule")
    def schedule(request: Request):
        if set(request.query_params) != {"epoch"}:
            raise SetupError("invalid_input")
        return timing.get(tasks, _epoch(request))

    @app.post("/schedule")
    async def apply_schedule(request: Request):
        if request.query_params:
            raise SetupError("invalid_input")
        return await run_in_threadpool(timing.change, tasks, await _body(request))

    @app.get("/tasks")
    def status(request: Request):
        if set(request.query_params) != {"epoch"}:
            raise SetupError("invalid_input")
        return tasks.status(_epoch(request))

    @app.get("/tasks/{job_id}")
    def task(request: Request, job_id: str):
        if not reading._valid_id(job_id):
            raise SetupError("invalid_input")
        return tasks.status(_epoch(request), job_id)

    @app.post("/tasks")
    async def submit(request: Request):
        if request.query_params:
            raise SetupError("invalid_input")
        body = await _body(request)
        if {"topic", "count"} & body.keys() and body.get("action") != "append":
            raise SetupError("invalid_input")
        topic = body.pop("topic", "")
        if "count" in body and type(body["count"]) is not int:
            raise SetupError("invalid_input")
        batch = body.pop("count", None)
        if not isinstance(topic, str) or (topic and not topic.strip()):
            raise SetupError("invalid_input")
        return await run_in_threadpool(tasks.submit, body, topic=topic, batch=batch)

    @app.post("/tasks/{job_id}/{operation}")
    async def control(request: Request, job_id: str, operation: str):
        if request.query_params:
            raise SetupError("invalid_input")
        return await run_in_threadpool(tasks.control, job_id, operation, await _body(request))

    @app.get("/sources")
    def sources(request: Request):
        params = request.query_params
        day = params.get("day", tasks.today())
        if set(params) - {"day", "epoch"} or len(params.getlist("day")) > 1 or not reading._valid_day(day):
            raise SetupError("invalid_input")
        if day > tasks.today():
            raise SetupError("not_found")
        return service.read(catalog.sources, day, _epoch(request), allow_empty=True)

    @app.get("/statistics")
    def statistics(request: Request):
        if set(request.query_params) != {"epoch"}:
            raise SetupError("invalid_input")
        epoch = _epoch(request)
        return service.read(run_stats.statistics, (tasks.today(), epoch), epoch, allow_empty=True)

    @app.get("/storage")
    def storage(request: Request):
        if set(request.query_params) != {"epoch"}:
            raise SetupError("invalid_input")
        return service.read(catalog.storage, None, _epoch(request), allow_empty=True)

    @app.get("/issues/{day:path}")
    def issue(day: str, request: Request):
        epoch = _epoch(request)
        promoted = tasks.release(epoch) if day == tasks.today() else None
        if promoted and promoted.get("skipped") and not promoted["revision"]:
            raise SetupError("not_found", promoted["notice"])
        result = service.issue(day, epoch)
        if promoted and promoted.get("skipped"):
            result["notice"] = promoted["notice"]
        return JSONResponse(result)

    @app.get("/library")
    def search(request: Request):
        params, epoch = _library_params(request), _epoch(request)
        tasks.release(epoch)
        return JSONResponse(service.search(params, epoch))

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

    def mark_read(card_id, body):
        epoch = body.get("library_epoch")
        if (set(body) != {"library_epoch"} or not isinstance(epoch, str) or not epoch.strip()
                or not reading._valid_id(card_id)):
            raise SetupError("invalid_input")
        with tasks.library(epoch, writable=True) as (db, _, _):
            try:
                return feedback.mark_read(db, card_id)
            except KeyError as exc:
                raise SetupError("not_found") from exc

    @app.post("/read/{card_id:path}")
    async def read_card(card_id: str, request: Request):
        if request.query_params:
            raise SetupError("invalid_input")
        return await run_in_threadpool(mark_read, card_id, await _body(request))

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
