"""Local picker decisions. No target enrollment, screenshots or real process access."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import app_snapshots as apps


class AppPickerTests(unittest.TestCase):
    def test_unlocked_desktop_required_and_inventory_failure_is_not_silent(self):
        with patch.object(apps.cs, "desktop_open", return_value=False), patch.object(apps, "_windows") as windows:
            blocked = set()
            self.assertEqual(apps.candidates(blocked=blocked), [])
            self.assertIn(("", "desktop-locked"), blocked)
            windows.assert_not_called()
        with patch.object(apps.cs, "psutil", None):
            blocked = set()
            self.assertEqual(apps.candidates(blocked=blocked), [])
            self.assertIn(("", "inventory-unavailable"), blocked)

    def test_only_empty_nonactivating_tools_can_be_ignored(self):
        api = Mock()
        api.GetWindowLongW.return_value = 0x08000080
        api.GetWindowTextLengthW.return_value = 0
        api.IsIconic.return_value = False
        def window_class(hwnd, dest, size):
            dest.value = "STATIC"
            return 6
        api.GetClassNameW.side_effect = window_class
        def rect(hwnd, ptr):
            ptr._obj.right, ptr._obj.bottom = 500, 250
            return True
        with patch.object(apps.cs, "user", api):
            self.assertEqual(apps._app_frames([1]), [])
            api.GetWindowLongW.return_value = 0x80
            self.assertEqual(apps._app_frames([1]), [1])
            api.GetWindowLongW.return_value = 0x08000080
            api.IsIconic.return_value = True
            self.assertEqual(apps._app_frames([1]), [1])
            api.IsIconic.return_value = False
            api.GetWindowTextLengthW.return_value = 1
            self.assertEqual(apps._app_frames([1]), [1])
            api.GetWindowTextLengthW.return_value = 0
            api.GetWindowRect.side_effect = rect
            self.assertEqual(apps._app_frames([1,2]), [1,2])

    def test_reasons_are_local_and_duplicate_paths_block_both_processes(self):
        def proc(pid, name, user="demo"):
            return SimpleNamespace(pid=pid, username=lambda:user, name=lambda:name,
                                   exe=lambda:str(Path.cwd() / name))
        processes = {0:proc(0,"wbsm.exe"),1:proc(1,"First.exe"),2:proc(2,"Second.exe"),
                     3:proc(3,"Third.exe"),4:proc(4,"firefox.exe"),5:proc(5,"Other.exe","different"),
                     6:proc(6,"Second.exe"),7:proc(7,"Elevated.exe"),8:proc(8,"Dialog.exe")}
        frames = {pid:[pid] for pid in range(1,9)}
        session = {1:processes[1],2:processes[2],8:processes[8]}
        def check(process, handles):
            if process.pid == 3:
                raise RuntimeError("minimized")
            if process.pid == 8:
                raise PermissionError("protected")
            return handles[0], "demo", "local-only"
        with patch.object(apps.cs, "desktop_open", return_value=True), \
                patch.object(apps.cs, "session_apps", return_value=session), \
                patch.object(apps.cs.psutil, "Process", side_effect=lambda pid=0:processes[pid]), \
                patch.object(apps.cs.user,"GetWindowTextLengthW",return_value=8), \
                patch.object(apps,"_file"), patch.object(apps,"_window",side_effect=check), \
                patch.object(apps,"_empty_helper",return_value=False), patch.object(apps,"_windows",return_value=frames):
            blocked = set()
            self.assertEqual([row[0].pid for row in apps.candidates(blocked=blocked)], [1])
            self.assertEqual(blocked, {("Second.exe","multiple-windows"),("Third.exe","minimized"),
                                       ("firefox.exe","protected"),("Elevated.exe","restricted"),
                                       ("Dialog.exe","protected")})
