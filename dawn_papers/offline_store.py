"""单期离线文件发布。调用方持有当前资料库的写锁。"""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import tempfile

from . import reading, store


_NOTE = re.compile(r"files/card-[0-9a-f]{24}/summary\.md")
_REPORT = re.compile(r"reports/([0-9]{4}-[0-9]{2}-[0-9]{2})\.html")
_MARKER = b"\n\n<!-- DawnPapers:offline:v1:sha256="


def _marked(name, body):
    # 路径也参与校验，避免把其他卡片的副本当成本卡可替换的旧稿。
    digest = sha256(name.encode("ascii") + b"\0" + body).hexdigest()
    return body + _MARKER + digest.encode("ascii") + b" -->\n"


def _outputs(files):
    if not isinstance(files, dict):
        raise ValueError("需要单期文件字典。")
    outputs = {}
    report = None
    for name, text in files.items():
        if not isinstance(name, str) or not isinstance(text, str):
            raise ValueError("离线路径和正文必须为字符串。")
        match = _REPORT.fullmatch(name)
        if match and reading._valid_day(match[1]) and report is None:
            report = name
        elif not _NOTE.fullmatch(name):
            raise ValueError("离线路径或期次无效。")
        outputs[name] = _marked(name, text.encode("utf-8"))
    if report is None:
        raise ValueError("每期必须包含一份 HTML。")
    outputs[report] = outputs.pop(report)  # 其他文件成功后才发布阅读入口。
    return outputs


def _read(root, name):
    """不跟随链接。只接受缺失文件或校验通过的原稿。"""
    path = root
    reading._check_directory(root)
    try:
        for part in name.split("/")[:-1]:
            path /= part
            reading._check_directory(path)
        target = root / name
        info = store._check_file(target)
    except FileNotFoundError:
        return None
    with target.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("离线文件已被替换。")
        data = stream.read()
    body, marker, _ = data.rpartition(_MARKER)
    if not marker or data != _marked(name, body):
        raise ValueError("目标文件来源未知或已手动修改。")
    return data


@contextmanager
def _staging():
    pending = {}
    try:
        yield pending
    finally:
        for path, info in pending.items():
            try:
                if os.path.samestat(path.lstat(), info):
                    path.unlink()
            except FileNotFoundError:
                pass


def _stage(root, data, pending):
    with tempfile.NamedTemporaryFile(dir=root, prefix=".offline-", delete=False) as stream:
        path = Path(stream.name)
        pending[path] = os.fstat(stream.fileno())
        stream.write(data)
    return path


def _restore(root, name, published, backup, pending):
    if backup is not None:
        # 回滚本身也失败时保留旧稿副本，不能再由暂存清理删除。
        original = pending.pop(backup)
        if not os.path.samestat(store._check_file(backup), original):
            raise ValueError("原稿副本已被替换。")
    # 回滚也不得删除或替换外部刚刚改动的文件。
    if _read(root, name) != published:
        raise OSError("离线文件在发布后发生变化，无法安全恢复。")
    if backup is None:
        (root / name).unlink()
    else:
        os.replace(backup, root / name)


def write_issue(directory: Path, files: dict[str, str]) -> int:
    """预检、暂存整期，再按文件原子发布。返回新建或更新的文件数。"""
    root = directory.absolute()
    reading._check_directory(root)
    if root.resolve(strict=True) != root:
        raise ValueError("请使用真实资料库目录。")
    outputs = _outputs(files)
    old = {name: _read(root, name) for name in outputs}
    with _staging() as pending, ExitStack() as rollback:
        staged = {}
        for name, data in outputs.items():
            if data == old[name]:
                continue
            new = _stage(root, data, pending)
            backup = _stage(root, old[name], pending) if old[name] is not None else None
            staged[name] = new, backup

        for name, (new, backup) in staged.items():
            parent = root
            for part in name.split("/")[:-1]:
                parent /= part
                parent.mkdir(exist_ok=True)
                reading._check_directory(parent)
            if _read(root, name) != old[name]:
                raise ValueError("预检后离线文件已变化。")
            if not os.path.samestat(store._check_file(new), pending[new]):
                raise ValueError("暂存文件已被替换。")
            if backup is None:
                store.publish(new, root / name)
            else:
                os.replace(new, root / name)
            pending.pop(new)
            rollback.callback(_restore, root, name, outputs[name], backup, pending)
        rollback.pop_all()
    return len(staged)
