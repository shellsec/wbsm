import json
import hashlib
import os
import secrets
from pathlib import Path
import tempfile
import unittest
import zipfile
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

    def test_main_window_requires_exact_hwnd_and_window_only_backend_without_input(self):
        meta = dict(window=100, source="Windows Graphics Capture", requested=0, attempted=0, completed=0)
        def frame(**changes):
            return {"_meta": {"ai.cua/live": dict(meta, **changes)}}
        with patch.object(rt, "_check_png_frame", return_value="ok") as check:
            self.assertEqual(rt.check_wbsm_frame(frame(), 100), "ok")
            for bad in (None, {}, frame(window=9), frame(source="Desktop"), frame(window="100"),
                        frame(requested=1),frame(attempted=1),frame(completed=1)):
                with self.assertRaises(rt.DriverFrameError):
                    rt.check_wbsm_frame(bad, 100)
            check.assert_called_once_with(frame(),2560,4096)

    def test_main_window_fails_closed_for_locked_desktop_and_open_dialog(self):
        with patch.object(self.cs, "desktop_open", return_value=False):
            with self.assertRaisesRegex(RuntimeError,"interactive-desktop-required"):
                self.cs._main_window(123)
        with patch.object(self.cs, "desktop_open", return_value=True), patch.object(self.cs, "user") as user, \
                patch.object(self.cs, "_window_unavailable", return_value="") as unavailable:
            user.GetAncestor.return_value = 400
            def title(_handle, out, _length):
                out.value = "WBSM"
                return len(out.value)
            user.GetWindowTextW.side_effect = title
            def get_pid(_hwnd, pid):
                pid._obj.value = os.getpid()
                return 1
            user.GetWindowThreadProcessId.side_effect = get_pid
            user.IsIconic.return_value = False
            user.EnumWindows.side_effect = lambda visit, _: visit(400,0)
            self.assertEqual(self.cs._main_window(123),400)
            for reason in ("hidden", "minimized", "untitled"):
                unavailable.return_value = reason
                with self.assertRaisesRegex(RuntimeError, "wbsm-window-not-visible"):
                    self.cs._main_window(123)
            unavailable.return_value = ""
            user.EnumWindows.side_effect = lambda visit, _: visit(401,0)
            with self.assertRaisesRegex(RuntimeError, "wbsm-dialog-open"):
                self.cs._main_window(123)
            def composition(_handle, name, _length):
                name.value = "MSCTFIME Composition"
                return len(name.value)
            user.GetClassNameW.side_effect = composition
            self.assertEqual(self.cs._main_window(123), 400)
            user.GetWindowThreadProcessId.side_effect = None
            with self.assertRaises(PermissionError):
                self.cs._main_window(123)

    def test_window_discovery_reports_why_a_window_is_unavailable(self):
        with patch.object(self.cs, "user") as user, patch.object(self.cs.c.windll.dwmapi, "DwmGetWindowAttribute") as dwm:
            self.assertEqual(self.cs._window_unavailable(1, "   "), "untitled")
            user.IsIconic.return_value = True
            self.assertEqual(self.cs._window_unavailable(1, "app"), "minimized")
            user.IsIconic.return_value = False
            def bounds(_hwnd, out):
                out._obj.right, out._obj.bottom = 800, 600
                return True
            user.GetWindowRect.side_effect = bounds
            dwm.return_value = -1
            self.assertEqual(self.cs._window_unavailable(1, "app"), "hidden")
            dwm.return_value = 0
            self.assertEqual(self.cs._window_unavailable(1, "app"), "")

    def test_distinct_readers_can_coexist_but_writer_stays_exclusive(self):
        for first in ("share", "test", "wbsm", None):
            for second in ("share", "test", "wbsm", None):
                with self.subTest(first=first, second=second), rt._runtime_lock(self.root, usage=first):
                    if first and second and first != second:
                        with rt._runtime_lock(self.root, usage=second):
                            with self.assertRaises(OSError), rt._runtime_lock(self.root):
                                self.fail("Writer entered while readers were active")
                    else:
                        expected = rt.DriverBusy if second else OSError
                        with self.assertRaises(expected), rt._runtime_lock(self.root, usage=second):
                            self.fail("The same slot or a writer entered twice")
                    with self.assertRaises(OSError), rt._runtime_lock(self.root):
                        self.fail("A failed request released the other owner's lock")
                with rt._runtime_lock(self.root):
                    pass

    def test_capture_reports_busy_without_starting_a_second_worker(self):
        with patch.object(rt, "home", return_value=self.root), \
                patch.object(rt, "supported", return_value=True), patch.object(rt, "installed", return_value=True), \
                patch.object(self.cs, "desktop_open", return_value=True), \
                patch.object(self.cs, "account_sid", return_value="sid"), \
                patch.object(self.cs, "grant_revision", return_value="revision"), \
                patch("remote_access._load_connection_info", return_value={"enabled": True, "account": "demo"}), \
                patch.object(self.cs.Share, "_prepare_worker") as launch:
            for usage in ("test", None):
                with rt._runtime_lock(self.root, usage=usage):
                    self.assertEqual(self.cs.test_capture(), {
                        "error": "cua-runtime-busy", "stage": "runtime-lock", "status": 409})
            launch.assert_not_called()

    def fixture(self):
        # Exercise the ZIP validation, transaction and cleanup with synthetic binaries.
        archive = self.root / "driver.zip"
        spec = rt.artifact()
        with zipfile.ZipFile(archive, "w") as z:
            for name in rt.FILES:
                z.writestr(spec["name"] + "/" + name, name.encode())
        spec.update(size=archive.stat().st_size, sha256=hashlib.sha256(archive.read_bytes()).hexdigest())
        pins = (spec["size"], spec["sha256"], *(hashlib.sha256(n.encode()).hexdigest() for n in rt.FILES[:2]))
        build = patch.dict(rt.BUILDS, {rt.architecture(): pins})
        build.start()
        self.addCleanup(build.stop)
        return archive

    def test_real_file_lock_during_probe_success_does_not_break_activation(self):
        archive = self.fixture()
        handles = []
        def probe(exe, pid=None):
            self.assertEqual(exe, rt.executable(self.root))
            self.assertFalse(rt.installed(self.root))
            handles.append(exe.open("rb"))
            return ["computer"]
        try:
            with patch.object(rt, "check_stdio", side_effect=probe):
                self.assertEqual(rt.install(self.root, Mock(), archive), ["computer"])
            self.assertEqual(len(handles), 2)
            self.assertTrue(rt.installed(self.root))
            self.assertFalse(list(self.root.glob(".cua-install-*")))
        finally:
            for handle in handles:
                handle.close()

    def test_probe_failure_retries_rollback_and_restores_old_driver(self):
        archive = self.fixture()
        with patch.object(rt, "check_stdio", return_value=["computer"]):
            rt.install(self.root, Mock(), archive)
        exe = rt.executable(self.root)
        exe.write_bytes(b"previous")
        (self.root / "verified").write_text("previous-version")
        handles = []
        def fail(path, pid=None):
            handles.append(path.open("rb"))
            raise RuntimeError("MCP probe failed")
        try:
            with patch.object(rt, "check_stdio", side_effect=fail), \
                    patch.object(rt.time, "sleep", side_effect=lambda _: handles[0].close()) as wait:
                with self.assertRaisesRegex(RuntimeError, "^MCP probe failed$"):
                    rt.install(self.root, Mock(), archive)
                wait.assert_called()
        finally:
            for handle in handles:
                handle.close()
        self.assertEqual(exe.read_bytes(), b"previous")
        self.assertEqual((self.root / "verified").read_text(), "previous-version")
        self.assertFalse(list(self.root.glob(".cua-install-*")))

    def test_locked_temp_file_does_not_hide_primary_error(self):
        archive = self.fixture()
        handles = []
        def fail(path):
            handles.append((path / rt.FILES[0]).open("rb"))
            raise ValueError("probe preparation failed")
        try:
            with patch.object(rt, "_validate", side_effect=fail), patch.object(rt.time, "sleep"):
                with self.assertRaisesRegex(ValueError, "probe preparation failed"):
                    rt.install(self.root, Mock(), archive)
            self.assertFalse(rt.installed(self.root))
        finally:
            for handle in handles:
                handle.close()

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

    def _bound_share(self):
        cs = self.cs
        app = Mock(pid=73)
        with patch.object(cs, "account_sid", return_value="sid"):
            share = cs.Share("demo", lambda _: True, apps={app.pid: app}, revision="fixture")
        share.valid = Mock(return_value=True)
        share.state, share.process, share.control = "connected", app, True
        share.stack, share.driver = Mock(), Mock()
        share.driver.poll.return_value = None
        self.addCleanup(share.close)
        return share

    def test_early_pipe_disconnect_reuses_only_a_valid_preapproved_grant(self):
        cs = self.cs
        for direct, valid in ((True, True), (True, False), (False, True)):
            share = self._bound_share()
            process = share.process
            share.preapproved = direct
            if not valid:
                share.valid.side_effect = [True, False]
            with self.subTest(direct=direct, valid=valid), patch.object(share.stop, "wait", return_value=False), \
                    patch.object(cs, "kernel") as kernel, patch.object(cs.c, "get_last_error", side_effect=[232, 536, 535]):
                kernel.ConnectNamedPipe.return_value = False
                self.assertEqual(share._accept(42), direct and valid)
                if direct and valid:
                    kernel.DisconnectNamedPipe.assert_called_once_with(42)
                    self.assertEqual(kernel.ConnectNamedPipe.call_count, 3)
                else:
                    kernel.DisconnectNamedPipe.assert_not_called()
                    kernel.ConnectNamedPipe.assert_called_once_with(42, None)
                self.assertIs(share.process, process)
                self.assertTrue(share.control)

    def test_relay_preserves_desktop_startup_failure_at_bind_and_recovery(self):
        cs = self.cs
        def read(_handle, data, _length, count, _overlapped):
            data.value = b'{}\n'
            count._obj.value = len(data.value)
            return True
        for stage in ("bind", "recover"):
            share = self._bound_share()
            share.startup_stage = stage
            failure = cs.standard.DesktopStartupError({"desktop": "desktop-mcp-timeout"})
            with self.subTest(stage=stage), patch.object(cs.kernel, "ReadFile", side_effect=read), \
                    patch.object(share, "_dispatch", side_effect=failure) as dispatch, \
                    patch.object(rt, "installed_version", return_value=rt.VERSION):
                share._relay(42)
                dispatch.assert_called_once()
                self.assertTrue(share.stop.is_set())
                share.state = "ended"
                self.assertEqual(cs.startup_failure(share)["stage"], stage)
                self.assertEqual(cs.startup_failure(share)["results"], failure.results)

    def test_malformed_computer_reply_blocks_input_until_a_fresh_observation(self):
        cs = self.cs
        action = dict(view=8, actions=[{"click": {"row": 2}}])
        invalid = (None, {}, {"result": None}, {"result": {}}, {"result": {"content": []}},
                   {"result": {"content": ["PRIVATE"]}}, {"result": {"content": [{"type": "image"}]}},
                   {"result": cs.result("  ")}, {"result": cs.result("PRIVATE"), "error": {"code": -1}})
        for bad in invalid:
            share = self._bound_share()
            process = share.process
            share.need_view = False
            replacement = Mock()
            replacement.poll.return_value = None
            def reconnect(app, control):
                share.driver = replacement
            with self.subTest(bad=bad), patch.object(share, "_connect", side_effect=reconnect) as connect, \
                    patch.object(rt, "installed_version", return_value=rt.VERSION), patch.object(rt, "exit_status"), \
                    patch.object(rt, "driver_rpc", side_effect=[bad, {"result": cs.result("Current view 9")}]) as rpc:
                response = share._computer(1, {})
                self.assertTrue(response["result"]["isError"])
                self.assertNotIn("PRIVATE", str(response))
                self.assertTrue(share.need_view)
                self.assertEqual(share.capture_diagnostics["reason"], "invalid-reply")
                self.assertTrue(share._computer(2, action)["result"]["isError"])
                connect.assert_not_called()
                rpc.assert_called_once()
                self.assertFalse(share._computer(3, {})["result"]["isError"])
                connect.assert_called_once_with(process, True)
                self.assertFalse(share.need_view)
                self.assertIsNone(share.capture_diagnostics)
                self.assertEqual([call.args[1]["params"]["arguments"] for call in rpc.call_args_list], [{}, {}])

    def test_client_disconnect_discards_the_view_before_reconnecting(self):
        cs = self.cs
        share = self._bound_share()
        share.need_view = False
        with patch.object(share, "_connect") as connect, patch.object(share, "_relay") as relay, \
                patch.object(cs, "inventory", return_value=dict(installed=True)):
            share._serve_client(42)
            connect.assert_called_once_with(share.process, True)
            relay.assert_called_once_with(42)
            self.assertIsNone(share.driver)
            share.state = "waiting"
            self.assertTrue(cs.session_inventory(share.account, share)["needsObservation"])

    def test_observation_status_covers_binding_and_failed_input(self):
        cs = self.cs
        share = self._bound_share()
        def info():
            return cs.session_inventory(share.account, share)
        image = {"content": [{"type": "image", "data": "YWJj", "mimeType": "image/png"}]}
        replies = [{"result": image}, {"result": cs.result("stale view", True)}, {"result": image}, {}]
        with patch.object(cs, "inventory", side_effect=lambda _: dict(installed=True)), \
                patch.object(rt, "installed_version", return_value=rt.VERSION), patch.object(rt, "exit_status"), \
                patch.object(rt, "driver_rpc", side_effect=replies) as rpc:
            self.assertTrue(info()["needsObservation"])
            self.assertNotIn("驱动中断", cs.instructions(info()))
            self.assertEqual(share._computer(1, {})["result"], image)
            self.assertNotIn("needsObservation", info())
            action = dict(view=2, actions=[{"click": {"row": 1}}])
            self.assertTrue(share._computer(2, action)["result"]["isError"])
            self.assertTrue(info()["needsObservation"])
            self.assertEqual(share._computer(3, {})["result"], image)
            self.assertNotIn("needsObservation", info())
            error = share._computer(4, action)["result"]
            self.assertTrue(error["isError"])
            self.assertIn("Outcome unknown", error["content"][0]["text"])
            self.assertEqual(info()["captureDiagnostics"]["stage"], "input")
            self.assertTrue(info()["needsObservation"])
            self.assertTrue(share._computer(5, action)["result"]["isError"])
            self.assertEqual(rpc.call_count, 4)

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

    def test_codex_session_is_restricted_and_not_persistent(self):
        name = "wbsm-cua-" + "f"*32
        config = self.cs.ssh_config("wbsm-test", "host.local", 2222, name)
        command = self.cs.codex_command(config, name)
        self.assertTrue(command.startswith('codex -c "mcp_servers.wbsm-app-ffffffff='))
        self.assertIn("ConnectTimeout=30", command)
        self.assertIn("startup_timeout_sec=90", command)
        for option in ("StrictHostKeyChecking=yes", "BatchMode=yes", "ClearAllForwardings=yes", "ForwardAgent=no"):
            self.assertIn(option, command)
        self.assertNotIn("mcp add", command)
        self.assertNotIn("password", command.lower())
        config["mcpServers"]["wbsm-app"]["args"].append("$(hostname)")
        self.assertRaises(ValueError, self.cs.codex_command, config, name)

    def test_selected_route_and_share_permissions_in_handoff(self):
        import remote_access as ra
        conn = dict(account="ops", enabled=True, host="host", addresses=["192.0.2.10", "192.0.2.20"], ports=[2222])
        share = Mock(state="waiting", account="ops", control=True)
        share.name = "wbsm-cua-" + "a"*32
        share.process.pid = 135
        share.stop.is_set.return_value = False
        with patch.object(self.cs, "inventory", side_effect=lambda _: dict(installed=True)):
            def info(**kwargs):
                return ra._connection_handoff(conn, service_status="Running", app_share=share,
                                              desktop_endpoint=("192.0.2.20", 2222), **kwargs)
            result = info()
            self.assertEqual(result["sshCommands"], ["ssh -p 2222 -l ops 192.0.2.20", "ssh -p 2222 -l ops 192.0.2.10"])
            self.assertEqual(result["sftpCommands"][0], "sftp -P 2222 ops@192.0.2.20")
            self.assertIn("最新 view", result["aiInstructions"])
            desktop = result["desktopEnvironment"]
            self.assertEqual(desktop["endpoint"], "192.0.2.20:2222")
            self.assertIn("'192.0.2.20'", desktop["codexCommand"])
            self.assertIn("192.0.2.20", desktop["mcpConfig"]["mcpServers"]["wbsm-app"]["args"])
            self.assertTrue(desktop["singleUse"])
            self.assertNotIn("expiresAtUtc", desktop)
            self.assertNotIn("expiresInSeconds", desktop)
            self.assertIn("不设时长上限", result["aiInstructions"])
            ts = info(tailscale={"name":"pc.example.ts.net","address":"100.64.1.2"})
            self.assertEqual(ts["sshCommands"][0], "ssh -p 2222 -l ops pc.example.ts.net")
            self.assertIn("pc.example.ts.net", ts["desktopEnvironment"]["codexCommand"])
            self.assertNotIn("192.0.2.20", ts["desktopEnvironment"]["codexCommand"])
            share.control = False
            self.assertIn("禁止点击", info()["aiInstructions"])
            share.state = "connected"
            self.assertIn("不要重复连接", info()["aiInstructions"])
            self.assertNotIn("codexCommand", info()["desktopEnvironment"])
            share.state = "waiting"
            share.valid.return_value = False
            self.assertNotIn("mcpConfig", info()["desktopEnvironment"])
            self.assertNotIn("codexCommand", info()["desktopEnvironment"])

    def test_handoff_scalar_values_and_selected_port(self):
        import remote_access as ra
        info = dict(host="win",account="ops",ports=5020,addresses="192.0.2.10",hostKeyFingerprints="sample")
        actual = ra._connection_handoff(info)
        self.assertEqual(actual["sshCommands"], ["ssh -p 5020 -l ops 192.0.2.10"])
        self.assertEqual(actual["hostKeyFingerprints"], ["sample"])
        info.update(ports=[22, "5020", 5020, None, -1, True],addresses=[None, "192.0.2.10", "bad", "192.0.2.20"])
        actual = ra._connection_handoff(info, desktop_endpoint=("192.0.2.20",5020))
        self.assertEqual(actual["ports"], [22,5020])
        self.assertEqual(actual["addresses"], ["192.0.2.10","192.0.2.20"])
        self.assertEqual(actual["sshCommands"][0], "ssh -p 5020 -l ops 192.0.2.20")
        self.assertEqual(actual["sftpCommands"][0], "sftp -P 5020 ops@192.0.2.20")
        self.assertEqual(len(set(actual["sshCommands"])),4)
        self.assertFalse(ra._ssh_endpoints(dict(info,ports=[65536])))

    def test_legacy_windows_mcp_only_removes_existing_private_install(self):
        import desktop_mcp
        self.assertFalse(hasattr(desktop_mcp, "install"))
        self.assertFalse(hasattr(desktop_mcp, "config"))
        root = self.root / "Windows-MCP"
        python = root / "python"
        python.mkdir(parents=True)
        self.assertFalse(desktop_mcp.has_installation(root))
        desktop_mcp.uninstall(root)
        self.assertTrue(python.is_dir())
        other = root / "keep.txt"
        other.touch()
        driver = desktop_mcp.executable(root)
        driver.parent.mkdir(parents=True)
        driver.touch()
        self.assertTrue(desktop_mcp.has_installation(root))
        desktop_mcp.uninstall(root)
        self.assertFalse(desktop_mcp.has_installation(root))
        self.assertTrue(other.is_file())

    def test_discovery_does_not_disclose_window_title_or_accept_raw_pid(self):
        cs = self.cs
        app = Mock(pid=111)
        app.name.return_value = "sample.exe"
        label = "sample.exe · PID 111 · 腾讯 iOA confidential"
        with patch.object(cs, "windows", return_value=[(app, label)]), \
             patch.object(cs, "account_sid", return_value="S-1-5-11"):
            share = cs.Share("wbsm-a", lambda _:True)
            share.initialized = True
            def call(name, **args):
                msg = dict(method="tools/call", jsonrpc="2.0", id=5, params=dict(name=name, arguments=args))
                return json.loads(share._dispatch(None, msg))["result"]
            self.assertFalse(cs.discover(" "))
            self.assertFalse(cs.discover("*"))
            self.assertFalse(cs.discover("unknown"))
            results = call("find_app", query="ioa")
            self.assertNotIn("confidential", str(results))
            row = json.loads(results["content"][0]["text"])[0]
            self.assertEqual(set(row), {"ref", "app"})
            self.assertTrue(call("request_app", ref="111", permission="interact")["isError"])
            self.assertTrue(call("computer")["isError"])
            self.assertIsNone(share.driver)
            call("find_app", query="sample")
            self.assertTrue(call("request_app", ref=row["ref"], permission="view")["isError"])
            app.is_running.return_value = False
            self.assertTrue(call("request_app", ref=next(iter(share.matches)), permission="view")["isError"])
            self.assertIsNone(share.request)

    def test_direct_session_keeps_its_original_process_and_permissions(self):
        cs = self.cs
        app = Mock(pid=90)
        app.name.return_value = "demo.exe"
        app.is_running.return_value = True
        replacement = Mock(pid=90)
        replacement.name.return_value = "demo.exe"
        shell = Mock(pid=91)
        shell.name.return_value = "powershell.exe"
        label = "demo.exe · PID 90 · Demo"
        with patch.object(cs, "account_sid", return_value="S-1-5-11"), \
             patch.object(cs, "windows", return_value=[(app,label),(shell,"shell")]) as windows, \
             patch.object(cs, "desktop_open", return_value=True), \
             patch.object(cs.standard, "standard_target", return_value=True) as medium:
            apps = cs.session_apps()
            self.assertEqual(apps,{90:app})
            s = cs.Share("wbsm-a",lambda _:True,apps=apps)
            s.initialized = True
            apps.clear()
            def call(name, **args):
                msg = dict(method="tools/call", jsonrpc="2.0", id=5, params=dict(name=name, arguments=args))
                return json.loads(s._dispatch(None, msg))["result"]
            self.assertTrue(call("computer")["isError"])
            call("find_app",query="demo")
            ref = next(iter(s.matches))
            with patch.object(s, "_connect") as connect:
                medium.return_value = False
                self.assertTrue(call("request_app", ref=ref, permission="view")["isError"])
                medium.return_value = True
                windows.return_value = [(replacement,label)]
                call("find_app",query="demo")
                self.assertFalse(s.matches)
                windows.return_value = [(app,label)]
                call("find_app",query="demo")
                s.close()
                self.assertTrue(call("request_app",ref=next(iter(s.matches)),permission="view")["isError"])
                connect.assert_not_called()
                self.assertIsNone(s.request)

    def test_direct_ambiguous_and_empty_scope_fail_closed(self):
        cs = self.cs
        with patch.object(cs, "account_sid", return_value="S-1-5-11"), \
             patch.object(cs.standard, "standard_target", return_value=True), \
             patch.object(cs, "windows") as windows:
            apps = {pid:Mock(pid=pid) for pid in (2,3)}
            for app in apps.values():
                app.name.return_value = "sample.exe"
                app.is_running.return_value = True
            windows.return_value = [(a, "sample") for a in apps.values()]
            for scope in ({},apps):
                share = cs.Share("wbsm-a",lambda _:True,apps=scope)
                share.initialized = True
                msg = dict(method="tools/call",jsonrpc="2.0",id=9,
                           params=dict(name="find_app", arguments=dict(query="sample")))
                share._dispatch(None,msg)
                self.assertFalse(share.matches)
                self.assertTrue(share.preapproved)

    def test_interaction_can_only_be_granted_for_eligible_request(self):
        cs = self.cs
        for requested, reason in [(False, ""), (True, "elevated app")]:
            req = cs.Request(Mock(), "title", requested, reason)
            req.decide("interact")
            self.assertIsNone(req.decision)
        req = cs.Request(Mock(), "title", True, "")
        req.decide("view")
        req.decide("interact")
        self.assertEqual(req.decision, "view")
        with patch.object(cs, "identity", return_value=("sid",True)), \
             patch.object(cs.standard, "can_interact", return_value=True), \
             patch.object(cs.standard, "standard_target", return_value=False) as target:
            self.assertTrue(cs.interact_reason(Mock(pid=22)))
            target.return_value = True
            self.assertFalse(cs.interact_reason(Mock(pid=22)))

    def test_worker_prefers_linked_token_and_retries_actual_launch(self):
        std = self.cs.standard
        exe = self.root / "cua-driver.exe"
        schema = {"name": "computer"}
        with patch.object(std, "check_limited_driver", return_value=schema) as probe:
            self.assertEqual(std.prepare_worker(True, exe), ("linked", schema))
            probe.assert_called_once_with(exe, "linked", stop=None, guard=None)
        with patch.object(std, "check_limited_driver", side_effect=[PermissionError("No split UAC token"), schema]) as probe:
            self.assertEqual(std.prepare_worker(True, exe), ("restricted", schema))
            self.assertEqual([call.args[1] for call in probe.call_args_list], ["linked", "restricted"])
        with patch.object(std, "check_limited_driver", side_effect=[False, PermissionError("blocked")]):
            with self.assertRaisesRegex(PermissionError, "linked: MCP handshake failed, restricted: blocked"):
                std.prepare_worker(True, exe)

    def test_limited_probe_reuses_schema_without_an_elevated_second_launch(self):
        from contextlib import nullcontext
        cs = self.cs
        schema = {"name":"computer","description":"app","inputSchema":{"properties":{}}}
        with patch.object(cs, "account_sid", return_value="S-1-5-11"), \
             patch.object(cs, "identity", return_value=("S-1-5-99", True)), \
             patch.object(rt, "_runtime_lock", return_value=nullcontext()), \
             patch.object(rt, "_validate"), patch.object(rt,"check_stdio") as other, \
             patch.object(cs.standard, "check_limited_driver", return_value=schema) as probe, \
             patch.object(cs, "desktop_open", return_value=True), \
             patch.object(cs, "create_pipe", side_effect=OSError("test boundary")) as pipe:
            share = cs.Share("wbsm-a", lambda _:True, apps={42:Mock()})
            share._run()
            self.assertEqual(share.error,"test boundary")
            self.assertEqual(share.worker_mode, "linked")
            self.assertEqual(share.catalog["tools"][-1]["name"], "computer")
            probe.assert_called_once()
            other.assert_not_called()
            pipe.assert_called_once()

    def test_driver_rejects_wrong_version_and_unscoped_catalog(self):
        info = {"name":"cua-driver","version":"unexpected"}
        hello = {"result":{"serverInfo":info}}
        with patch.object(rt,"driver_rpc",return_value=hello):
            with self.assertRaisesRegex(ValueError,"version"):
                rt.initialize_app_driver(Mock())
        info["version"] = rt.VERSION
        with patch.object(rt,"driver_rpc",side_effect=[hello,None,{"result":{"tools":[{"name":"apps"}]}}]):
            with self.assertRaisesRegex(ValueError,"tool list"):
                rt.initialize_app_driver(Mock(), catalog=True)

    def test_driver_handshake_timeout_terminates_pending_worker(self):
        import threading
        driver, ended = Mock(), threading.Event()
        driver.terminate.side_effect = ended.set
        driver.stdout.readline.side_effect = lambda _: b"" if ended.wait(2) else b"{}"
        with self.assertRaisesRegex(TimeoutError,"Handshake timed out"):
            rt.initialize_app_driver(driver,timeout=.05)
        driver.terminate.assert_called_once()

    def test_worker_termination_does_not_repeat_pending_windows_call(self):
        std = self.cs.standard
        worker = std.Worker(42, None, None)
        with patch.object(worker, "poll", return_value=None), \
             patch.object(std._winapi, "TerminateProcess", side_effect=[PermissionError(), None]) as stop:
            self.assertRaises(PermissionError, worker.terminate)
            worker.terminate()
            worker.terminate()
            self.assertEqual(stop.call_count, 2)

    def test_worker_rejects_wrong_session_user_or_elevation(self):
        std = self.cs.standard
        own, child = 10, 20
        def number(token, kind):
            return 1 if kind == 8 else token
        with patch.object(std, "info", side_effect=lambda t,k,b:b), \
             patch.object(std, "number", side_effect=number) as get, \
             patch.object(std, "standard", return_value=True) as medium, \
             patch.object(std.adv, "EqualSid", return_value=True) as same:
            self.assertRaises(PermissionError, std.validate_worker, own, child)
            get.side_effect = None
            get.return_value = 1
            same.return_value = False
            self.assertRaises(PermissionError, std.validate_worker, own, child)
            same.return_value = True
            medium.return_value = False
            self.assertRaises(PermissionError, std.validate_worker, own, child)
            medium.return_value = True
            std.validate_worker(own, child)

    def test_unverified_direct_share_never_opens_pipe(self):
        cs = self.cs
        from contextlib import nullcontext
        with patch.object(cs, "account_sid", return_value="S-1-5-11"), \
             patch.object(cs, "desktop_open", return_value=True), \
             patch.object(cs, "identity", return_value=("S-1-5-99", True)), \
             patch.object(rt, "_runtime_lock", return_value=nullcontext()), \
             patch.object(rt, "_validate"), patch.object(cs, "create_pipe") as pipe, \
             patch.object(cs.standard, "prepare_worker", side_effect=PermissionError("restricted: WinError 5")):
            share = cs.Share("wbsm-a", lambda _:True, apps={42:Mock()})
            share._run()
            pipe.assert_not_called()
            self.assertEqual(share.state, "ended")
            self.assertIn("WinError 5", share.error)
            self.assertFalse(share.can_control)

    def test_discovery_instructions(self):
        cs = self.cs
        for phase in ("waiting", "connected"):
            text = cs.instructions(dict(remote=phase, permission="discover"))
            self.assertIn("find_app", text)
            self.assertIn("request_app", text)
            self.assertNotIn("PID None", text)

    def test_share_outlives_old_limit_while_waiting_and_controlling(self):
        cs = self.cs
        app = Mock(pid=123)
        app.is_running.return_value = True
        with patch.object(cs, "time") as clock, patch.object(cs, "desktop_open", return_value=True), \
                patch.object(cs, "account_sid", return_value="S-1-5-123"), \
                patch.object(cs.standard, "standard_target", return_value=True), \
                patch.object(cs, "interact_reason", return_value=""):
            for scope in (None, {123: app}):
                with self.subTest(direct=scope is not None):
                    clock.monotonic.return_value = 100
                    share = cs.Share("wbsm-a", lambda _: True, apps=scope)
                    share.state = "waiting"
                    clock.monotonic.return_value += 3600
                    self.assertTrue(share.valid())
                    share.state, share.process, share.control = "connected", app, True
                    clock.monotonic.return_value += 86400
                    self.assertTrue(share.valid())
                    share.close()
                    self.assertFalse(share.valid())

    def test_late_approval_still_denied_with_no_session_limit(self):
        cs = self.cs
        app = Mock(pid=42)
        with patch.object(cs, "time") as clock, patch.object(cs, "account_sid", return_value="S-1-5-42"), \
                patch.object(cs, "windows", return_value=[(app, "demo")]):
            clock.monotonic.return_value = 100
            share = cs.Share("wbsm-a", lambda _: True)
            share.matches["ref"] = (app, "demo", "demo.exe", "demo")
            req = cs.Request(app, "demo", False, "")
            self.assertEqual(req.deadline, 145)
            clock.monotonic.return_value = 146
            req.decide("view")
            with patch.object(cs, "Request", return_value=req), patch.object(share, "_connect") as bind:
                reply = share._approve(None, dict(ref="ref", permission="view"))
                self.assertTrue(reply["isError"])
                bind.assert_not_called()

    def test_account_changed_lock_and_process_exit(self):
        cs=self.cs
        with patch.object(cs,"account_sid",return_value="S-1-5-123") as sid, \
                patch.object(cs,"desktop_open",return_value=True) as desktop, \
                patch.object(cs,"identity",return_value=("S-1-5-999",False)) as ident:
            grant=Mock(return_value=True)
            share=cs.Share("wbsm-a",grant)
            share.process, share.control = Mock(), True
            with patch.object(cs.standard, "standard_target", return_value=True), \
                    patch.object(cs.standard, "can_interact", side_effect=lambda elevated:not elevated):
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
            share.process.is_running.return_value=False
            self.assertFalse(share.valid())

    def test_handoff_exposes_only_authorized_waiting_endpoint(self):
        import remote_access as ra
        conn=dict(account="wbsm-a",enabled=True,host="host",addresses=["127.0.0.1"],ports=[2222])
        share=Mock(state="waiting",account="wbsm-a",control=False)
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
