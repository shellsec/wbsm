"""Exercise the SSH snapshot switches without launching SSH or reading real aliases."""
import base64
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from build_ai_plugin import build_plugin
import remote_cli as cli


PAUSE = "--pause-wbsm-screenshot"
RESUME = "--resume-wbsm-screenshot"


class ControllerPackageTests(unittest.TestCase):
    def test_packaged_controller_has_matching_window_protocol(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "wbsm-operations"
            build_plugin(output, "http://127.0.0.1:8765/mcp")
            for filename in ("remote_cli.py", "management_client.py"):
                self.assertEqual((output / filename).read_bytes(),
                                 Path(cli.__file__).with_name(filename).read_bytes())
            self.assertEqual(set(cli.management.WINDOW_SWITCHES.values()),
                             {"desktop.wbsm.pause", "desktop.wbsm.resume"})
            for option in (PAUSE, RESUME):
                self.assertIn(option, (output / "remote_cli.py").read_text("utf-8"))


class WindowControlsCliTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.alias = root / "qa-pc.json"
        self.profile = dict(machine="QA", host="192.0.2.10", port=2222, account="tester",
                            pin="a" * 32, instance="b" * 20)
        self.alias.write_text(json.dumps(self.profile), encoding="utf-8")
        self.primary = "alias-primary-key-for-tests"
        self.owner = "wbsm-m1-" + self.profile["instance"] + "-" + "k" * 43
        self.keys = dict(WBSM_API_KEY_QA_PC=self.primary, WBSM_API_KEY="global-primary-key-for-tests",
                         WBSM_MANAGEMENT_KEY_QA_PC=self.owner, WBSM_MANAGEMENT_KEY=self.owner)
        stack.enter_context(patch.dict(os.environ, self.keys, clear=True))
        stack.enter_context(patch.object(cli, "_profile_path", return_value=self.alias))
        stack.enter_context(patch.object(cli, "_tool", return_value="ssh"))
        stack.enter_context(patch.object(cli, "_management_key",
                                         side_effect=AssertionError("Unexpected management key lookup")))
        self.ssh = stack.enter_context(patch.object(cli.subprocess, "run"))
        self.ssh.return_value.returncode = 0

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["remote_cli.py", "qa-pc", *args]), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main()
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, expected, err.getvalue())
        for secret in self.keys.values():
            self.assertNotIn(secret, out.getvalue() + err.getvalue())
        if expected:
            self.assertEqual(out.getvalue(), "")
            self.assertTrue(err.getvalue())
        return out.getvalue()

    def test_switches_use_pinned_ssh_and_send_only_primary_key_on_stdin(self):
        for action, state, changed in (("pause", "paused", True), ("resume", "enabled", False)):
            with self.subTest(action=action):
                self.ssh.reset_mock()
                receipt = dict(operationId="c" * 32, state=state, changed=changed)
                self.ssh.return_value.stdout = json.dumps(receipt).encode()
                out = self.invoke(f"--{action}-wbsm-screenshot", "--api-port", "8811", "--timeout", "35")
                self.assertEqual(json.loads(out), receipt)
                self.ssh.assert_called_once()
                cmd = self.ssh.call_args.args[0]
                opts = self.ssh.call_args.kwargs
                self.assertEqual(opts["timeout"], 35)
                self.assertFalse(opts["shell"])
                self.assertEqual(json.loads(opts["input"]), dict(primary=self.primary, machine="QA",
                                                                  instance="b" * 20, port=8811))
                self.assertTrue(opts["input"].endswith(b"\n"))
                self.assertTrue(self.keys.keys().isdisjoint(opts["env"]))
                known = self.alias.parent / (self.profile["pin"] + ".known_hosts")
                self.assertIn('UserKnownHostsFile="' + known.as_posix().replace("%", "%%") + '"', cmd)
                for arg in ("tester@192.0.2.10", "2222", "HostKeyAlias=wbsm-" + self.profile["pin"],
                            "GlobalKnownHostsFile=none", "BatchMode=yes", "StrictHostKeyChecking=yes",
                            "ClearAllForwardings=yes",
                            "ForwardAgent=no", "ForwardX11=no"):
                    self.assertIn(arg, cmd)
                script = base64.b64decode(cmd[cmd.index("-EncodedCommand") + 1]).decode("utf-16-le")
                self.assertIn("/remote-access/desktop/wbsm/" + action, script)
                self.assertIn("wbsm-ssh-window-" + action + "-v1", script)
                self.assertIn("[Console]::ReadLine()", script)
                for secret in self.keys.values():
                    self.assertNotIn(secret, str(cmd) + script + str(opts["env"]))

    def test_primary_key_alone_works_without_management_credentials(self):
        with patch.dict(os.environ, {"WBSM_API_KEY": self.primary}, clear=True):
            receipt = dict(operationId="e" * 32, state="enabled", changed=True)
            self.ssh.return_value.stdout = json.dumps(receipt).encode()
            self.assertEqual(json.loads(self.invoke(RESUME)), receipt)
            request = json.loads(self.ssh.call_args.kwargs["input"])
            self.assertEqual(request["port"], 8765)
            self.assertEqual(request["primary"], self.primary)
            self.assertNotIn("management", request)

    def test_missing_or_invalid_pins_fail_before_ssh(self):
        self.alias.unlink()
        self.invoke(PAUSE, expected=1)
        for invalid in (dict(instance=None, desktopHealthInstance="b" * 20),
                        dict(instance="wrong"), dict(pin="../bad")):
            with self.subTest(invalid=invalid):
                self.alias.write_text(json.dumps(dict(self.profile, **invalid)), encoding="utf-8")
                self.invoke(RESUME, expected=1)
        self.ssh.assert_not_called()

    def test_management_key_cannot_replace_missing_or_invalid_primary(self):
        for key in ("", "short", "invalid primary key"):
            with self.subTest(key=key), patch.dict(os.environ, WBSM_API_KEY_QA_PC=key, WBSM_API_KEY=""):
                self.invoke(PAUSE, expected=1)
        self.ssh.assert_not_called()

    def test_switches_are_exclusive_and_reject_unrelated_arguments(self):
        self.invoke(PAUSE, RESUME, expected=2)
        for switch in (PAUSE, RESUME):
            for extra in (("--wbsm-screenshot", "capture.png"), ("--manage", "status"), ("--cua-status",),
                          ("--desktop-health",), ("--script", "-"), ("--data", "-"), ("--no-wait",),
                          ("--request-id", "d" * 32), ("--password-prompt",), ("--directory", "."),
                          ("--data", "{}"), ("--directory=",), ("--request-id=",), ("--endpoint=",),
                          ("--endpoint", "192.0.2.7:22"), ("--identity", "key"), ("--timeout", "0"),
                          ("--api-port", "0"), ("--api-port", "65536")):
                with self.subTest(switch=switch, extra=extra):
                    self.invoke(switch, *extra, expected=2)
        self.ssh.assert_not_called()

    def test_invalid_or_mismatched_receipts_are_rejected(self):
        valid = dict(operationId="c" * 32, state="paused", changed=True)
        for reply in ([], {}, dict(valid, operationId="invalid"), dict(valid, operationId=12),
                      dict(valid, changed=1), dict(valid, changed="true"), dict(valid, state="enabled"),
                      dict(valid, extra=self.primary)):
            with self.subTest(reply=reply):
                self.ssh.return_value.stdout = json.dumps(reply).encode()
                self.invoke(PAUSE, expected=1)
        self.ssh.return_value.stdout = json.dumps(valid).encode()
        self.invoke(RESUME, expected=1)
        self.ssh.return_value.stdout = b"not JSON"
        self.invoke(RESUME, expected=1)

    def test_denial_never_retries_with_management_key_or_echoes_remote_output(self):
        for code, raw in ((44, self.primary.encode()), (45, b"http 403"), (48, self.owner.encode())):
            with self.subTest(code=code):
                self.ssh.reset_mock()
                self.ssh.return_value.returncode = code
                self.ssh.return_value.stdout = raw
                self.invoke(RESUME, expected=1)
                self.ssh.assert_called_once()
                self.assertNotIn("management", json.loads(self.ssh.call_args.kwargs["input"]))


if __name__ == "__main__":
    unittest.main()
