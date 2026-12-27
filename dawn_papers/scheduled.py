"""一次到期检查。仅供已显式启用的正式入口使用。无常驻轮询、无后台注册。"""

from datetime import datetime, timedelta
import json
import os
import subprocess
from pathlib import Path
import sys
from hashlib import sha256

from . import jobs, schedule, timing
from .service import SetupError


def _last(db, epoch, day, stage):
    if not jobs._table(db, "jobs"):
        return None
    # 同一库已完成的阶段跨切换有效。失败、取消和重试进度只属于原来的关联。
    row = db.execute("""
        SELECT body FROM jobs WHERE day=?
        AND json_extract(body, '$.automatic_key') = json_extract(body, '$.epoch') || ?
        AND (json_extract(body, '$.status')='done' OR json_extract(body, '$.epoch')=?)
        ORDER BY json_extract(body, '$.status')='done' DESC, seq DESC LIMIT 1
    """, (day, f".{day}.{stage}", epoch)).fetchone()
    return json.loads(row[0]) if row else None


def _notice():
    """用当前用户的通知区域显示一次短消息。无文件路径、无正文，不打开浏览器。"""
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = """
$app = [Console]::In.ReadToEnd() | ConvertFrom-Json
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$icon = New-Object System.Windows.Forms.NotifyIcon
try {
  $icon.Icon = [System.Drawing.SystemIcons]::Information
  $icon.add_BalloonTipClicked({
    if (-not $script:opened) {
      $script:opened = $true
      Start-Process -FilePath $app.python -ArgumentList '-E -B -X utf8 -m dawn_papers.cli open' -WorkingDirectory $app.root -WindowStyle Hidden
    }
  })
  $icon.Visible = $true
  $icon.ShowBalloonTip(8000, '朝闻道', '今天的日报已准备好。点击阅读。', 'Info')
  $end = [DateTime]::UtcNow.AddSeconds(15)
  while (-not $script:opened -and [DateTime]::UtcNow -lt $end) {
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 120
  }
} finally { $icon.Dispose() }
"""
    params = dict(root=str(Path(__file__).resolve().parents[1]),
                  python=str(Path(sys.executable).with_name("pythonw.exe")))
    process = subprocess.Popen([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    with process.stdin:
        process.stdin.write(json.dumps(params).encode("ascii"))


def _notify(manager, epoch, day, notify):
    if day != manager.today():
        return
    with manager.library(epoch, writable=True) as (db, _, lib):
        if (not manager.service.official or day not in lib.issue_days or not lib.settings["notify"]
                or not lib.settings["auto_run"] or not lib.settings["directions"]
                or not timing.authorized(manager.service.config_dir)):
            return
        db.execute("CREATE TABLE IF NOT EXISTS notified(day TEXT PRIMARY KEY)")
        if not db.execute("SELECT 1 FROM notified WHERE day=?", (day,)).fetchone():
            try:
                notify()
            except OSError:
                return
            db.execute("INSERT INTO notified VALUES(?)", (day,))


def _retry_due(job, advanced, now):
    retries = (advanced or {}).get("retries", 2)
    minutes = (advanced or {}).get("retry_minutes", 15)
    if job["attempt"] > retries:
        return False
    return datetime.fromisoformat(job["updated_at"]) + timedelta(minutes=minutes) <= now


def _process(manager, epoch, stage):
    day = stage["day"]
    draft = day > manager.today()
    key = ".".join((epoch, day, stage["stage"]))
    if not draft:
        manager.release(epoch)
    with manager.library(epoch) as (db, directory, lib):
        if not lib.settings["auto_run"] or not lib.settings["directions"]:
            return
        advanced = timing.preferences(db)
        if stage not in schedule.plan(manager.clock(), lib.settings, advanced=advanced):
            return
        last = jobs._load(db)
        jobs._recover(last, directory, epoch)
        if last and last["status"] == "running":
            return
        previous = _last(db, epoch, day, stage["stage"])
        if previous:
            jobs._recover(previous, directory, epoch)
            if previous["status"] not in ("failed", "retry_wait"):
                return
            if not _retry_due(previous, advanced, manager.clock()):
                return
        # 夜间关机，凌晨开机已有可读内容时，不必重跑昨晚的准备。
        if day in lib.issue_days and stage["stage"] == "evening":
            return
        issue = jobs.reading.read_issue(db, directory, day) if day in lib.issue_days else None
        revision = issue["revision"] if issue else 0
        attempt = previous["attempt"] if previous else 0
    # 同阶段同次尝试使用稳定请求号，避免多个登录、唤起检查并发领取。
    fingerprint = sha256(f"{key}:{attempt + 1}:{int(draft)}".encode()).hexdigest()
    request = dict(library_epoch=epoch, request_id="scheduled-" + fingerprint)
    if previous and previous["job_id"] == last["job_id"] and previous["draft"] == draft:
        return manager.control(previous["job_id"], "retry", request, wait=True)
    return manager.submit(dict(request, day=day, action="generate", revision=revision),
                          automatic_key=key, draft=draft, wait=True, attempt=attempt + 1)


def on_start(manager):
    """正式桌面程序启动后只读回查已确认的计划。关闭、已移除、失联时不运行。"""
    svc = manager.service
    try:
        if not svc.official or not timing.authorized(svc.config_dir):
            return
        actual = timing.windows_tasks.status(svc.config_dir)
        if actual.get("ok") and actual.get("enabled"):
            check_due(manager)
    except (SetupError, OSError, ValueError):
        # 启动检查不阻塞阅读。计划状态可在设置中手动复查。
        return


def check_due(manager, *, notify=_notice):
    """先保障当天有内容，再准备次日。每次触发只做本库尚未完成的阶段。"""
    svc = manager.service
    if not svc.official or not timing.authorized(svc.config_dir):
        return []
    state = svc.bootstrap()
    if state.get("state") != "ready":
        return []
    epoch = state["library_epoch"]
    results = []
    try:
        with manager.library(epoch) as (db, _, lib):
            due = schedule.plan(manager.clock(), lib.settings, advanced=timing.preferences(db))
        for stage in due:
            if not timing.authorized(svc.config_dir):
                break
            job = _process(manager, epoch, stage)
            if job:
                results.append(job)
            if stage["stage"] == "morning" and job and job["status"] == "done":
                _notify(manager, epoch, stage["day"], notify)
    except SetupError as exc:
        if exc.status not in (409, 503):
            raise
    return results
