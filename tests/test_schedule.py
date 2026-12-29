"""模拟时钟和任务计划服务。所有系统调用均在接口边界替换。"""

from datetime import datetime, timedelta, timezone
import os
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from dawn_papers import schedule as s, service, timing, windows_tasks as win

if __package__:
    from .test_jobs import TempLibrary
else:
    from test_jobs import TempLibrary


SETTINGS = dict(auto_run=True, directions=["模型推理"], reading_time="08:30")
ADVANCED = dict(evening="22:10", morning="06:05", retry_minutes=7, retries=2)


def now(clock):
    return datetime.fromisoformat(f"2026-12-31T{clock}:00+08:00")


class ScheduleTests(unittest.TestCase):
    def test_midnight_catch_up_and_morning_supersedes_evening(self):
        night = dict(day="2026-12-31", stage="evening", at="2026-12-30T21:30:00+08:00")
        morning = dict(day="2026-12-31", stage="morning", at="2026-12-31T07:30:00+08:00")
        tomorrow = dict(day="2027-01-01", stage="evening", at="2026-12-31T21:30:00+08:00")
        self.assertEqual(s.plan(now("00:00"), SETTINGS), [night])
        self.assertEqual(s.plan(now("07:29"), SETTINGS), [night])
        self.assertEqual(s.plan(now("07:30"), SETTINGS), [morning])
        self.assertEqual(s.plan(now("21:29"), SETTINGS), [morning])
        self.assertEqual(s.plan(now("21:30"), SETTINGS), [morning, tomorrow])
        after = now("21:30") + timedelta(days=10)
        self.assertEqual([i["day"] for i in s.plan(after, SETTINGS)], ["2027-01-10", "2027-01-11"])

    def test_next_is_strictly_future_and_uses_beijing(self):
        self.assertEqual(s.next_run(now("07:29"), SETTINGS), now("07:30"))
        self.assertEqual(s.next_run(now("07:30"), SETTINGS), now("21:30"))
        utc = now("21:30").astimezone(timezone.utc)
        self.assertEqual(s.next_run(utc, SETTINGS).isoformat(), "2027-01-01T07:30:00+08:00")
        self.assertEqual(s.plan(utc, SETTINGS), s.plan(now("21:30"), SETTINGS))
        with self.assertRaises(ValueError):
            s.plan(datetime(2026, 12, 31), SETTINGS)

    def test_target_offsets_can_cross_a_date(self):
        early = SETTINGS | {"reading_time": "00:30"}
        self.assertEqual(s.plan(now("23:30"), early)[1],
                         dict(day="2027-01-01", stage="morning", at="2026-12-31T23:30:00+08:00"))
        self.assertEqual(s.next_run(now("23:30"), early), now("13:30") + timedelta(days=1))
        late = SETTINGS | {"reading_time": "21:00"}
        self.assertEqual(s.plan(now("09:59"), late), [])
        self.assertEqual(s.next_run(now("09:59"), late), now("10:00"))
        self.assertEqual(s.plan(now("10:00"), late)[0]["day"], "2026-12-31")

    def test_overrides_and_paused_recommendations(self):
        args = dict(advanced=ADVANCED)
        self.assertEqual(s.next_run(now("05:50"), SETTINGS, **args), now("06:05"))
        self.assertEqual(s.next_run(now("06:05"), SETTINGS, **args), now("22:10"))
        self.assertEqual(len(s.plan(now("22:10"), SETTINGS, **args)), 2)
        self.assertEqual(s.next_run(now("06:05"), SETTINGS, advanced={}), now("07:30"))
        for disabled in (dict(auto_run=False), dict(directions=[])):
            self.assertEqual(s.plan(now("22:10"), SETTINGS | disabled), [])
            self.assertIsNone(s.next_run(now("22:10"), SETTINGS | disabled))
        with self.assertRaises(ValueError):
            s.plan(now("06:00"), SETTINGS, advanced=ADVANCED | dict(morning="24:65"))


