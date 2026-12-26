"""开发入口。运行 check 无需资料库或网络。"""

import argparse
from contextlib import closing
from pathlib import Path
import sys


def check():
    expected = Path(__file__).resolve().parents[1] / ".venv"
    if sys.version_info[:2] != (3, 11):
        raise RuntimeError("请使用 Python 3.11。")
    if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != expected:
        raise RuntimeError("请使用当前项目 .venv 中的 Python。")

    import sqlite3

    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE probe (value TEXT)")
            db.execute("INSERT INTO probe VALUES (?)", ("朝闻道",))
            if db.execute("SELECT value FROM probe").fetchone() != ("朝闻道",):
                raise RuntimeError("SQLite 写入与读取不一致。")
    except sqlite3.Error as exc:
        raise RuntimeError(f"SQLite 自检失败，{exc}") from exc
    print(f"DawnPapers OK | Python {sys.version.split()[0]} | SQLite {sqlite3.sqlite_version}")


def serve(port, open_browser):
    import socket

    import uvicorn

    from .web import create_app

    host = "127.0.0.1"
    with socket.socket() as listener:
        listener.bind((host, port))
        listener.listen()
        port = listener.getsockname()[1]
        config = uvicorn.Config(create_app(), host=host, port=port, proxy_headers=False,
                                access_log=False, log_level="warning")
        url = f"http://{host}:{port}/"
        print(f"朝闻道 · {url}  按 Ctrl+C 停止服务。", flush=True)
        if open_browser:
            import webbrowser
            webbrowser.open(url)
        uvicorn.Server(config).run(sockets=[listener])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dawn-papers", description="朝闻道 · 本机工具")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("help", help="显示帮助")
    commands.add_parser("check", help="检查运行环境")
    web = commands.add_parser("serve", help="启动本机设置页面")
    web.add_argument("--port", type=int, default=8765, help="默认 8765，0 表示自动选择空闲端口")
    web.add_argument("--open", action="store_true", help="自动打开浏览器")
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
    if args.command == "serve":
        try:
            serve(args.port, args.open)
        except (ImportError, RuntimeError, OSError) as exc:
            print(f"启动失败，{exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
