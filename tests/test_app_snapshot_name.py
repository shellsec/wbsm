"""Exercise exact filename selection with stubbed SSH and a temporary alias."""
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

import remote_cli as cli


APP = "sublime_text.exe"
READY = dict(app=APP, grant="a"*16, state="ready")
OTHER = dict(app="unrelated.exe", grant="b"*16, state="ready")
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"IEND\xaeB\x60\x82"
CAPTURE = subprocess.CompletedProcess([], 0, b"c"*32 + b" " + base64.b64encode(PNG))


def listing(*rows):
    return subprocess.CompletedProcess([], 0, json.dumps({"applications": rows}).encode())


class AppSnapshotNameTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.out = root / "snapshot.png"
        self.alias = root / "qa.json"
        self.alias.write_text(json.dumps(dict(machine="QA", host="192.0.2.10", port=2222,
                                              account="tester", pin="a"*32, instance="e"*20)), "utf-8")
        stack.enter_context(patch.dict(os.environ, WBSM_API_KEY_QA="test-primary-key-qa",
                                       WBSM_MANAGEMENT_KEY_QA="unused", clear=True))
        stack.enter_context(patch.object(cli, "_profile_path", return_value=self.alias))
        stack.enter_context(patch.object(cli, "_tool", return_value="ssh"))
        stack.enter_context(patch.object(cli, "_management_key", side_effect=AssertionError("Owner lookup")))
        self.ssh = stack.enter_context(patch.object(cli.subprocess, "run"))

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["remote_cli.py", "qa", *args]), redirect_stdout(out), redirect_stderr(err):
            code = cli.main()
        for value in (OTHER["app"], OTHER["grant"]):
            self.assertNotIn(value, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def capture(self, selector=APP, *extra):
        return self.invoke("--app-screenshot", selector, str(self.out), *extra)

    def test_only_grant_id_crosses_wire_after_exact_case_insensitive_match(self):
        self.ssh.side_effect = [listing(OTHER, READY), CAPTURE]
        code, out, err = self.capture("Sublime_Text.EXE", "--api-port", "8811")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), dict(target="app-"+READY["grant"], operationId="c"*32, path=str(self.out)))
        self.assertEqual(self.out.read_bytes(), PNG)
        self.assertEqual(self.ssh.call_count, 2)
        for call, proof in zip(self.ssh.call_args_list, ("list:-", "screenshot:"+READY["grant"])):
            cmd = call.args[0]
            self.assertIn("StrictHostKeyChecking=yes", cmd)
            script = base64.b64decode(cmd[-1]).decode("utf-16-le")
            self.assertIn("wbsm-app-v1:" + proof, script)
            self.assertNotIn(APP, script.lower())
            self.assertEqual(json.loads(call.kwargs["input"]),
                             dict(primary="test-primary-key-qa", machine="QA", instance="e"*20, port=8811))

    def test_legacy_grant_skips_list(self):
        self.ssh.return_value = CAPTURE
        self.assertEqual(self.capture(READY["grant"])[0], 0)
        self.ssh.assert_called_once()
        self.assertEqual(self.out.read_bytes(), PNG)

    def test_ambiguous_unapproved_and_invalid_lists_stop_after_lookup(self):
        for rows, reason in (
                ([OTHER, dict(READY, app="my_"+APP)], "No approved grant"),
                ([READY, dict(OTHER, app=APP.upper())], "Multiple grants"),
                ([READY, dict(OTHER, app=APP, state="paused")], "Multiple grants"),
                ([READY, dict(OTHER, grant=READY["grant"])], "ambiguous"),
                ([dict(READY, grant="-")], "Invalid application list"),
                ([dict(READY, title="private")], "Invalid application list")):
            with self.subTest(rows=rows):
                self.ssh.reset_mock()
                self.ssh.return_value = listing(*rows)
                code, out, err = self.capture()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(reason, err)
                self.ssh.assert_called_once()
                self.assertFalse(self.out.exists())

    def test_non_ready_states_never_resume_request_or_capture(self):
        for state, hint in (("paused", "paused"), ("local-pause", "paused locally"),
                            ("not-open", "not open"), ("minimized", "Restore"),
                            ("multiple-windows", "Multiple"), ("private", "not ready")):
            with self.subTest(state=state):
                self.ssh.reset_mock()
                self.ssh.return_value = listing(OTHER, dict(READY, state=state))
                code, out, err = self.capture()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(hint, err)
                self.assertNotIn("private", err)
                self.ssh.assert_called_once()
                self.assertFalse(self.out.exists())

    def test_capture_denied_after_lookup_never_retries(self):
        self.ssh.side_effect = [listing(READY), subprocess.CompletedProcess([], 48, b"")]
        self.assertEqual(self.capture()[0], 1)
        self.assertEqual(self.ssh.call_count, 2)
        self.assertFalse(self.out.exists())

    def test_list_denied_never_falls_back_to_other_credentials_or_capture(self):
        self.ssh.return_value = subprocess.CompletedProcess([], 45, b"http 403")
        code, out, err = self.capture()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("permission", err)
        self.ssh.assert_called_once()
        self.assertFalse(self.out.exists())

    def test_invalid_names_output_pins_and_control_selectors_never_open_ssh(self):
        for name in ("", "-", "*", "sublime*", "sublime_text", "../"+APP, "C:\\"+APP, APP+"\n", "x"*73+".exe"):
            self.assertEqual(self.capture(name)[0], 1, repr(name))
        for action in ("--pause-app-screenshot", "--resume-app-screenshot"):
            self.assertEqual(self.invoke(action, APP)[0], 1)
        self.assertEqual(self.invoke("--app-screenshot", APP, str(self.alias))[0], 1)
        self.out.write_bytes(b"original")
        self.assertEqual(self.capture()[0], 1)
        self.assertEqual(self.out.read_bytes(), b"original")
        self.out.unlink()
        self.alias.unlink()
        self.assertEqual(self.capture()[0], 1)
        self.ssh.assert_not_called()

    def test_existing_mode_and_argument_exclusions_hold(self):
        for extra in (("--app-snapshots",), ("--request-app-snapshot", APP), ("--instance", "b"*20),
                      ("--data", "{}"), ("--password-prompt",), ("--api-port", "65536")):
            with self.assertRaises(SystemExit) as exc:
                self.capture(APP, *extra)
            self.assertEqual(exc.exception.code, 2)
        self.ssh.assert_not_called()
