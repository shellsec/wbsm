import ctypes
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main
import management_client as wire
import management_service as service
import remote_cli
import WindowsBatchScriptManager_api_server as api


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = "wbsm-m1-" + wire.instance_id(self.root) + "-" + secrets.token_urlsafe(32)
        self.policy = dict(key=self.key, sid="S-1-5-1")
        self.ops = Mock()
        self.ops.status.return_value = {"account": "fixture"}
        self.ops.run.return_value = {"done": True}
        self.database = self.root / "history.sqlite3"
        self.prepare_server()

    def prepare_server(self):
        self.server = service.Service(self.policy, self.database, self.ops)
        self.server._prepare()
        self.addCleanup(self.server.close)

    def run_request(self, action="status", args=None, **options):
        data = {"nonce": secrets.token_hex(16), "id": secrets.token_hex(16),
                "action": action, "args": args or {}, "time": int(time.time()), **options}
        result = self.server.handle(wire.sign(self.key, b"request:", data))
        reply = wire.verify(self.key, b"response:", result)
        self.assertEqual(reply.pop("nonce"), data["nonce"])
        return reply

    def done(self):
        deadline = time.monotonic() + 5
        while self.server.active and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertIsNone(self.server.active)

    def ssh_ticket(self, request=wire.WINDOW_ISSUE):
        with patch.object(service, "_account_peer", return_value=True) as peer:
            ticket = self.server.handle(request, pipe=17).decode("ascii")
            peer.assert_called_once_with(17, self.policy["sid"])
        self.assertEqual(wire.WINDOW_TICKET.fullmatch(ticket)[1], wire.instance_id(self.root))
        return ticket

    def test_ssh_application_proof_is_bound_to_one_grant_and_operation(self):
        grant = "a" * 16
        args = {"grant": grant}
        self.assertRaises(PermissionError, self.run_request, wire.APP_CAPTURE, args)
        self.assertRaises(PermissionError, wire.call, self.key, wire.APP_LIST)
        with patch.object(wire, "_window_exchange", side_effect=lambda _,record,t:self.server.handle(record)), \
                patch.object(service, "_window_peer", return_value=True):
            proof = self.ssh_ticket(b"wbsm-app-v1:pause:" + grant.encode())
            for action, other in [(wire.WINDOW_CAPTURE, {}), (wire.APP_CAPTURE,args), (wire.APP_LIST,{}),
                                  (wire.APP_CONTROLS[0],{"grant":"b"*16}), (wire.APP_CONTROLS[0],dict(args,pid=9))]:
                self.assertRaises(PermissionError,wire.call,proof,action,other)
            self.assertTrue(wire.call(proof,wire.APP_CONTROLS[0],args)["changed"])
            self.assertRaises(PermissionError,wire.call,proof,wire.APP_CONTROLS[0],args)
            self.server.close()
            self.prepare_server()
            self.assertEqual(self.server.paused_apps,{grant})
            self.assertFalse(self.server.window_paused)
            with patch.object(service,"_account_peer",return_value=True):
                self.assertEqual(self.server.handle(b"wbsm-app-v1:screenshot:"+grant.encode()),b"paused")
                self.assertEqual(self.server.handle(b"wbsm-app-v1:list:"+grant.encode()),b"denied")
                self.assertEqual(self.server.handle(b"wbsm-app-v1:screenshot:-"),b"denied")
            proof = self.ssh_ticket(b"wbsm-app-v1:resume:" + grant.encode())
            self.assertTrue(wire.call(proof,wire.APP_CONTROLS[1],args)["changed"])
            self.assertFalse(self.server.paused_apps)
            self.ops.run.assert_not_called()

    def test_app_ticket_rechecks_target_on_delivery_and_never_stores_frame(self):
        grant = "a"*16
        with patch.object(wire, "_window_exchange", side_effect=lambda _,record,t:self.server.handle(record)), \
                patch.object(service, "_window_peer", return_value=True):
            proof = self.ssh_ticket(b"wbsm-app-v1:screenshot:" + grant.encode())
            self.ops.run.return_value = "private-frame"
            self.ops.check_app_delivery.side_effect = PermissionError()
            data = wire._window_image(proof,None,grant)
            self.assertEqual(data["status"],403)
            self.assertIsNone(self.server._frame)
            self.assertIsNone(self.server._ticket)
            self.ops.check_window_delivery.assert_not_called()
            self.assertNotIn(b"private-frame", self.database.read_bytes())

    def test_application_grant_checks_keys_and_local_pause(self):
        import app_snapshots as apps
        grant = "8"*16
        item = dict(id=grant, name="Demo.exe", path="Demo.exe", paused=False, revision="old")
        policy = dict(appSnapshots=[item])
        with patch.object(apps.cs,"grant_revision",return_value="old") as revision:
            self.assertEqual(apps.authorized(policy,grant),item)
            self.assertEqual(set(apps.summary(policy,set())[0]),{"app","grant","state"})
            item["paused"]=True
            self.assertRaises(PermissionError,apps.authorized,policy,grant)
            self.assertEqual(apps.summary(policy,set())[0]["state"],"local-pause")
            item["paused"]=False
            revision.return_value="new"
            self.assertRaises(PermissionError,apps.authorized,policy,grant)
            self.assertEqual(apps.summary(policy,set())[0]["state"],"keys-changed")
        for name in ("wbsm.exe","ioa.exe","cmd.exe","firefox.exe","putty.exe","1password.exe","authenticator.exe"):
            self.assertFalse(apps.safe_name(name))

    def test_ssh_window_switch_tickets_are_single_use_and_action_bound(self):
        with patch.object(wire, "_window_exchange", side_effect=lambda _, record, t: self.server.handle(record)), \
                patch.object(service, "_window_peer", return_value=True) as worker:
            for request, action in wire.WINDOW_SWITCHES.items():
                with self.subTest(action=action):
                    ticket = self.ssh_ticket(request)
                    worker.return_value = False
                    self.assertRaises(PermissionError, wire.call, ticket, action)
                    worker.return_value = True
                    for other in (wire.WINDOW_CAPTURE, wire.WINDOW_PART, *wire.WINDOW_CONTROLS):
                        if other != action:
                            self.assertRaises(PermissionError, wire.call, ticket, other)
                    self.assertRaises(PermissionError, wire.call, ticket, action, {"pid": 1})
                    self.assertRaises(PermissionError, wire.call, ticket, action, command=["ssh"])
                    ident = secrets.token_hex(16)
                    request_body = dict(key=ticket, action=action, id=ident)
                    for extra in ({"args": {"pid": 1}}, {"target": "other"}):
                        stdout = io.StringIO()
                        wire.local_worker(self.root, io.StringIO(json.dumps({**request_body, **extra})), stdout)
                        self.assertEqual(json.loads(stdout.getvalue())["status"], 400)
                    stdout = io.StringIO()
                    wire.local_worker(self.root, io.StringIO(json.dumps(request_body)), stdout)
                    self.assertEqual(json.loads(stdout.getvalue())["operationId"], ident)
                    self.assertRaises(PermissionError, wire.call, ticket, action)
        self.ops.run.assert_not_called()

    def test_listener_close_during_resume_does_not_clear_saved_pause(self):
        with patch.object(wire, "_window_exchange", side_effect=lambda _, record, t: self.server.handle(record)), \
                patch.object(service, "_window_peer", return_value=True):
            proof = self.ssh_ticket(b"wbsm-ssh-window-pause-v1")
            self.assertTrue(wire.call(proof, "desktop.wbsm.pause")["changed"])
            proof = self.ssh_ticket(b"wbsm-ssh-window-resume-v1")
            self.ops.validate.side_effect = lambda *_: self.server.close()
            self.assertEqual(wire.call(proof, "desktop.wbsm.resume")["status"], 403)
        replacement = service.Service(self.policy, self.database, self.ops)
        self.addCleanup(replacement.close)
        replacement._prepare()
        self.assertTrue(replacement.window_paused)

    def test_ssh_window_switches_reject_management_key_on_client_and_server(self):
        with patch.object(wire, "_window_exchange") as exchange, patch.object(wire, "_bridge_exchange") as bridge, \
                patch.object(service, "_window_peer", return_value=True):
            for action in wire.WINDOW_CONTROLS:
                self.assertRaises(PermissionError, wire.call, self.key, action)
                self.assertRaises(PermissionError, self.run_request, action)
            exchange.assert_not_called()
            bridge.assert_not_called()
        self.assertEqual(self.run_request("history")["operations"], [])

    def test_ssh_window_switches_require_current_grant_at_issue_and_use(self):
        with patch.object(service, "_account_peer", return_value=False) as peer:
            for request in wire.WINDOW_SWITCHES:
                self.assertEqual(self.server.handle(request, pipe=17), b"denied")
            peer.return_value = True
            self.ops.validate.side_effect = PermissionError("not granted")
            for request in wire.WINDOW_SWITCHES:
                self.assertEqual(self.server.handle(request, pipe=17), b"scope-denied")
            self.ops.validate.assert_called_with(wire.SSH_WINDOW_CAPTURE, {})
            self.assertIsNone(self.server._ticket)
            self.ops.validate.side_effect = None

        with patch.object(wire, "_window_exchange", side_effect=lambda _, record, t: self.server.handle(record)), \
                patch.object(service, "_window_peer", return_value=True):
            pause = self.ssh_ticket(b"wbsm-ssh-window-pause-v1")
            self.assertTrue(wire.call(pause, "desktop.wbsm.pause")["changed"])
            for method in (self.ops.check_identity, self.ops.validate):
                ticket = self.ssh_ticket(b"wbsm-ssh-window-resume-v1")
                method.side_effect = PermissionError("revoked")
                self.assertEqual(wire.call(ticket, "desktop.wbsm.resume")["status"], 403)
                method.side_effect = None
                self.assertRaises(PermissionError, wire.call, ticket, "desktop.wbsm.resume")
                self.assertTrue(self.server.window_paused)
        self.ops.run.assert_not_called()

    def test_ssh_window_pause_and_resume_are_persistent_and_idempotent(self):
        self.ops.window_readiness.return_value = ("ready", "connected")
        with patch.object(wire, "_window_exchange", side_effect=lambda _, record, t: self.server.handle(record)), \
                patch.object(service, "_window_peer", return_value=True), \
                patch.object(service, "_account_peer", return_value=True):
            for request, action, state, readiness in (
                    (b"wbsm-ssh-window-pause-v1", "desktop.wbsm.pause", "paused", b"paused connected"),
                    (b"wbsm-ssh-window-resume-v1", "desktop.wbsm.resume", "enabled", b"ready connected")):
                with self.subTest(action=action):
                    for changed in (True, False):
                        result = wire.call(self.ssh_ticket(request), action)
                        self.assertEqual(result["state"], state)
                        self.assertIs(result["changed"], changed)
                    self.server.close()
                    self.prepare_server()
                    self.assertEqual(self.server.handle(wire.WINDOW_CHECK, pipe=17), readiness)
                    if state == "paused":
                        self.assertEqual(self.server.handle(wire.WINDOW_ISSUE, pipe=17), b"paused")
                    else:
                        self.ssh_ticket()
        self.ops.run.assert_not_called()
        receipts = self.run_request("history")["operations"]
        self.assertEqual([(r["action"], r["state"]) for r in receipts],
                         [("desktop.wbsm.resume", "succeeded")] * 2 + [("desktop.wbsm.pause", "succeeded")] * 2)

    def test_cua_readiness_requires_same_grant_and_never_issues_or_replaces_a_ticket(self):
        self.assertEqual(self.server.handle(wire.WINDOW_CHECK), b"denied")
        with patch.object(service, "_account_peer", return_value=True):
            self.ops.validate.side_effect = PermissionError("scope changed")
            self.assertEqual(self.server.handle(wire.WINDOW_CHECK, pipe=17), b"scope-denied")
            self.ops.window_readiness.assert_not_called()
            self.ops.validate.side_effect = None
            self.ops.window_readiness.return_value = ("wbsm-dialog-open", "waiting")
            self.assertEqual(self.server.handle(wire.WINDOW_CHECK, pipe=17), b"wbsm-dialog-open waiting")
            self.ops.validate.assert_called_with(wire.SSH_WINDOW_CAPTURE, {})
            self.assertIsNone(self.server._ticket)
            ticket = self.ssh_ticket()
            self.assertEqual(self.server.handle(wire.WINDOW_CHECK, pipe=17), b"busy waiting")
            self.assertEqual(self.server._ticket[0], ticket)
            self.ops.window_readiness.return_value = ("private-path", "connected")
            self.assertEqual(self.server.handle(wire.WINDOW_CHECK, pipe=17), b"unavailable off")

    def test_ssh_ticket_requires_enrolled_pipe_peer_and_current_scope(self):
        self.assertEqual(self.server.handle(wire.WINDOW_ISSUE), b"denied")
        with patch.object(service, "_account_peer", return_value=False):
            self.assertEqual(self.server.handle(wire.WINDOW_ISSUE, pipe=17), b"denied")
        self.ops.check_identity.assert_not_called()
        with patch.object(service, "_account_peer", return_value=True):
            for method in (self.ops.check_identity, self.ops.validate):
                method.side_effect = PermissionError("revoked")
                self.assertEqual(self.server.handle(wire.WINDOW_ISSUE, pipe=17), b"scope-denied")
                self.assertIsNone(self.server._ticket)
                method.side_effect = None
            self.ops.validate.assert_called_once_with(wire.SSH_WINDOW_CAPTURE, {})
            self.ssh_ticket()
            self.assertEqual(self.server.handle(wire.WINDOW_ISSUE, pipe=17), b"busy")
            self.server.close()
            self.assertIsNone(self.server._ticket)
            self.assertEqual(self.server.handle(wire.WINDOW_ISSUE, pipe=17), b"denied")
        self.ops.run.assert_not_called()

    def test_ssh_ticket_is_instance_bound_and_never_a_management_credential(self):
        ticket = self.ssh_ticket()
        with patch.object(wire, "_window_exchange") as exchange, patch.object(wire, "_bridge_exchange") as bridge:
            for root, action, args, status in (
                    (self.root / "other", wire.WINDOW_CAPTURE, {}, 403),
                    (self.root, "status", {}, 403),
                    (self.root, wire.WINDOW_PART, {}, 403),
                    (self.root, wire.WINDOW_CAPTURE, {"pid": 1}, 400)):
                stdin = io.StringIO(json.dumps(dict(key=ticket, action=action, args=args)))
                stdout = io.StringIO()
                wire.local_worker(root, stdin, stdout)
                self.assertEqual(json.loads(stdout.getvalue())["status"], status)
            self.assertRaises(PermissionError, wire.call, ticket, "status")
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_CAPTURE, command=["ssh"])
            exchange.assert_not_called()
            bridge.assert_not_called()
        with patch.object(service, "_window_peer", return_value=True):
            self.assertRaises(PermissionError, self.run_request, wire.SSH_WINDOW_CAPTURE)
            for action, args in (("status", {}), ("api.start", {}), (wire.SSH_WINDOW_CAPTURE, {}),
                                 ("desktop.wbsm.pause", {}), ("desktop.wbsm.resume", {}),
                                 (wire.WINDOW_CAPTURE, {"target": 1}), (wire.WINDOW_PART, {"id": "a"*32})):
                data = dict(action=action, args=args, id="b"*32, nonce=secrets.token_hex(16), time=int(time.time()))
                record = wire.sign(ticket, b"request:", data)
                self.assertRaises(PermissionError, self.server.handle, wire.WINDOW_PREFIX + record)
                self.assertRaises(PermissionError, self.server.handle, record)
        self.ops.run.assert_not_called()
        self.ops.status.assert_not_called()

    def test_ssh_ticket_expires_and_cannot_authorize_a_later_request(self):
        with patch.object(service, "time", wraps=time) as clock, patch.object(service, "_window_peer", return_value=True), \
                patch.object(wire, "_window_exchange", side_effect=lambda _, record, t: self.server.handle(record)):
            clock.monotonic.return_value = 10
            ticket = self.ssh_ticket()
            clock.monotonic.return_value = 41
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_CAPTURE)
            self.assertNotEqual(ticket, self.ssh_ticket())
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_CAPTURE)
        self.ops.run.assert_not_called()

    def test_ssh_ticket_allows_only_one_worker_capture_and_its_own_chunks(self):
        ticket = self.ssh_ticket()
        self.ops.run.return_value = "A" * wire.WINDOW_PART_SIZE + "private-frame"
        with patch.object(wire, "_window_exchange", side_effect=lambda _, record, t: self.server.handle(record)), \
                patch.object(service, "_window_peer", return_value=False) as worker:
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_CAPTURE)
            self.ops.run.assert_not_called()
            worker.return_value = True
            ident = wire.call(ticket, wire.WINDOW_CAPTURE)["operationId"]
            self.done()
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_CAPTURE)
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_PART, dict(id="f"*32, offset=0))
            args = dict(id=ident, offset=0)
            self.assertEqual(self.run_request(wire.WINDOW_PART, args)["status"], 404)
            worker.return_value = False
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_PART, args)
            worker.return_value = True
            self.assertFalse(wire.call(ticket, wire.WINDOW_PART, args)["last"])
            args["offset"] = wire.WINDOW_PART_SIZE
            self.assertEqual(wire.call(ticket, wire.WINDOW_PART, args)["data"], "private-frame")
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_PART, args)
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_CAPTURE)
        self.ops.run.assert_called_once()
        self.assertIsNone(self.server._frame)
        self.assertIsNone(self.server._ticket)
        receipt, = self.run_request("history")["operations"]
        self.assertEqual((receipt["operationId"], receipt["action"], receipt["state"]),
                         (ident, wire.SSH_WINDOW_CAPTURE, "succeeded"))
        detail = self.run_request("operation", {"id": ident})
        for secret in (ticket, "private-frame"):
            self.assertNotIn(secret, json.dumps(detail))
            self.assertNotIn(secret.encode(), self.database.read_bytes())

    def test_ssh_ticket_cannot_finish_a_download_after_revocation(self):
        ticket = self.ssh_ticket()
        self.ops.run.return_value = "A" * (wire.WINDOW_PART_SIZE + 1)
        with patch.object(wire, "_window_exchange", side_effect=lambda _, record, t: self.server.handle(record)), \
                patch.object(service, "_window_peer", return_value=True):
            ident = wire.call(ticket, wire.WINDOW_CAPTURE)["operationId"]
            self.done()
            self.assertFalse(wire.call(ticket, wire.WINDOW_PART, dict(id=ident, offset=0))["last"])
            self.ops.check_identity.side_effect = PermissionError("enrollment revoked")
            args = dict(id=ident, offset=wire.WINDOW_PART_SIZE)
            reply = wire.call(ticket, wire.WINDOW_PART, args)
            self.assertEqual(reply["status"], 403)
            self.assertNotIn("data", reply)
            self.assertIsNone(self.server._frame)
            self.assertIsNone(self.server._ticket)
            self.ops.check_identity.side_effect = None
            self.assertRaises(PermissionError, wire.call, ticket, wire.WINDOW_PART, args)

    def test_window_download_is_single_use_signed_chunked_and_not_archived(self):
        payload = "A" * (wire.WINDOW_PART_SIZE * 2) + "nonpublic-frame"
        ident = secrets.token_hex(16)
        self.ops.run.return_value = payload
        self.assertEqual(self.run_request(wire.WINDOW_CAPTURE)["status"], 403)
        self.assertEqual(self.run_request(wire.WINDOW_PART, {"id":ident,"offset":0})["status"], 403)
        self.ops.run.assert_not_called()
        with patch.object(service, "_window_peer", return_value=True):
            with patch.object(wire, "_window_exchange", side_effect=lambda _, record, t: self.server.handle(record)):
                result = wire._window_image(self.key, ident)
                self.assertEqual(result["data"], payload)
                self.assertIsNone(self.server._frame)
                self.assertEqual(wire._window_image(self.key, ident)["status"], 409)
            self.assertEqual(self.run_request(wire.WINDOW_PART, {"id":ident, "offset":0})["status"],409)
        self.ops.run.assert_called_once()
        self.assertNotIn("nonpublic",json.dumps(self.run_request("history")))
        self.assertNotIn("nonpublic",json.dumps(self.run_request("operation", {"id":ident})))
        self.assertNotIn(b"nonpublic",self.database.read_bytes())

    def test_window_chunks_require_the_same_scope_and_offset_until_consumed(self):
        self.ops.run.return_value = "Y" * (wire.WINDOW_PART_SIZE+100)
        with patch.object(service, "_window_peer", return_value=True):
            job = self.run_request(wire.WINDOW_CAPTURE)
            self.done()
            ident = job["operationId"]
            chunk = lambda n: self.run_request(wire.WINDOW_PART, dict(id=ident, offset=n))
            self.assertEqual(self.run_request(wire.WINDOW_CAPTURE)["status"],409)
            self.assertEqual(chunk(-1)["status"],409)
            self.assertEqual(chunk(False)["status"],400)
            self.assertFalse(chunk(0)["last"])
            self.assertEqual(chunk(0)["status"],409)
            self.ops.validate.side_effect = PermissionError("revoked")
            self.assertEqual(chunk(wire.WINDOW_PART_SIZE)["status"],403)
            self.ops.validate.side_effect = None
            self.server._expire_frame(ident)
            self.assertIsNone(self.server._frame)
            self.assertEqual(chunk(wire.WINDOW_PART_SIZE)["status"],409)

    def test_window_revocation_during_capture_drops_the_frame(self):
        entered, release = threading.Event(), threading.Event()
        def delayed(*_):
            entered.set()
            release.wait(4)
            return "private"
        self.ops.run.side_effect = delayed
        with patch.object(service, "_window_peer", return_value=True):
            ident = self.run_request(wire.WINDOW_CAPTURE)["operationId"]
            self.assertTrue(entered.wait(2))
            self.server.close()
            release.set()
            self.done()
            self.assertIsNone(self.server._frame)
            self.assertEqual(self.server.results[ident]["status"],403)

    def test_window_driver_error_is_not_exposed_in_history_or_shared_with_other_actions(self):
        self.ops.run.side_effect = RuntimeError("private driver output")
        with patch.object(service, "_window_peer", return_value=True):
            ident = self.run_request(wire.WINDOW_CAPTURE)["operationId"]
            self.done()
            reply = self.run_request(wire.WINDOW_PART, dict(id=ident,offset=0))
            self.assertEqual(reply["status"],503)
            self.assertNotIn("private",str(reply))
            self.assertIsNone(self.server._frame)

    def test_reject_wrong_key_tampered_payload_and_reflection(self):
        valid = wire.sign(self.key, b"request:", {"test": 1})
        for record in (valid[:-1] + b"!", wire.sign("different", b"request:", {}),
                       wire.sign(self.key, b"response:", {})):
            with self.assertRaises(PermissionError):
                self.server.handle(record)
        self.ops.run.assert_not_called()

    def test_unsupported_result_leaves_a_readable_failed_receipt(self):
        self.ops.run.return_value = {"process": object()}
        job = self.run_request("api.sync")
        self.done()
        result = self.run_request("operation", {"id": job["operationId"]})
        self.assertEqual(result["state"], "failed")
        self.assertIn("error", result)

    def test_timestamps_and_replays_even_after_restart(self):
        nonce = secrets.token_hex(16)
        self.assertEqual(self.run_request(nonce=nonce)["account"], "fixture")
        self.assertEqual(self.run_request(nonce=nonce)["status"], 409)
        self.server = service.Service(self.policy, self.database, self.ops)
        self.server._prepare()
        self.assertEqual(self.run_request(nonce=nonce)["status"], 409)
        for stamp in (False, 0, time.time(), int(time.time()) + 130):
            self.assertEqual(self.run_request(time=stamp)["status"], 400)

    def test_concurrent_requests_and_idempotency(self):
        proceed = threading.Event()
        self.ops.run.side_effect = lambda *args: {"done": proceed.wait(5)}
        try:
            job = self.run_request("api.start")
            ident = job["operationId"]
            self.assertEqual(job["status"], 202)
            self.assertEqual(self.run_request("api.start", id=ident)["operationId"], ident)
            self.assertEqual(self.run_request("api.stop", id=ident)["status"], 409)
            self.assertEqual(self.run_request("api.start")["status"], 409)
            self.assertEqual(self.run_request()["activeOperation"], ident)
        finally:
            proceed.set()
            self.done()
        self.assertTrue(self.run_request("operation", {"id": ident})["result"]["done"])
        self.assertEqual(self.run_request("api.start", id=ident)["state"], "succeeded")
        self.ops.run.assert_called_once()
        self.assertEqual(len(self.run_request("history")["operations"]), 1)

    def test_failure_and_restart_are_not_reported_as_success(self):
        self.ops.run.side_effect = RuntimeError("API failed verification")
        receipt = self.run_request("api.start")
        self.done()
        result = self.run_request("operation", {"id": receipt["operationId"]})
        self.assertEqual(result["state"], "failed")
        self.assertIn("verification", result["error"])
        self.assertEqual(self.run_request("operation", {"id": secrets.token_hex(16)})["status"], 404)
        self.server._prepare()
        self.server.results.clear()
        self.assertEqual(self.run_request("operation", {"id": receipt["operationId"]})["status"], 409)

    def test_revoke_desktop_while_verification_is_running(self):
        done = threading.Event()
        self.ops.account = self.ops.share.return_value.account = "wbsm-test"
        self.ops.share.return_value.close.side_effect = done.set
        self.ops.run.side_effect = lambda *_: {"revoked": done.wait(5)}
        try:
            job = self.run_request("desktop.start")
            self.assertEqual(job["status"], 202)
            self.assertEqual(self.run_request("ssh.restart")["status"],409)
            stop = self.run_request("desktop.stop")
            self.assertEqual(stop["state"],"succeeded")
            self.assertTrue(done.is_set())
            self.assertEqual(self.run_request("desktop.stop",id=stop["operationId"])["state"],"succeeded")
            self.ops.share.return_value.close.assert_called_once()
        finally:
            done.set()
        self.done()
        self.assertEqual(len(self.run_request("history")["operations"]),2)

    def test_receipts_only_store_metadata(self):
        sensitive = secrets.token_hex(20)
        self.ops.run.return_value = {"data": sensitive}
        job = self.run_request("dummy", {"arg": sensitive})
        self.done()
        self.assertEqual(self.run_request("operation", {"id": job["operationId"]})["result"]["data"], sensitive)
        self.assertNotIn(sensitive.encode(), self.database.read_bytes())
        self.assertNotIn(self.key.encode(), self.database.read_bytes())
        self.assertNotIn(sensitive, json.dumps(self.run_request("history")))

    def test_revocation_and_bad_arguments(self):
        self.ops.validate.side_effect = PermissionError("Not in the approved scope")
        result = self.run_request("ssh.port", {"port": 2022})
        self.assertEqual(result["status"], 403)
        self.assertEqual(self.run_request("history")["operations"][0]["state"], "denied")
        self.assertEqual(self.run_request("test;injection")["status"], 400)
        self.server.close()
        self.assertEqual(self.run_request()["status"], 403)
        self.ops.run.assert_not_called()

    def test_request_signature_and_argv_are_secret_free(self):
        args = {"path": "D:\\测试目录"}
        command = ["ssh", "fixture"]
        def invoke(argv, **kwargs):
            self.assertEqual(command, argv)
            self.assertNotIn(self.key.encode(), kwargs["input"])
            self.assertNotIn("WBSM_MANAGEMENT_KEY", kwargs["env"])
            for name in ("WBSM_MANAGEMENT_KEY_OFFICE", "WBSM_API_KEY", "WBSM_API_KEY_OTHER", "API_KEY"):
                self.assertNotIn(name, kwargs["env"])
            data = wire.verify(self.key, b"request:", kwargs["input"].strip().split(b" ")[1])
            self.assertEqual(data["args"], args)
            return SimpleNamespace(returncode=0, stdout=wire.sign(self.key, b"response:", {"nonce": data["nonce"]}))
        with patch.dict(os.environ, WBSM_MANAGEMENT_KEY=self.key, WBSM_MANAGEMENT_KEY_OFFICE="owner",
                        WBSM_API_KEY="primary", WBSM_API_KEY_OTHER="other", API_KEY="legacy"), \
                patch.object(subprocess, "run", side_effect=invoke):
            self.assertEqual(wire.call(self.key, "directory.revoke", args, command=command), {})
        with self.assertRaises(ValueError):
            wire.call(self.key, "bad", {"x": "a" * 30000}, command=command)
        with self.assertRaises(ValueError):
            wire.desktop_args("name;extra")

    def test_response_must_match_request(self):
        old = wire.sign(self.key, b"response:", {"nonce": secrets.token_hex(16)})
        with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=old)):
            with self.assertRaises(PermissionError):
                wire.call(self.key, "status", command=["ssh"])

    def test_instance_binding_and_local_worker_fail_closed(self):
        from io import StringIO
        output = StringIO()
        with patch.object(wire, "call") as call:
            wire.local_worker(self.root / "different", StringIO(json.dumps({"key": self.key, "action": "status"})), output)
            call.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["status"], 403)
        self.assertNotIn(self.key, output.getvalue())

    def test_ssh_handoff_can_include_examples_and_unicode(self):
        data = dict(enabled=True, host="TEST", hostKeyFingerprints=["key"], comment="说明")
        text = 'Example {}\n{"example":true}\n\n' + json.dumps(data, ensure_ascii=False, indent=2)
        self.assertEqual(remote_cli._read_handoff(text), data)
        for invalid in ('{}', '[]', '{"host":"bad","enabled":true}', text + ' {}'):
            with self.assertRaises(ValueError):
                remote_cli._read_handoff(invalid)

    def test_new_port_must_verify_before_saving_alias(self):
        args = SimpleNamespace(target="office", data='{"port":2600,"previousPort":22}', manage="ssh.port",
                               timeout=20, no_wait=False, request_id=secrets.token_hex(16))
        initial = {"port": 22}
        with patch.dict(os.environ, WBSM_MANAGEMENT_KEY_OFFICE=self.key), \
                patch.object(remote_cli, "command_arguments"), patch.object(remote_cli, "_save") as save, \
                patch.object(remote_cli, "_verify", side_effect=ConnectionError("SFTP verification failed")), \
                patch.object(wire, "call", return_value={"state": "succeeded"}):
            result = remote_cli._manage(args, initial)
            self.assertFalse(result["aliasPortUpdated"])
            self.assertIn("SFTP verification failed", result["error"])
            save.assert_not_called()

    def test_desktop_lookup_and_stream_allow_a_slow_banner_only_for_desktop(self):
        args = SimpleNamespace(target="office", timeout=None)
        profile = dict(host="192.0.2.1", port=2222, account="wbsm-demo", pin="a"*32)
        ready = {"result": {"remote": "waiting", "pipe": "wbsm-cua-" + "a"*32}}
        with patch.dict(os.environ, WBSM_MANAGEMENT_KEY_OFFICE=self.key), \
                patch.object(remote_cli, "_tool", return_value="ssh"), \
                patch.object(wire, "call", return_value=ready) as call, \
                patch.object(remote_cli.subprocess, "call", return_value=0) as client:
            self.assertEqual(remote_cli._desktop(args, profile), 0)
            self.assertEqual(call.call_args.kwargs["timeout"], 45)
            for cmd in (call.call_args.kwargs["command"], client.call_args.args[0]):
                self.assertIn("ConnectTimeout=30", cmd)
                self.assertIn("StrictHostKeyChecking=yes", cmd)
                self.assertIn("BatchMode=yes", cmd)
                self.assertNotIn(self.key, cmd)
            args.manage = "status"
            remote_cli._manage(args, profile)
            self.assertIn("ConnectTimeout=10", call.call_args.kwargs["command"])
            self.assertNotIn("timeout", call.call_args.kwargs)

    def test_controller_pins_alias_and_never_forwards_credentials(self):
        profile = dict(host="192.0.2.1", port=2222, account="wbsm-demo", pin="a"*32)
        args = remote_cli._endpoint("demo", profile)
        self.assertEqual(args[-2:], ["--", "wbsm-demo@192.0.2.1"])
        self.assertIn("GlobalKnownHostsFile=none", args)
        self.assertIn("UpdateHostKeys=no", args)
        for bad in (dict(account="-o"), dict(host="example.com"), dict(port=True), dict(pin="../test")):
            with self.assertRaises(ValueError):
                remote_cli._endpoint("demo", {**profile, **bad})

    def test_cua_status_is_pinned_and_accepts_no_credentials_or_arbitrary_output(self):
        args = SimpleNamespace(target="office", timeout=30)
        profile = dict(host="192.0.2.1", machine="OFFICE", port=2222, account="demo", pin="a"*32,
                       instance="b"*20)
        with patch.object(remote_cli, "_tool", return_value="ssh"), patch.object(subprocess,"run") as run:
            with self.assertRaises(PermissionError):
                remote_cli._cua_status(args, dict(profile, instance=""))
            run.assert_not_called()
            run.return_value = SimpleNamespace(returncode=0, stdout=b"ready off\r\n")
            result = remote_cli._cua_status(args, profile)
            self.assertEqual(result, dict(mainWindow="ready", applicationShare="off", apiVerified=False, captureReady=True))
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), dict(machine="OFFICE", instance="b"*20))
            self.assertIn("StrictHostKeyChecking=yes",run.call_args.args[0])
            self.assertIn("ClearAllForwardings=yes",run.call_args.args[0])
            for status in (0, 44, 47, 48, 50, 51, 255):
                run.return_value = SimpleNamespace(returncode=status, stdout=b"ready private-info")
                with self.assertRaises(ConnectionError) as cm:
                    remote_cli._cua_status(args, profile)
                self.assertNotIn("private-info",str(cm.exception))

    def test_window_controller_requires_pinned_instance_and_never_overwrites_or_logs_keys(self):
        import base64
        args = SimpleNamespace(target="office", api_port=8822, wbsm_screenshot=self.root/"main.png", timeout=90)
        profile = dict(host="192.0.2.1", machine="OFFICE", port=2222, account="demo", pin="a"*32,
                       instance=wire.key_instance(self.key))
        image = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRdemoIEND\xaeB\x60\x82"
        result = b"1"*32 + b" " + base64.b64encode(image)
        with patch.dict(os.environ,WBSM_MANAGEMENT_KEY_OFFICE=self.key,WBSM_API_KEY_OFFICE="p"*30), \
             patch.object(remote_cli,"_tool",return_value="ssh"), \
             patch.object(subprocess,"run",return_value=SimpleNamespace(returncode=0,stdout=result)) as run:
            for bad in (None, dict(profile,instance=None), dict(profile,instance="0"*20)):
                with self.assertRaises(PermissionError):
                    remote_cli._wbsm_screenshot(args,bad)
            with patch.dict(os.environ, WBSM_API_KEY_OFFICE=self.key), self.assertRaises(PermissionError):
                remote_cli._wbsm_screenshot(args, profile)
            run.assert_not_called()
            r = remote_cli._wbsm_screenshot(args,profile)
            self.assertEqual(r["operationId"], "1"*32)
            self.assertEqual(args.wbsm_screenshot.read_bytes(), image)
            opts = run.call_args.kwargs
            self.assertFalse(opts["shell"])
            self.assertNotIn("WBSM_API_KEY_OFFICE",opts["env"])
            self.assertNotIn("WBSM_MANAGEMENT_KEY_OFFICE",opts["env"])
            for key in (self.key,"p"*30):
                self.assertNotIn(key,str(run.call_args.args))
                self.assertNotIn(key,str(r))
            self.assertEqual(json.loads(opts["input"])["port"],8822)
            self.assertIn("ClearAllForwardings=yes",run.call_args.args[0])
            self.assertIn("StrictHostKeyChecking=yes",run.call_args.args[0])
            with self.assertRaises(ValueError):
                remote_cli._wbsm_screenshot(args,profile)
            run.assert_called_once()
            args.wbsm_screenshot.unlink()
            run.return_value = SimpleNamespace(returncode=45,stdout=b"http 403")
            with self.assertRaises(ConnectionError):
                remote_cli._wbsm_screenshot(args,profile)
            run.return_value = SimpleNamespace(returncode=45,stdout=b"http 503 blank-image")
            with self.assertRaisesRegex(ConnectionError, "blank-image"):
                remote_cli._wbsm_screenshot(args,profile)
            run.return_value = SimpleNamespace(returncode=45,stdout=b"http 503 private-output")
            with self.assertRaisesRegex(ConnectionError, "HTTP 503") as exc:
                remote_cli._wbsm_screenshot(args,profile)
            self.assertNotIn("private-output", str(exc.exception))
            self.assertFalse(args.wbsm_screenshot.exists())

    def test_desktop_command_activates_only_an_armed_session(self):
        args = SimpleNamespace(target="office",timeout=30)
        profile = dict(host="192.0.2.1", port=2222, account="wbsm-demo", pin="a"*32)
        actions = []
        def manage(args, _profile):
            actions.append(args.manage)
            if args.manage == "desktop.info":
                return {"result":{"remote":"armed","installed":False}}
            return {"result":{"remote":"waiting","pipe":"wbsm-cua-"+"a"*32}}
        with patch.object(remote_cli,"_manage",side_effect=manage), \
                patch.object(remote_cli,"_tool",return_value="ssh"), \
                patch.object(remote_cli.subprocess,"call",return_value=0):
            self.assertEqual(remote_cli._desktop(args,profile),0)
        self.assertEqual(actions,["desktop.info","desktop.start"])
        for state in ("requires-local-share","keys-changed","starting","startup-failed"):
            with patch.object(remote_cli,"_manage",return_value={"result":{"remote":state}}) as submit:
                self.assertRaises(PermissionError,remote_cli._desktop,args,profile)
                submit.assert_called_once()

    def test_api_does_not_let_weak_or_scoped_keys_manage_access(self):
        with patch.object(api, "API_KEY", "a" * 20), patch.object(api, "DISABLE_AUTH", False):
            self.assertFalse(api.management_available())
            marker = api._management_key.set(self.key)
            self.addCleanup(api._management_key.reset, marker)
            self.assertTrue(api.management_available())
            with patch.object(api, "API_KEY", self.key):
                self.assertFalse(api.management_available())
            with patch.object(api, "API_KEY", "change-me-in-production"):
                self.assertFalse(api.management_available())
            with patch.object(api, "DISABLE_AUTH", True):
                self.assertFalse(api.management_available())
            marker = api._principal.set({"role": "request", "actor": "user", "tasks": []})
            self.addCleanup(api._principal.reset, marker)
            self.assertFalse(api.management_available())
            self.assertFalse(api._route_allowed(api._principal.get(), "POST", "/remote-access/operations"))
            self.assertFalse(api._tool_allowed(api._principal.get(), "manage_remote_access"))

    @unittest.skipUnless(api.HAS_FASTAPI, "Optional API package")
    def test_approval_and_self_restart_are_not_bypassed_by_http(self):
        marker = api._management_key.set(self.key)
        self.addCleanup(api._management_key.reset, marker)
        with patch.object(api, "API_KEY", "a"*24), patch.object(api, "DISABLE_AUTH", False), \
                patch.object(api, "task_approval_required", return_value=True), patch.object(subprocess, "run") as invoke:
            for action, status in (("ssh.forwarding", 403), ("api.restart", 409), ("api.stop", 409)):
                with self.assertRaises(api.HTTPException) as error:
                    api.management_request({"action": action})
                self.assertEqual(error.exception.status_code, status)
            invoke.assert_not_called()

    def test_api_process_tree_separates_different_instances(self):
        def process(pid, parent=None, port="8765"):
            return SimpleNamespace(pid=pid, parent=lambda: parent, ppid=lambda: parent.pid if parent else 1,
                                   cmdline=lambda: ["python.exe", "api.py", "--port", port])
        launcher = process(10)
        by_id = {10: launcher, 11: process(11, launcher), 12: process(12), 13: process(13, launcher, "9900")}
        with patch.object(main, "HAS_PSUTIL", True), patch.object(main.psutil, "Process", side_effect=by_id.get):
            self.assertEqual(main._api_process_roots([11, 10, 12, 13]), [10, 12, 13])


