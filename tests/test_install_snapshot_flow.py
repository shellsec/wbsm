"""Local setup only. Fake SSH, Cua, grants and window discovery."""
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

import cua_runtime as rt
import cua_session as cs
import management_ui as ui
import remote_access as ra


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


class SnapshotSetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        self.root = tk.Tk()
        self.root.withdraw()
        self.errors = []
        self.root.report_callback_exception = lambda *args: self.errors.append(args)
        self.manager = self.root.wbsm_management = Mock(service=None, settings=None, fault="")
        self.manager.store.instance = "instance-id"
        self.manager.core.CONFIG_PATH = folder / "tasks.json"
        self.manager.core.read_api_server_launch_settings.return_value = {}
        self.manager.maintenance.return_value = self.manager.active.return_value = False
        self.manager.listener_health.return_value = {"listenerState": "off"}
        self.manager.ssh_window_state.return_value = "not-granted"

        def stub(module, name, value=None):
            change = patch.object(module, name, return_value=value)
            self.addCleanup(change.stop)
            return change.start()

        info = dict(enabled=True, account="demo", host="demo", addresses=["192.0.2.1"], ports=[22])
        self.connection = stub(ra, "_load_connection_info", info)
        stub(ra, "starts_with_wbsm", False)
        stub(ra, "_service_status", "Running")
        stub(ra, "_bundled_installer")
        stub(ra, "_browser_root", folder / "browser")
        stub(ra, "_browser_handoff", {"status": "not-ready"})
        stub(ra, "_connection_handoff", {})
        stub(ra, "_detect_tailscale", {"status": "missing"})
        stub(ra.desktop_mcp, "has_installation", False)
        self.configure = stub(ra, "_configure")
        self.error = stub(ra.messagebox, "showerror")
        self.copy = stub(tk.Misc, "clipboard_append")
        stub(tk.Misc, "clipboard_clear")
        stub(rt, "home", folder / "cua")
        stub(rt, "supported", True)
        stub(rt, "installed_version", rt.VERSION)
        self.installed = stub(rt, "installed", False)
        self.install = stub(rt, "install")
        self.desktop = stub(cs, "desktop_open", True)
        stub(cs, "grant_revision", "keys")
        stub(cs, "session_apps", {})
        self.share = stub(cs, "Share")
        self.enroll = stub(ui.app_snapshots, "enroll")
        self.addCleanup(self.root.destroy)

    def tearDown(self):
        self.assertFalse(self.errors)
        self.copy.assert_not_called()
        self.configure.assert_not_called()
        self.manager.configure.assert_not_called()
        self.manager.disable.assert_not_called()
        self.enroll.assert_not_called()

    def until(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.root.update()
            self.assertFalse(self.errors)
            if predicate():
                return
            time.sleep(.01)
        self.fail("Timed out waiting for local setup")

    def button(self, prefix):
        return next(w for w in widgets(self.root) if isinstance(w, (ttk.Button, ttk.Checkbutton)) and w.cget("text").startswith(prefix))

    def show(self, english=False):
        ra.show_remote_access(self.root, tr=lambda zh, en: en if english else zh)
        self.until(lambda: self.button("Refresh" if english else "刷新").instate(["!disabled"]))
        self.root.update_idletasks()

    def selected_tab(self):
        book = next(w for w in widgets(self.root.grab_current()) if isinstance(w, ttk.Notebook))
        return book.tab("current", "text")

    @staticmethod
    def displayed(widget):
        # This test deliberately withdraws the owner window. Check the layout
        # chain independently of OS visibility and transient window mapping.
        while not isinstance(widget, tk.Toplevel):
            if not widget.winfo_manager():
                return False
            widget = widget.master
        return True

    def test_default_panel_shows_setup_permissions_and_no_duplicate_handoff(self):
        self.show()
        self.assertTrue(any(isinstance(w, ttk.LabelFrame) and self.displayed(w) and
                            w.cget("text").startswith("Computer Use") for w in widgets(self.root)))
        self.assertFalse(self.displayed(self.button("临时控制")))
        for prefix in ("启用 Computer Use", "权限设置"):
            self.assertTrue(self.displayed(self.button(prefix)))
        self.assertFalse(self.displayed(self.button("仅安装 Cua")))
        self.assertEqual(sum(isinstance(w, ttk.Button) and self.displayed(w) and
                             w.cget("text").startswith("复制 AI 接入信息") for w in widgets(self.root)), 1)
        self.button("权限设置").invoke()
        self.assertEqual(self.selected_tab(), "应用截图")
        self.install.assert_not_called()
        self.share.assert_not_called()

    def test_local_driver_only_install_does_not_authorize_or_copy(self):
        self.show()
        self.button("更多设置").invoke()
        button = self.button("仅安装 Cua")
        button.invoke()
        self.installed.return_value = True
        self.until(lambda: button.instate(["!disabled"]))
        self.assertTrue(self.displayed(self.button("启用 Computer Use")))
        self.assertTrue(self.button("启用 Computer Use").instate(["!selected"]))
        self.assertTrue(self.displayed(self.button("权限设置")))
        self.assertIsNone(self.root.grab_current())
        self.install.assert_called_once()
        self.share.assert_not_called()

    def test_permissions_available_during_ssh_outage_without_control(self):
        with patch.object(ra, "_service_status", return_value="Stopped"):
            self.show()
            self.assertTrue(self.displayed(self.button("权限设置")))
            self.assertFalse(self.displayed(self.button("临时控制")))
            self.assertTrue(self.button("启用 Computer Use").instate(["disabled"]))
            self.button("权限设置").invoke()
            self.assertEqual(self.selected_tab(), "应用截图")
            self.install.assert_not_called()
            self.share.assert_not_called()

    def test_install_opens_only_snapshot_tab_after_success(self):
        self.show()
        setup = self.button("启用 Computer Use")
        setup.invoke()
        self.assertTrue(setup.instate(["disabled"]))
        self.assertIsNone(self.root.grab_current())
        self.installed.return_value = True
        self.until(self.root.grab_current)
        self.assertEqual(self.selected_tab(), "应用截图")
        self.install.assert_called_once()
        self.share.assert_not_called()
        self.assertTrue(self.button("启用应用截图").instate(["selected"]))
        self.root.grab_current().destroy()
        self.assertTrue(setup.instate(["!selected"]))
        self.button("远程管理").invoke()
        self.assertEqual(self.selected_tab(), "管理范围")

    def test_saved_switch_toggles_without_new_selection_or_temp_control(self):
        self.installed.return_value = True
        row = dict(id="saved-id", name="demo.exe", paused=True, revision="keys")
        self.manager.settings = policy = dict(account="demo", appSnapshots=[row])
        def save(account, enabled):
            self.assertEqual(account, "demo")
            policy["computerUseEnabled"] = enabled
            return True
        self.manager.set_computer_use.side_effect = save
        self.show()
        toggle = self.button("启用 Computer Use")
        self.assertTrue(toggle.instate(["selected"]))
        toggle.invoke()
        self.assertTrue(toggle.instate(["!selected"]))
        self.assertFalse(policy["computerUseEnabled"])
        toggle.invoke()
        self.assertTrue(toggle.instate(["selected"]))
        self.assertTrue(policy["computerUseEnabled"])
        self.assertTrue(row["paused"])
        self.assertIsNone(self.root.grab_current())
        self.install.assert_not_called()
        self.share.assert_not_called()

    def test_aborted_grant_editor_keeps_unavailable_selection_disabled(self):
        self.installed.return_value = True
        self.manager.settings = dict(account="demo", computerUseEnabled=False,
            appSnapshots=[dict(id="old", name="old.exe", paused=True, revision="keys", systemPicker=True)])
        self.manager.set_computer_use.return_value = False
        self.show()
        toggle = self.button("启用 Computer Use")
        toggle.invoke()
        self.assertEqual(self.selected_tab(), "应用截图")
        self.assertTrue(self.button("启用应用截图").instate(["selected"]))
        self.root.grab_current().destroy()
        self.assertTrue(toggle.instate(["!selected"]))
        self.assertFalse(self.manager.settings["computerUseEnabled"])
        self.install.assert_not_called()
        self.share.assert_not_called()

    def test_switch_failure_resets_to_saved_state(self):
        self.installed.return_value = True
        self.manager.settings = dict(account="demo", appSnapshots=[dict(id="saved-id", paused=False)])
        self.manager.set_computer_use.side_effect = OSError("write failed")
        self.show()
        toggle = self.button("启用 Computer Use")
        toggle.invoke()
        self.error.assert_called_once()
        self.assertTrue(toggle.instate(["selected"]))
        self.share.assert_not_called()

    def test_existing_install_does_not_reinstall_or_change_paused_grants(self):
        self.installed.return_value = True
        paused = dict(id="demo-grant", name="demo.exe", paused=True, revision="keys")
        self.manager.settings = dict(account="demo", appSnapshots=[dict(paused)])
        self.show(english=True)
        self.button("Permissions").invoke()
        self.assertEqual(self.selected_tab(), "App snapshots")
        self.assertTrue(any("120 seconds" in w.cget("text") and "still shared" in w.cget("text")
                            for w in widgets(self.root.grab_current()) if isinstance(w, ttk.Label)))
        self.assertEqual(self.manager.settings["appSnapshots"], [paused])
        self.install.assert_not_called()
        self.share.assert_not_called()

    def test_disabled_account_and_stale_setup_label_do_not_trigger_install(self):
        self.connection.return_value["enabled"] = False
        self.show()
        setup = self.button("启用 Computer Use")
        self.assertTrue(setup.instate(["disabled"]))
        setup.invoke()
        self.connection.return_value["enabled"] = True
        self.installed.return_value = True
        self.button("刷新").invoke()
        self.until(lambda: setup.instate(["!disabled"]) and self.button("权限设置").instate(["!disabled"]))
        self.installed.return_value = False
        setup.invoke()
        self.assertTrue(setup.winfo_manager())
        self.assertIsNone(self.root.grab_current())
        self.install.assert_not_called()
        self.share.assert_not_called()

    def test_install_does_not_replace_an_open_management_dialog(self):
        self.show()
        setup = self.button("启用 Computer Use")
        setup.invoke()
        self.button("远程管理").invoke()
        original = self.root.grab_current()
        self.installed.return_value = True
        self.until(lambda: self.button("权限设置").instate(["!disabled"]))
        self.assertIs(self.root.grab_current(), original)
        self.assertEqual(self.selected_tab(), "管理范围")
        self.share.assert_not_called()

    def test_system_choice_is_separate_from_add_all_and_cancel_stores_nothing(self):
        self._select_admin_window(False)

    def test_keep_sharing_requires_custom_key_and_resets_after_selection_change(self):
        self._select_admin_window(True)

    def _select_admin_window(self, keep):
        self.installed.return_value = True
        self.show()
        self.button("权限设置").invoke()
        self.until(lambda: self.selected_tab() == "应用截图")
        original = self.root.grab_current()
        entry = (Mock(), 77, "C:/Editor.exe", "Editor", "Example")
        def inventory(*, blocked, system_choices):
            system_choices.append(entry)
            return []
        with patch.object(cs, "account_sid", return_value="sid"), \
                patch.object(ui.app_snapshots, "candidates", side_effect=inventory), \
                patch.object(ra.messagebox, "askyesno", return_value=True) as confirm, \
                patch.object(ui.app_snapshots, "pick_system_window", side_effect=RuntimeError("picker-unconfirmed")) as choose:
            self.button("添加应用").invoke()
            child = self.root.grab_current()
            self.assertIsNot(child, original)
            tree = next(w for w in widgets(child) if isinstance(w, ttk.Treeview))
            self.assertTrue(self.button("添加全部").instate(["disabled"]))
            self.button("全选").invoke()
            self.assertFalse(tree.selection())
            tree.selection_set(tree.get_children())
            self.until(lambda: self.button("系统选窗").instate(["!disabled"]))
            self.assertTrue(self.button("添加选中").instate(["disabled"]))
            check = self.button("WBSM 退出后")
            self.assertEqual(check.winfo_manager(), "pack")
            self.assertTrue(check.instate(["!selected"]))
            if keep:
                check.invoke()
                tree.selection_remove(tree.selection())
                self.until(lambda: not check.winfo_manager())
                tree.selection_set(tree.get_children())
                self.until(lambda: check.winfo_manager())
                self.assertTrue(check.instate(["!selected"]))
                check.invoke()
                with patch.object(ra.messagebox, "showwarning") as warning:
                    self.button("系统选窗").invoke()
                    warning.assert_called_once()
                    choose.assert_not_called()
                self.manager.core.read_api_server_launch_settings.return_value = dict(auth_enabled=True, api_key="X"*32)
            self.button("系统选窗").invoke()
            self.until(lambda: self.root.grab_current() is original)
            self.assertIn("退出后保留" if keep else "120 秒", confirm.call_args.args[1])
            self.assertIn("停止共享", confirm.call_args.args[1])
            choose.assert_called_once()
            self.assertEqual(choose.call_args.args[1:], (entry, "keys"))
            self.assertEqual(choose.call_args.kwargs, {"account": "demo", "keep": keep})
            self.assertGreater(choose.call_args.args[0], 0)

    def test_install_error_missing_driver_and_locked_desktop_do_not_continue(self):
        self.show()
        setup = self.button("启用 Computer Use")
        self.install.side_effect = RuntimeError("installation failed")
        setup.invoke()
        self.until(lambda: self.error.called)
        self.assertIsNone(self.root.grab_current())
        self.install.side_effect = None
        setup.invoke()
        self.until(lambda: setup.instate(["!disabled"]))
        self.assertIsNone(self.root.grab_current())
        setup.invoke()
        self.installed.return_value = True
        self.desktop.return_value = False
        self.until(lambda: self.button("权限设置").instate(["!disabled"]))
        self.assertIsNone(self.root.grab_current())
        self.share.assert_not_called()

    def test_verify_only_and_existing_share_do_not_open_settings(self):
        self.installed.return_value = True
        self.show()
        self.button("更多设置").invoke()
        verify = self.button("检查 Cua")
        verify.invoke()
        self.until(lambda: verify.instate(["!disabled"]))
        self.assertIsNone(self.root.grab_current())
        self.share.assert_not_called()
        self.share.return_value = active = Mock(state="starting", request=None, process=None, account="demo")
        self.button("启用桌面操作").invoke()
        active.start.assert_called_once()
        setup = self.button("权限设置")
        self.assertTrue(setup.instate(["disabled"]))
        setup.invoke()
        self.assertIsNone(self.root.grab_current())
        self.install.assert_called_once()
        active.close.assert_not_called()
