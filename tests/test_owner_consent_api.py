"""Exercise owner consent in-process with a temporary API root and a stubbed bridge."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import WindowsBatchScriptManager_api_server as api
if __package__:
    from .test_api_performance import KEY, WINDOW_PROOF, request
else:
    from test_api_performance import KEY, WINDOW_PROOF, request


REQUEST_ID = "d38f" * 8
PATH = f"/remote-access/desktop/apps/requests/{REQUEST_ID}/approve"
OWNER = (b"x-wbsm-owner-consent", b"wbsm-o1-" + b"e"*20 + b"-" + b"Ab9_-"*8 + b"xyA")
MANAGEMENT = (b"x-wbsm-management-key", b"wbsm-m1-" + b"e"*20 + b"-" + b"x"*43)
APPROVED = {"requestId": REQUEST_ID, "state": "approved", "grant": "a2"*8}


class OwnerConsentAPI(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.multiple(api, ROOT=root, API_KEY=KEY, DISABLE_AUTH=False,
                                           MAIN_SCRIPT=root/"main.py", MAIN_EXE=root/"wbsm.exe"))
        stack.callback(api._timing_queue.join)
        self.bridge = stack.enter_context(patch.object(api.subprocess, "run"))
        self.bridge.return_value = subprocess.CompletedProcess([], 0, json.dumps(APPROVED).encode())
        self.app = api.create_app()

    def call(self, body=None, *, path=PATH, key=KEY, headers=(OWNER,), method="POST", **kwargs):
        return asyncio.run(request(self.app, path, body, key, headers=headers, method=method, **kwargs))

    def test_picker_readiness_is_local_and_never_reveals_choices(self):
        probe = "/remote-access/desktop/picker/readiness"
        def check(**kwargs):
            return self.call(path=probe, method="GET", **kwargs)
        with patch.object(api, "run_cli", return_value=('{"picker":"available"}', "", 0)) as run:
            self.assertEqual(check(client="192.0.2.1")[0], 403)
            self.assertEqual(check(key="incorrect")[0], 401)
            self.assertEqual(check(headers=[(b"x-forwarded-for", b"localhost")])[0], 403)
            run.assert_not_called()
            status, data, headers = check(headers=[])
            self.assertEqual(status, 200)
            self.assertEqual(headers[b"cache-control"], b"no-store")
            self.assertEqual(data, {"picker":"available", "windowVerification":"requires-selection"})
            run.assert_called_once_with("--internal-picker-health", json_out=False, timeout=25)
            run.return_value = ('{"picker":"available","title":"private"}', "", 0)
            self.assertEqual(check()[0], 503)
        self.bridge.assert_not_called()

    def test_only_owner_proof_and_bound_action_reach_the_bridge(self):
        for client in ("127.0.0.1", "::1"):
            with self.subTest(client=client):
                self.bridge.reset_mock()
                with patch.dict(os.environ, API_KEY=KEY, WBSM_API_KEY_OFFICE=KEY, WBSM_MANAGEMENT_KEY=KEY):
                    code, data, headers = self.call(client=client)
                self.assertEqual((code, data, headers[b"cache-control"]), (200, APPROVED, b"no-store"))
                self.bridge.assert_called_once()
                cmd, options = self.bridge.call_args.args[0], self.bridge.call_args.kwargs
                self.assertEqual(json.loads(options["input"]), {
                    "action": "desktop.apps.approve", "id": REQUEST_ID, "key": OWNER[1].decode(),
                })
                for secret in (KEY, OWNER[1].decode()):
                    self.assertNotIn(secret, repr((cmd, headers)))
                    self.assertFalse(any(secret in value for value in options.get("env", {}).values()))

    def test_only_direct_loopback_can_approve(self):
        for scheme in ("http", "https"):
            self.assertEqual(self.call(client="192.0.2.10", scheme=scheme)[0], 403)
        for name in (b"forwarded", b"x-forwarded-for", b"x-forwarded-host", b"x-real-ip"):
            with self.subTest(header=name):
                self.assertEqual(self.call(headers=[OWNER, (name, b"127.0.0.1")])[0], 403)
        self.bridge.assert_not_called()

    def test_primary_key_and_current_approval_policy_are_required(self):
        for key in ("", "wrong"):
            self.assertEqual(self.call(key=key)[0], 401)
        with patch.object(api, "DISABLE_AUTH", True):
            self.assertEqual(self.call()[0], 403)
        with patch.object(api, "task_approval_required", return_value=True):
            self.assertEqual(self.call()[0], 403)
        with patch.object(api, "_independent_key", return_value={"role": "request"}), \
                patch.object(api, "_audit_key_use"):
            self.assertEqual(self.call(key="wbsm_scoped_demo")[0], 403)
        with patch.object(api, "API_KEY", api.PUBLIC_DEFAULT_KEY):
            self.app = api.create_app(allow_default_key=True)
            self.assertEqual(self.call(key=api.PUBLIC_DEFAULT_KEY)[0], 403)
        self.bridge.assert_not_called()

    def test_proofs_cannot_be_omitted_duplicated_or_combined(self):
        for headers in ([], [MANAGEMENT], [WINDOW_PROOF], [OWNER, MANAGEMENT], [OWNER, WINDOW_PROOF],
                        [OWNER, OWNER], [OWNER, (b"x-api-key", KEY.encode())],
                        [OWNER, (b"authorization", b"Bearer demo")]):
            with self.subTest(names=[name for name, _ in headers]):
                self.assertEqual(self.call(headers=headers)[0], 403)
        name, proof = OWNER
        for value in (b"", MANAGEMENT[1], WINDOW_PROOF[1], proof[:-1], proof+b"A", proof[:-1]+b"=",
                      proof.replace(b"e"*20, b"E"*20), proof.replace(b"e"*20, b"e"*19)):
            with self.subTest(value=value):
                self.assertEqual(self.call(headers=[(name, value)])[0], 403)
        self.bridge.assert_not_called()

    def test_approval_is_unavailable_through_generic_management(self):
        body = {"action": "desktop.apps.approve", "id": REQUEST_ID}
        for headers in ([MANAGEMENT], [OWNER], [MANAGEMENT, OWNER]):
            self.assertIn(self.call(body, path="/remote-access/operations", headers=headers)[0], (400, 403))
        self.bridge.assert_not_called()

    def test_only_an_empty_post_to_one_exact_request_is_accepted(self):
        self.assertEqual(self.call(method="GET")[0], 405)
        for ident in (REQUEST_ID.upper(), REQUEST_ID[1:], REQUEST_ID+"a", "g"*32, "0"*16):
            self.assertIn(self.call(path=PATH.replace(REQUEST_ID, ident))[0], (400, 404))
        self.assertEqual(self.call(path=PATH+"?approve=true")[0], 400)
        self.assertEqual(self.call(path=PATH+"?&")[0], 400)
        for body in ({}, [], False, "", {"id": REQUEST_ID}, {"app": "demo.exe"}, {"args": {}}):
            with self.subTest(body=body):
                self.assertEqual(self.call(body)[0], 400)
        self.bridge.assert_not_called()

    def test_json_null_is_not_an_empty_body(self):
        # The shared helper sends an empty body for None. Supply literal JSON null here.
        async def send_null(scope, receive, send):
            async def receive_null():
                event = await receive()
                return dict(event, body=b"null") if event["type"] == "http.request" else event
            await self.app(scope, receive_null, send)

        code, _, _ = asyncio.run(request(send_null, PATH, headers=[OWNER], method="POST"))
        self.assertEqual(code, 400)
        self.bridge.assert_not_called()

    def test_only_an_exact_approved_receipt_for_this_request_is_returned(self):
        for bad in (None, [], {}, dict(APPROVED, requestId="b"*32), dict(APPROVED, state="pending"),
                    dict(APPROVED, grant="A"*16), dict(APPROVED, grant="a"*15), dict(APPROVED, grant=True),
                    dict(APPROVED, title="private")):
            with self.subTest(bad=bad):
                self.bridge.return_value = subprocess.CompletedProcess([], 0, json.dumps(bad).encode())
                code, data, _ = self.call()
                self.assertEqual(code, 503)
                self.assertNotIn("private", str(data))

    def test_bridge_failures_never_disclose_private_details(self):
        for status, expected in ((400, 403), (403, 403), (409, 403), (503, 503)):
            error = json.dumps({"status": status, "error": "private"}).encode()
            self.bridge.return_value = subprocess.CompletedProcess([], 0, error)
            code, data, _ = self.call()
            self.assertEqual(code, expected)
            self.assertNotIn("private", str(data))
        for result in (subprocess.CompletedProcess([], 0, b"private"),
                       subprocess.CompletedProcess([], 1, json.dumps(APPROVED).encode(), b"private")):
            self.bridge.return_value = result
            code, data, _ = self.call()
            self.assertEqual(code, 503)
            self.assertNotIn("private", str(data))
