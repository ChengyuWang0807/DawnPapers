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


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dawn-papers", description="朝闻道开发工具")
    parser.add_argument("command", choices=["help", "check"], nargs="?", default="help")
    args = parser.parse_args(argv)
    if args.command == "help":
        parser.print_help()
        return 0
    try:
        check()
    except (ImportError, RuntimeError, OSError) as exc:
        print(f"环境检查失败，{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
