"""Request-only path. In-memory ASGI and stubbed SSH, no desktop or live credentials."""
import asyncio
import base64
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import management_client as wire
import remote_cli as cli
import WindowsBatchScriptManager_api_server as api
if __package__:
    from .test_api_performance import request, WINDOW_PROOF
else:
    from test_api_performance import request, WINDOW_PROOF


PATH = "/remote-access/desktop/apps/requests"
APP = "sublime_text.exe"
BODY = {"app": APP}
PENDING = {"requestId": "c"*32, "app": APP, "state": "pending", "expiresAt": 1900000000}
INVALID = ("", "Sublime.exe", "应用.exe", "a..b.exe", "a..exe", "a.exe\n", "x.exe;whoami",
           "a/b.exe", "D:\\x.exe", "--help.exe", "a"*65+".exe", ".exe", "file.txt", "*")


class ApplicationRequestAPI(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.multiple(api, ROOT=root, API_KEY=api.PUBLIC_DEFAULT_KEY,
                                           DISABLE_AUTH=False, MAIN_SCRIPT=root/"main.py", MAIN_EXE=root/"wbsm.exe"))
        stack.callback(api._timing_queue.join)
        self.bridge = stack.enter_context(patch.object(api.subprocess, "run"))
        self.app = api.create_app(allow_default_key=True)

    def call(self, body=BODY, *, path=PATH, key=api.PUBLIC_DEFAULT_KEY, headers=(WINDOW_PROOF,), **kwargs):
        return asyncio.run(request(self.app, path, body, key, headers=headers, method="POST", **kwargs))

    def test_only_a_bound_pending_receipt_is_returned(self):
        ids = set()
        def submit(cmd, *, input, **options):
            payload = json.loads(input)
            self.assertEqual(set(payload), {"action","args","id","key"})
            self.assertEqual(payload["action"], wire.APP_REQUEST)
            self.assertEqual(payload["args"], BODY)
            self.assertEqual(payload["key"], WINDOW_PROOF[1].decode())
            self.assertRegex(payload["id"], r"^[a-f0-9]{32}$")
            ids.add(payload["id"])
            return subprocess.CompletedProcess(cmd, 0, json.dumps(dict(PENDING, requestId=payload["id"])).encode())
        self.bridge.side_effect = submit
        for host in ("127.0.0.1", "::1"):
            code, data, headers = self.call(client=host)
            self.assertEqual(code, 202)
            self.assertEqual(headers[b"cache-control"], b"no-store")
            self.assertIn(data["requestId"], ids)
            self.assertEqual(data, dict(PENDING, requestId=data["requestId"]))
        self.assertEqual(len(ids), 2)
        self.assertIn(PATH, api.DOCS_HTML)

    def test_no_self_approval_or_remote_submission(self):
        self.assertEqual(self.call(key="wrong")[0], 401)
        for extra in (dict(headers=[]), dict(headers=[WINDOW_PROOF]*2),
                      dict(client="192.0.2.4",scheme="https"),
                      dict(headers=[WINDOW_PROOF, (b"x-wbsm-management-key", b"owner")]),
                      dict(headers=[WINDOW_PROOF, (b"x-forwarded-for", b"127.0.0.1")])):
            self.assertEqual(self.call(**extra)[0], 403)
        with patch.object(api, "task_approval_required", return_value=True):
            self.assertEqual(self.call()[0], 403)
        with patch.object(api, "DISABLE_AUTH", True):
            self.assertEqual(self.call()[0], 403)
        self.assertEqual(self.call(path=PATH+"?approve=true")[0], 400)
        self.assertIn(self.call(path=PATH+"/approve")[0], (400,404))
        for args in (None, [], {}, {"app":False}, {"app":{}}, {"app":1},
                     dict(BODY, approve=True), dict(BODY, pid=2), dict(BODY, id="a"*32),
                     dict(BODY, path="app.exe"), dict(BODY, title="doc"), dict(BODY, grant="a"*16)):
            self.assertEqual(self.call(args)[0], 400, args)
        self.bridge.assert_not_called()

    def test_app_filename_contract_matches_plugin(self):
        for name in (*INVALID, APP, "a"*64+".exe", "app-v3.0+test.exe"):
            args = {"app":name}
            valid = name not in INVALID
            self.assertEqual(api._valid_snapshot_request(args), valid)
            self.assertEqual(wire.valid_app_args(wire.APP_REQUEST, args), valid)
            if not valid:
                self.assertEqual(self.call(args)[0], 400)
        self.bridge.assert_not_called()

    def test_sensitive_or_malformed_bridge_output_is_never_forwarded(self):
        def complete(value):
            self.bridge.return_value = subprocess.CompletedProcess([],0,json.dumps(value).encode())
            return self.call()
        for status in (400, 403, 409, 503):
            code, data, _ = complete({"status":status,"error":"private"})
            self.assertEqual(code, status)
            self.assertNotIn("private", str(data))
        with patch.object(api.os, "urandom", return_value=bytes.fromhex(PENDING["requestId"])):
            for bad in (dict(PENDING,requestId="0"*32), dict(PENDING,app="other.exe"),
                        dict(PENDING,expiresAt=True), dict(PENDING,expiresAt=-1),
                        dict(PENDING,title="private"), dict(PENDING,state="approved"), {}):
                code, data, _ = complete(bad)
                self.assertEqual(code,503)
                self.assertNotIn("private", str(data))