class FakeScheduler:
    """只保存在内存。模拟注册成功、超时、回读不一致及写入失败。"""

    def __init__(self):
        self.current = dict(sid="S-1-5-21-111-222-333-1001", xml=None, next=None)
        self.calls, self.effects = [], []

    def __call__(self, request):
        self.calls.append(request)
        if request["op"] != "read":
            assert request["before"] == self.current["xml"]
            assert request["sid"] == self.current["sid"]
            effect = self.effects.pop(0) if self.effects else None
            if effect == "race":
                return dict(changed=True)
            if effect == "failure":
                raise OSError("模拟系统拒绝写入")
            if isinstance(effect, Exception):
                raise effect
            xml = request["xml"]
            if callable(effect):
                xml = effect(xml)
            if effect == "tamper":
                xml = xml.replace("WakeToRun>false", "WakeToRun>true")
            self.current.update(xml=xml, next="2099-12-31T16:30:00Z" if xml else None)
            if effect == "no_time":
                self.current["next"] = None
            if effect == "timeout":
                raise subprocess.TimeoutExpired("模拟写入后超时", 1)
        return self.current.copy()


class WindowsTasksTests(unittest.TestCase):
    def setUp(self):
        # 双层隔离。即使模拟执行器漏接，也绝不启动 PowerShell。
        guard = patch.object(win.subprocess, "run", side_effect=AssertionError("禁止调用系统"))
        guard.start()
        self.addCleanup(guard.stop)
        self.fake = FakeScheduler()
        hook = patch.object(win, "_execute", self.fake)
        hook.start()
        self.addCleanup(hook.stop)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "测试 & 项目's"
        self.root.mkdir()
        self.config = self.root / "config"
        self.python = self.root / "python.exe"
        self.gui = self.root / "pythonw.exe"
        self.gui.touch()
        self.enterContext(patch.object(service, "ROOT", self.root))
        self.enterContext(patch.object(timing.sys, "executable", str(self.python)))

    def install(self, advanced=None):
        return win.install(self.config, self.python, self.root, SETTINGS, advanced=advanced)

    def test_actions_triggers_privileges_and_status(self):
        self.assertEqual(win.status(self.config)["status"], "missing")
        result = self.install(ADVANCED)
        self.assertEqual(result, win.status(self.config))
        self.assertEqual(result, dict(ok=True, installed=True, enabled=True, status="installed",
                                     next_run="2100-01-01T00:30:00+08:00", message="系统计划已启用。"))
        root = ET.fromstring(self.fake.current["xml"])
        ns = {"": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        def value(path):
            return root.findtext(path, namespaces=ns)
        self.assertEqual(value("Actions/Exec/Command"), str(self.gui))
        self.assertEqual(value("Actions/Exec/Arguments"), "-E -B -X utf8 -m dawn_papers.cli scheduled")
        self.assertEqual(value("Actions/Exec/WorkingDirectory"), str(self.root))
        self.assertEqual(value("Principals/Principal/LogonType"), "InteractiveToken")
        self.assertEqual(value("Principals/Principal/RunLevel"), "LeastPrivilege")
        self.assertEqual(value("Principals/Principal/UserId"), self.fake.current["sid"])
        self.assertEqual(value("Triggers/LogonTrigger/UserId"), self.fake.current["sid"])
        self.assertEqual(value("Triggers/TimeTrigger/Repetition/Interval"), "PT7M")
        self.assertEqual(value("Settings/WakeToRun"), "false")
        self.assertEqual(value("Settings/StartWhenAvailable"), "true")
        self.assertEqual(value("Settings/MultipleInstancesPolicy"), "IgnoreNew")
        self.assertEqual(value("Settings/DisallowStartIfOnBatteries"), "false")
        self.assertEqual(value("Settings/StopIfGoingOnBatteries"), "false")
        times = root.findall("Triggers/CalendarTrigger/StartBoundary", ns)
        self.assertEqual([t.text[11:] for t in times], ["22:10:00+08:00", "06:05:00+08:00"])
        self.assertFalse(self.config.exists())

    def test_idempotent_install_update_remove_and_config_isolation(self):
        self.assertTrue(self.install()["ok"])
        self.assertTrue(self.install()["ok"])
        self.assertEqual(win.status(self.root / "other")["status"], "conflict")
        self.assertTrue(self.install(ADVANCED)["ok"])
        self.assertTrue(win.remove(self.config)["ok"])
        self.assertEqual(win.remove(self.config)["status"], "missing")
        self.assertEqual([r["op"] for r in self.fake.calls if r["op"] != "read"],
                         ["put", "put", "remove"])

    def test_update_failure_recovers_and_verifies_original(self):
        self.install()
        before = self.fake.current.copy()
        for effect in ("timeout", "tamper", "no_time", "failure"):
            with self.subTest(effect=effect):
                self.fake.effects = [effect]
                result = self.install(ADVANCED)
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], "restored")
                self.assertEqual(self.fake.current, before)
        self.fake.effects = ["timeout"]
        self.assertEqual(win.remove(self.config)["status"], "restored")
        self.assertEqual(self.fake.current, before)

    def test_first_install_failure_and_failed_restore(self):
        self.fake.effects = ["no_time"]
        self.assertEqual(self.install()["status"], "restored")
        self.assertIsNone(self.fake.current["xml"])
        self.install()
        self.fake.effects = ["tamper", "failure"]
        result = self.install(ADVANCED)
        self.assertEqual(result["status"], "out_of_sync")
        self.assertFalse(result["ok"])
        self.assertIsNone(result["installed"])
        self.assertEqual(win.status(self.config)["status"], "out_of_sync")

    def test_concurrent_change_does_not_restore_over_newer_schedule(self):
        self.install()
        self.fake.effects = ["race"]
        self.assertEqual(self.install(ADVANCED)["status"], "conflict")
        self.assertEqual([r["op"] for r in self.fake.calls], ["read", "put", "read", "put"])

    def test_foreign_or_disabled_task_and_missing_gui_executable(self):
        self.install()
        self.fake.current["xml"] = self.fake.current["xml"].replace("<Enabled>true", "<Enabled>false")
        self.assertEqual(win.status(self.config)["status"], "disabled")
        self.assertTrue(self.install()["enabled"])
        self.fake.current["sid"] = "S-1-5-21-111-222-333-1002"
        self.assertEqual(self.install(ADVANCED)["status"], "conflict")
        self.assertEqual(win.remove(self.config)["status"], "conflict")
        self.assertEqual(self.fake.calls[-1]["op"], "read")
        self.assertFalse(win.install(self.config, self.python, self.root, SETTINGS | {"auto_run": False})["ok"])

    def test_bad_input_or_unavailable_scheduler_is_not_reported_as_success(self):
        self.assertFalse(win.install(self.config, self.root / "missing" / "python.exe", self.root, SETTINGS)["ok"])
        self.assertIsNone(self.fake.current["xml"])
        with patch.object(win, "_execute", side_effect=OSError("模拟不可用")):
            self.assertEqual(win.status(self.config)["status"], "error")
            self.assertFalse(self.install()["ok"])
            self.assertFalse(win.remove(self.config)["ok"])

    def test_verified_windows_names_at_0630_and_idempotent_reread(self):
        sid = self.fake.current["sid"]
        user = r"测试电脑\读者甲"
        self.fake.current["aliases"] = [user]
        for fields in (("LogonTrigger",), ('Principal id="Reader"',), ("LogonTrigger", 'Principal id="Reader"')):
            with self.subTest(fields=fields):
                def rewrite(xml):
                    for field in fields:
                        mark = f"<{field}><UserId>"
                        xml = xml.replace(mark + sid, mark + user)
                    return xml
                self.fake.effects = [rewrite]
                self.fake.calls.clear()
                def enable():
                    return win.install(self.config, self.python, self.root, SETTINGS | {"reading_time": "06:30"})
                self.assertTrue(enable()["ok"])
                xml = self.fake.current["xml"]
                self.assertIn(user, xml)
                self.assertIn("T19:30:00+08:00", xml)
                self.assertIn("T05:30:00+08:00", xml)
                self.assertTrue(win.status(self.config)["ok"])
                self.assertTrue(enable()["ok"])
                self.assertTrue(win.remove(self.config)["ok"])
                self.assertEqual(self.fake.calls[-1]["before"], xml)
                self.assertEqual([r["op"] for r in self.fake.calls], ["read", "put", "read", "read", "read", "remove"])

    def test_unverified_users_and_foreign_permissions_block_writes(self):
        self.install()
        self.fake.current["aliases"] = [r"正确的电脑\读者"]
        sid, xml = self.fake.current["sid"], self.fake.current["xml"]
        changes = [("LeastPrivilege", "HighestAvailable"), ("InteractiveToken", "S4U")]
        for key in ("LogonTrigger", 'Principal id="Reader"'):
            tag = f"<{key}><UserId>"
            for value in ("", sid+"2", r"另一台电脑\读者", "读者", " "):
                changes.append((tag+sid, tag+value))
        for existing, new in changes:
            with self.subTest(new=new):
                self.fake.current["xml"] = xml.replace(existing, new)
                for state in (win.status(self.config), self.install(ADVANCED), win.remove(self.config)):
                    self.assertEqual(state["status"], "conflict")
        self.assertEqual(sum(c["op"] != "read" for c in self.fake.calls), 1)

    def test_first_install_reports_specific_failure_and_no_leftover(self):
        private = "PRIVATE-account-or-command"
        for effect, expected in (
                ("failure", "写入计划失败"), ("timeout", "超时"), ("no_time", "下次检查时间"),
                ("tamper", "电源选项"), (PermissionError(private), "权限"),
                (win._TaskError("put", -2147024891), "0x80070005"),
                (win._TaskError("put", 0x80041318), "0x80041318"),
                (win._TaskError("verify", 0x80041315), "回读计划失败"),
                (lambda xml: xml.replace("PT15M", "PT5M"), "复查间隔"),
                (lambda xml: xml.replace("T07:30", "T07:35"), "出刊时间"),
                (lambda xml: xml.replace("<LogonTrigger>", "<LogonTrigger><Enabled>false</Enabled>"), "触发条件")):
            with self.subTest(expected=expected):
                self.fake.effects = [effect]
                state = self.install()
                self.assertFalse(state["ok"])
                self.assertFalse(state["installed"])
                self.assertIn(expected, state["message"])
                self.assertIn("没有留下计划", state["message"])
                self.assertNotIn("原计划", state["message"])
                self.assertNotIn(private, state["message"])
                self.assertIsNone(self.fake.current["xml"])

    def test_failure_after_first_install_does_not_claim_rollback(self):
        self.fake.effects = ["no_time", win._TaskError("remove", 0x80070005)]
        state = self.install()
        self.assertIsNone(state["installed"])
        self.assertIn("无法确认本次是否留下计划", state["message"])
        self.assertIn("移除计划被拒绝", state["message"])
        self.assertIsNotNone(self.fake.current["xml"])

    def test_denied_write_cannot_remove_concurrent_matching_task(self):
        for error in (PermissionError(), win._TaskError("put", 0x80070005)):
            with self.subTest(error=type(error).__name__):
                self.fake.current.update(xml=None, next=None)
                def competing_writer(xml):
                    self.fake.current.update(xml=xml, next="2030-01-01T10:00:00Z")
                    raise error
                self.fake.effects = [competing_writer]
                result = self.install()
                self.assertEqual(result["status"], "conflict")
                self.assertIn("拒绝", result["message"])
                self.assertNotIn("remove", [req["op"] for req in self.fake.calls])
                self.assertIsNotNone(self.fake.current["xml"])

    def test_timeout_and_restoration_use_original_raw_xml(self):
        self.install()
        name = "电脑甲\\用户名"
        user = self.fake.current["sid"]
        self.fake.current.update(aliases=[name], xml=self.fake.current["xml"].replace(user, name))
        original = self.fake.current["xml"]
        self.fake.effects = ["timeout"]
        state = self.install(ADVANCED)
        self.assertEqual(state["status"], "restored")
        self.assertEqual(self.fake.current["xml"], original)
        self.assertEqual(self.fake.calls[-1]["xml"], original)
        self.assertNotIn(name, state["message"])

    def test_matching_name_and_sid_do_not_authorize_changed_action(self):
        self.install()
        original = self.fake.current["xml"]
        for field in ("Command", "WorkingDirectory", "Arguments"):
            with self.subTest(field=field):
                foreign = original.replace(f"<{field}>", f"<{field}>other-")
                self.fake.current["xml"] = foreign
                self.assertEqual(win.status(self.config)["status"], "conflict")
                self.assertEqual(self.install(ADVANCED)["status"], "conflict")
                self.assertEqual(win.remove(self.config)["status"], "conflict")
                self.assertEqual(self.fake.current["xml"], foreign)
        self.assertEqual(sum(c["op"] != "read" for c in self.fake.calls), 1)


