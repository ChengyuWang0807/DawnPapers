"""使用内存数据和独立临时库，不触发调度。"""

from pathlib import Path
import tempfile
import unittest

from dawn_papers.automation import automatic_directions
from dawn_papers.service import SetupService
from dawn_papers.store import DEFAULTS, create_library, inspect_library


class AutomaticDirectionsTests(unittest.TestCase):
    def setUp(self):
        self.current = {"library_id": "A", "library_epoch": "a1", "path": "sample-a"}
        self.task = {"library_id": "A", "library_epoch": "a1"}
        self.settings = {"auto_run": True, "directions": ["Agent", "模型推理"]}

    def check_task(self):
        return automatic_directions(self.current, self.settings, self.task, official=True)

    def test_notification_setting_does_not_disable_generation(self):
        self.settings = {**DEFAULTS, "auto_run": True, "notify": False,
                         "directions": DEFAULTS["directions"].copy()}
        self.assertEqual(self.check_task(), tuple(DEFAULTS["directions"]))

    def test_only_current_library_can_run(self):
        self.assertEqual(self.check_task(), ("Agent", "模型推理"))
        other = {"library_id": "B", "library_epoch": "b1"}
        allowed = automatic_directions(self.current, self.settings, other, official=True)
        self.assertEqual(allowed, ())
        # 预览和取消未改变当前库，原任务仍可运行。
        self.assertEqual(self.check_task(), ("Agent", "模型推理"))
        self.current = other.copy()
        self.assertEqual(self.check_task(), ())
        self.current = {"library_id": "A", "library_epoch": "a2"}
        self.assertEqual(self.check_task(), ())
        self.task = self.current.copy()
        self.assertEqual(self.check_task(), ("Agent", "模型推理"))

    def test_wrong_library_even_with_same_epoch(self):
        self.current["library_id"] = "B"
        self.assertEqual(self.check_task(), ())

    def test_unavailable_or_incomplete_identity(self):
        for identity in (None, {}, {"library_id": "A"}, {"library_epoch": "a1"},
                         {"library_id": " ", "library_epoch": "a1"}):
            with self.subTest(identity=identity):
                allowed = automatic_directions(identity, self.settings, identity, official=True)
                self.assertEqual(allowed, ())
        self.assertEqual(automatic_directions(None, self.settings, self.task, official=True), ())
        self.assertEqual(automatic_directions(self.current, self.settings, None, official=True), ())
        self.assertEqual(automatic_directions(self.current, None, self.task, official=True), ())

    def test_sample_entry_cannot_run(self):
        allowed = automatic_directions(self.current, self.settings, self.task, official=False)
        self.assertEqual(allowed, ())

    def test_latest_settings_at_each_stage(self):
        queued = self.check_task()
        self.settings["directions"].remove("Agent")
        self.assertEqual(self.check_task(), ("模型推理",))
        self.assertEqual(queued, ("Agent", "模型推理"))
        self.settings["directions"].clear()
        self.assertEqual(self.check_task(), ())
        self.assertIs(self.settings["auto_run"], True)
        self.settings["directions"].append("Agent")
        self.assertEqual(self.check_task(), ("Agent",))
        self.settings["auto_run"] = False
        self.assertEqual(self.check_task(), ())

    def test_invalid_settings_do_not_enable_automation(self):
        for changes in ({"auto_run": 1}, {"directions": None}, {"directions": "Agent"},
                        {"directions": ["未知"]}, {"directions": ["Agent", "Agent"]}):
            with self.subTest(changes=changes):
                settings = {**self.settings, **changes}
                allowed = automatic_directions(self.current, settings, self.task, official=True)
                self.assertEqual(allowed, ())


class AutomaticLibraryTests(unittest.TestCase):
    def test_only_active_library_after_restart_and_round_trip(self):
        with tempfile.TemporaryDirectory() as root:
            config = Path(root) / "config"
            a, b = Path(root) / "A", Path(root) / "B"
            for folder, auto in ((a, True), (b, False)):
                folder.mkdir()
                create_library(folder, {**DEFAULTS, "directions": ["Agent"],
                                        "auto_run": auto, "notify": False})
            ui = SetupService(config, iter([a, b, a]).__next__)
            scheduler = SetupService(config, None, official=True)

            def switch(folder, operation):
                epoch = ui.bootstrap()["library_epoch"]
                preview = ui.pick({"library_epoch": epoch})
                state = ui.write("confirm", {"library_epoch": epoch, "operation_id": operation,
                                             "pick_id": preview["pick_id"]})
                return {"library_id": inspect_library(folder).library_id,
                        "library_epoch": state["library_epoch"]}

            with scheduler.automatic_stage(None) as topics:
                self.assertFalse(topics)
            first = switch(a, "a")
            with ui.automatic_stage(first) as topics:
                self.assertFalse(topics)
            with scheduler.automatic_stage(first) as topics:
                self.assertEqual(topics, ("Agent",))
            with scheduler.automatic_stage(first, notification=True) as topics:
                self.assertFalse(topics)
            second = switch(b, "b")
            for task in (first, second):
                with scheduler.automatic_stage(task) as topics:
                    self.assertFalse(topics)
            third = switch(a, "a-again")
            scheduler = SetupService(config, None, official=True)
            with scheduler.automatic_stage(first) as topics:
                self.assertFalse(topics)
            with scheduler.automatic_stage(third) as topics:
                self.assertEqual(topics, ("Agent",))
            ui.write("patch", {"library_epoch": third["library_epoch"], "operation_id": "pause",
                               "changes": {"directions": []}, "field_revisions": {"directions": 1}})
            with scheduler.automatic_stage(third) as topics:
                self.assertFalse(topics)
            a.rename(Path(root) / "detached")
            with scheduler.automatic_stage(third) as topics:
                self.assertFalse(topics)
            self.assertFalse(a.exists())
