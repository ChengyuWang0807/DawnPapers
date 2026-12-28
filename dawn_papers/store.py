"""独立库的只读识别、创建及设置事务。"""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import struct
import tempfile
from uuid import uuid4


APP_ID = 0x44505753  # DPWS
SCHEMA_VERSION = 1
DATABASE = "dawn.sqlite3"
MAX_BATCH_COUNT = 50
DEFAULTS = json.loads(Path(__file__).with_name("defaults.json").read_text(encoding="utf-8"))


class FieldConflict(Exception):
    """至少一个待改字段的版本已过期。"""


class LibraryMismatch(ValueError):
    """打开写事务时库身份已变化。"""


def valid_settings(values, *, partial=False):
    if not isinstance(values, dict) or not values.keys() <= DEFAULTS.keys():
        return False
    if not partial and values.keys() != DEFAULTS.keys():
        return False
    for key, value in values.items():
        if type(value) is not type(DEFAULTS[key]):
            return False
        if key == "directions":
            if any(d not in DEFAULTS[key] for d in value) or len(set(value)) != len(value):
                return False
        elif key in ("initial_limit", "append_count") and not 1 <= value <= MAX_BATCH_COUNT:
            return False
        elif key == "reading_time" and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            return False
    return True


@dataclass(frozen=True)
class Library:
    library_id: str
    settings: dict
    field_revisions: dict
    issue_days: list[str]
    # 仅供当前进程识别文件替换，不进入数据库、位置文件或页面。
    file_id: tuple = field(default=(), compare=False, repr=False)


def _check_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("资料库文件不是独立的普通文件。")
    return info


def file_id(path):
    info = _check_file(path)
    return (info.st_dev, info.st_ino, info.st_ctime_ns if os.name == "nt" else None)


