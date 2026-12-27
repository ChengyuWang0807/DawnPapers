"""朝闻道本机入口。运行 check 无需资料库或网络。"""

import argparse
import json
from contextlib import closing
from pathlib import Path
import sys


def check():
    expected = Path(__file__).resolve().parents[1] / ".venv"
    if sys.version_info[:2] != (3, 11):
        raise RuntimeError("请使用 Python 3.11。")
    runtime = expected.parent / "runtime"
    packaged = (Path(sys.executable).resolve().parent == runtime
                and Path(sys.prefix).resolve() == runtime and (runtime / "python311.dll").is_file())
    if not packaged and (sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != expected):
        raise RuntimeError("请使用项目独立环境或随附的 Python。")

    import sqlite3

    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE probe (value TEXT)")
            db.execute("INSERT INTO probe VALUES (?)", ("朝闻道",))
            if db.execute("SELECT value FROM probe").fetchone() != ("朝闻道",):
                raise RuntimeError("SQLite 写入与读取不一致。")
    except sqlite3.Error as exc:
        raise RuntimeError(f"SQLite 自检失败，{exc}") from exc


def serve(port, open_browser, directory=None):
    import socket

    import uvicorn

    from .web import create_app

    host = "127.0.0.1"
    with socket.socket() as listener:
        listener.bind((host, port))
        listener.listen()
        port = listener.getsockname()[1]
        config = uvicorn.Config(create_app(config_dir=directory), host=host, port=port, proxy_headers=False,
                                access_log=False, log_level="warning")
        url = f"http://{host}:{port}/"
        print(f"朝闻道 · {url}  按 Ctrl+C 停止服务。", flush=True)
        if open_browser:
            import webbrowser
            webbrowser.open(url)
        uvicorn.Server(config).run(sockets=[listener])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dawn-papers", allow_abbrev=False, description="朝闻道 · 本机工具")
    from . import commands as actions, service
    parser.add_argument("--config", type=Path, help="使用独立体验配置，禁止实际 Windows 计划")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("help", help="显示帮助")
    commands.add_parser("check", help="检查运行环境")
    web = commands.add_parser("serve", help="启动本机设置页面")
    web.add_argument("--port", type=int, default=8765, help="默认 8765，0 表示自动选择空闲端口")
    web.add_argument("--open", action="store_true", help="自动打开浏览器")
    actions.register(commands)
    args = parser.parse_args(argv)
    if args.command in (None, "help"):
        parser.print_help()
        return 0
    if args.command == "serve" and not 0 <= args.port <= 65535:
        parser.error("端口必须在 0 到 65535 之间。")
    try:
        check()
    except (ImportError, RuntimeError, OSError) as exc:
        print(f"环境检查失败，{exc}", file=sys.stderr)
        return 1
    if args.command == "check":
        import sqlite3
        print(f"DawnPapers OK | Python {sys.version.split()[0]} | SQLite {sqlite3.sqlite_version}")
    elif args.command == "serve":
        try:
            serve(args.port, args.open, args.config)
        except (ImportError, RuntimeError, OSError) as exc:
            print(f"启动失败，{exc}", file=sys.stderr)
            return 1
    else:
        try:
            result = actions.execute(args)
        except (service.SetupError, OSError, ValueError, RuntimeError, ImportError) as exc:
            message = exc.message if isinstance(exc, service.SetupError) else "无法完成操作，请检查本机环境与资料库。"
            if sys.stderr:
                print(json.dumps({"error": message}, ensure_ascii=False), file=sys.stderr)
            return 1
        if sys.stdout:
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        if isinstance(result, dict) and result.get("status") in ("failed", "cancelled"):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
