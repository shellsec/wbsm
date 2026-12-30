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
        for options in ((), ("--via-api",)):
            self.invoke(self.request, *options, tty=False)
            self.invoke(self.request, *options, visible=False)
        self.ssh.assert_not_called()

    def test_via_api_uses_same_review_then_one_pinned_owner_bridge(self):
        fallback = "controller-fallback-test-key"
        for extra, supplied, key, port in (
                ((), {"WBSM_API_KEY_OWNER": self.secret, "WBSM_API_KEY": fallback}, self.secret, 8765),
                (("--api-port", "9001"), {"WBSM_API_KEY": fallback}, fallback, 9001)):
            with self.subTest(port=port), patch.dict(os.environ, supplied, clear=True):
                self.ssh.reset_mock()
                self.ssh.side_effect = [self.reply(self.review), self.reply(self.approved)]
                out, err = self.invoke(self.request, "--via-api", *extra, expect=0)
                self.assertEqual(json.loads(out), self.approved)
                self.assertNotIn(key, out + err)
                self.assertNotIn(self.review["windowTitle"], out)
                self.assertIn(self.review["windowTitle"], err)
                self.assertIn("APPROVE 01234567", err)
                first, second = self.ssh.call_args_list
                self.assertEqual(json.loads(first.kwargs["input"]), dict(
                    machine="SAMPLE", instance=self.profile["instance"], record="wbsm-owner-review-v1:" + self.request))
                self.assertEqual(json.loads(second.kwargs["input"]), dict(
                    machine="SAMPLE", instance=self.profile["instance"], port=port, primary=key,
                    record="wbsm-owner-consent-v1:" + self.request + ":" + self.review["challenge"]))
                self.assertEqual(first.args[0][:-1], second.args[0][:-1])
                cmd = second.args[0]
                self.assertFalse(second.kwargs["shell"])
                for arg in ("StrictHostKeyChecking=yes", "HostKeyAlias=wbsm-" + self.profile["pin"],
                            "BatchMode=yes", "ClearAllForwardings=yes", "owner@192.0.2.8"):
                    self.assertIn(arg, cmd)
                self.assertLess(len(cmd[-1]), 7900)
                script = base64.b64decode(cmd[-1]).decode("utf-16-le")
                for private in (key, fallback, self.review["challenge"], self.request, self.review["windowTitle"]):
                    self.assertNotIn(private, str(cmd) + script + str(second.kwargs["env"]))
                for text in ("TokenImpersonationLevel]::Identification", "$env:COMPUTERNAME -ne $item.machine",
                             "wbsm-owner-consent-v1:", "wbsm-o1-'+$item.instance+", "http://127.0.0.1:",
                             "/remote-access/desktop/apps/requests/'+$id+'/approve", "$req.Method='POST'",
                             "$req.ContentLength=0", "$req.Proxy=$null", "$req.AllowAutoRedirect=$false",
                             "$req.Timeout=", "['X-WBSM-Owner-Consent']=$proof", "['X-API-Key']=$item.primary"):
                    self.assertIn(text, script)
                self.assertEqual(script.count("GetResponse()"), 1)
                self.assertEqual(script.count("[Console]::WriteLine("), 1)
                self.assertIn("[Console]::WriteLine($body)", script)
                self.assertNotIn("approve-v1:", script)
                self.assertNotIn("X-WBSM-Management-Key", script)

    def test_via_api_requires_custom_primary_before_ssh(self):
        for key in ("", "too-short", "change-me-in-production", "bad key in transport", "a"*20 + "\r\n"):
            with self.subTest(key=key), patch.dict(os.environ, {"WBSM_API_KEY": key}, clear=True):
                self.invoke(self.request, "--via-api")
        self.ssh.assert_not_called()

    def test_via_api_only_accepts_approval_and_valid_loopback_port(self):
        for options in ((self.request, "--via-api", "--deny"), ("--revoke", self.approved["grant"], "--via-api"),
                        (self.request, "--api-port", "8765"), (self.request, "--via-api", "--yes"),
                        (self.request, "--via-api", "--api-key", self.secret)):
            self.invoke(*options, expect=2)
        for port in ("", "-1", "0", "65536", "8765/path", self.secret):
            self.invoke(self.request, "--via-api", "--api-port", port, expect=2)
        self.ssh.assert_not_called()

    def test_via_api_cancel_expired_or_self_review_never_sends_consent_or_key(self):
        self.ssh.return_value = self.reply(self.review)
        for answer in ("", "yes\n", "APPROVE 12345678\n"):
            self.invoke(self.request, "--via-api", answer=answer)
        with patch.object(owner.time, "time", side_effect=[0, self.review["expiresAt"]]):
            self.invoke(self.request, "--via-api")
        self.ssh.return_value = self.reply(dict(self.review, account="OWNER"))
        self.invoke(self.request, "--via-api")
        self.assertEqual(self.ssh.call_count, 5)
        for call in self.ssh.call_args_list:
            self.assertIn(b"owner-review", call.kwargs["input"])
            self.assertNotIn(self.secret.encode(), call.kwargs["input"])

    def test_via_api_no_retry_or_direct_fallback_after_uncertain_delivery(self):
        proof = "wbsm-o1-" + self.profile["instance"] + "-" + "x"*43
        for failure in (self.reply(b"private diagnostic", 48), self.reply(b"private diagnostic", 49),
                        owner.subprocess.TimeoutExpired("ssh", 90), self.reply(dict(proof=proof)),
                        self.reply(dict(self.approved, proof=proof)), self.reply(dict(self.approved, requestId="0"*32)),
                        self.reply(dict(self.approved, state="pending")), self.reply(dict(error=proof))):
            with self.subTest(failure=failure):
                self.ssh.reset_mock()
                self.ssh.side_effect = [self.reply(self.review), failure]
                out, err = self.invoke(self.request, "--via-api")
                self.assertNotIn(proof, out + err)
                self.assertEqual(self.ssh.call_count, 2)
                self.assertIn(b"wbsm-owner-consent-v1:", self.ssh.call_args.kwargs["input"])

    def test_elevated_app_stops_review_with_safe_owner_instructions(self):
        self.ssh.return_value = self.reply({"error": "app-elevated"})
        for options in ((), ("--via-api",)):
            self.ssh.reset_mock()
            _, err = self.invoke(self.request, *options)
            self.assertIn("standard Windows user", err)
            self.assertIn("Running WBSM as administrator will not help", err)
            self.assertIn("Windows picker locally", err)
            self.assertIn("this session only", err)
            self.assertNotIn("APPROVE", err)
            self.ssh.assert_called_once()
        self.ssh.reset_mock()
        self.ssh.side_effect = [self.reply(self.review), self.reply(b"private diagnostic", 50)]
        _, err = self.invoke(self.request, "--via-api")
        self.assertIn(owner._ERRORS["app-elevated"], err)
        self.assertEqual(self.ssh.call_count, 2)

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
