"""Snapshot picker help uses only the locally reported reasons."""
import unittest

from app_snapshot_ui import _picker_summary


def english(zh, en):
    return en


def chinese(zh, en):
    return zh


class SnapshotPickerHelpTests(unittest.TestCase):
    def test_elevated_app_takes_priority_over_security_client(self):
        blocked = {("Editor.exe", "elevated"), ("iOA.exe", "security-client")}
        for tr, steps in (
            (chinese, ("0 个", "管理员身份运行", "截图授权", "保存工作", "普通用户会话", "非管理员", "刷新")),
            (english, ("0 available", "running as administrator", "snapshot grants", "Save your work",
                       "without admin rights", "standard user session", "Refresh")),
        ):
            with self.subTest(language=tr.__name__):
                text = _picker_summary(0, 0, blocked, tr)
                self.assertNotIn("iOA", text)
                for step in steps:
                    self.assertIn(step, text)

    def test_elevation_help_keeps_the_selection_count_and_clears_on_refresh(self):
        text = _picker_summary(2, 1, {("Editor.exe", "elevated")}, english)
        self.assertIn("1 of 2", text)
        self.assertIn("Save your work", text)
        self.assertNotIn("administrator", _picker_summary(3, 0, set(), english))

    def test_other_empty_states_keep_their_own_guidance(self):
        for reason, expected in (("added", "Renew grant"), ("security-client", "iOA"),
                                 ("restricted", "Check the reasons"), ("cannot-verify", "Check the reasons")):
            with self.subTest(reason=reason):
                text = _picker_summary(0, 0, {("Demo.exe", reason)}, english)
                self.assertIn(expected, text)
                self.assertNotIn("running as administrator", text)
