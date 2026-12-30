"""Exercise local credential views without using real keys or the clipboard."""
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main
import ops_ui
from secret_ui import SecretField


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


def button(parent, label):
    return next(w for w in descendants(parent) if isinstance(w, ttk.Button) and w.cget("text") == label)


class SecretUiTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.errors = []
        self.root.report_callback_exception = lambda *args: self.errors.append(args)
        self.app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        self.app.root = self.root
        self.app._current_language = "zh-CN"
        self.app._api_config = {"access_scope": "local"}
        self.app.items = []

    def tearDown(self):
        self.root.update_idletasks()
        self.assertFalse(self.errors)

    def test_primary_key_uses_current_value_and_never_implicitly_copies_or_saves(self):
        with patch.object(main, "read_api_server_launch_settings",
                          return_value=dict(api_key="fixture-primary-key", auth_enabled=True)), \
             patch.object(main, "save_api_config", return_value=True) as save, \
             patch.object(self.app, "_restart_running_api_after_auth") as restart, \
             patch.object(self.root, "clipboard_clear") as clear, \
             patch.object(self.root, "clipboard_append") as copy, \
             patch.object(main.messagebox, "showinfo"):
            self.app._on_api_auth_settings()
            dialog = self.root.grab_current()
            field = next(w for w in descendants(dialog) if isinstance(w, SecretField))
            self.assertEqual(field.entry.cget("show"), "*")
            button(dialog, "查看密钥").invoke()
            self.assertEqual(field.entry.cget("show"), "")
            field.entry.insert("end", "-edited")
            button(dialog, "隐藏密钥").invoke()
            self.assertEqual(field.entry.get(), "fixture-primary-key-edited")
            field.toggle.invoke()
            dialog.destroy()
            self.app._on_api_auth_settings()
            dialog = self.root.grab_current()
            entry = next(w for w in descendants(dialog) if isinstance(w, ttk.Entry))
            self.assertEqual(entry.cget("show"), "*")
            self.assertEqual(entry.get(), "fixture-primary-key")
            button(dialog, "查看密钥").invoke()
            button(dialog, "随机生成").invoke()
            self.assertEqual(entry.cget("show"), "*")
            generated = entry.get()
            self.assertNotEqual(generated, "fixture-primary-key")
            clear.assert_not_called()
            copy.assert_not_called()
            save.assert_not_called()
            restart.assert_not_called()
            button(dialog, "复制").invoke()
            copy.assert_called_once_with(generated)
            button(dialog, "保存").invoke()
            self.assertEqual(save.call_args.args[0]["auth"]["key"], generated)
            restart.assert_called_once_with(save.call_args.args[0]["auth"])

    def test_invalid_failed_or_busy_save_leaves_api_alone(self):
        with patch.object(main, "read_api_server_launch_settings",
                          return_value=dict(api_key="fixture-primary-key", auth_enabled=True)), \
             patch.object(main, "save_api_config", return_value=False) as save, \
             patch.object(self.app, "_restart_running_api_after_auth") as restart, \
             patch.object(main.messagebox, "showwarning"), patch.object(main.messagebox, "showerror"):
            self.app._on_api_auth_settings()
            dialog = self.root.grab_current()
            entry = next(w for w in descendants(dialog) if isinstance(w, ttk.Entry))
            self.app._sync_busy = True
            button(dialog, "保存").invoke()
            self.app._sync_busy = False
            entry.delete(0, "end")
            button(dialog, "保存").invoke()
            save.assert_not_called()
            entry.insert(0, "fixture-new-key-value")
            button(dialog, "保存").invoke()
            save.assert_called_once()
            restart.assert_not_called()
            self.assertTrue(dialog.winfo_exists())
            self.assertNotIn("auth", self.app._api_config)

    def test_http_editor_masks_existing_and_refilled_credentials_only(self):
        with patch.object(main, "load_language", return_value="en-US"):
            dialog = main.AddEditDialog(self.root, "edit", dict(
                name="Test", script_type="http_get", path="http://localhost/health",
                http_headers="Accept: text/plain\nX-API-Key: example"))
        field = dialog.header_field
        self.assertEqual(field.entry.cget("show"), "*")
        button(field, "Show key").invoke()
        self.assertEqual(field.entry.cget("show"), "")
        with patch.object(main, "resolve_api_call_config", return_value=dict(
                api_key="new-fixture", auth_enabled=True, base_url="http://127.0.0.1:8765")):
            dialog._on_fill_local_api()
        self.assertEqual(field.entry.cget("show"), "*")
        self.assertEqual(dialog.var_http_headers.get(), "Accept: text/plain\nX-API-Key: new-fixture")
        dialog.var_http_headers.set("Accept: text/plain")
        self.assertEqual(field.entry.cget("show"), "")
        self.assertFalse(field.toggle.winfo_manager())
        dialog.var_http_headers.set("authorization: test")
        self.assertEqual(field.entry.cget("show"), "*")
        dialog.destroy()

    def test_independent_key_is_available_only_in_the_issue_dialog(self):
        with tempfile.TemporaryDirectory() as folder:
            core = SimpleNamespace(CONFIG_PATH=Path(folder) / "tasks.json",
                read_api_server_launch_settings=lambda: dict(api_key="fixture-primary-key", auth_enabled=True))
            self.app._copy_to_clipboard = Mock()
            panel = ops_ui.keys(self.app, core)
            with patch.object(ops_ui, "form", return_value=("client", "read", "", "30")):
                button(panel.win, "新建").invoke()
            top = self.root.grab_current()
            field = next(w for w in descendants(top) if isinstance(w, SecretField))
            self.assertTrue(field.entry.instate(["readonly"]))
            self.assertEqual(field.entry.cget("show"), "*")
            field.toggle.invoke()
            self.assertEqual(field.entry.cget("show"), "")
            token = field.entry.get()
            self.app._copy_to_clipboard.assert_not_called()
            button(top, "复制密钥").invoke()
            self.app._copy_to_clipboard.assert_called_once_with(token)
            button(top, "关闭").invoke()
            self.assertNotIn(token, repr(ops_ui.data.rows(Path(folder), "SELECT * FROM credentials")))
            self.assertFalse(any(isinstance(w, SecretField) for w in descendants(panel.win)))
