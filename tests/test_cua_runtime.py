import json
import os
import secrets
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import cua_runtime as rt


@unittest.skipUnless(os.name == "nt", "Windows desktop")
class DesktopTests(unittest.TestCase):
    def setUp(self):
        import cua_session as cs
        self.cs = cs
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_invalid_zip_does_not_replace_current_install(self):
        dest = self.root/"managed"
        dest.mkdir()
        (dest/"wbsm.json").write_bytes(b'{"owner":"WBSM-Cua"}')
        exe = rt.executable(self.root)
        exe.write_bytes(b"keep")
        archive = self.root/"test.zip"
        archive.write_bytes(b"fake")
        with self.assertRaisesRegex(ValueError,"SHA-256"):
            rt.install(self.root,Mock(),archive)
        self.assertEqual(exe.read_bytes(),b"keep")
        with self.assertRaises(ValueError):
            rt.local_config(self.root)
        (dest/"unknown").touch()
        with self.assertRaises(ValueError):
            rt.uninstall(self.root)
        self.assertTrue(exe.exists())
        (dest/"unknown").unlink()
        rt.uninstall(self.root)
        self.assertFalse(dest.exists())
        self.assertTrue(archive.exists())

    def test_architecture_and_preflight(self):
        for arch in rt.BUILDS:
            with patch.object(rt,"architecture",return_value=arch):
                artifact=rt.artifact()
                self.assertTrue(artifact["url"].endswith(arch+".zip"))
                self.assertEqual(len(artifact["sha256"]),64)
        with patch.object(rt,"architecture",return_value=None),patch.object(rt,"_download") as download:
            self.assertRaises(RuntimeError,rt.install,self.root,Mock())
            download.assert_not_called()

    def test_share_scopes(self):
        def call(tool, args, control=False):
            return self.cs.permitted(dict(jsonrpc="2.0",method="tools/call",
                                           params=dict(name=tool,arguments=args)),control)
        self.assertTrue(call("computer",{}))
        self.assertTrue(call("computer",{"query":"statistics"}))
        for field in ("actions","stop","replay","view","pid","launch","record"):
            self.assertFalse(call("computer",{field:True}))
        self.assertTrue(call("computer",{"actions":[]},True))
        for tool in ("browser","apps","recording","run_script"):
            self.assertFalse(call(tool,{},True))

    def test_windows_rejects_pipe_client_with_different_sid(self):
        cs = self.cs
        name = "wbsm-cua-" + secrets.token_hex(16)
        other = "S-1-5-21-111111111-222222222-333333333-1005"
        self.assertNotEqual(cs.identity()[0], other)
        pipe = cs.create_pipe(name, other)
        try:
            with self.assertRaises(PermissionError):
                with open("\\\\.\\pipe\\" + name, "r+b", buffering=0):
                    pass
        finally:
            cs.kernel.CloseHandle(pipe)

    def test_disconnected_rdp_is_not_an_interactive_desktop(self):
        with patch.object(self.cs, "session_active", return_value=False):
            self.assertFalse(self.cs.desktop_open())

    def test_no_injection_or_host_key_bypass(self):
        name="wbsm-cua-"+"0"*32
        for host in ("-oProxyCommand=x","a&x","bad%h","x y"):
            self.assertRaises(ValueError,self.cs.ssh_config,"wbsm-test",host,22,name)
        config=self.cs.ssh_config("wbsm-test","host.local",2222,name)["mcpServers"]["wbsm-app"]
        self.assertIn("StrictHostKeyChecking=yes",config["args"])
        self.assertIn("BatchMode=yes",config["args"])
        self.assertNotIn("password",json.dumps(config))
        self.assertRaises(ValueError,self.cs.client_args,"bad")

    def test_account_changed_lock_and_expiry(self):
        cs=self.cs
        with patch.object(cs,"account_sid",return_value="S-1-5-123") as sid, \
                patch.object(cs,"desktop_open",return_value=True) as desktop, \
                patch.object(cs,"identity",return_value=("S-1-5-999",False)) as ident:
            grant=Mock(return_value=True)
            share=cs.Share("wbsm-a",Mock(),True,grant)
            self.assertTrue(share.valid())
            ident.return_value=("S-1-5-999",True)
            self.assertFalse(share.valid())
            share.control=False
            self.assertTrue(share.valid())
            desktop.return_value=False
            self.assertFalse(share.valid())
            desktop.return_value=True
            sid.return_value="S-1-5-124"
            self.assertFalse(share.valid())
            sid.return_value=share.sid
            grant.return_value=False
            self.assertFalse(share.valid())
            grant.return_value=True
            share.deadline=0
            self.assertFalse(share.valid())

    def test_handoff_exposes_only_authorized_waiting_endpoint(self):
        import remote_access as ra
        conn=dict(account="wbsm-a",enabled=True,host="host",addresses=["127.0.0.1"],ports=[2222])
        share=Mock(state="waiting",account="wbsm-a",deadline=1e12,control=False)
        share.name="wbsm-cua-"+"1"*32
        share.stop.is_set.return_value=False
        with patch.object(self.cs,"inventory",side_effect=lambda _:dict(installed=True)):
            def info():
                return ra._connection_handoff(conn,service_status="Running",app_share=share)["desktopEnvironment"]
            self.assertIn("mcpConfig",info())
            self.assertEqual(info()["permission"],"view")
            share.state="connected"
            self.assertNotIn("mcpConfig",info())
            share.state="waiting"
            share.account="wbsm-b"
            self.assertNotIn("mcpConfig",info())
            share.account="wbsm-a"
            share.stop.is_set.return_value=True
            self.assertNotIn("mcpConfig",info())
