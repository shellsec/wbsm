import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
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
