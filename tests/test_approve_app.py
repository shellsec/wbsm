"""Owner approval protocol tests. All profiles are fixtures, all SSH calls mocked."""
import base64
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import approve_app as owner


class OwnerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.alias = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "owner.json"
        self.profile = dict(host="192.0.2.8", machine="SAMPLE", account="owner", port=2200,
                            pin="a" * 32, instance="b" * 20)
        self.alias.write_text(json.dumps(self.profile), encoding="utf-8")
        self.secret = "must-not-pass-to-ssh"
        stack.enter_context(patch.dict(os.environ, {"WBSM_API_KEY_OWNER": self.secret,
            "WBSM_MANAGEMENT_KEY": self.secret, "API_KEY": self.secret}, clear=True))
        stack.enter_context(patch.object(owner.cli, "_profile_path", return_value=self.alias))
        stack.enter_context(patch.object(owner.cli, "_tool", return_value="ssh"))
        self.ssh = stack.enter_context(patch.object(owner.subprocess, "run"))
        self.request = "a" * 24 + "01234567"
        self.review = dict(requestId=self.request, account="wbsm-test", app="sample.exe",
                           windowTitle="演示数据", state="review", sha256="f" * 64,
                           challenge="c" * 32, expiresAt=int(time.time()) + 600)
        self.approved = dict(state="approved", requestId=self.request, grant="9" * 16)

    def reply(self, payload, code=0):
        return SimpleNamespace(returncode=code, stderr=b"private diagnostic",
                               stdout=payload if isinstance(payload, bytes) else json.dumps(payload).encode())

    def invoke(self, *args, expect=1, answer="APPROVE 01234567\n", tty=True, visible=True):
        inp, out, err = io.StringIO(answer), io.StringIO(), io.StringIO()
        inp.isatty = lambda: tty
        err.isatty = lambda: visible
        with patch.object(sys, "stdin", inp), redirect_stdout(out), redirect_stderr(err):
            try:
                code = owner.main(["owner", *args])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expect, err.getvalue())
        for private in (self.review["challenge"], self.secret, "private diagnostic"):
            self.assertNotIn(private, out.getvalue() + err.getvalue())
        if expect:
            self.assertEqual(out.getvalue(), "")
        return out.getvalue(), err.getvalue()

    def test_review_and_tty_approval_binds_request_and_uses_fixed_bridge(self):
        self.ssh.side_effect = [self.reply(self.review), self.reply(self.approved)]
        out, err = self.invoke(self.request, expect=0)
        self.assertEqual(json.loads(out), self.approved)
        for field in ("SAMPLE", "owner", "wbsm-test", "sample.exe", "演示数据", "f" * 64, "b" * 20):
            self.assertIn(field, err)
        self.assertNotIn(self.review["windowTitle"], out)
        self.assertEqual(self.ssh.call_count, 2)
        records = ["wbsm-owner-review-v1:" + self.request,
                   "wbsm-owner-approve-v1:" + self.request + ":" + self.review["challenge"]]
        for call, record in zip(self.ssh.call_args_list, records):
            cmd = call.args[0]
            self.assertFalse(call.kwargs["shell"])
            self.assertNotIn(self.secret, str(call.kwargs["env"]))
            self.assertNotIn(self.review["challenge"], str(cmd))
            self.assertNotIn(self.request, str(cmd))
            self.assertEqual(json.loads(call.kwargs["input"]),
                             dict(machine="SAMPLE", instance="b" * 20, record=record))
            for arg in ("StrictHostKeyChecking=yes", "BatchMode=yes", "GlobalKnownHostsFile=none",
                        "HostKeyAlias=wbsm-" + "a" * 32, "ClearAllForwardings=yes", "ForwardAgent=no",
                        "ForwardX11=no", "owner@192.0.2.8", "2200"):
                self.assertIn(arg, cmd)
            script = base64.b64decode(cmd[-1]).decode("utf-16-le")
            self.assertIn("TokenImpersonationLevel]::Identification", script)
            self.assertIn("$env:COMPUTERNAME -ne $item.machine", script)
            self.assertNotIn(self.review["challenge"], script)
            self.assertLess(len(cmd[-1]), 7900)

    def test_redirected_input_or_review_output_denied_before_network(self):
        self.invoke(self.request, tty=False)
        self.invoke(self.request, visible=False)
        self.ssh.assert_not_called()

    def test_rejects_typo_cancel_or_late_confirmation(self):
        self.ssh.return_value = self.reply(self.review)
        for answer in ("", "yes\n", "approve 01234567\n", "APPROVE 12345678\n"):
            self.invoke(self.request, answer=answer)
        with patch.object(owner.time, "time", side_effect=[0, self.review["expiresAt"]]):
            self.invoke(self.request)
        self.assertEqual(self.ssh.call_count, 5)
        for call in self.ssh.call_args_list:
            self.assertIn(b"owner-review", call.kwargs["input"])

    def test_review_rejects_control_characters_self_approval_and_invalid_targets(self):
        for change in (dict(windowTitle="x\nnew line"), dict(windowTitle="x\x1b[30m"),
                       dict(windowTitle="demo\u202eexe"), dict(account="OWNER"), dict(app="a/b.exe"),
                       dict(sha256="bad"), dict(expiresAt=0), dict(requestId="d" * 32),
                       dict(challenge="z" * 32), dict(extra=True)):
            with self.subTest(change=change):
                self.ssh.reset_mock()
                self.ssh.return_value = self.reply(dict(self.review, **change))
                _, err = self.invoke(self.request)
                self.assertNotIn("演示数据", err)
                self.ssh.assert_called_once()

    def test_no_replay_or_raw_error_on_malformed_reply(self):
        for failure in (self.reply(b"private diagnostic", 44), self.reply(b"denied"),
                        self.reply(dict(error="private diagnostic")),
                        self.reply(b'{"error":"busy"}\nprivate diagnostic'),
                        self.reply(b'{"state":"denied",' + json.dumps(self.approved).encode()[1:]),
                        self.reply(json.dumps(self.approved).encode() + b"\n\n"),
                        self.reply(dict(self.approved, requestId="0" * 32))):
            with self.subTest(failure=failure):
                self.ssh.reset_mock()
                self.ssh.side_effect = [self.reply(self.review), failure]
                self.invoke(self.request)
                self.assertEqual(self.ssh.call_count, 2)

    def test_owner_only_deny_and_revoke_are_distinct_operations(self):
        grant = self.approved["grant"]
        for args, reply, record in (
            ((self.request, "--deny"), dict(requestId=self.request, state="denied"),
             "wbsm-owner-deny-v1:" + self.request),
            (("--revoke", grant), dict(grant=grant, state="revoked"), "wbsm-owner-revoke-v1:" + grant),
        ):
            self.ssh.reset_mock()
            self.ssh.return_value = self.reply(reply)
            out, err = self.invoke(*args, expect=0)
            self.assertEqual(json.loads(out), reply)
            self.assertEqual(err, "")
            self.ssh.assert_called_once()
            self.assertEqual(json.loads(self.ssh.call_args.kwargs["input"])["record"], record)
        for args in (("--revoke", grant, "--deny"), ("--revoke", grant, self.request),
                     ("--revoke", self.request), (grant, "--deny"), (self.request, "--yes"),
                     (self.request, "--api-key", self.secret)):
            self.invoke(*args, expect=2)

    def test_explicit_pin_cannot_override_enrollment_or_health_pin(self):
        self.invoke(self.request, "--instance", "d" * 20)
        self.alias.write_text(json.dumps(dict(self.profile, instance=None,
                                              desktopHealthInstance="b" * 20)), encoding="utf-8")
        self.invoke(self.request, "--instance", "d" * 20)
        self.invoke(self.request)
        self.ssh.assert_not_called()
        self.ssh.return_value = self.reply(dict(requestId=self.request, state="denied"))
        self.invoke(self.request, "--deny", "--instance", "b" * 20, expect=0)
        self.ssh.assert_called_once()

    def test_invalid_or_absent_profiles_refused_before_connect(self):
        for changes in (dict(host="bad"), dict(account="-oProxy"), dict(machine="bad\nhost"),
                        dict(pin="../keys"), dict(port=0), dict(instance="d" * 19)):
            self.alias.write_text(json.dumps(dict(self.profile, **changes)), encoding="utf-8")
            self.invoke(self.request)
        self.alias.unlink()
        self.invoke(self.request)
        self.ssh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
