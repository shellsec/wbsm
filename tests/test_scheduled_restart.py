import os
import subprocess
import sys
import tempfile
import tkinter as tk
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import main


class ScheduledRestartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        config = patch.multiple(main, CONFIG_PATH=self.base / "tasks.json",
                                HISTORY_PATH=self.base / "history.json",
                                get_app_path=lambda: str(self.base / "wbsm.exe"))
        config.start()
        self.addCleanup(config.stop)
        self.launch = Mock()
        for key, value in (("launch_child_process", self.launch),
                           ("system_power_action", Mock(side_effect=AssertionError)),
                           ("messagebox", Mock(askyesno=Mock(side_effect=AssertionError)))):
            p = patch.object(main, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.app = self.make_app()
        now = datetime.now()
        self.item = dict(id=1, name="restart", script_type="restart_wbsm", path="(wbsm:restart)",
                         schedule_type="once", schedule_enabled=True, schedule_action="start",
                         schedule_time=now.strftime("%H:%M"), schedule_once_date=now.date().isoformat())
        self.app.items = [self.item]

    def make_app(self):
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app.root = Mock()
        app._lang = main.LANGUAGES["zh-CN"]
        app._task_text = lambda zh, en: en
        app.status_var = Mock()
        app._schedule_last_run = {}
        app._execution_history = {}
        app._sync_tree = Mock()
        app._write_schedule_debug = Mock()
        app._schedule_paused = app._refresh_paused = app._maintenance_active = False
        return app

    def test_editor_and_date_round_trip(self):
        root = tk.Tk()
        root.withdraw()
        try:
            future = (datetime.now() + timedelta(days=3)).date().isoformat()
            dialog = main.AddEditDialog(root, "add", {"path": "", "name": ""})
            dialog.withdraw()
            dialog.var_task_type.set(dialog._type_display_map["restart_wbsm"])
            dialog._on_task_type_changed()
            dialog.var_schedule_enabled.set(True)
            dialog.var_schedule_type.set(dialog._lang["schedule_type_once"])
            dialog.var_schedule_once_date.set(future)
            dialog._do_on_ok()
            self.assertEqual(dialog.result["script_type"], "restart_wbsm")
            self.assertEqual(dialog.result["schedule_action"], "start")
            self.assertFalse(dialog.result["launch_on_app_start"])
            self.assertFalse(dialog.result["restart_on_app_start"])
            self.app._next_id = 2
            self.app._refresh_paused = True
            with patch.object(main, "AddEditDialog", return_value=Mock(result=dialog.result)):
                self.app._do_add_manual()
            self.app._load_config()
            self.assertEqual(self.app.items[1]["schedule_once_date"], future)
            self.assertEqual(self.app._get_invalid_rows(), [])
            self.app._get_selected_rows = lambda: [1]
            with patch.object(main, "AddEditDialog", return_value=Mock(result=dialog.result)) as edit:
                self.app._on_edit()
                self.assertEqual(edit.call_args.args[2]["schedule_once_date"], future)
        finally:
            root.update_idletasks()
            root.destroy()

    def test_handoff_preserves_real_process_and_coalesces_schedules(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]) as proc:
            try:
                self.app.items.extend([
                    dict(self.item, id=2, schedule_type="daily"),
                    dict(id=3, name="worker", script_type="python", path="worker.py",
                         pid=proc.pid, _popen=proc, restart_on_app_start=True)])
                self.app._check_schedules()
                self.app._check_schedules()
                self.app.root.after_idle.assert_called_once()
                self.app.root.after_idle.call_args.args[0]()
                self.launch.assert_called_once()
                self.app.root.quit.assert_called_once()
                new = self.make_app()
                new._load_config()
                new._load_history()
                new._init_schedule_last_run()
                new._check_schedules()
                new.root.after_idle.assert_not_called()
                with patch.dict(os.environ, self.launch.call_args.kwargs["env"]):
                    self.assertTrue(new._restore_restarted_tasks())
                self.assertFalse(new.items[0]["schedule_enabled"])
                self.assertTrue(new.items[1]["schedule_enabled"])
                self.assertEqual(new.items[2]["pid"], proc.pid)
                self.assertIsNone(proc.poll())
                for ident in (1, 2):
                    run, = main.load_history()[ident]
                    self.assertEqual((run["trigger"], run["status"]), ("schedule", "success"))
            finally:
                proc.terminate()

    def test_wait_for_delay_and_queue_then_cancel_if_disabled(self):
        self.app.items.append(dict(self.item, id=2, script_type="command", path="test", schedule_pre_delay=4))
        self.app._do_schedule_start = Mock()
        self.app._check_schedules()
        callback = self.app.root.after.call_args.args[1]
        self.app._restart_self_when_ready()
        self.launch.assert_not_called()
        callback()
        self.app._do_schedule_start.assert_called_once()
        self.app._task_queue = Mock(pending=[9])
        self.app._restart_self_when_ready()
        self.launch.assert_not_called()
        self.app._task_queue.pending = []
        self.item["schedule_enabled"] = False
        self.app._restart_self_when_ready()
        self.launch.assert_not_called()
        self.assertFalse(self.app._restart_pending)

    def test_launch_failure_keeps_old_app_and_restores_once(self):
        self.launch.side_effect = OSError("blocked")
        self.app._check_schedules()
        self.app._restart_self_when_ready()
        self.app.root.quit.assert_not_called()
        self.assertTrue(main.load_config()[0]["schedule_enabled"])
        self.assertFalse(self.app._restart_pending)
        self.assertEqual(main.load_history()[1][-1]["status"], "failed")
        self.assertFalse(list(self.base.glob(".wbsm-update-*")))
        self.app._check_schedules()
        self.launch.assert_called_once()

    def test_restart_preserves_external_edits_even_for_once_schedule(self):
        self.assertTrue(self.app._save_config())
        self.app._check_schedules()
        self.assertTrue(main.save_config([self.item, dict(self.item, id=2, name="API edit")]))
        self.app._config_mtime = main.CONFIG_PATH.stat().st_mtime - 3
        before = main.CONFIG_PATH.read_bytes()
        self.app._restart_self_when_ready()
        self.launch.assert_not_called()
        self.assertTrue(self.item["schedule_enabled"])
        self.assertEqual(main.CONFIG_PATH.read_bytes(), before)
        self.assertFalse(self.app._restart_pending)

    def test_reload_preserves_owned_process_for_unchanged_task_only(self):
        self.item.update(script_type="exe", path="old.exe")
        owner = Mock()
        self.item.update(pid=320, _startup_owned_process=owner)
        for path, same in ((self.item["path"], True), ("new.exe", False)):
            self.assertTrue(main.save_config([dict(main.config_item_to_save(self.item), path=path)]))
            self.app._config_mtime = -1
            self.app._config_reload_cooldown = 0
            self.app._check_config_changed()
            self.assertEqual(self.app.items[0]["path"], path)
            self.assertIs(self.app.items[0].get("_startup_owned_process"), owner if same else None)

    def test_non_schedule_paths_do_not_restart(self):
        self.app._confirm_batch_action = Mock(return_value=True)
        self.app._on_start_all()
        self.app._start_single_script(self.item, "startup")
        self.app._start_single_script(self.item, "chain")
        self.app._update_busy = True
        self.app._check_schedules()
        self.app.root.after_idle.assert_not_called()
        self.launch.assert_not_called()