class ApplicationRequestCLI(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        alias = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "qa.json"
        self.alias = alias
        self.profile = dict(machine="QA", host="192.0.2.10", port=2222, account="tester",
                            pin="a"*32, instance="e"*20)
        alias.write_text(json.dumps(self.profile),encoding="utf-8")
        self.secrets = dict(WBSM_API_KEY_QA="demo-api-primary-qa", WBSM_MANAGEMENT_KEY_QA="do-not-use")
        stack.enter_context(patch.dict(os.environ,self.secrets,clear=True))
        stack.enter_context(patch.object(cli, "_profile_path", return_value=alias))
        stack.enter_context(patch.object(cli, "_tool", return_value="ssh"))
        stack.enter_context(patch.object(cli, "_management_key", side_effect=AssertionError("No owner lookup")))
        self.ssh = stack.enter_context(patch.object(cli.subprocess, "run"))
        self.ssh.return_value = subprocess.CompletedProcess([],0,json.dumps(PENDING).encode())

    def invoke(self, name=APP, *extra):
        out, err = io.StringIO(), io.StringIO()
        argv = ["remote_cli.py","qa","--request-app-snapshot",name,*extra]
        with patch.object(sys,"argv",argv), redirect_stdout(out), redirect_stderr(err):
            code = cli.main()
        return code, out.getvalue(), err.getvalue()

    def test_pinned_request_only_with_no_secrets_in_command(self):
        code, out, err = self.invoke(APP, "--api-port", "8811")
        self.assertEqual((code,err),(0,""))
        receipt = json.loads(out)
        self.assertEqual(receipt.pop("instance"),self.profile["instance"])
        self.assertIn("approve_app.py OWNER_ALIAS " + PENDING["requestId"],receipt.pop("next"))
        self.assertEqual(receipt,PENDING)
        self.ssh.assert_called_once()
        cmd, options = self.ssh.call_args.args[0], self.ssh.call_args.kwargs
        self.assertFalse(options["shell"])
        self.assertIn("StrictHostKeyChecking=yes",cmd)
        self.assertIn("ClearAllForwardings=yes",cmd)
        self.assertLess(len(cmd[-1]),8100)
        script = base64.b64decode(cmd[-1]).decode("utf-16-le")
        self.assertIn(PATH,script)
        self.assertIn("wbsm-app-request-v1:",script)
        self.assertIn("-ne 202",script)
        self.assertNotIn("X-WBSM-Management-Key",script)
        self.assertNotIn(APP,script)
        self.assertEqual(json.loads(options["input"]),dict(primary=self.secrets["WBSM_API_KEY_QA"],
                          app=APP, machine="QA", instance=self.profile["instance"], port=8811))
        for value in self.secrets.values():
            self.assertNotIn(value, script + str(cmd) + str(options["env"]) + out + err)

    def test_invalid_request_never_opens_ssh(self):
        for app in INVALID:
            if app.startswith("--"):
                continue
            self.assertEqual(self.invoke(app)[0],1,repr(app))
        for extra in (("--data","{}"), ("--app-snapshots",), ("--manage","status"), ("--password-prompt",)):
            with self.assertRaises(SystemExit) as exc:
                self.invoke(APP,*extra)
            self.assertEqual(exc.exception.code,2)
        self.ssh.assert_not_called()

    def test_explicit_instance_is_temporary_and_cannot_replace_an_existing_pin(self):
        pin = self.profile["instance"]
        self.assertEqual(self.invoke(APP,"--instance","b"*20)[0],1)
        diagnostic = dict(self.profile, instance=None, desktopHealthInstance=pin)
        self.alias.write_text(json.dumps(diagnostic),encoding="utf-8")
        self.assertEqual(self.invoke()[0],1)
        self.assertEqual(self.invoke(APP,"--instance","b"*20)[0],1)
        self.ssh.assert_not_called()
        self.assertEqual(self.invoke(APP,"--instance",pin)[0],0)
        self.assertEqual(json.loads(self.ssh.call_args.kwargs["input"])["instance"],pin)
        self.assertEqual(json.loads(self.alias.read_text(encoding="utf-8")),diagnostic)
        self.assertEqual(self.invoke()[0],1)
        self.ssh.assert_called_once()

    def test_rejects_wrong_or_sensitive_receipts(self):
        for bad in (dict(PENDING, app="other.exe"), dict(PENDING,state="approved"), dict(PENDING,expiresAt=False),
                    dict(PENDING, requestId="bad"), dict(PENDING,secret="private"), []):
            self.ssh.return_value = subprocess.CompletedProcess([],0,json.dumps(bad).encode())
            code,out,err = self.invoke()
            self.assertEqual((code,out),(1,""))
            self.assertNotIn("private",err)
        for status in (400,403,409,503):
            self.ssh.return_value = subprocess.CompletedProcess([],45,f"http {status}".encode(),b"private")
            code,out,err = self.invoke()
            self.assertEqual((code,out),(1,""))
            self.assertNotIn("private",err)
