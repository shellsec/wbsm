"""Saving auth must not start a stopped API or touch other instances or jobs."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main
import runtime_checks


class AuthRestartTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.script = str(Path(folder.name) / main.API_SERVER_SCRIPT_NAME)
        self.auth = dict(enabled=True, key="fixture-new-api-key", default_key_confirmed=False)
        self.server = Mock()
        self.server.cwd.return_value = folder.name
        self.cmd = ["python", self.script, "--docs", "--host", "127.0.0.1"]
        self.server.cmdline.return_value = self.cmd
        self.server.children.return_value = []
        self.core = SimpleNamespace(
            HAS_PSUTIL=True, API_BIND_HOSTS=main.API_BIND_HOSTS,
            api_server_launch_args=main.api_server_launch_args,
            get_api_server_script_path=lambda: self.script,
            default_python_executable=lambda: "python",
            load_api_config=lambda: {"auth": self.auth},
            read_api_server_launch_settings=lambda path: dict(
                auth_enabled=self.auth["enabled"], api_key=self.auth["key"], port=9123),
            find_api_server_pids=Mock(side_effect=[[42], [42], []]),
            psutil=SimpleNamespace(Process=Mock(return_value=self.server),
                                   wait_procs=Mock(return_value=([self.server], []))),
            start_api_server=Mock())
        check = patch.object(runtime_checks, "check_started", return_value=True)
        self.health = check.start()
        self.addCleanup(check.stop)

    def restart(self, scope="local"):
        return runtime_checks.restart_api_after_auth(self.core, None, scope, self.auth)

    def test_stopped_multiple_and_changed_processes_are_untouched(self):
        for pids, reason in (([[]], "stopped"), ([[42, 43]], "ambiguous"),
                             ([[42], []], "changed"), ([[42], [43]], "changed")):
            self.core.find_api_server_pids.side_effect = pids
            self.assertEqual(self.restart()["status"], reason)
        self.server.terminate.assert_not_called()
        self.core.start_api_server.assert_not_called()

    def test_other_directory_and_custom_arguments_stay_intact(self):
        for cmd in (["python", "elsewhere.py", *self.cmd[2:]],
                    [*self.cmd, "--port", "9999"], [*self.cmd, "--api-key", "fixture"]):
            self.core.find_api_server_pids.side_effect = [[42]]
            self.server.cmdline.return_value = cmd
            self.assertEqual(self.restart(), {"status": "custom"})
        self.server.terminate.assert_not_called()
        self.core.start_api_server.assert_not_called()

    def test_old_auth_flags_and_venv_child_are_replaced_but_task_survives(self):
        self.cmd.append("--no-auth")
        launcher_child, task = Mock(), Mock()
        launcher_child.cmdline.return_value = ["venv-python", *self.cmd[1:]]
        task.cmdline.return_value = ["python", "worker.py"]
        self.server.children.return_value = [launcher_child, task]
        result = self.restart("network")
        launcher_child.terminate.assert_called_once()
        self.server.terminate.assert_called_once()
        task.terminate.assert_not_called()
        self.core.start_api_server.assert_called_once_with("network")
        self.health.assert_called_once_with(self.core, result["process"], 9123)
        self.assertEqual(result["status"], "restarted")

    def test_unsafe_network_settings_or_incomplete_stop_never_launch(self):
        self.auth["enabled"] = False
        self.assertEqual(self.restart("network")["status"], "settings")
        self.server.terminate.assert_not_called()
        self.core.find_api_server_pids.side_effect = [[42], [42], [42]]
        self.assertEqual(self.restart()["status"], "stop-failed")
        self.core.start_api_server.assert_not_called()

    def test_failed_start_or_health_is_not_reported_as_success(self):
        self.core.start_api_server.return_value = None
        self.assertEqual(self.restart()["status"], "start-failed")
        self.core.find_api_server_pids.side_effect = [[42], [42], []]
        self.core.start_api_server.return_value = Mock()
        self.health.return_value = False
        self.assertEqual(self.restart()["status"], "unverified")

    def test_preserves_policy_on_auth_save(self):
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app._api_config = {"access_scope": "local", "call": {}}
        with patch.object(main, "load_api_config", return_value={"require_task_approval": True}):
            app._load_api_config()
        self.assertTrue(app._api_config["require_task_approval"])
