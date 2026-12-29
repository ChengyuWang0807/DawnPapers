"""只从正式桌面入口发起更新。外部助手在原服务退出后切换目录。"""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import mkdtemp
from threading import Lock, Thread

from . import desktop, jobs, update_package, updates
from .service import ROOT, SetupError

# 文件只交接目标版本和有限的结果码，不把配置路径、凭据或异常原文带到页面。
_RESULTS = {
    "restarting": ("restarting", ""),
    "done": ("done", ""),
    "rollback": ("rolled_back", "新版启动未通过检查，请稍后重试。"),
    "locked": ("rolled_back", "程序文件被占用，请关闭使用该目录的窗口后重试。"),
    "busy": ("failed", "出刊、写入或其他操作尚未结束，请稍后重试。"),
    "offline": ("failed", "旧版程序已保留。请重新打开朝闻道检查端口和运行状态。"),
    "restore": ("failed", "未能自动恢复。请保留程序旁的备份文件夹，关闭占用后手动恢复。"),
}


def is_switching(config):
    """仅在停服和换目录的短窗口内排他，进程退出后由系统释放。"""
    try:
        with (config / "switch.lock").open("rb"):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _status(stage="idle", target="", message="", *, failure_stage=None):
    state = dict(stage=stage, target=target, message=message)
    if failure_stage:
        state["failure_stage"] = failure_stage
    return state


def _discard(work, manifest):
    """只清理已回退的本次暂存副本。若有额外文件、链接或内容变化则原样保留。"""
    if (work.parent != ROOT.parent or not re.fullmatch(r"\.dawn-update-[a-z0-9_]{8}", work.name)
            or work.resolve() != work or not work.is_dir()):
        return
    stage = work / "new"
    update_package.preflight(stage)
    if sha256((stage / "程序清单.json").read_bytes()).hexdigest() == manifest:
        shutil.rmtree(stage)


def _busy(manager):
    # 包括刚取消但仍在清理的工作线程。任务锁的核验与发放共用本机配置锁。
    state = manager.service.bootstrap()
    if state["state"] != "ready":
        return False
    with manager.library(state["library_epoch"]) as (_, directory, _):
        lease = jobs._lease(directory)
        if lease is False:
            return True
        if lease:
            lease.close()
    return False


