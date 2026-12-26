"""Main-window delivery with a fake clock, deferred worker and no real pipes."""
from contextlib import ExitStack
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import management_client as wire
import management_service as service


@unittest.skipUnless(os.name == "nt", "Windows desktop")
class WindowDeliveryTests(unittest.TestCase):
    def setUp(self):
        import management_actions as actions
        self.actions = actions
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.key = "wbsm-m1-" + wire.instance_id(folder) + "-" + secrets.token_urlsafe(32)
        settings = dict(key=self.key, sid="S-1-5-1", account="fixture")
        self.ops = actions.Operations(SimpleNamespace(CONFIG_PATH=folder / "tasks.json"),
                                      settings, main_widget=123)
        self.ops.check_identity = Mock()
        self.ops.validate = Mock()
        self.window = stack.enter_context(patch.object(actions.cua_session, "_main_window", return_value=42))
        self.capture = stack.enter_context(patch.object(
            self.ops._window_worker, "capture", return_value=b"A" * wire.WINDOW_PART_SIZE))
        self.native = Mock()
        stack.enter_context(patch.dict(sys.modules, wbsm_window_capture=self.native))
        self.server = service.Service(settings, folder / "history.sqlite3", self.ops)
        stack.callback(self.server.close)
        self.server._prepare()
        self.clock = stack.enter_context(patch.object(service, "time", wraps=time))
        self.clock.monotonic.return_value = 100
        # Hold callbacks so tests can cross a deadline without wall-clock sleeps.
        self.threads = stack.enter_context(patch.object(service, "threading"))
        stack.enter_context(patch.object(service, "_account_peer", return_value=True))
        stack.enter_context(patch.object(service, "_window_peer", return_value=True))
        stack.enter_context(patch.object(wire, "_window_exchange",
                                         side_effect=lambda _, data, timeout: self.server.handle(data)))

    def enqueue(self, ssh=True):
        self.credential = (self.server.handle(wire.WINDOW_ISSUE, pipe=17).decode()
                           if ssh else self.key)
        job = wire.call(self.credential, wire.WINDOW_CAPTURE)
        self.assertEqual(job["status"], 202)
        self.ident = job["operationId"]
        self.threads.Thread.return_value.start.assert_called_once_with()

    def execute(self):
        kw = self.threads.Thread.call_args.kwargs
        kw["target"](*kw["args"])
        self.assertIsNone(self.server.active)

    def part(self, offset):
        return wire.call(self.credential, wire.WINDOW_PART, dict(id=self.ident, offset=offset))

    def first_chunk(self, ssh=True):
        self.enqueue(ssh)
        self.execute()
        first = self.part(0)
        self.assertFalse(first["last"])
        self.assertEqual(len(first["data"]), wire.WINDOW_PART_SIZE)

    def assert_cleared(self, expected):
        reply = self.part(wire.WINDOW_PART_SIZE)
        self.assertEqual(reply["status"], expected)
        self.assertNotIn("data", reply)
        self.assertIsNone(self.server._frame)
        self.assertEqual(self.server._frame_deadline, 0)
        self.assertIsNone(self.server._ticket)
        self.threads.Timer.return_value.cancel.assert_called_once_with()

    def test_frame_deadline_is_enforced_even_if_timer_has_not_run(self):
        self.first_chunk(ssh=False)
        self.clock.monotonic.return_value = self.server._frame_deadline
        self.assert_cleared(409)
        self.assertEqual(self.part(wire.WINDOW_PART_SIZE)["status"], 409)

    def test_new_dialog_during_transfer_discards_remaining_chunks_and_ticket(self):
        self.first_chunk()
        self.window.side_effect = RuntimeError("wbsm-dialog-open")
        self.assert_cleared(403)
        self.window.side_effect = None
        with self.assertRaises(PermissionError):
            self.part(wire.WINDOW_PART_SIZE)

    def test_replaced_window_cannot_receive_a_previous_frame(self):
        self.first_chunk(ssh=False)
        self.window.return_value = 43
        self.assert_cleared(403)

    def test_ticket_expired_before_dispatch_never_starts_a_worker(self):
        self.enqueue()
        self.clock.monotonic.return_value = self.server._ticket[1]
        self.execute()
        self.capture.assert_not_called()
        self.native.capture_main.assert_not_called()
        self.assertEqual(self.server.results[self.ident]["status"], 403)
        self.assertIsNone(self.server._frame)

    def test_ticket_expiring_on_driver_failure_never_falls_back(self):
        self.enqueue()
        def fail(authorize):
            authorize()
            self.clock.monotonic.return_value = self.server._ticket[1]
            raise self.actions.WorkerUnavailable("driver-eof")
        self.capture.side_effect = fail
        with patch.object(self.actions.cua_runtime, "installed") as installed:
            self.execute()
            installed.assert_not_called()
        self.capture.assert_called_once()
        self.native.capture_main.assert_not_called()
        self.assertEqual(self.server.results[self.ident]["status"], 403)
        self.assertIsNone(self.server._frame)
        self.assertEqual(self.ops.window_health()["lastCapture"], "failed")

    def test_lost_ticket_discards_a_completed_frame(self):
        self.enqueue()
        def revoke(authorize):
            authorize()
            self.server._ticket = None
            return b"never deliver"
        self.capture.side_effect = revoke
        self.execute()
        self.assertEqual(self.server.results[self.ident]["status"], 403)
        self.assertIsNone(self.server._frame)
        self.assertEqual(self.ops.window_health()["lastCapture"], "failed")
        self.native.capture_main.assert_not_called()

    def test_ticket_expiring_while_rechecking_window_discards_chunk(self):
        self.enqueue()
        # Capture used half the ticket's lifetime, so the frame deadline is later.
        self.clock.monotonic.return_value += 50
        self.execute()
        self.assertFalse(self.part(0)["last"])
        self.assertLess(self.server._ticket[1], self.server._frame_deadline)
        def stall(_):
            self.clock.monotonic.return_value = self.server._ticket[1]
            return 42
        self.window.side_effect = stall
        self.assert_cleared(409)