class ScheduleHandoffTests(TempLibrary):
    """真实临时配置，任务服务完全在内存。"""

    def setUp(self):
        super().setUp()
        self.service.official = True
        self.fake = FakeScheduler()
        self.enterContext(patch.object(win.subprocess, "run", side_effect=AssertionError("禁止调用系统")))
        self.enterContext(patch.object(win, "_execute", self.fake))
        self.marker = self.config / "schedule.json"
        self.program("旧版")

    def program(self, name):
        root = self.base / name
        gui = root / "runtime/pythonw.exe"
        gui.parent.mkdir(parents=True)
        gui.touch()
        self.enterContext(patch.object(service, "ROOT", root))
        self.enterContext(patch.object(timing.sys, "executable", str(gui)))

    def change(self, action="install"):
        return timing.change(self.manager, dict(library_epoch=self.epoch, action=action))

    def failed_save(self, action):
        old = self.fake.current.copy()
        before = self.marker.read_bytes() if self.marker.exists() else None
        with patch.object(os, "replace", side_effect=PermissionError("模拟配置替换失败")):
            with self.assertRaises(service.SetupError) as caught:
                self.change(action)
        self.assertEqual(self.fake.current, old)
        self.assertEqual(self.marker.read_bytes() if self.marker.exists() else None, before)
        self.assertIn("配置", caught.exception.message)
        if old["xml"]:
            self.assertIn("原计划", caught.exception.message)
        else:
            self.assertIn("没有留下计划", caught.exception.message)
            self.assertNotIn("原计划", caught.exception.message)

    def test_saved_reading_time_survives_denial_then_upgrade_accepts_alias(self):
        self.save(reading_time="06:30")
        self.fake.effects = [win._TaskError("put", 0x80070005)]
        with self.assertRaises(service.SetupError) as caught:
            self.change()
        self.assertIn("0x80070005", caught.exception.message)
        self.assertEqual(caught.exception.diagnostic, dict(result="restored", enabled=False,
                                                           stage="put", windows_code="0x80070005"))
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.manager.bootstrap()["settings"]["reading_time"], "06:30")
        self.assertTrue(self.change()["synced"])
        self.assertEqual(json.loads(self.marker.read_text("utf-8"))["spec"]["reading_time"], "06:30")
        original, sid = self.fake.current["xml"], self.fake.current["sid"]
        self.fake.current.update(aliases=["reader"], xml=original.replace(sid, "reader"))
        self.program("升级版")
        self.assertFalse(timing.get(self.manager, self.epoch)["synced"])
        self.assertTrue(self.change()["synced"])
        self.assertIn("升级版", self.fake.current["xml"])
        self.assertEqual(self.fake.calls[-1]["before"], original.replace(sid, "reader"))
        self.assertTrue(timing.authorized(self.config))

    def test_commit_failure_cannot_overwrite_a_changed_but_equivalent_alias(self):
        def replace_user(*args):
            self.fake.current.update(aliases=["reader"], xml=self.fake.current["xml"].replace(
                self.fake.current["sid"], "reader"))
            raise OSError()
        with patch.object(timing, "_remember", side_effect=replace_user):
            with self.assertRaises(service.SetupError) as caught:
                self.change()
        self.assertIn("已变化", caught.exception.message)
        self.assertFalse(self.marker.exists())
        self.assertIn("<UserId>reader</UserId>", self.fake.current["xml"])
        self.assertNotIn("remove", [req["op"] for req in self.fake.calls])

    def test_failed_config_commit_on_install_noop_upgrade_and_remove(self):
        self.failed_save("install")
        self.assertTrue(self.change()["synced"])
        self.failed_save("install")
        self.program("新版本")
        self.assertFalse(timing.authorized(self.config))
        before = timing.get(self.manager, self.epoch)
        self.assertTrue(before["enabled"])
        self.assertFalse(before["synced"])
        self.failed_save("install")
        self.assertFalse(timing.authorized(self.config))
        self.assertTrue(self.change()["synced"])
        self.assertIn("新版本", self.fake.current["xml"])
        self.failed_save("remove")
        self.assertTrue(timing.authorized(self.config))
        self.assertFalse(self.change("remove")["enabled"])
        self.assertFalse(timing.authorized(self.config))

    def test_upgrade_rejects_mixed_old_and_new_paths(self):
        self.change()
        self.program("新版本")
        self.fake.current["xml"] = self.fake.current["xml"].replace("旧版", "新版本", 1)
        for action in ("install", "remove"):
            with self.assertRaises(service.SetupError) as caught:
                self.change(action)
            self.assertIn("工作目录", caught.exception.message)
        self.assertEqual(sum(c["op"] != "read" for c in self.fake.calls), 1)

    def test_restore_refuses_newer_definition_after_failed_save(self):
        self.change()
        self.program("新版本")

        def concurrent_change(*args):
            self.fake.current["xml"] = self.fake.current["xml"].replace("PT15M", "PT7M")
            raise OSError("保存失败")

        with patch.object(timing, "_remember", side_effect=concurrent_change):
            with self.assertRaises(service.SetupError) as caught:
                self.change()
        self.assertIn("PT7M", self.fake.current["xml"])
        self.assertIn("已变化", caught.exception.message)
        self.assertEqual(sum(c["op"] == "put" for c in self.fake.calls), 2)

    def test_remove_does_not_restore_over_foreign_task(self):
        self.change()
        foreign = self.fake.current["xml"].replace("<WorkingDirectory>", "<WorkingDirectory>other-")

        def replaced(*args):
            self.fake.current["xml"] = foreign
            raise OSError("保存失败")

        with patch.object(timing, "_remember", side_effect=replaced):
            with self.assertRaises(service.SetupError) as caught:
                self.change("remove")
        self.assertIn("已变化", caught.exception.message)
        self.assertEqual(self.fake.current["xml"], foreign)
        self.assertEqual(sum(c["op"] == "put" for c in self.fake.calls), 1)

    def test_failed_restore_is_reported_and_can_be_retried(self):
        self.change()
        self.fake.effects = [None, "failure"]
        with patch.object(timing, "_remember", side_effect=PermissionError):
            with self.assertRaises(service.SetupError) as caught:
                self.change("remove")
        self.assertIn("无法确认原计划已恢复", caught.exception.message)
        self.assertIsNone(self.fake.current["xml"])
        self.assertTrue(timing.authorized(self.config))
        self.assertFalse(self.change("remove")["enabled"])
        self.assertFalse(timing.authorized(self.config))
