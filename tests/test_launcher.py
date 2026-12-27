"""隔离测试。即使在 Windows 上运行也不写真实桌面或全局技能目录。"""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dawn_papers import launcher


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.folder = self.base / "配置" / "skills/dawn-papers"
        self.link = self.base / "试验.lnk"
        self.shortcut = self.enterContext(patch.object(launcher, "_shortcut"))

    def program(self, name):
        root = self.base / name
        root.mkdir()
        (root / "朝闻道.exe").touch()
        for filename in launcher.FILES:
            f = root / "skills/dawn-papers" / filename
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(name, encoding="utf-8")
        return root

    def test_new_and_update_keep_user_data(self):
        first = self.program("旧版")
        updated = self.program("新 版本")
        launcher.connect(first, self.folder, self.link)
        self.shortcut.assert_called_once_with(first, self.link, previous=None)
        launcher.connect(updated, self.folder, self.link)
        self.shortcut.assert_called_with(updated, self.link, previous=first)
        self.assertEqual((self.folder / "application.txt").read_text("utf-8"), str(updated))
        self.assertEqual((self.folder / "SKILL.md").read_text("utf-8"), updated.name)
        self.assertEqual((first / "skills/dawn-papers/SKILL.md").read_text("utf-8"), first.name)
        self.assertFalse(list(self.base.rglob("dawn.sqlite3")))

    def test_foreign_or_modified_folder_refused(self):
        root = self.program("安装")
        self.folder.mkdir(parents=True)
        local = self.folder / "自写说明.md"
        local.write_text("保留我", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            launcher.connect(root, self.folder, self.link)
        self.assertEqual(local.read_text("utf-8"), "保留我")
        self.shortcut.assert_not_called()

    def test_keep_edits_even_when_file_list_is_unchanged(self):
        first, updated = self.program("旧"), self.program("新")
        launcher.connect(first, self.folder, self.link)
        local = self.folder / "SKILL.md"
        local.write_text("我的补充", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            launcher.connect(updated, self.folder, self.link)
        self.assertEqual(local.read_text("utf-8"), "我的补充")
        self.assertEqual(self.shortcut.call_count, 1)

    def test_keep_old_copy_if_another_folder_appears_during_rollback(self):
        first, updated = self.program("旧"), self.program("新")
        launcher.connect(first, self.folder, self.link)
        original = Path.rename

        def conflict(path, dest):
            if path.name.endswith(".previous"):
                raise PermissionError("占用")
            return original(path, dest)

        self.shortcut.side_effect = RuntimeError
        with patch.object(Path, "rename", conflict), self.assertRaises(PermissionError):
            launcher.connect(updated, self.folder, self.link)
        kept = list(self.folder.parent.glob("*.previous/SKILL.md"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text("utf-8"), "旧")

    def test_failed_link_restores_earlier_version(self):
        first, updated = self.program("一"), self.program("二")
        launcher.connect(first, self.folder, self.link)
        self.shortcut.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            launcher.connect(updated, self.folder, self.link)
        self.assertEqual((self.folder / "application.txt").read_text("utf-8"), str(first))
        self.assertEqual((self.folder / "SKILL.md").read_text("utf-8"), "一")

    def test_double_click_does_not_install_or_write_settings(self):
        with patch.object(launcher, "_dialog", return_value=False), patch.object(launcher.desktop, "launch") as run:
            self.assertEqual(launcher.main(["connect"]), 0)
            self.assertEqual(launcher.main(["open", "--config", str(self.folder)]), 0)
            run.assert_called_once_with(self.folder)
            self.assertFalse(self.folder.exists())
        self.shortcut.assert_not_called()
