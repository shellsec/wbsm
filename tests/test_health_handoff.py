"""Separate the GUI diagnostic pin from the authority to manage or capture."""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import remote_cli as cli


class HealthHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.alias = Path(tmp.name) / "qa.json"
        self.instance = "e" * 20
        self.args = SimpleNamespace(target="qa", api_port=8765, timeout=40)
        key = b"only a fingerprint fixture"
        fp = "SHA256:" + base64.b64encode(hashlib.sha256(key).digest()).decode("ascii").rstrip("=")
        self.info = dict(host="QA", account="tester", enabled=True, ports=[22],
                         addresses=["192.0.2.7"], hostKeyFingerprints=[fp],
                         sshCommands=["ssh -p 22 -l tester 192.0.2.7"],
                         desktopHealth=dict(instance=self.instance, sshWindowGranted=True))
        self.keys = b"host ssh-ed25519 " + base64.b64encode(key)

    def enroll(self, info):
        with patch.object(cli, "_read_utf8", return_value=json.dumps(info)), \
                patch.object(cli, "_scan_host_keys", return_value=self.keys), \
                patch.object(cli, "_verify", return_value={}), \
                patch.object(cli, "_profile_path", return_value=self.alias):
            cli._enroll("qa", "-", None, None)
        return json.loads(self.alias.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "Windows GUI")
    def test_listener_off_still_provides_a_health_handoff(self):
        import remote_access as ra
        with patch.object(ra, "_browser_handoff", return_value={"status":"not-ready"}), \
                patch.object(ra.cua_session, "session_inventory", return_value={"remote":"requires-local-share"}), \
                patch.object(ra.desktop_mcp, "is_ready", return_value=False):
            info = ra._connection_handoff(self.info, service_status="Running", health_instance=self.instance)
        self.assertNotIn("remoteManagement", info)
        self.assertNotIn("--manage status", info["aiInstructions"])
        self.assertIn("--desktop-health", info["aiInstructions"])
        self.assertEqual(info["desktopHealth"]["instance"], self.instance)
        self.assertEqual(self.enroll(info)["desktopHealthInstance"], self.instance)

    def test_health_only_alias_cannot_use_management_or_screenshot(self):
        profile = self.enroll(self.info)
        self.assertIsNone(profile.get("instance"))
        self.assertNotIn("sshWindowGranted", profile)
        with patch.dict(os.environ, WBSM_API_KEY_QA="x"*30, WBSM_MANAGEMENT_KEY_QA="y"*30), \
                patch.object(cli, "_tool", return_value="ssh"), patch.object(cli.subprocess, "run") as run:
            for fn in (cli._management_key, cli._cua_status, cli._wbsm_screenshot, cli._desktop):
                with self.assertRaises(PermissionError):
                    fn(self.args, profile)
            run.assert_not_called()
            run.return_value.returncode = 0
            run.return_value.stdout = json.dumps(dict(instance=self.instance, gui="not-reporting")).encode()
            self.assertEqual(cli._desktop_health(self.args, profile), {"gui":"not-reporting"})
            run.return_value.stdout = json.dumps(dict(instance="a"*20, gui="not-reporting")).encode()
            with self.assertRaises(PermissionError):
                cli._desktop_health(self.args, profile)

    def test_conflicting_or_malformed_diagnostic_pins_rejected_before_ssh(self):
        managed = dict(self.info, remoteManagement=dict(instance=self.instance))
        for value in ("", [], {}, {"instance":True}, {"instance":"wrong"}, {"instance":"f"*20}):
            with self.subTest(value=value), self.assertRaises((ValueError, PermissionError)):
                self.enroll(dict(managed, desktopHealth=value))
        self.assertFalse(self.alias.exists())
        with self.assertRaises(PermissionError):
            cli._desktop_health(self.args, dict(instance=self.instance, desktopHealthInstance="f"*20))

    def test_existing_management_aliases_keep_their_scope(self):
        info = dict(self.info, remoteManagement=dict(instance=self.instance, sshWindowGranted=True))
        for _ in range(2):
            profile = self.enroll(info)
            self.assertEqual(profile["instance"], self.instance)
            self.assertTrue(profile["sshWindowGranted"])
            self.assertEqual(cli._health_instance(profile), self.instance)
            info.pop("desktopHealth", None)


if __name__ == "__main__":
    unittest.main()