def _read(db, identity=()):
    if (db.execute("PRAGMA application_id").fetchone()[0] != APP_ID
            or db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
        raise ValueError("库标识或版本不受支持。")
    rows = db.execute("SELECT library_id, settings, revisions FROM library LIMIT 2").fetchall()
    if len(rows) != 1:
        raise ValueError("库信息不完整。")
    library_id, settings, revisions = rows[0]
    if not all(isinstance(item, str) and item for item in rows[0]):
        raise ValueError("库信息格式错误。")
    settings, revisions = json.loads(settings), json.loads(revisions)
    # 已发布的 1.0.2 及更早资料库没有写作方式。读取不改库，用户保存时再持久化。
    if (isinstance(settings, dict) and isinstance(revisions, dict) and
            settings.keys() == revisions.keys() == DEFAULTS.keys() - {"write_one_by_one"}):
        settings["write_one_by_one"] = DEFAULTS["write_one_by_one"]
        revisions["write_one_by_one"] = 1
    if isinstance(settings, dict) and isinstance(settings.get("research_preference"), str):
        settings["research_preference"].encode("utf-8")
    if (not valid_settings(settings) or not isinstance(revisions, dict)
            or revisions.keys() != settings.keys()
            or any(type(n) is not int or n < 1 for n in revisions.values())):
        raise ValueError("库设置无效。")
    days = []
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='issues'").fetchone():
        days = [row[0] for row in db.execute("SELECT day FROM issues ORDER BY day DESC")]
    return Library(library_id, settings, revisions, days, identity)


@contextmanager
def open_library(directory, *, writable=False):
    path = directory / DATABASE
    identity = file_id(path)
    # 预览不回放日志，也不生成辅助文件。带有未完成事务的库需先恢复。
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("资料库忙或需要恢复。")
    mode = "?mode=rw" if writable else "?mode=ro&immutable=1"
    with closing(sqlite3.connect(path.as_uri() + mode, uri=True)) as db, db:
        if identity != file_id(path):
            raise LibraryMismatch("打开资料库时数据库文件已更换。")
        db.execute("PRAGMA trusted_schema=OFF")
        if writable:
            db.execute("BEGIN IMMEDIATE")
        yield db, _read(db, identity)


def inspect_library(directory):
    with open_library(directory) as (_, library):
        return library


def _plain_directory(path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("校验目录必须是规范的绝对路径。")
    for part in (path, *path.parents):
        info = part.lstat()
        if (not stat.S_ISDIR(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("目录不能含链接或重解析点。")


@contextmanager
def _stable_reader(path):
    """Windows 仅读共享。已有写句柄时拒绝；复制结束前禁止新增写句柄或替换文件。"""
    if os.name != "nt":
        raise ValueError("此平台暂不支持排除并发写入的副本校验。")
    import _winapi
    import msvcrt

    info = _check_file(path)
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT
    handle = _winapi.CreateFile(str(path), 0x80000000, 1, 0, 3, 0x00200000, 0)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ValueError("资料库文件已变化。")
        yield stream
        if not os.path.samestat(info, _check_file(path)):
            raise ValueError("资料库文件已变化。")


def _check_journal(main, journal):
    """只接受独立回滚日志的完整页段。拒绝超级日志引用和不支持的格式。"""
    header = main.read(100)
    page_size = int.from_bytes(header[16:18], "big")
    if page_size == 1:
        page_size = 65536
    if (header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01"
            or int.from_bytes(header[68:72], "big") != APP_ID
            or int.from_bytes(header[60:64], "big") != SCHEMA_VERSION):
        raise ValueError("不是可校验的朝闻道回滚日志模式库。")
    magic = b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7"
    size = journal.seek(0, os.SEEK_END)
    if size <= 512:
        raise ValueError("日志过短。")
    journal.seek(-8, os.SEEK_END)
    if journal.read(8) == magic:
        raise ValueError("日志可能涉及其他数据库。")
    offset = 0
    first = None
    seen = set()
    database_size = os.fstat(main.fileno()).st_size
    while offset < size:
        journal.seek(offset)
        block = journal.read(28)
        if len(block) != 28:
            raise ValueError("日志头被截断。")
        tag, count, nonce, pages, sector, width = struct.unpack(">8s5I", block)
        if (width != page_size or width < 512 or width & (width - 1)
                or not 512 <= sector <= 65536 or sector & (sector - 1)
                or not pages or pages * width > database_size or database_size % width
                or first and first != (pages, sector)):
            raise ValueError("日志与数据库页格式不符。")
        # SQLite 刷盘前可能留下最后一段尚未同步的全零标记，不把它算作已同步页。
        tail = offset > 0 and tag == bytes(8) and count == 0
        if tail:
            count, rest = divmod(size - offset - sector, width + 8)
            if rest or count < 0:
                raise ValueError("日志尾段不完整。")
        elif tag != magic or not 0 < count <= pages:
            raise ValueError("日志头无效或不受支持。")
        first = pages, sector
        if journal.read(sector - 28) != bytes(sector - 28):
            raise ValueError("日志头填充异常。")
        for _ in range(count):
            page = journal.read(width + 8)
            number = int.from_bytes(page[:4], "big")
            # SQLite 从页尾倒数第 200 字节开始，每 200 字节采样一次。
            checksum = (nonce + sum(page[4:-4][-200::-200])) & 0xffffffff
            if (len(page) != width + 8 or not 1 <= number <= pages or number in seen
                    or checksum != int.from_bytes(page[-4:], "big")):
                raise ValueError("日志页不完整或校验不符。")
            seen.add(number)
        offset = (journal.tell() + sector - 1) // sector * sector
        padding = min(size, offset) - journal.tell()
        if journal.read(padding) != bytes(padding):
            raise ValueError("日志段填充异常。")
    main.seek(0)
    journal.seek(0)


@contextmanager
def _verified_copy(directory, library_id, parent):
    """只读源文件。调用方须持有写锁，复核当前关联后再发布已校验的目录。"""
    _plain_directory(directory)
    _plain_directory(parent)
    if parent.is_relative_to(directory):
        raise ValueError("请在原资料库外保存校验副本。")
    path = directory / DATABASE
    sidecars = [directory / (DATABASE + ext) for ext in ("-wal", "-shm")]
    with tempfile.TemporaryDirectory(dir=parent) as scratch:
        with _stable_reader(path) as main, _stable_reader(directory / (DATABASE + "-journal")) as journal:
            if any(os.path.lexists(p) for p in sidecars):
                raise ValueError("不支持 WAL 或共享内存文件。")
            _check_journal(main, journal)
            # 先在无日志的隔离副本读取原库身份，不在原库创建 SQLite 连接。
            work = Path(scratch)
            copy = work / DATABASE
            with copy.open("xb") as output:
                shutil.copyfileobj(main, output)
            if inspect_library(work).library_id != library_id:
                raise LibraryMismatch("当前库编号不符。")
            staged = work / "verified"
            staged.mkdir()
            shutil.copyfile(copy, staged / "database.raw")
            with (staged / "journal.raw").open("xb") as output:
                shutil.copyfileobj(journal, output)
            shutil.copyfile(staged / "journal.raw", work / (DATABASE + "-journal"))
            with closing(sqlite3.connect(copy.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                if (db.execute("PRAGMA journal_mode").fetchone() != ("delete",)
                        or _read(db).library_id != library_id
                        or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                        or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
                    raise ValueError("回滚副本未通过校验。")
            if (work / (DATABASE + "-journal")).exists() or any(os.path.lexists(p) for p in sidecars):
                raise ValueError("不能确认隔离回滚已完成。")
            copy.rename(staged / "checked.sqlite3")
        yield staged


def publish(temp, target):
    """同目录原子发布，若目标已出现则失败，不替换。"""
    if os.name == "nt":
        temp.rename(target)
    else:
        os.link(temp, target)
        temp.unlink()


def create_library(directory, settings):
    if any(directory.iterdir()):
        raise FileExistsError("目录已变化。")
    library_id = uuid4().hex
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as file:
        temp = Path(file.name)
    try:
        with closing(sqlite3.connect(temp)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(f"PRAGMA application_id={APP_ID}")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.execute("CREATE TABLE library (library_id TEXT PRIMARY KEY, "
                       "settings TEXT NOT NULL, revisions TEXT NOT NULL)")
            db.execute("INSERT INTO library VALUES (?, ?, ?)", (
                library_id, json.dumps(settings, ensure_ascii=False),
                json.dumps(dict.fromkeys(settings, 1)),
            ))
            result = _read(db, file_id(temp))
        if any(entry != temp for entry in directory.iterdir()):
            raise FileExistsError("目录已变化。")
        publish(temp, directory / DATABASE)
        return result
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def edit_settings(directory, library_id, changes, expected, *, expected_file=None, on_save=None):
    """在调用方完成位置发布后才提交；异常退出时由 SQLite 回滚。"""
    with open_library(directory, writable=True) as (db, current):
        if current.library_id != library_id or (expected_file and current.file_id != expected_file):
            raise LibraryMismatch("资料库编号不符。")
        if any(current.field_revisions[k] != v for k, v in expected.items()):
            raise FieldConflict
        changed = {k: v for k, v in changes.items() if current.settings[k] != v}
        if changed:
            current.settings.update(changed)
            for key in changed:
                current.field_revisions[key] += 1
            db.execute("UPDATE library SET settings=?, revisions=? WHERE library_id=?", (
                json.dumps(current.settings, ensure_ascii=False),
                json.dumps(current.field_revisions), library_id,
            ))
        if on_save is not None:
            on_save(db, current.settings)
        yield current


def save_settings(directory, library_id, changes, expected, *, expected_file=None, on_save=None):
    with edit_settings(directory, library_id, changes, expected,
                       expected_file=expected_file, on_save=on_save) as current:
        return current


@contextmanager
def write_lock(config_dir):
    """多进程共享本机配置时，串行核对切库代号和写入。"""
    config_dir.mkdir(parents=True, exist_ok=True)
    with (config_dir / "write.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield  # 关闭文件时释放锁


def save_location(config_dir, location, *, replace=False):
    with tempfile.NamedTemporaryFile(dir=config_dir, delete=False) as file:
        temp = Path(file.name)
    try:
        temp.write_text(json.dumps(location, ensure_ascii=False), encoding="utf-8")
        target = config_dir / "location.json"
        if replace:
            os.replace(temp, target)
        else:
            publish(temp, target)
    finally:
        temp.unlink(missing_ok=True)
