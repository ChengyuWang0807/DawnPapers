"""当前用户的 Windows 任务计划适配。独立于资料库；计划仅唤起正式入口检查。"""

import base64
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from xml.etree import ElementTree as ET

from .schedule import BEIJING, _next_times


_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_ARGS = "-E -B -X utf8 -m dawn_papers.cli scheduled"

# 固定脚本，参数和备份 XML 都只经标准输入传入。重查原定义，避免覆盖检查后出现的任务。
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$p = [Console]::In.ReadToEnd() | ConvertFrom-Json
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$s = New-Object -ComObject Schedule.Service
$s.Connect()
$folder = $s.GetFolder('\')
function Read-DawnTask {
    try { return $folder.GetTask($p.name) }
    catch {
        $e = $_.Exception.GetBaseException()
        if ($e.HResult -ne -2147024894) { throw }
        return $null
    }
}
$task = Read-DawnTask
if ($p.op -ne 'read') {
    if ([string]$task.Xml -cne [string]$p.before -or $sid -ne $p.sid) {
        @{changed=$true} | ConvertTo-Json -Compress
        return
    }
    if ($p.op -eq 'remove') {
        $folder.DeleteTask($p.name, 0)
    } elseif ($p.op -eq 'put') {
        $flags = if ($null -eq $task) { 2 } else { 4 }
        $null = $folder.RegisterTask($p.name, $p.xml, $flags, $sid, $null, 3)
    } else { throw 'unknown operation' }
    $task = Read-DawnTask
}
$next = $null
if ($task -and $task.Enabled -and $task.NextRunTime.Year -gt 1900) {
    $next = $task.NextRunTime.ToUniversalTime().ToString('o')
}
@{sid=$sid; xml=$task.Xml; next=$next} | ConvertTo-Json -Compress
"""


def _execute(request):
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    encoded = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        input=json.dumps(request).encode("ascii"), capture_output=True, check=True, timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return json.loads(result.stdout.decode("utf-8-sig"))


def _name(config_dir):
    path = os.path.normcase(os.path.abspath(config_dir))
    return "DawnPapers-" + sha256(path.encode("utf-8")).hexdigest()[:20]


def _field(parent, key, value):
    ET.SubElement(parent, key).text = str(value)


def _definition(name, sid, python_exe, project_dir, settings, advanced, now):
    python = Path(python_exe).absolute()
    if python.name.lower() == "python.exe":
        python = python.with_name("pythonw.exe")
    project = Path(project_dir).absolute()
    if python.name.lower() != "pythonw.exe" or not python.is_file() or not project.is_dir():
        raise ValueError("请检查项目目录和独立环境的 pythonw.exe。")
    minutes = (advanced or {}).get("retry_minutes", 15)
    if type(minutes) is not int or minutes < 1:
        raise ValueError("重试间隔应为正整数分钟。")

    root = ET.Element("Task", version="1.2", xmlns=_NS)
    _field(ET.SubElement(root, "RegistrationInfo"), "Source", name)
    triggers = ET.SubElement(root, "Triggers")
    for at in _next_times(now, settings, advanced):
        trigger = ET.SubElement(triggers, "CalendarTrigger")
        _field(trigger, "StartBoundary", at.isoformat())
        _field(ET.SubElement(trigger, "ScheduleByDay"), "DaysInterval", 1)
    _field(ET.SubElement(triggers, "LogonTrigger"), "UserId", sid)
    # 登录、漏跑和定期复查共用同一入口。不用系统的进程失败重启代替业务重试。
    check = ET.SubElement(triggers, "TimeTrigger")
    _field(check, "StartBoundary", (now.replace(second=0, microsecond=0)
                                     + timedelta(minutes=1)).isoformat())
    _field(ET.SubElement(check, "Repetition"), "Interval", f"PT{min(15, minutes)}M")
    principal = ET.SubElement(ET.SubElement(root, "Principals"), "Principal", id="Reader")
    _field(principal, "UserId", sid)
    _field(principal, "LogonType", "InteractiveToken")
    _field(principal, "RunLevel", "LeastPrivilege")
    options = ET.SubElement(root, "Settings")
    for key, value in (("MultipleInstancesPolicy", "IgnoreNew"),
                       ("DisallowStartIfOnBatteries", "false"), ("StopIfGoingOnBatteries", "false"),
                       ("StartWhenAvailable", "true"), ("Enabled", "true"), ("WakeToRun", "false")):
        _field(options, key, value)
    action = ET.SubElement(ET.SubElement(root, "Actions", Context="Reader"), "Exec")
    _field(action, "Command", python)
    _field(action, "Arguments", _ARGS)
    _field(action, "WorkingDirectory", project)
    return ET.tostring(root, encoding="unicode")


def _parse(xml):
    root = ET.fromstring(xml)
    for node in root.iter():
        node.tag = node.tag.removeprefix("{" + _NS + "}")
    return root


def _clock(boundary):
    at = datetime.fromisoformat(boundary)
    if at.utcoffset() is None:
        raise ValueError("计划时间缺少时区。")
    return at.astimezone(BEIJING).time()


def _signature(xml):
    """系统会补写 XML 默认值、规范化时区。逐项核对影响执行的字段。"""
    if not xml:
        return None
    root = _parse(xml)
    text = root.findtext
    triggers = root.findall("Triggers/*")
    actions = root.findall("Actions/*")
    if len(triggers) != 4 or len(actions) != 1 or actions[0].tag != "Exec":
        raise ValueError("计划触发器或操作不符。")
    daily = sorted((_clock(t.findtext("StartBoundary")), t.findtext("ScheduleByDay/DaysInterval"))
                   for t in root.findall("Triggers/CalendarTrigger"))
    return (text("RegistrationInfo/Source"), text("Principals/Principal/UserId"),
            text("Principals/Principal/LogonType"), text("Principals/Principal/RunLevel", "LeastPrivilege"),
            text("Actions/Exec/Command"), text("Actions/Exec/Arguments"), text("Actions/Exec/WorkingDirectory"),
            text("Settings/Enabled", "true"), text("Settings/StartWhenAvailable", "false"),
            text("Settings/WakeToRun", "false"), text("Settings/MultipleInstancesPolicy", "IgnoreNew"),
            text("Settings/DisallowStartIfOnBatteries", "true"), text("Settings/StopIfGoingOnBatteries", "true"),
            text("Triggers/LogonTrigger/UserId"), text("Triggers/TimeTrigger/Repetition/Interval"),
            text("Triggers/TimeTrigger/Repetition/Duration"), daily,
            all(t.findtext("Enabled", "true") == "true" for t in triggers))


def _state(code, message, *, installed=None, enabled=None, next_run=None):
    return dict(ok=code in ("installed", "missing", "disabled"), status=code, message=message,
                installed=installed, enabled=enabled, next_run=next_run)


def _describe(name, raw):
    if not raw["xml"]:
        return _state("missing", "尚未注册计划。", installed=False, enabled=False)
    root = _parse(raw["xml"])
    if (root.findtext("RegistrationInfo/Source") != name
            or root.findtext("Principals/Principal/UserId") != raw["sid"]):
        return _state("conflict", "同名任务不属于当前配置或用户，未进行操作。")
    if root.findtext("Settings/Enabled", "true") != "true":
        return _state("disabled", "系统计划已禁用。", installed=True, enabled=False)
    if (root.findtext("Actions/Exec/Arguments") != _ARGS
            or root.findtext("Settings/WakeToRun", "false") != "false"
            or root.findtext("Principals/Principal/RunLevel", "LeastPrivilege") != "LeastPrivilege"
            or root.findtext("Principals/Principal/LogonType") != "InteractiveToken"):
        return _state("out_of_sync", "系统计划的运行方式已变化。", installed=True, enabled=True)
    if not raw.get("next"):
        return _state("out_of_sync", "系统未返回下次检查时间。", installed=True, enabled=True)
    at = datetime.fromisoformat(raw["next"]).astimezone(BEIJING)
    return _state("installed", "系统计划已启用。", installed=True, enabled=True, next_run=at.isoformat())


_FAILURES = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, ET.ParseError)


def status(config_dir):
    name = _name(config_dir)
    try:
        return _describe(name, _execute(dict(op="read", name=name)))
    except _FAILURES:
        return _state("error", "无法读取 Windows 任务计划。")


def _replace(name, old, xml):
    return _execute(dict(op="put" if xml else "remove", name=name, sid=old["sid"],
                         before=old["xml"], xml=xml))


def _change(config_dir, build):
    name = _name(config_dir)
    try:
        old = _execute(dict(op="read", name=name))
        prior = _describe(name, old)
        if prior["status"] == "conflict":
            return prior
        desired = build(name, old["sid"]) if build else None
        expected = _signature(desired)
        if prior["ok"] and _signature(old["xml"]) == expected:
            return prior
    except _FAILURES:
        return _state("error", "无法读取旧计划或核对新设置，未修改计划。")

    try:
        current = _replace(name, old, desired)
        if current.get("changed"):
            return _state("conflict", "系统计划已被其他操作更改，请重新读取。")
        actual = _describe(name, current)
        if actual["ok"] and _signature(current["xml"]) == expected:
            return actual
    except _FAILURES:
        pass

    # 超时可能已经写入，先重查。失败时只恢复本配置的旧定义，不动其他用户的任务。
    try:
        live = _execute(dict(op="read", name=name))
        state = _describe(name, live)
        if state["status"] != "conflict" and live["sid"] == old["sid"]:
            if live["xml"] != old["xml"]:
                live = _replace(name, live, old["xml"])
                state = _describe(name, live)
            if state["ok"] and _signature(live["xml"]) == _signature(old["xml"]):
                return state | dict(ok=False, status="restored", message="未能更新计划，已核对并保留原计划。")
    except _FAILURES:
        pass
    return _state("out_of_sync", "更新失败且无法确认旧计划已恢复，请检查系统任务计划。")


def install(config_dir, python_exe, project_dir, settings, *, advanced=None):
    if settings.get("auto_run") is not True or settings.get("directions") == []:
        return _state("error", "未启用自动推荐，请使用移除计划操作。")
    return _change(config_dir, lambda name, sid: _definition(
        name, sid, python_exe, project_dir, settings, advanced, datetime.now(BEIJING)))


def remove(config_dir):
    return _change(config_dir, None)
