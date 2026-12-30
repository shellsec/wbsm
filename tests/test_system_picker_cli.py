"""Picker failures stop the existing app snapshot CLI without a retry."""
import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import remote_cli as cli


class SystemPickerCliTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = stack.enter_context(tempfile.TemporaryDirectory())
        self.args = SimpleNamespace(target="qa", api_port=None, timeout=None,
                                    wbsm_screenshot=Path(folder) / "app.png")
        self.profile = dict(machine="QA", instance="e" * 20, pin="a" * 32,
                            host="192.0.2.10", port=2222, account="tester")
        self.grant = "a" * 16
        stack.enter_context(patch.dict(os.environ, WBSM_API_KEY_QA="test-primary-key-qa", clear=True))
        stack.enter_context(patch.object(cli, "_profile_path", return_value=Path(folder) / "qa.json"))
        stack.enter_context(patch.object(cli, "_tool", return_value="ssh"))
        self.ssh = stack.enter_context(patch.object(cli.subprocess, "run"))

    def test_filename_lookup_stops_with_local_instructions(self):
        for state, hint in (("elevated", "Windows picker locally"),
                            ("picker-ended", "select the same window again"),
                            ("picker-unavailable", "cannot verify the exact window"),
                            ("picker-no-frame", "no usable image")):
            with self.subTest(state=state):
                self.ssh.reset_mock()
                row = dict(grant=self.grant, app="sample.exe", state=state)
                self.ssh.return_value = subprocess.CompletedProcess([], 0, json.dumps({"applications": [row]}).encode())
                with self.assertRaisesRegex(ConnectionError, hint):
                    cli._app_screenshot_grant(self.args, self.profile, row["app"])
                self.ssh.assert_called_once()
                self.assertFalse(self.args.wbsm_screenshot.exists())

    def test_direct_grant_failure_has_fixed_hint_and_no_image(self):
        for state, hint in (("picker-ended", "Windows picker locally"),
                            ("picker-unavailable", "cannot verify the exact window"),
                            ("picker-no-frame", "no usable image")):
            with self.subTest(state=state):
                self.ssh.reset_mock()
                self.ssh.return_value = subprocess.CompletedProcess([], 45, f"http 409 {state}".encode())
                with self.assertRaisesRegex(ConnectionError, f"{state}: .*{hint}"):
                    cli._wbsm_screenshot(self.args, self.profile, app=self.grant)
                self.ssh.assert_called_once()
                script = base64.b64decode(self.ssh.call_args.args[0][-1]).decode("utf-16-le")
                self.assertIn(f"/remote-access/desktop/apps/{self.grant}/screenshot", script)
                self.assertIn(f"wbsm-app-v1:screenshot:{self.grant}", script)
                self.assertFalse(self.args.wbsm_screenshot.exists())
