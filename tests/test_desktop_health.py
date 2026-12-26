"""Desktop health is per GUI instance, volatile, read-only and fail-closed."""
from pathlib import Path
from types import SimpleNamespace
import json
import os
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import desktop_health as health
import management_client as wire
import remote_cli


class DesktopHealthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manager = SimpleNamespace(
            core=SimpleNamespace(CONFIG_PATH=self.root/"tasks.json"),
            settings=None, service=None, fault="", supervise=Mock(),
            listener_health=lambda: dict(listenerState="off",listenerReason="none",listenerRetries=0))

    def test_saved_grant_cannot_look_ready_until_pause_state_is_loaded(self):
        self.manager.settings = {"sshWindowRevision": "test"}
        self.manager.listener_health = lambda: dict(listenerState="starting", listenerReason="none")
        with patch("management_actions.ssh_window_allowed", return_value=True):
            self.assertEqual(health._decode(health._frame(self.manager))["windowGrant"], "unknown")

    def test_off_listener_is_distinct_from_missing_gui_and_drops_raw_faults(self):
        self.manager.fault = "sensitive-account-path"
        frame = health._frame(self.manager)
        self.assertNotIn(b"sensitive-account-path",frame)
        self.assertEqual(health._decode(frame)["windowGrant"],"unknown")
        self.assertIsNone(health._decode(frame[:40]+b"X"+frame[41:]))
        with patch.object(time,"monotonic",return_value=time.monotonic()+20):
            self.assertEqual(health._decode(frame),{"gui":"stale"})

    @unittest.skipUnless(os.name == "nt", "Windows session-local mapping")
    def test_gui_diagnostics_without_pipe_and_without_enrollment(self):
        pulse = health.Monitor(self.manager)
        root = Mock()
        try:
            pulse.tick(root)
            other = self.root/"another-instance"
            self.assertNotEqual(health.read(other)["gui"],"reporting")
            result = health.read(self.root)
            self.assertEqual(result["instance"],wire.instance_id(self.root))
            self.assertEqual(result["listenerState"],"off")
            self.assertEqual(result["windowGrant"],"not-configured")
            root.after.assert_called_once()
            self.manager.supervise.assert_called_once()
        finally:
            pulse.close()
        self.assertNotEqual(health.read(self.root)["gui"],"reporting")

    def test_controller_never_uses_wrong_instance_or_passes_credentials_on_command_line(self):
        profile = dict(host="192.0.2.7", machine="QA", port=22, account="tester",
                       pin="a"*32, instance="e"*20)
        args = SimpleNamespace(target="qa", timeout=60, api_port=8765)
        secret = "private"+"x"*25
        with patch.dict(os.environ, WBSM_API_KEY_QA=secret), patch.object(remote_cli,"_tool",return_value="ssh"), \
                patch.object(remote_cli.subprocess,"run") as run:
            def reply(**data):
                run.return_value = SimpleNamespace(returncode=0,stdout=json.dumps(data).encode())
                return remote_cli._desktop_health(args,profile)
            self.assertEqual(reply(instance=profile["instance"],gui="stale"),{"gui":"stale"})
            self.assertNotIn(secret,str(run.call_args.args))
            self.assertNotIn(secret,str(run.call_args.kwargs["env"]))
            self.assertIn("StrictHostKeyChecking=yes", run.call_args.args[0])
            with self.assertRaises(PermissionError):
                reply(instance="a"*20,gui="stale")
            with self.assertRaises(ValueError):
                reply(instance=profile["instance"],gui="reporting",window="private")
