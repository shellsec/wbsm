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

    def test_owner_peer_needs_the_owner_sid_and_a_separate_session(self):
        adv, kernel = Mock(), Mock()
        session = 2

        def token_info(_, kind, value, length, returned):
            if kind == 12:
                value._obj.value = session
            return True

        def session_id(_, result):
            result._obj.value = 2
            return True

        adv.GetTokenInformation.side_effect = token_info
        kernel.ProcessIdToSessionId.side_effect = session_id
        with patch.object(cua_session, "adv", adv), patch.object(cua_session, "kernel", kernel), \
                patch.object(cua_session, "sid_text", return_value="S-1-5-43") as read:
            self.assertFalse(service._owner_peer(20, self.policy["sid"]))
            session = 0
            self.assertTrue(service._owner_peer(20, self.policy["sid"]))
            self.assertFalse(service._owner_peer(20, "S-1-5-43"))
            read.return_value = self.policy["sid"]
            self.assertFalse(service._owner_peer(20, self.policy["sid"]))
            self.assertEqual(adv.RevertToSelf.call_count, 3)
            self.assertEqual(kernel.CloseHandle.call_count, 3)

    def test_controller_approval_separates_owner_and_ssh_and_preserves_scope(self):
        self._controller_approval(via_api=False)

    def test_consent_api_requires_owner_and_applies_only_once(self):
        self._controller_approval(via_api=True)

    def _controller_approval(self, *, via_api):
        import management_client as wire
        import app_approvals
        manager = self.start()
        server = manager.service
        self.assertTrue(server.ready.wait(3))
        server.ops.main_widget = 1
        ident = "a"*32
        proof = wire.APP_REQUEST_PREFIX + b"sample.exe"
        review = b"wbsm-owner-review-v1:" + ident.encode()
        def peer(pipe, expected, *, separate_session=False):
            return ((pipe == 10 and not separate_session and expected == "S-1-5-42")
                    or (pipe == 20 and separate_session and expected == "S-1-5-43"))
        row = dict(id="b"*16, name="sample.exe", sha256="c"*64, revision="revision-a",
                   path=r"C:\fixture\sample.exe", paused=False)
        args = dict(app="sample.exe")
        with patch.object(service, "_account_peer", side_effect=peer), \
                patch.object(service, "_window_peer", side_effect=lambda pipe: pipe == 30), \
                patch.object(wire, "_window_exchange", side_effect=lambda _, data, t: server.handle(data, pipe=30)), \
                patch.object(app_approvals, "_target", return_value=(row, "Fixture title", b"binding")) as target:
            self.assertEqual(server.handle(proof, pipe=20), b"denied")
            ticket = server.handle(proof, pipe=10).decode()
            with self.assertRaises(PermissionError):
                wire.call(ticket, wire.APP_REQUEST, {"app":"other.exe"}, operation_id=ident)
            response = wire.call(ticket, wire.APP_REQUEST, args, operation_id=ident)
            self.assertEqual(response["state"], "pending")
            self.assertNotIn("appSnapshots", self.store.read())
            self.assertEqual(server.handle(review, pipe=10), b"denied")
            self.assertEqual(server.handle(review, pipe=30), b"denied")
            target.assert_not_called()
            with self.assertRaises(PermissionError):
                wire.call(ticket, wire.APP_REQUEST, args)
            with self.assertRaises(PermissionError):
                wire.call(server.key, wire.APP_REQUEST, args)
            challenge = json.loads(server.handle(review, pipe=20))["challenge"]
            approve = f"wbsm-owner-approve-v1:{ident}:{challenge}".encode()
            self.assertEqual(server.handle(approve, pipe=10), b"denied")
            self.assertNotIn("appSnapshots", self.store.read())
            if via_api:
                consent = approve.replace(b"owner-approve", b"owner-consent")
                for pipe in (10, 30):
                    self.assertEqual(server.handle(consent, pipe=pipe), b"denied")
                self.assertEqual(server.handle(consent[:-32] + b"0"*32, pipe=20), b"denied")
                token = json.loads(server.handle(consent, pipe=20))["proof"]
                self.assertRegex(token, wire.OWNER_CONSENT)
                self.assertEqual(server.handle(consent, pipe=20), b"denied")
                self.assertIn("error", json.loads(server.handle(approve, pipe=20)))
                self.assertNotIn("appSnapshots", self.store.read())
                reply = self._apply_through_api(server, token, ident)
                self.assertNotIn(token.encode(), self.store.database.read_bytes())
            else:
                reply = json.loads(server.handle(approve, pipe=20))
            self.assertEqual(reply, dict(state="approved", requestId=ident, grant=row["id"]))
            self.assertIn("error", json.loads(server.handle(approve, pipe=20)))
            self.assertEqual(manager.settings, self.store.read())
            self.assertEqual(manager.settings["key"], self.saved["key"])
            self.assertEqual(manager.settings["sshWindowRevision"], self.saved["sshWindowRevision"])
            self.assertTrue(manager.settings["appSnapshots"][0]["viaController"])
            server.ops.check_identity()
            with self.assertRaises(ValueError):
                manager.configure(self.policy, expected_apps=[])
            self.assertEqual(manager.settings, self.store.read())
            manager.close()
            manager = self.start()
            server = manager.service
            self.assertTrue(server.ready.wait(3))
            self.assertEqual(manager.settings["appSnapshots"][0]["id"], row["id"])
            revoke = b"wbsm-owner-revoke-v1:" + row["id"].encode()
            self.assertEqual(server.handle(revoke, pipe=10), b"denied")
            self.assertEqual(json.loads(server.handle(revoke, pipe=20))["state"], "revoked")
            self.assertFalse(self.store.read()["appSnapshots"])
            self.assertIn("error", json.loads(server.handle(revoke, pipe=20)))
            self.assertNotIn(b"Fixture title",self.store.database.read_bytes())
            self.assertNotIn(challenge.encode(),self.store.database.read_bytes())

    def _apply_through_api(self, server, token, ident):
        import asyncio
        import io
        import subprocess
        import management_client as wire
        import WindowsBatchScriptManager_api_server as api
        if __package__:
            from .test_api_performance import request, KEY
        else:
            from test_api_performance import request, KEY
        root = self.core.CONFIG_PATH.parent
        def worker(cmd, *, input, **options):
            out = io.StringIO()
            wire.local_worker(root, io.StringIO(input.decode()), out)
            return subprocess.CompletedProcess(cmd, 0, out.getvalue().encode())
        with patch.multiple(api, ROOT=root, MAIN_SCRIPT=root/"main.py", MAIN_EXE=root/"wbsm.exe",
                            API_KEY=KEY, DISABLE_AUTH=False), patch.object(api.subprocess, "run", side_effect=worker):
            app = api.create_app()
            def post(key, request_id=ident):
                return asyncio.run(request(app, f"/remote-access/desktop/apps/requests/{request_id}/approve",
                                           headers=[(b"x-wbsm-owner-consent", key.encode())], method="POST"))
            self.assertEqual(post(token, "c"*32)[0], 403)
            self.assertEqual(post(token[:-1]+("a" if token[-1]!="a" else "b"))[0], 403)
            with patch.object(service, "_window_peer", return_value=False):
                self.assertEqual(post(token)[0], 403)
            self.assertNotIn("appSnapshots", self.store.read())
            code, reply, _ = post(token)
            self.assertEqual(code, 200, reply)
            self.assertEqual(post(token)[0], 403)
            api._timing_queue.join()
            return reply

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