@unittest.skipUnless(os.name == "nt", "Windows management actions")
class ScopeTests(unittest.TestCase):
    def test_ssh_pipe_requires_the_exact_windows_sid_and_reverts_impersonation(self):
        session = self.act.cua_session
        with patch.object(session, "adv") as adv, patch.object(session, "kernel") as kernel, \
                patch.object(session, "sid_text", return_value=self.policy["sid"]) as sid:
            self.assertFalse(service._account_peer(17, "S-1-5-8"))
            adv.ImpersonateNamedPipeClient.assert_called_once_with(17)
            adv.RevertToSelf.assert_called_once()
            kernel.CloseHandle.assert_called_once()
            self.assertTrue(service._account_peer(17, self.policy["sid"]))
            adv.OpenThreadToken.return_value = False
            self.assertFalse(service._account_peer(17, self.policy["sid"]))
            self.assertEqual(adv.RevertToSelf.call_count, 3)
            self.assertEqual(sid.call_count, 2)
            adv.RevertToSelf.return_value = False
            self.assertRaises(RuntimeError, service._account_peer, 17, self.policy["sid"])

    def test_ssh_window_grant_is_separate_and_rechecks_key_revision_during_capture(self):
        self.ops.main_widget = object()
        self.policy["wbsmWindow"] = True
        with patch.object(self.act.cua_runtime, "supported", return_value=True), \
                patch.object(self.act.cua_session, "grant_revision", return_value="old") as revision, \
                patch.object(self.ops, "check_identity"), \
                patch.object(self.act.cua_session, "_main_window", return_value=22), \
                patch.object(self.ops._window_worker, "capture") as capture:
            self.ops.validate(wire.WINDOW_CAPTURE, {})
            self.assertNotIn(wire.SSH_WINDOW_CAPTURE, self.ops.available())
            self.policy.update(wbsmWindow=False, sshWindowRevision="old")
            self.assertNotIn(wire.WINDOW_CAPTURE, self.ops.available())
            self.ops.validate(wire.SSH_WINDOW_CAPTURE, {})
            self.assertRaises(ValueError, self.ops.validate, wire.SSH_WINDOW_CAPTURE, {"window": 123})
            with patch.object(self.act, "approvals_required", return_value=True):
                self.assertNotIn(wire.SSH_WINDOW_CAPTURE, self.ops.available())
            with patch.object(self.ops, "maintenance", return_value=True):
                self.assertNotIn(wire.SSH_WINDOW_CAPTURE, self.ops.available())

            def revoke(authorize):
                revision.return_value = "changed"
                authorize()

            capture.side_effect = revoke
            self.assertRaises(PermissionError, self.ops.run, wire.SSH_WINDOW_CAPTURE, {}, Mock(), lease=lambda:True)
            capture.assert_called_once()
            self.assertNotIn(wire.SSH_WINDOW_CAPTURE, self.ops.available())
            revision.side_effect = OSError()
            self.assertNotIn(wire.SSH_WINDOW_CAPTURE, self.ops.available())

    def test_main_window_requires_explicit_consent_current_owner_and_zero_arguments(self):
        ops = self.act.Operations(self.core, self.policy, main_widget=1)
        with patch.object(self.act.cua_runtime, "supported", return_value=True), \
             patch.object(self.act, "approvals_required", return_value=False):
            for allowed in (None, False, "true", 1):
                self.policy["wbsmWindow"] = allowed
                self.assertNotIn(wire.WINDOW_CAPTURE, ops.available())
            self.policy["wbsmWindow"] = True
            self.assertNotIn(wire.WINDOW_CAPTURE, self.ops.available())
            ops.validate(wire.WINDOW_CAPTURE, {})
            for key in ("actions", "pid", "target", "title", "window", "path"):
                with self.assertRaises(ValueError):
                    ops.validate(wire.WINDOW_CAPTURE, {key:10})
            with patch.object(self.act, "approvals_required", return_value=True):
                self.assertNotIn(wire.WINDOW_CAPTURE, ops.available())
            ops.maintenance = lambda: True
            self.assertNotIn(wire.WINDOW_CAPTURE, ops.available())

    def setUp(self):
        import management_actions as actions
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.act = actions
        self.policy = dict(account="wbsm-test", sid="S-1-5-7", forwarding=["localhost:22"],
                           ports=[5000], keys=True)
        self.core = SimpleNamespace(CONFIG_PATH=self.root / "wbsm/tasks.json")
        self.core.CONFIG_PATH.parent.mkdir()
        self.ops = actions.Operations(self.core, self.policy)
        self.admin = patch.object(ctypes.windll.shell32, "IsUserAnAdmin", return_value=True)
        self.admin.start()
        self.addCleanup(self.admin.stop)
        env = patch.dict(os.environ, WBSM_REQUIRE_TASK_APPROVAL="0")
        env.start()
        self.addCleanup(env.stop)

    def test_window_readiness_reports_the_main_frame_separately_from_app_share(self):
        share = SimpleNamespace(account="wbsm-test", stop=threading.Event(), state="connected")
        self.ops.share = lambda: share
        with patch.object(self.act.cua_runtime, "installed", return_value=True) as installed, \
                patch.object(self.act.cua_session, "_main_window", return_value=20) as frame:
            self.assertEqual(self.ops.window_readiness(), ("ready","connected"))
            frame.side_effect = RuntimeError("wbsm-dialog-open")
            share.account = "different"
            self.assertEqual(self.ops.window_readiness(), ("wbsm-dialog-open","off"))
            installed.return_value = False
            self.assertEqual(self.ops.window_readiness(), ("cua-not-installed","off"))
            self.assertEqual(frame.call_count, 2)

    def test_saved_scope_is_detached_and_external_revocation_suspends_running_manager(self):
        store = service.Enrollment(self.core.CONFIG_PATH.parent, self.root)
        saved = store.save(self.policy)
        self.policy["ports"].append(2222)
        self.assertEqual(saved["ports"], [5000])
        ops = self.act.Operations(self.core, saved, enrollment_current=lambda: store.read() == saved)
        with patch.object(self.act.ra, "_load_connection_info", return_value=dict(enabled=True, account="wbsm-test")), \
                patch.object(self.act.cua_session, "account_sid", return_value=self.policy["sid"]):
            ops.check_identity()
            store.save(self.policy, rotate=True)
            with self.assertRaises(PermissionError):
                ops.check_identity()
            store.clear()
            with self.assertRaises(PermissionError):
                ops.check_identity()

    def test_desktop_diagnostics_do_not_publish_unshared_names(self):
        session = self.act.cua_session
        private = Mock(pid=400)
        private.name.return_value = "PRIVATE-APP.exe"
        def candidates(counts):
            counts.update(excluded=2, restricted=1)
            return {400:private}
        with patch.object(session,"session_inventory",return_value=dict(remote="not-shared",interactiveDesktop=True)), \
             patch.object(session,"session_apps",side_effect=candidates):
            info = self.ops._desktop("desktop.info", Mock())
        self.assertEqual(info["applicationCounts"], {"eligible":1, "excluded":2, "restricted":1})
        self.assertNotIn("PRIVATE",json.dumps(info))
        self.assertNotIn("400",json.dumps(info))

    def test_key_import_rechecks_current_sid_in_helper(self):
        data = dict(account="wbsm-test", importedKeyFingerprint="fp")
        with patch.object(self.act.ra, "_configure", return_value=data) as helper:
            self.ops._ssh("ssh.key.add", {"publicKey": "ssh-ed25519 AAAA fixture"})
        self.assertEqual(helper.call_args.args[0]["expectedSid"], self.policy["sid"])
        self.assertIs(helper.call_args.kwargs["elevate"], False)

    def test_api_sync_does_not_return_process_or_claim_deferred_success(self):
        self.core.HAS_PSUTIL = True
        self.core.find_api_server_pids = lambda: [212]
        self.core.read_api_server_launch_settings = lambda: dict(port=4567, auth_enabled=True, api_key="x" * 24)
        self.core.psutil = Mock()
        with patch.object(self.act.runtime_checks, "update_api") as update:
            update.return_value = dict(status="updated", process=SimpleNamespace(pid=345))
            self.assertEqual(self.ops._api("api.sync"), {"status": "updated", "pid": 345})
            for status in ("custom", "deferred", "unavailable"):
                update.return_value = dict(status=status)
                with self.assertRaisesRegex(RuntimeError, status):
                    self.ops._api("api.sync")
        with patch.object(self.act.runtime_checks, "check_started", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "failed verification"):
                self.ops._api("api.start")

    def test_requires_exact_account_and_sid(self):
        with patch.object(self.act.ra, "_load_connection_info", return_value=dict(enabled=True, account="wbsm-test")), \
                patch.object(self.act.cua_session, "account_sid", return_value="S-1-5-8"):
            with self.assertRaises(PermissionError):
                self.ops.check_identity()

    def test_scopes_not_arbitrary_commands(self):
        for action in ["shell", "service.stop", "enable", "desktop.open", "ssh.key.revoke.all",
                       "api.expose", "directory.grant", "program.update"]:
            with self.assertRaises(PermissionError):
                self.ops.validate(action, {})
        with self.assertRaises(ValueError):
            self.ops.validate("api.start", {"args": ["--no-auth"]})
        with patch.object(ctypes.windll.shell32, "IsUserAnAdmin", return_value=False):
            self.assertFalse(self.ops.available() & self.act.REQUIRES_ADMIN)

    def test_ssh_restart_requires_all_enrolled_listeners_owned_by_live_service(self):
        ps = self.core.psutil = Mock(CONN_LISTEN="LISTEN", Error=OSError)
        service = ps.win_service_get.return_value
        service.pid.return_value = 4432
        service.status.return_value = "running"
        proc = ps.Process.return_value
        proc.is_running.return_value = True
        proc.net_connections.return_value = [
            SimpleNamespace(status="LISTEN",laddr=SimpleNamespace(port=5020)),
            SimpleNamespace(status="ESTABLISHED",laddr=SimpleNamespace(port=22))]
        result = {"serviceStatus":"Running"}
        check = self.ops._verified_ssh
        self.assertRaises(RuntimeError, check, result,[22,5020],True,0)
        self.assertTrue(check(result,[5020],True,0)["verified"])
        service.pid.side_effect = [4432,4480]
        self.assertRaises(RuntimeError, check, result,[5020],True,0)
        service.pid.side_effect = None
        proc.net_connections.side_effect = OSError()
        self.assertRaises(RuntimeError, check, result,[5020],True,0)
        self.assertRaises(RuntimeError, check, {"serviceStatus":"Stopped"},[5020],True,0)

    def test_exact_forwarding_targets_and_port_binding(self):
        self.ops.validate("ssh.forwarding", {"enabled": True})
        self.ops.validate("ssh.forwarding", {"enabled": True, "targets": ["localhost:22"]})
        self.ops.validate("ssh.port", {"port": 5000, "previousPort": 22})
        for value in ["*", "0.0.0.0", "linux:22", "localhost:999", "localhost:*", "other:22"]:
            with self.assertRaises((ValueError, PermissionError)):
                self.ops.validate("ssh.forwarding", {"enabled": True, "targets": [value]})
        with self.assertRaises(PermissionError):
            self.ops.validate("ssh.port", {"port": 1234, "previousPort": 22})
        with patch.object(self.ops, "check_identity", return_value={"ports": [2000]}), \
                patch.object(self.ops, "_configure") as apply:
            with self.assertRaises(ValueError):
                self.ops.run("ssh.port", {"port": 5000, "previousPort": 22}, None)
            apply.assert_not_called()

    def test_no_downgrade_of_local_approval_policy(self):
        path = self.core.CONFIG_PATH.parent / "api_config.json"
        for text in ('{"require_task_approval":true}', "malformed"):
            path.write_text(text)
            with self.assertRaises(PermissionError):
                self.ops.validate("browser.stop", {})
            self.ops.validate("ssh.keys", {})
        path.unlink()
        self.ops.maintenance = lambda: True
        with self.assertRaises(PermissionError):
            self.ops.validate("api.start", {})

    def test_directory_identity_and_scope(self):
        path = self.root / "allowed"
        path.mkdir()
        grant = self.act.approved_directory(str(path), self.core.CONFIG_PATH.parent)
        self.policy["directories"] = [dict(grant, permission="read")]
        self.ops.validate("directory.grant", {"path": str(path), "permission":"read"})
        with self.assertRaises(PermissionError):
            self.ops.validate("directory.grant", {"path": str(path), "permission":"modify"})
        for bad in (str(path / "child"), str(self.root), path.anchor, r"\\share\folder"):
            with self.assertRaises(PermissionError):
                self.ops.validate("directory.revoke", {"path": bad})
        path.rename(self.root / "old")
        path.mkdir()
        with self.assertRaises(PermissionError):
            self.ops.validate("directory.revoke", {"path": str(path)})

    def test_sensitive_paths_are_not_delegated(self):
        for path in (self.core.CONFIG_PATH.parent, self.root, os.environ["SystemRoot"], os.environ["ProgramData"]):
            with self.assertRaises(PermissionError):
                self.act.approved_directory(str(path), self.core.CONFIG_PATH.parent)

    def test_paged_results_and_key_filtering(self):
        rows = [dict(fingerprint=str(i), comment="key", publicKey="sensitive") for i in range(55)]
        with patch.object(self.ops, "_configure", return_value={"keys": rows}):
            first = self.ops.run("ssh.keys", {}, None)
            self.assertNotIn("publicKey", json.dumps(first))
            self.assertEqual(first["nextOffset"], 32)
            last = self.ops.run("ssh.keys", {"offset":32}, None)
            self.assertNotIn("nextOffset", last)
            self.assertEqual(len(last["keys"]), 23)
