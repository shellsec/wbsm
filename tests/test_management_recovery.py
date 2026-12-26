"""Supervise a private fixture without real accounts, SSH, GUI or live pipes."""
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cua_session
import desktop_health
import management_service as service
import management_ui as ui


class ListenerRecoveryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.core = SimpleNamespace(CONFIG_PATH=root / "tasks.json")
        self.policy = dict(sid="S-1-5-42", account="fixture", sshWindowRevision="revision-a")
        self.info = dict(enabled=True, account="fixture")
        self.store = service.Enrollment(root, root)
        self.saved = self.store.save(self.policy)
        self.clock = time.monotonic()
        self.sid = Mock(return_value=self.policy["sid"])
        self.create_pipe = Mock(return_value=123)
        self.kernel = Mock()
        # ConnectNamedPipe normally polls for a local client every 50 ms.
        self.kernel.ConnectNamedPipe.return_value = True
        self.ops = []
        operations = ui.Operations

        def fixture_ops(*args, **kw):
            ops = operations(*args, **kw)
            ops.close = Mock()
            ops.run = Mock()
            self.ops.append(ops)
            return ops

        for module, attr, value in [
            (ui, "Operations", fixture_ops),
            (ui, "time", SimpleNamespace(monotonic=lambda: self.clock)),
            (ui.ra, "_load_connection_info", Mock(return_value=self.info)),
            (cua_session, "account_sid", self.sid),
            (cua_session, "identity", lambda: ("S-1-5-43", False)),
            (cua_session, "grant_revision", lambda: "revision-a"),
            (cua_session, "create_pipe", self.create_pipe),
            (cua_session, "kernel", self.kernel),
        ]:
            change = patch.object(module, attr, value)
            change.start()
            self.addCleanup(change.stop)

    def start(self):
        self.mgr = ui.Management(self.core, lambda: False, data=self.core.CONFIG_PATH.parent)
        self.addCleanup(self.mgr.close)
        return self.mgr

    def failed(self, cause):
        actor = self.mgr.service
        actor.thread.join(3)
        self.assertFalse(actor.thread.is_alive())
        self.assertEqual(self.mgr.listener_health()["listenerReason"], cause)
        self.assertFalse(self.mgr.active())

    def advance(self, delay):
        self.mgr.supervise()
        self.clock += delay
        self.mgr.supervise()

    def check_window(self, state, granted):
        account = self.policy["account"]
        self.assertEqual(self.mgr.ssh_window_state(account), state)
        report = desktop_health._decode(desktop_health._frame(self.mgr))
        self.assertEqual(report["windowGrant"], state)
        management = self.mgr.handoff(account)
        self.assertEqual(management["sshWindowState"], state)
        self.assertIs(management["sshWindowGranted"], granted)
        with patch.object(ui.ra, "_browser_handoff", return_value={"status": "not-ready"}), \
                patch.object(cua_session, "session_inventory", return_value={"remote": "requires-local-share"}), \
                patch.object(ui.ra.desktop_mcp, "is_ready", return_value=False):
            info = ui.ra._connection_handoff(dict(self.info, host="QA"), service_status="Running",
                                             management=management)
        for command in ("--cua-status", "--pause-wbsm-screenshot", "--resume-wbsm-screenshot",
                        "--wbsm-screenshot main.png"):
            self.assertEqual(command in info["aiInstructions"], granted, command)
        self.assertEqual("当前已暂停" in info["aiInstructions"], state == "paused")
        self.assertEqual("公钥已变更" in info["aiInstructions"], state == "keys-changed")

    def test_pausing_preserves_the_saved_grant_for_the_enrolled_account_only(self):
        manager = self.start()
        self.assertTrue(manager.service.ready.wait(3))
        self.check_window("saved", True)
        manager.service.window_paused = True
        self.check_window("paused", True)
        self.assertEqual(manager.ssh_window_state("other"), "not-granted")
        self.assertIsNone(manager.handoff("other"))
        manager.service.window_paused = False
        self.check_window("saved", True)
        self.assertEqual(self.store.read(), self.saved)

    def test_key_changes_and_revocation_take_precedence_over_pause(self):
        manager = self.start()
        self.assertTrue(manager.service.ready.wait(3))
        manager.service.window_paused = True
        with patch.object(cua_session, "grant_revision", return_value="revision-b"):
            self.check_window("keys-changed", False)
        manager.configure(dict(self.policy, sshWindowRevision=None, wbsmWindow=True))
        self.assertTrue(manager.service.ready.wait(3))
        manager.service.window_paused = True
        self.check_window("not-granted", False)
        self.assertTrue(manager.handoff("fixture")["wbsmWindowGranted"])
        manager.disable()
        self.assertIsNone(manager.handoff("fixture"))
        self.assertEqual(desktop_health._decode(desktop_health._frame(manager))["windowGrant"], "not-configured")

    def test_recovery_check_is_off_ui_thread_and_never_duplicates_the_worker(self):
        self.create_pipe.side_effect = [PermissionError("private path"), 456]
        manager = self.start()
        self.failed("pipe-unavailable")
        self.assertNotIn("private", json.dumps(manager.listener_health()))
        entered, release = threading.Event(), threading.Event()

        def identity(_):
            entered.set()
            self.assertTrue(release.wait(3))
            return self.policy["sid"]

        self.sid.side_effect = identity
        try:
            self.advance(.5)
            self.assertEqual(self.create_pipe.call_count, 1)
            self.advance(.5)
            self.assertTrue(entered.wait(2))
            self.assertEqual(manager.listener_health()["listenerState"], "starting")
            self.advance(20)
            self.assertEqual(len(self.ops), 2)
        finally:
            release.set()
        self.assertTrue(manager.service.ready.wait(3))
        self.assertTrue(manager.active())
        self.assertEqual(self.store.read(), self.saved)
        self.assertTrue(manager.ssh_window_granted("fixture"))
        self.assertEqual(manager.listener_health()["listenerRetries"], 1)
        self.ops[0].close.assert_called_once()
        self.ops[1].close.assert_not_called()
        self.advance(75)
        self.assertEqual(manager.listener_health()["listenerRetries"], 0)
        manager.close()
        self.ops[1].close.assert_called_once()

    def test_external_revocation_during_backoff_never_opens_another_pipe(self):
        self.create_pipe.side_effect = OSError("busy")
        manager = self.start()
        self.failed("pipe-unavailable")
        manager.supervise()
        self.store.clear()
        self.advance(20)
        self.failed("authorization-changed")
        self.assertEqual(manager.listener_health()["listenerState"], "failed")
        self.advance(120)
        self.assertEqual(self.create_pipe.call_count, 1)
        self.assertFalse(self.store.file.exists())

    def test_changed_account_sid_never_starts_a_listener(self):
        self.sid.return_value = "S-1-5-99"
        manager = self.start()
        self.failed("authorization-changed")
        self.advance(100)
        self.create_pipe.assert_not_called()
        self.assertEqual(manager.listener_health()["listenerState"], "failed")

    def test_missing_enrollment_and_explicit_shutdown_do_not_schedule_recovery(self):
        self.store.clear()
        manager = self.start()
        self.advance(50)
        self.assertEqual(manager.listener_health()["listenerState"], "off")
        self.create_pipe.assert_not_called()
        self.create_pipe.side_effect = OSError("busy")
        manager.configure(self.policy)
        self.failed("pipe-unavailable")
        manager.supervise()
        manager.disable()
        self.advance(100)
        self.assertFalse(self.store.file.exists())
        self.assertEqual(self.create_pipe.call_count, 1)
        manager.configure(self.policy)
        self.failed("pipe-unavailable")
        manager.supervise()
        manager.close()
        self.advance(100)
        self.assertEqual(manager.listener_health()["listenerState"], "stopped")
        self.assertEqual(self.create_pipe.call_count, 2)

    def test_bounded_backoff_and_audit_initialization_failure(self):
        with patch.object(service.Service, "_prepare", side_effect=sqlite3.OperationalError("locked")):
            manager = self.start()
            for i, delay in enumerate(manager._RETRY_DELAYS):
                self.failed("audit-unavailable")
                self.advance(delay - .5)
                self.assertEqual(self.create_pipe.call_count, i + 1)
                self.advance(.5)
            self.failed("audit-unavailable")
            self.advance(300)
            self.assertEqual(self.create_pipe.call_count, len(manager._RETRY_DELAYS) + 1)
            self.assertEqual(manager.listener_health()["listenerState"], "failed")

    def test_unexpected_exit_drops_ticket_and_waits_for_inflight_work(self):
        manager = self.start()
        original = manager.service
        self.assertTrue(original.ready.wait(3))
        original._ticket = ("opaque", self.clock + 30, None)
        original._frame = ("request", 0, "fixture")
        original.active = "request"
        self.kernel.ConnectNamedPipe.side_effect = OSError("unexpected")
        self.failed("operation-finishing")
        self.assertIsNone(original._ticket)
        self.assertIsNone(original._frame)
        self.advance(10)
        self.assertIs(manager.service, original)
        self.kernel.ConnectNamedPipe.side_effect = None
        original.active = None
        self.advance(1)
        self.assertIsNot(manager.service, original)
        self.assertTrue(manager.service.ready.wait(3))
        self.assertTrue(manager.active())
        self.assertIsNone(manager.service._ticket)
        for ops in self.ops:
            ops.run.assert_not_called()
        original.close()
        self.ops[0].close.assert_called_once()
        self.ops[1].close.assert_not_called()

    def test_gui_can_revoke_while_readiness_holds_exchange_lock(self):
        manager = self.start()
        original = manager.service
        self.assertTrue(original.ready.wait(3))
        locked, release, stalled = threading.Event(), threading.Event(), threading.Event()

        def pending():
            with original.lock:
                original._ticket = ("opaque", self.clock + 10, None)
                locked.set()
                if not release.wait(2):
                    stalled.set()

        other = threading.Thread(target=pending, daemon=True)
        other.start()
        try:
            self.assertTrue(locked.wait(2))
            manager.disable()
            self.assertTrue(original.stopped.is_set())
            self.assertFalse(stalled.is_set())
        finally:
            release.set()
            other.join(2)
            original.thread.join(2)
        self.assertIsNone(original._ticket)
        self.ops[0].close.assert_called_once()
