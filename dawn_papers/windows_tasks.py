"""当前用户的 Windows 任务计划适配。独立于资料库；计划仅唤起正式入口检查。"""

import base64
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree as ET

from . import service
from .schedule import BEIJING, _next_times


_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_ARGS = "-E -B -X utf8 -m dawn_papers.cli scheduled"

# 固定脚本，参数和备份 XML 都只经标准输入传入。重查原定义，避免覆盖检查后出现的任务。
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
function Read-DawnTask {
    try { return $folder.GetTask($p.name) }
    catch {
        $e = $_.Exception.GetBaseException()
        if ($e.HResult -ne -2147024894) { throw }
        return $null
    }
}
function Get-DawnAliases([string]$xml) {
    if (!$xml) { return }
    $doc = [xml]$xml
    $users = @($doc.Task.Principals.Principal.UserId, $doc.Task.Triggers.LogonTrigger.UserId)
    foreach ($user in $users) {
        if ([string]::IsNullOrWhiteSpace($user) -or $user -match '^S-\d-') { continue }
        try {
            $id = [Security.Principal.NTAccount]::new($user).Translate([Security.Principal.SecurityIdentifier])
            if ($id.Value -ceq $sid) { $user }
        } catch { continue }
    }
}
$stage = 'read'
try {
    $p = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $s = New-Object -ComObject Schedule.Service
    $s.Connect()
    $folder = $s.GetFolder('\')
    $task = Read-DawnTask
    if ($p.op -ne 'read') {
        if (![string]::Equals([string]$task.Xml, [string]$p.before, [StringComparison]::Ordinal) -or $sid -ne $p.sid) {
            @{changed=$true} | ConvertTo-Json -Compress
            return
        }
        $stage = $p.op
        if ($p.op -eq 'remove') {
            $folder.DeleteTask($p.name, 0)
        } elseif ($p.op -eq 'put') {
            $flags = if ($null -eq $task) { 2 } else { 4 }
            $null = $folder.RegisterTask($p.name, $p.xml, $flags, $sid, $null, 3)
        } else { throw 'unknown operation' }
        $stage = 'verify'
        $task = Read-DawnTask
    }
    $xml = $task.Xml
    $next = $null
    for ($i = 0; $task -and $task.Enabled; $i++) {
        $date = $task.NextRunTime
        if ($date.Year -gt 1900) {
            $next = $date.ToUniversalTime().ToString('o')
            break
        }
        if ($p.op -ne 'put' -or $i -ge 2) { break }
        Start-Sleep -Milliseconds 300
        $task = Read-DawnTask
        if (![string]::Equals($xml, $task.Xml, [StringComparison]::Ordinal)) {
            @{changed=$true} | ConvertTo-Json -Compress
            return
        }
    }
    @{sid=$sid; xml=$xml; next=$next; aliases=@(Get-DawnAliases $xml)} | ConvertTo-Json -Compress
} catch {
    @{stage=$stage; hresult=$_.Exception.GetBaseException().HResult} | ConvertTo-Json -Compress
}
"""


class _TaskError(OSError):
    """只传递阶段和数字错误码，不向界面返回账户、命令或 XML。"""

    def __init__(self, stage, code):
        self.stage = stage
        self.code = code & 0xFFFFFFFF


def _details(exc, stage):
    """与显示文案分开保留系统返回的阶段和数字，不记录异常原文。"""
    if isinstance(exc, _TaskError):
        stage = exc.stage
    info = {"stage": stage} if stage in ("read", "put", "remove", "verify", "build") else {}
    code = exc.code if isinstance(exc, _TaskError) else getattr(exc, "winerror", None)
    if type(code) is int:
        info["windows_code"] = f"0x{code & 0xFFFFFFFF:08X}"
    if isinstance(exc, subprocess.TimeoutExpired):
        info["timeout"] = True
    return info


def _failure(exc, stage):
    info = _details(exc, stage)
    stage = info.get("stage")
    action = {"read": "读取计划", "put": "写入计划", "remove": "移除计划",
              "verify": "回读计划", "build": "生成计划"}.get(stage, "操作计划")
    if info.get("timeout"):
        return action + "超时，请稍后重新检查"
    code = info.get("windows_code")
    suffix = f"（{code}）" if code else ""
    if isinstance(exc, PermissionError) or code in ("0x00000005", "0x80070005"):
        return action + "被拒绝，请检查当前账户的任务计划权限" + suffix
    if code in ("0x80041315", "0x80041322", "0x80041323", "0x800706BA"):
        return action + "失败，请检查 Windows 任务计划服务" + suffix
    if isinstance(exc, (ET.ParseError, ValueError, TypeError, KeyError)) and stage == "verify":
        return "回读计划失败，系统返回的定义或时间格式异常"
    return action + "失败" + suffix


def _execute(request):
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    encoded = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        input=json.dumps(request).encode("ascii"), capture_output=True, check=True, timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    response = json.loads(result.stdout.decode("utf-8-sig"))
    if not isinstance(response, dict):
        raise ValueError("任务计划响应无效。")
    if "hresult" in response:
        raise _TaskError(response["stage"], response["hresult"])
    return response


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


def _parse(xml, raw=None):
    root = ET.fromstring(xml)
    for node in root.iter():
        node.tag = node.tag.removeprefix("{" + _NS + "}")
    # 只改本次比较用的树。别名由同一次 Windows 读取按当前 SID 验证。
    aliases = raw.get("aliases") if raw else None
    if isinstance(aliases, list) and aliases:
        for path in ("Principals/Principal/UserId", "Triggers/LogonTrigger/UserId"):
            node = root.find(path)
            if node is not None and node.text and node.text in aliases:
                node.text = raw["sid"]
    return root


def _clock(boundary):
    at = datetime.fromisoformat(boundary)
    if at.utcoffset() is None:
        raise ValueError("计划时间缺少时区。")
    return at.astimezone(BEIJING).time()


def _valid_triggers(root):
    triggers = root.findall("Triggers/*")
    return (sorted(t.tag for t in triggers) == ["CalendarTrigger", "CalendarTrigger", "LogonTrigger", "TimeTrigger"]
            and all(t.findtext("Enabled", "true") == "true" and t.find("EndBoundary") is None
                    and (t.tag == "TimeTrigger" or t.find("Repetition") is None) for t in triggers)
            and all(t.findtext("ScheduleByDay/DaysInterval") == "1" for t in root.findall("Triggers/CalendarTrigger")))


def _signature(xml, raw=None):
    """系统会补写 XML 默认值、规范化时区。逐项核对影响执行的字段。"""
    if not xml:
        return None
    root = _parse(xml, raw)
    text = root.findtext
    daily = sorted(_clock(t.findtext("StartBoundary")) for t in root.findall("Triggers/CalendarTrigger"))
    return {
        "任务来源": text("RegistrationInfo/Source"),
        "执行账户": text("Principals/Principal/UserId"),
        "登录账户": text("Triggers/LogonTrigger/UserId"),
        "运行权限": (text("Principals/Principal/LogonType"), text("Principals/Principal/RunLevel", "LeastPrivilege")),
        "执行命令": (text("Actions/Exec/Command"), text("Actions/Exec/Arguments")),
        "工作目录": text("Actions/Exec/WorkingDirectory"),
        "计划开关": (text("Settings/Enabled", "true"), text("Settings/StartWhenAvailable", "false")),
        "电源选项": (text("Settings/WakeToRun", "false"), text("Settings/DisallowStartIfOnBatteries", "true"),
                  text("Settings/StopIfGoingOnBatteries", "true")),
        "并发策略": text("Settings/MultipleInstancesPolicy", "IgnoreNew"),
        "复查间隔": (text("Triggers/TimeTrigger/Repetition/Interval"), text("Triggers/TimeTrigger/Repetition/Duration")),
        "出刊时间": daily,
        "触发条件": _valid_triggers(root),
    }


def _observed(raw):
    return _signature(raw["xml"], raw)


def _state(code, message, *, installed=None, enabled=None, next_run=None):
    return dict(ok=code in ("installed", "missing", "disabled"), status=code, message=message,
                installed=installed, enabled=enabled, next_run=next_run)


def _targets(previous, python_exe=None, project_dir=None):
    """仅接受当前入口，升级时还可接管上次明确授权的旧目录。"""
    project = Path(project_dir or service.ROOT).absolute()
    python = Path(python_exe or sys.executable).absolute().with_name("pythonw.exe")
    targets = {(python, project)}
    if isinstance(previous, str):
        old = Path(previous)
        if old.is_absolute() and old != project:
            targets.update((old / exe, old) for exe in ("runtime/pythonw.exe", ".venv/Scripts/pythonw.exe"))
    return targets


def _describe(name, raw, targets):
    if not raw["xml"]:
        return _state("missing", "尚未注册计划。", installed=False, enabled=False)
    root = _parse(raw["xml"], raw)
    action = (Path(root.findtext("Actions/Exec/Command", "")),
              Path(root.findtext("Actions/Exec/WorkingDirectory", "")))
    if (not raw["sid"] or len(root.findall("Principals/*")) != 1
            or len(root.findall("Principals/Principal/UserId")) != 1
            or len(root.findall("Triggers/LogonTrigger/UserId")) != 1
            or root.findtext("Principals/Principal/UserId") != raw["sid"]
            or root.findtext("Triggers/LogonTrigger/UserId") != raw["sid"]):
        return _state("conflict", "无法确认同名任务的执行账户和登录账户均为当前用户，未覆盖。")
    if (root.findtext("RegistrationInfo/Source") != name
            or len(root.findall("Actions/*")) != 1 or root.find("Actions/Exec") is None or action not in targets
            or root.findtext("Actions/Exec/Arguments") != _ARGS):
        return _state("conflict", "同名任务的来源、执行命令或工作目录不符，未覆盖。")
    if (root.findtext("Principals/Principal/RunLevel", "LeastPrivilege") != "LeastPrivilege"
            or root.findtext("Principals/Principal/LogonType") != "InteractiveToken"):
        return _state("conflict", "同名任务的运行权限或登录方式不符，未覆盖。")
    if root.findtext("Settings/Enabled", "true") != "true":
        return _state("disabled", "系统计划已禁用。", installed=True, enabled=False)
    if not _valid_triggers(root):
        return _state("out_of_sync", "系统计划的触发条件已变化。", installed=True, enabled=True)
    if root.findtext("Settings/WakeToRun", "false") != "false":
        return _state("out_of_sync", "系统计划的运行方式已变化。", installed=True, enabled=True)
    if not raw.get("next"):
        return _state("out_of_sync", "系统未返回下次检查时间。", installed=True, enabled=True)
    at = datetime.fromisoformat(raw["next"])
    if at.utcoffset() is None or at.year <= 1900:
        return _state("out_of_sync", "系统返回的下次检查时间无效。", installed=True, enabled=True)
    return _state("installed", "系统计划已启用。", installed=True, enabled=True,
                  next_run=at.astimezone(BEIJING).isoformat())


_FAILURES = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, ET.ParseError)


def status(config_dir, *, previous=None):
    name = _name(config_dir)
    try:
        return _describe(name, _execute(dict(op="read", name=name)), _targets(previous))
    except _FAILURES as exc:
        return _state("error", _failure(exc, "read") + "。") | _details(exc, "read")


def _replace(name, old, xml):
    return _execute(dict(op="put" if xml else "remove", name=name, sid=old["sid"],
                         before=old["xml"], xml=xml))


def _restore(name, targets, old, current, expected, reason, *, rejected=False):
    # 有回执时逐字核对本次写回的定义。超时无回执时至少须匹配预期计划。
    conflict = _state("conflict", reason + "。系统计划已变化，未覆盖，请重新检查。")
    try:
        live = _execute(dict(op="read", name=name))
        state = _describe(name, live, targets)
        if live["sid"] != old["sid"] or state["status"] == "conflict":
            return conflict
        if live["xml"] != old["xml"]:
            # 明确拒绝时没有本次写入。即使另一进程碰巧写了相同设置也不得撤销。
            if rejected or bool(live["xml"]) != bool(expected):
                return conflict
            if current is not None and live["xml"] != current["xml"]:
                return conflict
            if current is None and _observed(live) != expected:
                return conflict
            live = _replace(name, live, old["xml"])
            if live.get("changed") or live["sid"] != old["sid"]:
                return conflict
            state = _describe(name, live, targets)
        if state["ok"] and _observed(live) == _observed(old):
            outcome = "已核对并保留原计划。" if old["xml"] else "本机尚未开启，已确认没有留下计划。"
            return state | dict(ok=False, status="restored", message=reason + "。" + outcome)
    except _FAILURES as exc:
        reason += "。恢复时" + _failure(exc, "verify")
    outcome = "无法确认原计划已恢复" if old["xml"] else "无法确认本次是否留下计划"
    return _state("out_of_sync", reason + "。" + outcome + "，请重新检查。")


def _mismatch(current, actual, expected):
    observed = _observed(current)
    if observed != expected:
        if not observed or not expected:
            return "写入后未读到计划" if expected else "移除后仍读到计划"
        field = next(key for key in expected if observed[key] != expected[key])
        return f"计划校验不一致（{field}）"
    if not actual["ok"]:
        return actual["message"].rstrip("。")
    return None


def _change(config_dir, build, targets, commit):
    name = _name(config_dir)
    stage = "read"
    try:
        old = _execute(dict(op="read", name=name))
        prior = _describe(name, old, targets)
        if prior["status"] == "conflict":
            return prior
        stage = "build"
        desired = build(name, old["sid"]) if build else None
        expected = _signature(desired)
        stage = "verify"
        unchanged = prior["ok"] and _observed(old) == expected
    except _FAILURES as exc:
        return _state("error", _failure(exc, stage) + "，未修改计划。") | _details(exc, stage)

    current, actual = None, prior
    if not unchanged:
        stage = "put" if desired else "remove"
        rejected, details = False, {"stage": "verify"}
        try:
            current = _replace(name, old, desired)
            if current.get("changed") or current["sid"] != old["sid"]:
                return _state("conflict", "系统计划已被其他操作更改，请重新检查。")
            stage = "verify"
            actual = _describe(name, current, targets)
            if actual["status"] == "conflict":
                return actual
            reason = _mismatch(current, actual, expected)
        except _FAILURES as exc:
            reason = _failure(exc, stage)
            details = _details(exc, stage)
            rejected = isinstance(exc, PermissionError) or (isinstance(exc, _TaskError) and exc.stage != "verify")
        if reason:
            return _restore(name, targets, old, current, expected, reason, rejected=rejected) | details
    if commit:
        try:
            commit()
        except _FAILURES:
            if unchanged:
                outcome = "原计划未变。" if old["xml"] else "本机没有计划。"
                return prior | dict(ok=False, status="restored", message="本机配置保存失败，" + outcome)
            return _restore(name, targets, old, current, expected, "本机配置保存失败")
    return actual


def install(config_dir, python_exe, project_dir, settings, *, advanced=None, previous=None, commit=None):
    if settings.get("auto_run") is not True or settings.get("directions") == []:
        return _state("error", "未启用自动推荐，请使用移除计划操作。")
    return _change(config_dir, lambda name, sid: _definition(
        name, sid, python_exe, project_dir, settings, advanced, datetime.now(BEIJING)),
        _targets(previous, python_exe, project_dir), commit)


def remove(config_dir, *, previous=None, commit=None):
    return _change(config_dir, None, _targets(previous), commit)
