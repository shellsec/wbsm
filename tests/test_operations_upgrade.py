import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ai_operations as ops
import main
import runtime_checks as checks
import WindowsBatchScriptManager_api_server as api


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "ai_operations.sqlite3"
        self.task = {"id": 2, "script_type": "python", "path": str(self.root/"run.py"),
                     "name": "local", "work_dir": str(self.root), "interpreter": sys.executable}
        Path(self.task["path"]).write_text("print(42)")
        self.target = self.root/main.API_SERVER_SCRIPT_NAME
        self.bundle = self.root/"bundle"/self.target.name
        self.bundle.parent.mkdir()
        self.bundle.write_bytes(b"print(2)")
        self.old = b"print(1)"
        self.target.write_bytes(self.old)
        self.stop = Mock()
        self.launch = Mock()
        self.health = Mock(return_value=True)

    def sync(self, running=True):
        with patch.dict(checks.RELEASES, {checks.digest(self.old): "test"}):
            return checks.synchronize(self.target, self.bundle, main.restore_bundled_api_server_script,
                                      running=running, stop=self.stop, launch=self.launch, healthy=self.health)

    def test_sync_original_and_backup(self):
        result = self.sync()
        self.assertEqual(result["status"], "updated")
        self.assertEqual((self.root/result["backup"]).read_bytes(), self.old)
        self.assertEqual(self.target.read_bytes(), self.bundle.read_bytes())
        self.assertEqual(self.sync()["status"], "current")
        self.stop.assert_called_once()
        self.launch.assert_called_once()

    def test_stopped_stays_stopped(self):
        self.assertEqual(self.sync(False)["status"], "updated")
        self.stop.assert_not_called()
        self.launch.assert_not_called()

    def managed_sync(self, scope, settings, args):
        proc = Mock()
        proc.cmdline.return_value = [sys.executable, str(self.target), *args]
        core = SimpleNamespace(
            CONFIG_PATH=self.root / "config.json", API_SERVER_SCRIPT_NAME=self.target.name,
            sys=SimpleNamespace(_MEIPASS=str(self.bundle.parent)), HAS_PSUTIL=True,
            psutil=SimpleNamespace(Process=Mock(return_value=proc)),
            API_BIND_HOSTS=main.API_BIND_HOSTS, api_server_launch_args=main.api_server_launch_args,
            find_api_server_pids=Mock(side_effect=[[42], [42], []]),
            read_api_server_launch_settings=Mock(return_value=settings),
            stop_api_server_processes=self.stop, start_api_server=self.launch,
            restore_bundled_api_server_script=main.restore_bundled_api_server_script,
        )
        with patch.dict(checks.RELEASES, {checks.digest(self.old): "test"}), \
                patch.object(checks, "check_started", self.health):
            return checks.update_api(core, None, scope)

    def test_managed_launch_options_round_trip_through_sync(self):
        for scope, enabled, confirmed in (("local", True, False), ("local", False, False),
                                          ("network", True, False), ("network", True, True)):
            with self.subTest(scope=scope, enabled=enabled, confirmed=confirmed):
                self.target.write_bytes(self.old)
                self.stop.reset_mock()
                self.launch.reset_mock()
                settings = dict(port=8765, auth_enabled=enabled, default_key_confirmed=confirmed,
                                api_key="change-me-in-production" if confirmed else "custom-test-api-key")
                with patch.object(main, "get_api_server_script_path", return_value=str(self.target)), \
                        patch.object(main, "read_api_server_launch_settings", return_value=settings), \
                        patch.object(main, "start_script") as launch:
                    main.start_api_server(scope)
                args = launch.call_args.kwargs["extra_args"].split()
                result = self.managed_sync(scope, settings, args)
                self.assertEqual(result["status"], "updated")
                self.assertEqual((self.root / result["backup"]).read_bytes(), self.old)
                self.stop.assert_called_once()
                self.launch.assert_called_once_with(scope)

    def test_custom_options_and_pending_settings_do_not_interrupt_api(self):
        network = ["--docs", "--host", "0.0.0.0"]
        normal = dict(port=8765, auth_enabled=True, api_key="custom-test-api-key")
        for settings, args in (
            (normal, ["--port", "9876", *network]),
            (normal, ["--api-key", "private", *network]),
            (normal, [*network, "--allow-default-key"]),
            (normal, ["--docs", "--host", "127.0.0.1"]),
            (normal, [*network, "--no-auth"]),
            (dict(normal, api_key="change-me-in-production"), [*network, "--allow-default-key"]),
            (dict(normal, api_key="invalid key with spaces"), network),
            (dict(normal, auth_enabled=False), network),
        ):
            result = self.managed_sync("network", settings, args)
            self.assertEqual(result["status"], "deferred")
            self.assertNotIn("private", str(result))
            self.assertEqual(self.target.read_bytes(), self.old)
        self.stop.assert_not_called()
        self.launch.assert_not_called()

    def test_deferred_startup_is_nonblocking_and_manual_sync_explains_next_step(self):
        app = Mock()
        app._sync_busy = False
        app._api_config = {"access_scope": "network"}
        app._task_text.side_effect = lambda zh, en: zh
        app.root.after.side_effect = lambda delay, callback: callback()
        with patch.object(checks, "update_api", return_value={"status": "deferred", "reason": "arguments"}), \
                patch.object(main.threading, "Thread") as thread, \
                patch.object(main.messagebox, "showwarning") as warning, \
                patch.object(main.messagebox, "showinfo") as info:
            thread.side_effect = lambda target, daemon: SimpleNamespace(start=target)
            main.BatchManagerApp._sync_api_component(app, app._launch_api_after_sync)
            app._launch_api_after_sync.assert_not_called()
            self.assertIn("继续运行", app.status_var.set.call_args.args[0])
            self.assertFalse(app._sync_busy)
            info.assert_not_called()
            main.BatchManagerApp._sync_api_component(app)
            info.assert_called_once()
            self.assertIn("检测运行环境", info.call_args.args[1])
            warning.assert_not_called()

    def test_unknown_preserved(self):
        self.target.write_bytes(b"custom")
        self.assertEqual(self.sync()["status"], "custom")
        self.assertEqual(self.target.read_bytes(), b"custom")
        self.stop.assert_not_called()

    def test_missing_installed_once(self):
        self.target.unlink()
        with patch.object(main.sys, "_MEIPASS", str(self.bundle.parent), create=True), patch.object(
                main, "get_app_path", return_value=str(self.root/"wbsm.exe")):
            self.assertEqual(Path(main.ensure_api_server_script_path()), self.target)
            self.assertEqual(self.target.read_bytes(), self.bundle.read_bytes())

    def test_failed_health_restores_previous(self):
        self.health.side_effect = [False, True]
        with self.assertRaises(RuntimeError):
            self.sync()
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.target.read_bytes(), self.old)

    def request(self):
        receipt, _ = ops.reserve_operation(self.db, actor="test", action="restart", target="2",
                                           request_key="one", parameters=self.task)
        ident = receipt["operationId"]
        ops.transition_operation(self.db, ident, actor="test", event="request_approval", expires_at=time.time()+60)
        return ident

    def test_changed_file_does_not_stop_process(self):
        ident = self.request()
        ops.transition_operation(self.db, ident, actor="reviewer", event="approve", parameters=self.task, note="checked")
        Path(self.task["path"]).write_text("print(43)")
        probe = Mock()
        with self.assertRaises(ops.OperationConflict):
            main.execute_approved_task_operation(self.db, ident, self.task, probe, Mock())
        probe.assert_not_called()
        with patch.object(main, "CONFIG_PATH", self.root/"tasks.json"), patch.object(
                main, "load_cli_task_items", return_value=[self.task]):
            self.assertEqual(main.cli_main(["--execute-approved-task-operation", ident]), 1)
        receipt = ops.read_operation(self.db, ident)
        self.assertEqual(receipt["status"], "invalidated")
        self.assertEqual(receipt["events"][1]["note"], "checked")

    def test_review_note_tampering(self):
        ident = self.request()
        ops.transition_operation(self.db, ident, actor="other", event="reject", note="deny")
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE operation_notes SET note='modified' WHERE note='deny'")
        with self.assertRaises(ops.OperationConflict):
            ops.read_operation(self.db, ident)

    def test_index_filters_and_visibility(self):
        self.request()
        history = {3:[{"start_time": 123, "trigger":"manual", "status":"success"}]}
        self.assertEqual(ops.run_index(self.db, history, actor="else")["total"], 1)
        self.assertEqual(ops.run_index(self.db, history, actor="test", limit=1)["total"], 2)
        self.assertEqual(ops.run_index(self.db, history, status="pending_approval")["total"], 1)
        row = ops.run_index(self.db, history, trigger="manual", until=124, task_id=3)["items"][0]
        self.assertIsNone(row["run_id"])
        with self.assertRaises(ValueError):
            ops.run_index(self.db, history, offset=-1)

    def test_mcp_validation(self):
        with patch.object(api, "run_cli") as cli, patch.object(api, "API_KEY", "custom-local-test-key"):
            for arguments in ({"actor":"other"}, {"limit":201}, {"since":100, "until":50}, {"task_id":True}):
                self.assertTrue(api.execute_mcp_tool("list_task_runs", arguments)[1])
            with patch.object(api, "DISABLE_AUTH", True):
                self.assertTrue(api.execute_mcp_tool("get_capabilities", {})[1])
            cli.assert_not_called()

    def test_mcp_real_cli(self):
        with patch.object(api, "API_KEY", "custom-local-test-key"), patch.object(api, "DISABLE_AUTH", False):
            text, error = api.execute_mcp_tool("get_capabilities", {})
            self.assertFalse(error, text)
            self.assertIn("executionAccount", json.loads(text))
            self.assertNotIn(api.API_KEY, text)
