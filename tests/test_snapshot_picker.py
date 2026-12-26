"""Local picker decisions. No target enrollment, screenshots or real process access."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import app_snapshots as apps


class AppPickerTests(unittest.TestCase):
    def test_security_client_is_not_a_windows_elevation_problem(self):
        for name in ("iOA.exe", "IOAClient.exe", "Tencent-iOA.exe", "TencentIOA.exe"):
            self.assertFalse(apps.safe_name(name))
            self.assertEqual(apps.name_restriction(name), "security-client")
        for name in ("AudioApp.exe", "StudioAgent.exe"):
            self.assertTrue(apps.safe_name(name))
        for name in ("Chrome.exe", "PasswordManager.exe", "cmd.exe", "IOA.exe", "CredentialUIBroker.exe"):
            self.assertFalse(apps.safe_name(name))

    def test_ordinary_windows_show_precise_access_failures(self):
        proc = SimpleNamespace(pid=11, is_running=lambda:True)
        def caption(hwnd, out, size):
            out.value = "Demo"
            return len(out.value)
        def get_pid(hwnd, out):
            out._obj.value = proc.pid
        api = Mock()
        api.GetWindowTextW.side_effect = caption
        api.GetWindowThreadProcessId.side_effect = get_pid
        api.IsWindowEnabled.return_value = True
        api.IsWindowVisible.return_value = True
        api.GetWindow.return_value = 0
        with patch.object(apps.cs, "user", api), patch.object(apps.cs, "_window_unavailable", return_value=""), \
                patch.object(apps.cs.standard, "target_restriction", return_value="elevated") as reason:
            with self.assertRaisesRegex(PermissionError, "elevated"):
                apps._window(proc, [1])
            reason.return_value = ""
            api.GetWindow.return_value = 42
            with self.assertRaisesRegex(PermissionError, "dialog"):
                apps._window(proc, [1])
            api.GetWindow.return_value = 0
            api.IsWindowEnabled.return_value = False
            with self.assertRaisesRegex(PermissionError, "dialog"):
                apps._window(proc, [1])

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

    def test_notepad_titles_must_identify_exactly_one_approved_window(self):
        path = str(Path.cwd() / "notepad.exe")
        app = SimpleNamespace(pid=10, name=lambda: "notepad.exe", exe=lambda: path)
        entry = dict(path=path, name="notepad.exe", windowClass="Notepad", exactWindow=True,
                     titleId=apps._title_id("First"))
        titles = {10: "First", 11: "Second"}
        def caption(hwnd, out, size):
            out.value = titles[hwnd.value]
            return len(out.value)
        def check(process, frames, *, for_picker):
            self.assertEqual(frames, [10])
            return 10, "Notepad", titles[10]
        with patch.object(apps.cs, "desktop_open", return_value=True), \
                patch.object(apps.cs.psutil, "Process", return_value=app), \
                patch.object(apps.cs.user, "GetWindowTextW", side_effect=caption), \
                patch.object(apps, "_file"), patch.object(apps, "_window", side_effect=check), \
                patch.object(apps, "_empty_helper", return_value=False), \
                patch.object(apps, "_windows", return_value={10: [10,11]}):
            self.assertEqual(apps.resolve(entry)[1], 10)
            self.assertTrue(apps.matches_entry(entry, (app,10,path,"Notepad","First")))
            self.assertFalse(apps.matches_entry(entry, (app,11,path,"Notepad","Second")))
            with self.assertRaisesRegex(RuntimeError, "multiple-windows"):
                apps.resolve(dict(entry, exactWindow=False))
            titles[11] = "First"
            with self.assertRaisesRegex(RuntimeError, "multiple-windows"):
                apps.resolve(entry)
            titles.update({10:"New", 11:"Another"})
            with self.assertRaisesRegex(RuntimeError, "window-changed"):
                apps.resolve(entry)

    def test_reasons_are_local_and_duplicate_titles_block_both_processes(self):
        def proc(pid, name, user="demo"):
            return SimpleNamespace(pid=pid, username=lambda:user, name=lambda:name,
                                   exe=lambda:str(Path.cwd() / name))
        processes = {0:proc(0,"wbsm.exe"),1:proc(1,"First.exe"),2:proc(2,"Second.exe"),
                     3:proc(3,"Third.exe"),4:proc(4,"firefox.exe"),5:proc(5,"Other.exe","different"),
                     6:proc(6,"Second.exe"),7:proc(7,"Elevated.exe"),8:proc(8,"Dialog.exe")}
        frames = {pid:[pid] for pid in range(1,9)}
        session = {1:processes[1],2:processes[2],8:processes[8]}
        def check(process, handles, *, for_picker):
            self.assertTrue(for_picker)
            if process.pid == 3:
                raise RuntimeError("minimized")
            if process.pid == 8:
                raise PermissionError("protected")
            return handles[0], "demo", "local-only"
        with patch.object(apps.cs, "desktop_open", return_value=True), \
                patch.object(apps.cs, "session_apps", return_value=session), \
                patch.object(apps.cs.psutil, "Process", side_effect=lambda pid=0:processes[pid]), \
                patch.object(apps.cs.user,"GetWindowTextLengthW",return_value=8), \
                patch.object(apps,"_distinct_windows",return_value={"same":[(processes[2],2),(processes[6],6)]}), \
                patch.object(apps,"_file"), patch.object(apps,"_window",side_effect=check), \
                patch.object(apps,"_empty_helper",return_value=False), patch.object(apps,"_windows",return_value=frames):
            blocked = set()
            self.assertEqual([row[0].pid for row in apps.candidates(blocked=blocked)], [1])
            self.assertEqual(blocked, {("Second.exe","multiple-windows"),("Third.exe","minimized"),
                                       ("firefox.exe","protected"),("Elevated.exe","restricted"),
                                       ("Dialog.exe","protected")})
