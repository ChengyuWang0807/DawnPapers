"""单次、无会话的 Codex 调用。仅返回结构化结果及用量，不转发原始日志。"""

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic


class InvalidResult(ValueError):
    """调用未完成或结果不符合约定。"""


class InvocationFailed(InvalidResult):
    """子进程或本轮调用没有正常完成。"""

    category = "unknown"


class Cancelled(Exception):
    """用户已停止，丢弃本次结果。"""


_DISABLED = (
    "shell_tool", "unified_exec", "shell_snapshot", "view_image", "image_generation",
    "apps", "plugins", "remote_plugin", "hooks", "memories", "multi_agent_v2",
    "browser_use", "in_app_browser", "computer_use", "code_mode", "goals", "sleep_tool",
    "incremental_exec_tools", "skill_mcp_dependency_install", "workspace_dependencies",
)


def _installed_package():
    # 普通用户通常无权枚举 WindowsApps。用当前用户的包注册信息定位桌面版。
    from ctypes import WinDLL, byref, c_uint32, c_wchar_p, create_unicode_buffer

    api = WinDLL("kernel32")
    family = "OpenAI.Codex_2p2nqsd0c76g0"
    count, size = c_uint32(), c_uint32()
    status = api.GetPackagesByPackageFamily(family, byref(count), None, byref(size), None)
    if status != 122 or not count.value:  # ERROR_INSUFFICIENT_BUFFER
        return
    names = (c_wchar_p * count.value)()
    buffer = create_unicode_buffer(size.value)
    if api.GetPackagesByPackageFamily(family, byref(count), names, byref(size), buffer):
        return
    for name in names:
        path = create_unicode_buffer(32768)
        size = c_uint32(len(path))
        if name and not api.GetPackagePathByFullName(name, byref(size), path):
            yield Path(path.value) / "app/resources/codex.exe"


def _locations(windows):
    if windows:
        yield Path(os.environ.get("CODEX_APP_RUNTIME_CLI_PATH", "").strip('"'))
    found = shutil.which("codex.exe" if windows else "codex")
    if found:
        yield Path(found)
    if windows:
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        yield local / "Programs/Codex/resources/codex.exe"
        yield Path(os.environ.get("ProgramFiles", "")) / "Codex/resources/codex.exe"
        yield Path(os.environ.get("USERPROFILE", "")) / ".local/bin/codex.exe"
        yield from _installed_package()
        yield local / "Microsoft/WindowsApps/codex.exe"


def find_codex(*, windows=os.name == "nt"):
    """桌面运行时、PATH、常规安装目录、Windows 商店包。只启动原生可执行文件。"""
    for path in _locations(windows):
        if not path or not path.is_absolute():
            continue
        if windows and (path.name.lower() != "codex.exe" or str(path).startswith("\\\\")):
            continue
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise FileNotFoundError


def _command(exe, root):
    command = [
        exe, "--no-daemon", "--ask-for-approval", "never", "exec", "--ephemeral",
        "--ignore-user-config", "--no-subagents", "--no-read-memories",
        "--sandbox", "read-only", "--web-search", "disabled", "--skip-git-repo-check",
        "--enable", "skip_host_skill_discovery", "-c", "project_doc_max_bytes=0",
        # 启动时已知的实验功能告知会占用 error 事件。让 CLI 自己省略这条告知，
        # 其余错误与非编辑工具事件仍逐一拒收。
        "-c", "suppress_unstable_features_warning=true", "--effort", "low",
        "-c", "mcp_servers={}", "-c", 'shell_environment_policy.inherit="none"',
    ]
    for feature in _DISABLED:
        command.extend(("--disable", feature))
    return command + ["--cd", str(root), "--json", "--output-schema", str(root / "schema.json"),
                      "--output-last-message", str(root / "result.json"), "-"]


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise InvalidResult
    return obj


def _invalid_constant(_):
    raise InvalidResult


def _parse(data):
    try:
        result = json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                            parse_constant=_invalid_constant)
        if isinstance(result, dict):
            return result
    except (ValueError, RecursionError):
        # JSONDecodeError.doc 和 UnicodeDecodeError.object 可能携带原始响应。
        pass
    raise InvalidResult


_MAX_OUTPUT_BYTES = 2_000_000
_FAILURE_PATTERNS = {
    "limit": (r"\b(?:rate limit(?:ed| reached| exceeded| error|$)|too many requests|"
              r"usage limit (?:reached|exceeded)|"
              r"hit your usage limit|exceeded your (?:current )?quota|insufficient quota|quota exceeded|"
              r"(?:http|status)[: ]+429)\b"),
    "login": (r"\b(?:not logged in|login required|authentication required|"
              r"please (?:log out and )?(?:sign in|log in|login)|please run [`'\"]?codex login)\b"),
    "network": (r"\b(?:stream disconnected|connection (?:reset|refused|closed|timed out)|"
                r"network (?:is )?unreachable|request timed out|error sending request for url|failed to connect|"
                r"service (?:temporarily )?unavailable|bad gateway|gateway timeout|"
                r"(?:http|status)[: ]+50[234])\b"),
}


def _invocation_failure(output):
    """只在调用失败后检查本轮 JSON 事件。异常仅携带固定分类。"""
    failure = InvocationFailed()
    if len(output) > _MAX_OUTPUT_BYTES:
        return failure
    for line in reversed(output.splitlines()):
        if not line.strip():
            continue
        try:
            event = _parse(line)
        except InvalidResult:
            return failure
        kind = event.get("type")
        if kind in ("turn.started", "turn.completed", "turn.cancelled", "thread.started"):
            break
        if kind == "turn.failed":
            error = event.get("error")
            fields = (error.get("code"), error.get("message")) if isinstance(error, dict) else (error,)
        elif kind == "error":
            fields = (event.get("message"),)
        else:
            continue
        for value in fields:
            if not isinstance(value, str):
                continue
            message = value[:512].lower().replace("_", " ")
            for category, pattern in _FAILURE_PATTERNS.items():
                if re.search(pattern, message):
                    failure.category = category
                    return failure
    return failure


