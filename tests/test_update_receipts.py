"""Remote program update queue, GUI handoff and version verification."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import os
import sqlite3
import unittest

import main
import ops_fleet as fleet
import program_update as updater
import update_receipts as receipts


class UpdateReceipts(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.exe = Path(tmp.name) / "wbsm.exe"
        self.exe.touch()

    def receipt(self, ident):
        db = sqlite3.connect(receipts.database(self.exe))
        try:
            return db.execute("SELECT state, target, error FROM updates WHERE id=?", (ident,)).fetchone()
        finally:
            db.close()

    def test_missing_and_stale_manager(self):
        with patch.object(updater, "installed_executable", return_value=self.exe):
            with self.assertRaisesRegex(RuntimeError, "No running"):
                updater.request_update(self.exe, "1.0.0", "latest")
            self.assertTrue(receipts.register(self.exe, "1.0.0"))
            # The PID is real, but our Python process does not run this executable.
            self.assertFalse(receipts.available(self.exe, "1.0.0"))
            with self.assertRaises(RuntimeError):
                updater.request_update(self.exe, "1.0.0", "latest")
            with patch.object(receipts, "_alive", return_value=True):
                self.assertTrue(receipts.available(self.exe, "1.0.0"))
                self.assertFalse(receipts.available(self.exe, "0.9.9"))
                with self.assertRaises(RuntimeError):
                    updater.request_update(self.exe, "0.9.9", "latest")
                job = updater.request_update(self.exe, "1.0.0", "latest")
                self.assertEqual(updater.take_update_request(self.exe, "1.0.0", with_id=True), (job, "latest"))

    def test_serialized_and_consumed_only_once(self):
        def push(_):
            try:
                return "new", receipts.enqueue(self.exe, "1.0.0", "latest", require_manager=False)
            except FileExistsError as exc:
                return "pending", str(exc)
        with ThreadPoolExecutor(max_workers=5) as pool:
            replies = list(pool.map(push, range(10)))
        self.assertEqual(sum(s == "new" for s, _ in replies), 1)
        self.assertEqual(len({i for _, i in replies}), 1)
        job = replies[0][1]
        self.assertEqual(receipts.claim(self.exe, "1.0.0"), (job, "latest"))
        self.assertIsNone(receipts.claim(self.exe, "1.0.0"))
        self.assertEqual(push(1), ("pending", job))
        receipts.record(self.exe, job, "current")
        self.assertEqual(push(2)[0], "new")

    def test_expiry_and_restart_attestation(self):
        with patch.object(receipts.time, "time", return_value=100):
            old = receipts.enqueue(self.exe, "1.0.0", "latest", require_manager=False)
        self.assertIsNone(receipts.claim(self.exe, "1.0.0"))
        self.assertEqual(self.receipt(old), ("failed", None, "queue_expired"))
        for version, match, state in (("1.0.0", True, "failed"), ("1.0.1", False, "failed"),
                                      ("1.0.1", True, "succeeded")):
            job = receipts.enqueue(self.exe, "1.0.0", "latest", require_manager=False)
            receipts.claim(self.exe, "1.0.0")
            receipts.record(self.exe, job, "downloading", target="1.0.1")
            receipts.record(self.exe, job, "installing")
            receipts.register(self.exe, version, job if match else "a"*32)
            self.assertEqual(self.receipt(job)[0], state)
            receipts.record(self.exe, job, "failed", error="late_event")
            self.assertEqual(self.receipt(job)[0], state)

    def test_remote_wait_then_failed_save_requires_no_desktop_prompt(self):
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app._current_language = "zh-CN"
        app._lang = main.LANGUAGES["zh-CN"]
        app._append_disk_cleanup_log = app.status_var = app.root = Mock()
        app._update_executable = Mock(return_value=self.exe)
        app._save_config = Mock(return_value=False)
        app._sync_busy = True
        app._quit_for_restart = Mock()
        job = receipts.enqueue(self.exe, main.__version__, "latest", require_manager=False)
        receipts.claim(self.exe, main.__version__)
        app._api_update_id = job
        staged = self.exe.parent / ".wbsm-update-test.exe"
        staged.touch()
        with patch.object(main.messagebox, "showerror") as popup, patch.object(updater, "launch_installer") as install:
            app._install_program_update(self.exe, staged)
            self.assertEqual(self.receipt(job)[0], "waiting")
            app._sync_busy = False
            app.root.after.call_args.args[1]()
            self.assertEqual(self.receipt(job), ("failed", None, "install_failed"))
            self.assertFalse(staged.exists())
            popup.assert_not_called()
            install.assert_not_called()
            app._quit_for_restart.assert_not_called()

    def test_controller_correlates_and_confirms_executable(self):
        ident = "e"*32
        finished = dict(operation_id=ident, state="succeeded", current_version="2", target_version="2")
        with patch.object(fleet, "request", side_effect=[
                dict(current_version="1", available_version="2", can_request_install=True),
                dict(status="queued", operation_id=ident),
                dict(operation_id=ident, state="waiting"), finished, dict(wbsmVersion="1"),
                finished, dict(wbsmVersion="2"),
                dict(operation_id=ident, state="failed", error="download_failed"),
                dict(operation_id="a"*32, state="succeeded")]) as send:
            state, detail = fleet.operate({}, "upgrade", "batch")
            self.assertEqual((state, detail["operation_id"]), ("queued", ident))
            for expected in ("waiting", "unconfirmed", "verified", "failed"):
                self.assertEqual(fleet.operate({}, "upgrade", "batch", detail)[0], expected)
            with self.assertRaisesRegex(ValueError, "does not match"):
                fleet.operate({}, "upgrade", "batch", detail)
            self.assertEqual(sum(len(c.args) == 3 for c in send.call_args_list), 1)

    def test_dedicated_upgrade_credential_without_primary_in_controller(self):
        node = {"credential": "NODE", "endpoint": "http://127.0.0.1:8888"}
        with patch.dict(os.environ, {"NODE_UPGRADE": "test-only"}, clear=True), \
                patch.object(fleet.http.client, "HTTPConnection") as connect:
            conn = connect.return_value
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = b'{"wbsmVersion":"2"}'
            fleet.request(node, "/program/update")
            self.assertEqual(conn.request.call_args.args[3]["X-API-Key"], "test-only")
            self.assertEqual(fleet.operate(node, "upgrade", "batch", {"requested": "2"})[0], "verified")
            with self.assertRaisesRegex(ValueError, "Missing environment"):
                fleet.request(node, "/task-operations", {})

    def test_poll_resumes_after_disconnection_and_legacy_api_without_new_write(self):
        ident = "7"*32
        detail = {"operation_id": ident, "requested": "2"}
        with patch.object(fleet, "request", side_effect=[
                ConnectionResetError(), ValueError("HTTP 404"), dict(wbsmVersion="2")]) as send:
            state, pending = fleet.operate({}, "upgrade", "batch", detail)
            self.assertEqual((state, pending["operation_id"]), ("unconfirmed", ident))
            state, result = fleet.operate({}, "upgrade", "batch", pending)
            self.assertEqual(state, "verified")
            self.assertNotIn("error", result)
            self.assertTrue(all(len(c.args) == 2 for c in send.call_args_list))
