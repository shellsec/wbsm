import base64
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from main import BatchManagerApp
from program_update import launch_installer


class MaintenanceModeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = object.__new__(BatchManagerApp)
        self.app._maintenance_path = Path(directory.name) / "maintenance.json"
        self.app._maintenance_state = None
        self.app._maintenance_active = False
        self.app._maintenance_menu_index = 0
        self.app.root = Mock()
        self.app.status_var = Mock()
        self.app._settings_menu = Mock()
        self.app._task_text = lambda chinese, english: english
        self.app._init_task_features = Mock()
        self.app._refresh_remote_access_title = Mock()
        self.app._restore_restarted_tasks = Mock(return_value=False)
        self.app._should_start_minimized = Mock(return_value=False)
        self.app._update_executable = Mock(return_value=None)

    def test_armed_launch_persists_and_skips_startup_until_resumed(self):
        self.app._on_maintenance_action()
        self.assertEqual(self.app._read_maintenance_state(), "pending")
        self.assertFalse(self.app._maintenance_active)
        self.app._maintenance_state = self.app._read_maintenance_state()
        self.app._maintenance_active = True
        self.app.run()
        self.assertEqual(json.loads(self.app._maintenance_path.read_text()), {"state": "active"})
        callbacks = [call.args[1].__name__ for call in self.app.root.after.call_args_list]
        self.assertNotIn("_do_launch_on_start_items", callbacks)
        self.assertNotIn("_restart_on_start_items", callbacks)
        self.assertNotIn("_do_launch_api_on_start", callbacks)
        self.app._refresh_remote_access_title.assert_called_once_with(start_if_configured=False)
        self.assertEqual(self.app._read_maintenance_state(), "active")

        self.app._refresh_status = Mock()
        self.app._init_schedule_last_run = Mock()
        self.app._on_maintenance_action()
        self.app._init_schedule_last_run.assert_called_once()
        self.assertFalse(self.app._maintenance_active)
        self.assertIsNone(self.app._read_maintenance_state())
        self.assertEqual(len(self.app.root.after.call_args_list), len(callbacks))

    def test_cancel_pending_and_invalid_state_is_safe(self):
        self.app._on_maintenance_action()
        self.app._on_maintenance_action()
        self.assertIsNone(self.app._read_maintenance_state())
        self.app._maintenance_path.write_text("{")
        self.assertEqual(self.app._read_maintenance_state(), "active")

    def test_schedules_return_before_reading_items(self):
        self.app._maintenance_active = True
        self.app._schedule_paused = False
        self.app._refresh_paused = False
        self.app._write_schedule_debug = Mock()
        self.app._check_schedules()
        self.app._write_schedule_debug.assert_called_once()

    def test_cli_maintenance_does_not_create_a_persistent_marker(self):
        self.app._maintenance_active = True
        self.app.run()
        self.assertFalse(self.app._maintenance_path.exists())

        self.app._refresh_remote_access_title.assert_called_once_with(start_if_configured=False)
        callbacks = {call.args[1].__name__ for call in self.app.root.after.call_args_list}
        self.assertTrue(callbacks.isdisjoint({
            "_do_launch_on_start_items", "_restart_on_start_items", "_do_launch_api_on_start",
        }))
        self.app._refresh_status = Mock()
        self.app._init_schedule_last_run = Mock()
        self.app._on_maintenance_action()
        self.assertFalse(self.app._maintenance_active)
        self.assertFalse(self.app._maintenance_path.exists())

    def test_restart_handoff_skips_both_task_startup_policies(self):
        self.app._restore_restarted_tasks.return_value = True
        self.app.run()
        callbacks = {call.args[1].__name__ for call in self.app.root.after.call_args_list}
        self.assertTrue(callbacks.isdisjoint({"_do_launch_on_start_items", "_restart_on_start_items"}))
        self.assertIn("_do_launch_api_on_start", callbacks)

    def test_update_relaunch_passes_maintenance_only_when_active(self):
        launch = Mock()
        for maintenance in (False, True):
            launch_installer(launch, Path("WBSM.exe"), Path("staged.exe"), maintenance=maintenance)
            encoded = launch.call_args.args[0][-1]
            script = base64.b64decode(encoded).decode("utf-16-le")
            args = re.search(r"FromBase64String\('([^']+)'\)", script)[1]
            self.assertIs(json.loads(base64.b64decode(args))[4], maintenance)
            self.assertIn("if ($paths[4]) { $launch.ArgumentList = '-m' }", script)