def _usage(output, *, final=None):
    usage = None
    started = reconnecting = False
    last_message = None
    for line in output.splitlines():
        if not line.strip():
            continue
        event = _parse(line)
        kind = event.get("type")
        if usage is not None:
            raise InvalidResult
        if kind == "turn.failed":
            raise _invocation_failure(output)
        if kind == "turn.cancelled":
            raise InvocationFailed
        if kind == "error":
            # 只识别 CLI 在同一轮内部重连的进度提示。应用本身不重发。
            message = event.get("message")
            progress = re.fullmatch(
                r"Reconnecting(?:\.\.\.|…) ([1-9]\d?)/([1-9]\d?)"
                r"(?: \(request timed out\)|(?: - |: |\r?\n)request timed out)?",
                message if isinstance(message, str) else "",
            )
            if (not started or set(event) != {"type", "message"} or not progress
                    or int(progress[1]) > int(progress[2])):
                raise _invocation_failure(output)
            reconnecting = True
            last_message = None
        elif kind in ("item.started", "item.updated", "item.completed"):
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") not in ("agent_message", "reasoning"):
                raise InvalidResult
            if reconnecting and kind == "item.completed" and item["type"] == "agent_message":
                last_message = item.get("text")
        elif kind == "turn.completed":
            raw = event.get("usage")
            if raw is None:
                raw = {}
            if not isinstance(raw, dict):
                raise InvalidResult
            # 保留 CLI 实报字段，不计算合计，也不把缓存和推理子项与主项相加。
            fields = ("input_tokens", "cached_input_tokens", "output_tokens",
                      "reasoning_output_tokens", "total_tokens")
            usage = {k: raw[k] for k in fields if type(raw.get(k)) is int and raw[k] >= 0}
        elif kind == "turn.started" and not started:
            started = True
        elif kind != "thread.started" or started:
            raise InvalidResult
    if usage is None:
        raise InvocationFailed
    if reconnecting:
        if not isinstance(last_message, str) or not last_message:
            raise InvocationFailed
        # 必须有重连之后的新答复，并且与最终结构化结果一致，不能复用中断前的片段。
        if not final or _parse(last_message.encode("utf-8")) != _parse(final):
            raise InvalidResult
    return usage


@contextmanager
def _process_tree(process):
    """Windows 下连同继承管道的子进程一起结束，先释放管道，再等待读写线程退出。"""
    job = None
    try:
        if os.name == "nt":
            from ctypes import WinDLL, c_void_p

            api = WinDLL("kernel32")
            api.CreateJobObjectW.restype = c_void_p
            job = c_void_p(api.CreateJobObjectW(None, None))
            if not job:
                raise InvocationFailed
            if not api.AssignProcessToJobObject(job, c_void_p(int(process._handle))):
                if process.poll() is None:
                    raise InvocationFailed
        yield
    finally:
        if job:
            api.TerminateJobObject(job, 1)
            api.CloseHandle(job)
        if process.poll() is None:
            process.kill()


def _communicate(process, data, cancelled, timeout):
    # Windows 的管道写入也可能阻塞。把读写放在同一工作线程，主线程负责停止。
    deadline = monotonic() + timeout
    with ThreadPoolExecutor(max_workers=1) as executor, _process_tree(process):
        result = executor.submit(process.communicate, data)
        while not result.done():
            if cancelled():
                raise Cancelled
            if monotonic() >= deadline:
                raise TimeoutError
            wait([result], timeout=0.15)
        if cancelled():
            raise Cancelled
        if monotonic() >= deadline:
            raise TimeoutError
        return result.result()[0]


def run(prompt, schema, *, cancelled, timeout=180, report=None):
    """返回 (模型 JSON 对象, 用量字典)。另存已核验用量，正文无效也不丢失，不附在异常上。"""
    if report is None:
        report = {}
    if cancelled():
        raise Cancelled
    exe = find_codex()
    if cancelled():
        raise Cancelled
    # 仅继承运行时和现有登录所需的环境，不把调用方的密钥与会话传给子进程。
    env = {key: os.environ[key] for key in (
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "HOME",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "CODEX_HOME", "LANG",
    ) if key in os.environ}
    with TemporaryDirectory(prefix="dawn-ai-") as folder:
        root = Path(folder)
        (root / "schema.json").write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        with subprocess.Popen(
            _command(exe, root), cwd=root, env=env, shell=False,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            report["usage"] = {}
            output = _communicate(process, prompt.encode("utf-8"), cancelled, timeout)
            if process.returncode:
                if len(output) <= _MAX_OUTPUT_BYTES:
                    try:
                        report["usage"] = _usage(output)
                    except InvalidResult:
                        pass
                raise _invocation_failure(output)
            if len(output) > _MAX_OUTPUT_BYTES:
                raise InvalidResult
        path = root / "result.json"
        final = None
        if path.is_file() and not path.is_symlink():
            info = path.stat()
            # 同一来源最多可合写 50 条，结构化正文和证据注释共用事件流的大小限制。
            if info.st_nlink == 1 and 0 < info.st_size <= _MAX_OUTPUT_BYTES:
                final = path.read_bytes()
        usage = report["usage"] = _usage(output, final=final)
        if not final:
            raise InvalidResult
        return _parse(final), usage
