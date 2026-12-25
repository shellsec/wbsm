"""Compatibility for SSH enrollment, without relaxing host key verification."""
import base64
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import remote_cli as cli


class HostKeyTests(unittest.TestCase):
    failed = subprocess.CompletedProcess([], 1, b"", b"choose_kex: unsupported KEX method sntrup761x25519-sha512@openssh.com")
    got_key = subprocess.CompletedProcess([], 0, b"127.0.0.1 ssh-ed25519 " + base64.b64encode(b"fixture") + b"\n", b"")

    def test_git_scan_only_for_unavailable_ssh_keyscan_or_kex(self):
        for native in ("native", None):
            with self.subTest(native=native), patch.object(cli, "_tool", return_value=native) as tool, \
                    patch.object(cli, "_git_keyscan", return_value="git-scanner"), \
                    patch.object(subprocess, "run", side_effect=([self.failed] if native else []) + [self.got_key]) as run:
                if not native:
                    tool.side_effect = FileNotFoundError()
                self.assertEqual(cli._scan_host_keys("127.0.0.1", 222), self.got_key.stdout)
                self.assertEqual(run.call_args.args[0][0], "git-scanner")
                self.assertEqual(run.call_args.args[0][-3:], ["-p", "222", "127.0.0.1"])
                self.assertEqual(run.call_count, 2 if native else 1)

    def test_no_rescan_after_key_or_network_failure(self):
        for result in (self.got_key, subprocess.CompletedProcess([], 1, b"", b"Connection refused"),
                       subprocess.CompletedProcess([], 1, self.got_key.stdout, self.failed.stderr)):
            with patch.object(cli, "_tool", return_value="native"), patch.object(cli, "_git_keyscan") as fallback, \
                    patch.object(subprocess, "run", return_value=result):
                self.assertEqual(cli._scan_host_keys("127.0.0.1", 22), result.stdout)
                fallback.assert_not_called()

    def test_git_key_still_needs_to_match_trusted_fingerprint(self):
        info = {"host": "fixture", "enabled": True, "account": "demo",
                "hostKeyFingerprints": ["SHA256:" + "A"*43]}
        with patch.object(cli, "_read_utf8", return_value=json.dumps(info)), \
                patch.object(cli, "_tool", return_value="native"), \
                patch.object(cli, "_git_keyscan", return_value="git-scanner"), \
                patch.object(subprocess, "run", side_effect=[self.failed, self.got_key]), \
                patch.object(cli, "_verify") as verify, patch.object(cli, "_save") as save:
            with self.assertRaisesRegex(ValueError, "No verified server key"):
                cli._enroll("fixture", Path("-"), "127.0.0.1:22", None)
            verify.assert_not_called()
            save.assert_not_called()