class Installer:
    def __init__(self, versions, manager):
        self.versions = versions
        self.manager = manager
        self.config = manager.service.config_dir
        key = sha256(os.path.normcase(str(ROOT)).encode()).hexdigest()[:20]
        self.folder = self.config / "upgrades" / key
        self.result = self.folder / "result"
        self.guard = Lock()
        self.active = None

    def preparing(self):
        state = self.active
        return bool(state and state["stage"] in ("checking", "downloading", "verifying"))

    def _last(self):
        try:
            code, previous, target = self.result.read_text("ascii").split()
            if (not updates.VERSION.fullmatch(target) or not updates.VERSION.fullmatch(previous)
                    or self.versions.current not in (previous, target)):
                return _status()
            if code == "restarting" and not is_switching(self.config):
                return _status("failed", target, "上次更新意外中断，请核对当前版本后重试。", failure_stage="restarting")
            stage, message = _RESULTS[code]
            if code == "done" and self.versions.current != target:
                return _status()
            failed = stage in ("failed", "rolled_back")
            return _status(stage, target, message, failure_stage="restarting" if failed else None)
        except (OSError, KeyError, ValueError):
            return _status()

    def view(self, port):
        info = self.versions.view()
        job = self.active or (self._last() if port else _status())
        if (job["stage"] in ("failed", "done", "rolled_back") and info["available"]
                and info["available"] != job["target"]):
            job = _status()
        ready = bool(port and info["download"] and info["status"] == "ok"
                     and job["stage"] in ("idle", "failed", "rolled_back", "done"))
        return dict(info, can_install=ready, install=job)

    def start(self, body, port):
        if (set(body) != {"action", "target"} or body["action"] != "install"
                or not isinstance(body["target"], str) or not updates.VERSION.fullmatch(body["target"])):
            raise SetupError("invalid_input")
        if not port:
            raise SetupError("forbidden", "请通过正式版的朝闻道.exe 打开后再更新。")
        target = body["target"]
        with self.guard:
            current = self.view(port)
            if is_switching(self.config) or current["install"]["stage"] in (
                    "checking", "downloading", "verifying", "restarting"):
                raise SetupError("operation_conflict", "已有更新在进行中。")
            if not current["can_install"] or current["available"] != target:
                raise SetupError("operation_conflict", "可用版本已变化，请重新检查程序版本。")
            if _busy(self.manager):
                raise SetupError("operation_conflict", "正在出刊或收尾，等任务结束后再更新。")
            self.active = _status("checking", target)
            response = self.view(port)
            try:
                Thread(target=self._run, args=(target, port), name="DawnUpdate", daemon=True).start()
            except RuntimeError:
                self.active = None
                raise SetupError("unavailable", "未能启动更新，请稍后重试。") from None
            return response

    def _run(self, target, port):
        def report(stage, message=""):
            self.active = _status(stage, target, message)

        def progress(text):
            report("verifying", text)

        work = None
        try:
            self.folder.mkdir(exist_ok=True, parents=True)
            with desktop._ownership(self.folder) as acquired:
                if not acquired:
                    raise SetupError("operation_conflict", "另一个窗口正在更新。")
                self.result.unlink(missing_ok=True)
                update_package.preflight(ROOT, lambda text: report("checking", text))
                work = Path(mkdtemp(prefix=".dawn-update-", dir=ROOT.parent))
                archive = work / "release.zip"
                report("checking")
                updates.download(target, archive, report)
                update_package.extract(archive, work / "new", target, progress)
                archive.unlink()
                # 下载时用户仍可阅读。切换前再次确认旧目录完整、任务空闲。
                update_package.preflight(ROOT, progress)
                if _busy(self.manager):
                    raise SetupError("operation_conflict", "出刊尚未结束，本次没有切换版本。")
                report("restarting")
                self._handoff(work, target, port)
                # 正常停服后本进程不会返回。助手报告忙碌或启动失败时原服务仍在。
                if not self.result.exists():
                    raise SetupError("unavailable", "无法启动更新助手，请检查权限或手动下载。")
                self.active = None
        except SetupError as exc:
            self.active = _status("failed", target, exc.message, failure_stage=self.active["stage"])
        except Exception:
            self.active = _status("failed", target, "未能准备更新，请检查安装目录权限和可用空间。",
                                  failure_stage=self.active["stage"])
        finally:
            # 只清理本次创建的暂存区，原程序和备份始终在其外。
            if (work is not None and work.parent == ROOT.parent and work.name.startswith(".dawn-update-")
                    and work.resolve() == work):
                shutil.rmtree(work, ignore_errors=True)

    def _handoff(self, work, target, port):
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        # 脚本随当前程序构建。目录作为 JSON 数据传入，不拼接命令行。
        script = Path(__file__).with_name("switch.ps1").read_text("utf-8-sig")
        manifest = sha256((work / "new/程序清单.json").read_bytes()).hexdigest()
        args = dict(root=str(ROOT), work=str(work), config=str(self.config), result=str(self.result), manifest=manifest,
                    port=port, previous=self.versions.current, target=target)
        subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                       input=json.dumps(args).encode("ascii"), cwd=ROOT.parent,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    # 只处理切换助手已经加锁、身份核验成功的本机实例。
    config = Path(os.environ["LOCALAPPDATA"]) / "DawnPapers"
    if not is_switching(config):
        sys.exit(2)
    if len(sys.argv) == 4 and sys.argv[1] == "--discard":
        _discard(ROOT.parent / sys.argv[2], sys.argv[3])
        sys.exit(0)
    if len(sys.argv) != 3 or sys.argv[1] != "--stop":
        sys.exit(2)
    instance = desktop._verified(desktop._runtime(None, None))
    if not instance or instance[0] != int(sys.argv[2]) or not desktop.stop():
        sys.exit(1)
