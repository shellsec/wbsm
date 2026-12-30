"""Only synthetic tokens and synthetic pixels. These tests never give Windows consent."""
import base64
from contextlib import ExitStack
import ctypes
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import app_snapshots as apps
import management_actions as actions
import wbsm_window_capture as synthetic
from window_picker import Selection


class PickerSessionTests(unittest.TestCase):
    def setUp(self):
        self.picker = Selection()
        self.dll = self.picker._dll = Mock()
        self.dll.WbsmSupported.return_value = 1
        self.dll.WbsmPick.return_value = 1
        self.dll.WbsmActive.return_value = 1
        self.path = str(Path.cwd() / "demo.exe")
        self.row = dict(id="ab"*8, revision="rev", sha256="a"*64, systemPicker=True,
                        titleId=apps._title_id("Demo"), path=self.path, name="demo.exe",
                        windowClass="Editor", paused=False, exactWindow=True)
        self.proc = SimpleNamespace(pid=101, name=lambda: "demo.exe", exe=lambda: self.path)
        self.entry = (self.proc, 77, self.path, "Editor", "Demo")
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(apps, "selection", self.picker))
        self.stack.enter_context(patch.object(apps.cs, "grant_revision", return_value="rev"))

    def choose(self):
        self.picker.choose(55, self.row, self.proc, 77, "Demo")

    def test_saving_configuration_does_not_restore_a_live_choice(self):
        self.choose()
        self.picker.verify(self.row, self.proc, 77)
        for picker in (Selection(), self.picker):
            if picker is self.picker:
                picker.close(self.row["id"])
            with self.assertRaisesRegex(PermissionError, "picker-ended"):
                picker.verify(self.row, self.proc, 77)
        self.dll.WbsmGrab.assert_not_called()

    def test_selection_is_bound_to_the_exact_grant_and_real_window(self):
        self.choose()
        for key in ("name", "titleId", "path", "windowClass", "sha256", "revision", "id", "systemPicker"):
            with self.assertRaises(PermissionError):
                self.picker.verify(dict(self.row, **{key: "other"}), self.proc, 77)
        for process, hwnd in ((self.proc, 9), (object(), 77)):
            with self.assertRaises(PermissionError):
                self.picker.verify(self.row, process, hwnd)
        self.dll.WbsmActive.return_value = 0
        with self.assertRaises(PermissionError):
            self.picker.frame(self.row, self.proc, 77, "Demo")
        self.dll.WbsmGrab.assert_not_called()

    def test_conflict_unsupported_cancellation_and_closing_the_picker(self):
        self.dll.WbsmSupported.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "picker-unavailable"):
            self.choose()
        self.dll.WbsmPick.assert_not_called()
        self.dll.WbsmSupported.return_value = 1
        self.dll.WbsmPick.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "picker-unconfirmed"):
            self.choose()
        def overlap(*args):
            with self.assertRaisesRegex(RuntimeError, "picker-busy"):
                self.choose()
            self.picker.close()
            return 1
        self.dll.WbsmPick.side_effect = overlap
        with self.assertRaisesRegex(RuntimeError, "picker-unconfirmed"):
            self.choose()
        with self.assertRaises(PermissionError):
            self.picker.verify(self.row, self.proc, 77)

    def test_read_only_native_capture_exact_image_and_visible_notice(self):
        events = []
        self.choose()
        self.stub_target()
        data = synthetic._encode((b"\0\0\xff\xff"*120+b"\0\xff\0\xff"*120)*140, 240, 140)
        def deliver(hwnd, title, buffer, cap, size):
            self.assertEqual((hwnd, title), (77, "Demo"))
            self.assertLess(len(data), cap)
            events.append("frame")
            ctypes.memmove(buffer, data, len(data))
            size._obj.value = len(data)
            return 1
        self.dll.WbsmGrab.side_effect = deliver
        with patch.object(apps.rt, "_spawn") as driver:
            result, target = apps.capture(self.row, lambda:events.append("check"),
                                          lambda name:events.append("notice"), threading.Event())
            driver.assert_not_called()
        self.assertEqual(target[:2], (self.proc, 77))
        self.assertEqual(base64.b64decode(result), data)
        self.assertEqual(events, ["check", "check", "notice", "check", "frame", "check"])
        self.dll.WbsmGrab.assert_called_once()
        self.dll.WbsmPick.assert_called_once()

    def stub_target(self):
        for obj, method, value in (
            (apps.cs, "desktop_open", True), (apps, "_windows", {101:[77]}),
            (apps.cs.psutil, "Process", self.proc), (apps, "_empty_helper", False),
            (apps, "_system_window", (77, "Editor", "Demo")), (apps, "_file", (1, 2)),
            (apps, "_digest", self.row["sha256"]),
        ):
            self.stack.enter_context(patch.object(obj, method, return_value=value))

    def test_cancelled_or_changed_permission_no_frame_or_desktop_fallback(self):
        self.choose()
        self.stub_target()
        with patch.object(apps.rt, "_spawn") as driver:
            with self.assertRaises(PermissionError):
                apps.capture(self.row, Mock(), lambda _:self.picker.close(), threading.Event())
            self.dll.WbsmGrab.assert_not_called()
            self.choose()
            self.dll.WbsmGrab.return_value = 0
            with self.assertRaisesRegex(RuntimeError, "picker-no-frame"):
                apps.capture(self.row, Mock(), Mock(), threading.Event())
            driver.assert_not_called()
        with self.assertRaises(apps.rt.DriverFrameError):
            apps.rt.checked_window_png(b"not-a-frame")

    def test_invalidated_keys_while_in_system_ui_discard_the_item(self):
        self.stub_target()
        apps.cs.grant_revision.side_effect = ["rev", "changed"]
        with self.assertRaises(PermissionError):
            apps.pick_system_window(55, self.entry, "rev")
        self.assertIsNone(self.picker._binding)
        self.dll.WbsmGrab.assert_not_called()

    def test_revocation_during_native_read_is_immediate_and_discards_bytes(self):
        self.choose()
        def deliver(hwnd, title, buffer, cap, size):
            worker = threading.Thread(target=self.picker.close)
            worker.start()
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
            size._obj.value = 64
            return 1
        self.dll.WbsmGrab.side_effect = deliver
        with self.assertRaisesRegex(PermissionError, "picker-ended"):
            self.picker.frame(self.row, self.proc, 77, "Demo")

    def test_picker_cannot_make_a_protected_or_cross_session_target_eligible(self):
        proc = Mock(pid=101)
        def caption(hwnd, buf, n):
            buf.value = "Demo"
            return 4
        api = Mock()
        api.GetWindowTextW.side_effect = caption
        api.GetWindowThreadProcessId.side_effect = lambda h, p:setattr(p._obj, "value", 101)
        api.GetWindow.return_value = 0
        with patch.object(apps.cs, "user", api), patch.object(apps.cs, "_window_unavailable", return_value=""), \
                patch.object(apps.cs.standard, "target_restriction") as reason:
            for reason.return_value in ("different-session", "cannot-verify", "restricted", ""):
                with self.assertRaises(PermissionError):
                    apps._system_window(proc, 77)
            reason.return_value = "elevated"
            with self.assertRaisesRegex(PermissionError,"elevated"):
                apps._window(proc, [77])
            self.assertEqual(apps._system_window(proc, 77)[0], 77)
            api.GetWindowTextW.side_effect = lambda h,b,n: setattr(b, "value", "Password") or 8
            with self.assertRaisesRegex(PermissionError, "protected"):
                apps._system_window(proc, 77)

    def test_picker_grant_needs_custom_key(self):
        core = SimpleNamespace(CONFIG_PATH=Path.cwd()/"config", read_api_server_launch_settings=Mock())
        ops = actions.Operations(core, dict(account="demo", appSnapshots=[self.row]), main_widget=1)
        self.addCleanup(ops.close)
        with patch.object(actions, "approvals_required", return_value=False):
            for enabled, key in [(False,"x"*30), (True,"change-me-in-production"), (True,"short")]:
                core.read_api_server_launch_settings.return_value = dict(auth_enabled=enabled,api_key=key)
                with self.assertRaisesRegex(PermissionError,"custom API"):
                    ops.validate(actions.wire.APP_CAPTURE, {"grant":self.row["id"]})
            core.read_api_server_launch_settings.return_value = dict(auth_enabled=True, api_key="x"*30)
            ops.validate(actions.wire.APP_CAPTURE, {"grant":self.row["id"]})

    def test_summary_and_chunk_delivery_recheck_choice(self):
        self.stub_target()
        policy = dict(account="demo", appSnapshots=[self.row])
        ops = actions.Operations(SimpleNamespace(CONFIG_PATH=Path.cwd()/"config"), policy, main_widget=1)
        self.addCleanup(ops.close)
        with patch.object(apps.rt, "installed", return_value=False):
            self.assertEqual(ops.app_summary(set())[0]["state"], "picker-ended")
            self.choose()
            self.assertEqual(ops.app_summary(set())[0]["state"], "ready")
            self.assertEqual(ops.app_summary({self.row["id"]})[0]["state"], "paused")
            ops._app_target = apps.resolve(self.row)
            ops.check_app_delivery(self.row["id"])
            self.picker.close()
            with self.assertRaises(PermissionError):
                ops.check_app_delivery(self.row["id"])
            self.assertEqual(ops.app_summary(set())[0]["state"], "picker-ended")
