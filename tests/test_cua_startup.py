"""Regression coverage for Cua driver startup, shutdown races and desktop scope."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import cua_runtime as rt

DLL_FAILED = 0xC0000142


@unittest.skipUnless(os.name == "nt", "Windows Cua")
class StartupTests(unittest.TestCase):
    def setUp(self):
        import cua_session as cs
        import cua_standard as st
        self.cs, self.st = cs, st

    def test_no_write_or_second_flush_after_process_has_exited(self):
        driver = Mock()
        driver.poll.return_value = DLL_FAILED
        with self.assertRaisesRegex(rt.DriverStartupError, "0xC0000142"):
            rt.initialize_app_driver(driver)
        driver.stdin.write.assert_not_called()
        driver.stdin.flush.assert_not_called()

    def test_mcp_failure_preserves_unsigned_native_status_even_when_pipe_breaks_first(self):
        for code in (DLL_FAILED, DLL_FAILED - (1 << 32)):
            driver = Mock()
            driver.poll.side_effect = [None, code]
            driver.stdin.flush.side_effect = OSError(22, "Invalid argument")
            with self.assertRaisesRegex(OSError, "0xC0000142"):
                rt.initialize_app_driver(driver, catalog=True)

    def test_native_exit_on_eof_before_json(self):
        driver = Mock()
        driver.poll.side_effect = [None, DLL_FAILED]
        driver.stdout.readline.return_value = b""
        with self.assertRaisesRegex(OSError, "0xC0000142"):
            rt.initialize_app_driver(driver, catalog=True)

    def test_access_denied_on_termination_during_real_exit_does_not_mask_failure(self):
        st = self.st
        worker = st.Worker(12, None, None)
        with patch.object(worker, "poll", side_effect=[None, None, DLL_FAILED]), \
                patch.object(st._winapi, "TerminateProcess", side_effect=PermissionError("already exiting")):
            worker.terminate()

    def test_blocked_desktop_never_starts_worker(self):
        cs = self.cs
        with patch.object(cs, "account_sid", return_value="sid"), \
                patch.object(rt, "_runtime_lock", return_value=ExitStack()), patch.object(rt, "_validate"), \
                patch.object(cs, "desktop_open", return_value=False), patch.object(cs, "create_pipe") as pipe, \
                patch.object(cs.standard, "prepare_worker") as prepare:
            share = cs.Share("demo", lambda _: True, apps={42: Mock()})
            share._run()
            self.assertEqual(share.state, "ended")
            prepare.assert_not_called()
            pipe.assert_not_called()
            self.assertIn("desktop", share.error.lower())

    def test_healthy_files_not_redownloaded_for_session_error(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(rt, "installed", return_value=True), \
                patch.object(rt, "verify", side_effect=rt.DriverStartupError(DLL_FAILED)), \
                patch.object(rt, "_download") as fetch:
            with self.assertRaisesRegex(OSError, "0xC0000142"):
                rt.install(Path(folder), Mock())
            fetch.assert_not_called()

    def test_failed_limited_starts_never_retry_in_elevated_view_mode(self):
        cs = self.cs
        with patch.object(cs, "account_sid", return_value="sid"), \
                patch.object(cs, "desktop_open", return_value=True), \
                patch.object(cs, "identity", return_value=("sid", True)), \
                patch.object(rt, "_runtime_lock", return_value=ExitStack()), patch.object(rt, "_validate"), \
                patch.object(rt, "check_stdio") as fallback, patch.object(cs, "create_pipe") as pipe, \
                patch.object(cs.standard, "check_limited_driver", side_effect=rt.DriverStartupError(DLL_FAILED)) as start:
            share = cs.Share("demo", lambda _: True)
            share._run()
            self.assertEqual([call.args[1] for call in start.call_args_list], ["linked","restricted","safer"])
            fallback.assert_not_called()
            pipe.assert_not_called()
            self.assertEqual(share.state, "ended")
            self.assertEqual(share.startup_status, DLL_FAILED)
            self.assertIn("0xC0000142", share.error)
            with patch.object(cs, "inventory", side_effect=lambda _: dict(installed=True)):
                self.assertNotIn("startupError", cs.session_inventory("other", share))
                data = cs.session_inventory("demo", share)
                self.assertEqual(data["startupError"], "0xC0000142")
                self.assertEqual(data["startupDiagnostics"]["stage"], "preflight")
                self.assertEqual(data["startupDiagnostics"]["modes"], ["linked","restricted","safer"])
                self.assertFalse(data["controlAllowed"])
                self.assertFalse(data["controlAvailable"])
                self.assertIn("0xC0000142", cs.instructions(data))

    def test_non_primary_linked_token_selects_same_desktop_not_a_filtered_clone(self):
        import cua_desktop
        st = self.st
        exe = Path("cua-driver.exe")
        schema = {"name": "computer"}
        with patch.object(cua_desktop, "available", return_value=True), \
                patch.object(st, "check_limited_driver", side_effect=[st.NonPrimaryToken(), schema]) as start:
            self.assertEqual(st.prepare_worker(True, exe), ("desktop", schema))
            self.assertEqual([call.args[1] for call in start.call_args_list], ["linked", "desktop"])
        with patch.object(cua_desktop, "available", return_value=False), \
                patch.object(st, "check_limited_driver", side_effect=[st.NonPrimaryToken(), schema]) as start:
            self.assertEqual(st.prepare_worker(True, exe), ("restricted", schema))
            self.assertEqual([call.args[1] for call in start.call_args_list], ["linked", "restricted"])

    def test_desktop_failure_disables_control_and_keeps_private_details_local(self):
        import cua_desktop
        cs, st = self.cs, self.st
        for error, result in [(TimeoutError("private"), "timeout"), (PermissionError("private"), "identity-or-policy"),
                              (ValueError("private"), "handshake"), (rt.DriverStartupError(DLL_FAILED), "0xC0000142")]:
            with self.subTest(result=result), patch.object(cs, "account_sid", return_value="sid"), \
                    patch.object(cs, "desktop_open", return_value=True), \
                    patch.object(cs, "identity", return_value=("sid", True)), \
                    patch.object(rt, "_runtime_lock", return_value=ExitStack()), patch.object(rt, "_validate"), \
                    patch.object(rt, "check_stdio") as elevated, patch.object(cs, "create_pipe") as external, \
                    patch.object(cs, "inventory", side_effect=lambda _: {"installed": True}), \
                    patch.object(cua_desktop, "available", return_value=True), \
                    patch.object(st, "check_limited_driver", side_effect=[st.NonPrimaryToken(), error]) as start:
                share = cs.Share("demo", lambda _: True)
                share._run()
                self.assertEqual(share.state, "ended")
                self.assertEqual(start.call_count, 2)
                elevated.assert_not_called()
                external.assert_not_called()
                data = cs.session_inventory("demo", share)
                self.assertEqual(data["remote"], "startup-failed")
                self.assertFalse(data["controlAvailable"])
                self.assertEqual(data["startupDiagnostics"]["results"],
                                 {"linked": "non-primary-token", "desktop": result})
                self.assertNotIn("private", str(data))
                self.assertIn("资源管理器", cs.instructions(data))
                self.assertNotIn("startupDiagnostics", cs.session_inventory("other", share))

    def test_desktop_preflight_reports_which_timeout_before_opening_share(self):
        import cua_desktop as helper
        st, cs = self.st, self.cs

        def cold_start(exe, mode, **kwargs):
            if mode == "linked":
                raise st.NonPrimaryToken()
            self.assertEqual(mode, "desktop")
            helper._accept(1, None, 0)

        with patch.object(cs, "account_sid", return_value="sid"), \
                patch.object(cs, "desktop_open", return_value=True), \
                patch.object(cs, "identity", return_value=("sid", True)), \
                patch.object(rt, "_runtime_lock", return_value=ExitStack()), patch.object(rt, "_validate"), \
                patch.object(rt, "check_stdio") as elevated, patch.object(cs, "create_pipe") as external, \
                patch.object(helper, "available", return_value=True), \
                patch.object(st, "check_limited_driver", side_effect=cold_start):
            share = cs.Share("demo", lambda _: True)
            share._run()
            self.assertEqual(share.state, "ended")
            elevated.assert_not_called()
            external.assert_not_called()
            self.assertEqual(share.startup_diagnostics["stage"], "preflight")
            self.assertEqual(share.startup_diagnostics["results"], {
                "linked": "non-primary-token", "desktop": "desktop-helper-timeout"})
            self.assertEqual(share.startup_diagnostics["attempts"], 2)

    def test_cold_preflight_retries_only_the_desktop_probe_with_the_same_grant(self):
        import cua_desktop
        st, cs = self.st, self.cs
        for revoke in (False, True):
            with self.subTest(revoke=revoke), patch.object(cs, "account_sid", return_value="sid"), \
                    patch.object(cs, "desktop_open", return_value=True), \
                    patch.object(cs, "identity", return_value=("sid", True)), \
                    patch.object(cs, "grant_revision", return_value=1) as revision, \
                    patch.object(rt, "_runtime_lock", return_value=ExitStack()), patch.object(rt, "_validate"), \
                    patch.object(cs, "inventory", return_value={"installed": True}), \
                    patch.object(cs, "tools", return_value={}), patch.object(cs, "create_pipe", return_value=None) as external, \
                    patch.object(cs.Share, "_accept", return_value=False), \
                    patch.object(cua_desktop, "available", return_value=True):
                share = cs.Share("demo", lambda _: True, apps={})
                calls = []

                def cold_start(exe, mode, **kwargs):
                    calls.append(mode)
                    if mode == "linked":
                        raise st.NonPrimaryToken()
                    if len(calls) == 2:
                        if revoke:
                            revision.return_value = 2
                        raise rt.HandshakeTimeout("cold")
                    external.assert_not_called()
                    data = cs.session_inventory("demo", share)
                    self.assertEqual(data["remote"], "starting")
                    self.assertEqual(data["startupAttempt"], 2)
                    self.assertFalse(data["controlAllowed"])
                    self.assertIn("等待", cs.instructions(data))
                    return {"name": "computer"}

                with patch.object(st, "check_limited_driver", side_effect=cold_start):
                    share._run()
                if revoke:
                    self.assertTrue(share.enrollment_changed)
                    self.assertEqual(calls, ["linked", "desktop"])
                    external.assert_not_called()
                else:
                    self.assertEqual(calls, ["linked", "desktop", "desktop"])
                    self.assertEqual(share.error, "")
                    external.assert_called_once()

    def test_desktop_helper_rejects_wrong_scope_before_opening_io(self):
        import cua_desktop as helper
        ticket = "a" * 32
        option = "--internal-cua-desktop"
        with patch.object(helper, "_run") as run:
            for args in ([], [option], [option, "0", ticket], [option, "4294967296", ticket],
                         [option, "1", ticket + " foo"], [option, "1", ticket, "other.exe"]):
                self.assertEqual(helper.main(args), 2)
            run.assert_not_called()
        with patch.object(self.cs, "desktop_open", return_value=True), \
                patch.object(self.cs, "identity", return_value=("same", True)), \
                patch.object(helper, "_connect") as connect:
            self.assertEqual(helper.main([option, "1", ticket]), 3)
            connect.assert_not_called()
        with patch.object(self.cs, "desktop_open", return_value=False), \
                patch.object(helper, "_launch") as launch:
            with self.assertRaises(PermissionError):
                with helper.driver(rt.executable(rt.home()), 1):
                    self.fail("No interactive desktop")
            launch.assert_not_called()

    def test_desktop_lost_approval_during_launch_cannot_send_target(self):
        import cua_desktop as helper
        stop = threading.Event()
        stop.set()
        with self.assertRaises(PermissionError), patch.object(helper.kernel, "ConnectNamedPipe") as connect:
            helper._accept(None, stop, 1e12)
        connect.assert_not_called()

    def test_bundled_companion_does_not_relaunch_wbsm_or_receive_an_application_path(self):
        import cua_desktop as helper
        host = Path("C:/Test folder/WBSM.CuaHost.exe")
        launcher = Mock()
        launcher.__enter__ = Mock(return_value=launcher)
        launcher.__exit__ = Mock(return_value=False)
        launcher.poll.return_value = 0
        with patch.object(helper, "_shell", return_value=Path("C:/Windows")), \
                patch.object(self.cs, "desktop_open", return_value=True), \
                patch.object(rt, "driver_environment", return_value={}), \
                patch.object(helper.subprocess, "Popen", return_value=launcher) as start:
            with helper._launch("a" * 32, None, host=host):
                env = start.call_args.kwargs["env"]
                self.assertEqual(env["WBSM_CUA_APP"], str(host))
                self.assertRegex(env["WBSM_CUA_ARGS"], "^" + str(os.getpid()) + " a{32} [0-9a-f]{64}$")
                self.assertNotIn("--internal-cua-desktop", env["WBSM_CUA_ARGS"])

    def test_desktop_host_rejects_unexpected_executable_before_sending_pid(self):
        import cua_desktop as helper
        def client(handle, pid):
            pid._obj.value = 121
            return True
        from contextlib import nullcontext
        with patch.object(helper.kernel, "GetNamedPipeClientProcessId", side_effect=client), \
                patch.object(helper, "_process", return_value=nullcontext(123)), \
                patch.object(helper, "_image", return_value="wrong.exe"), \
                self.assertRaisesRegex(PermissionError, "unexpected-desktop-image"):
            with helper._peer(2, host="WBSM.CuaHost.exe"):
                self.fail("Unexpected peer")

    def test_cold_desktop_helper_has_one_deadline_for_both_streams(self):
        import cua_desktop as helper
        # On build 18363 even an isolated startup and exit can take over 15 seconds.
        # The second stream must not buy another full startup window.
        clock = [0.0]
        def connect(pipe, _):
            helper.c.set_last_error(535 if pipe == 1 and clock[0] >= 33 else 536)
            return False
        def advance(seconds):
            clock[0] += seconds
        with patch.object(helper.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(helper.time, "sleep", side_effect=advance), \
                patch.object(helper.kernel, "ConnectNamedPipe", side_effect=connect), \
                patch.object(helper.kernel, "SetNamedPipeHandleState", return_value=True), \
                patch.object(self.cs, "desktop_open", return_value=True):
            helper._accept(1, None, helper._STARTUP_TIMEOUT)
            self.assertGreaterEqual(clock[0], 33)
            with self.assertRaisesRegex(TimeoutError, "desktop-helper-timeout"):
                helper._accept(2, None, helper._STARTUP_TIMEOUT)
            self.assertAlmostEqual(clock[0], helper._STARTUP_TIMEOUT, delta=.15)

    def test_cold_desktop_can_accept_both_streams_before_shell_returns(self):
        import cua_desktop as helper
        import subprocess
        clock = [0.0]
        launcher = Mock()
        launcher.__enter__ = Mock(return_value=launcher)
        launcher.__exit__ = Mock(return_value=False)
        launcher.poll.return_value = None
        def wait(timeout):
            clock[0] += timeout
            raise subprocess.TimeoutExpired("launch", timeout)
        launcher.wait.side_effect = wait
        def pending(pipe, _):
            helper.c.set_last_error(535 if clock[0] >= 12 + pipe else 536)
            return False
        def advance(seconds):
            clock[0] += seconds
        with patch.object(helper.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(helper.time, "sleep", side_effect=advance), \
                patch.object(helper.kernel, "ConnectNamedPipe", side_effect=pending), \
                patch.object(helper.kernel, "SetNamedPipeHandleState", return_value=True), \
                patch.object(helper, "_shell", return_value=Path("Windows")), \
                patch.object(helper, "child_start", return_value=ExitStack()), \
                patch.object(self.cs, "desktop_open", return_value=True), \
                patch.object(rt, "driver_environment", return_value={}), \
                patch.object(helper.subprocess, "Popen", return_value=launcher) as start:
            with helper._launch("a"*32, None) as proc:
                helper._accept(1, None, 50, launcher=proc)
                helper._accept(2, None, 50, launcher=proc, output=True)
                self.assertIsNone(proc.poll())
            self.assertAlmostEqual(clock[0], 14, delta=.15)
            start.assert_called_once()
            launcher.terminate.assert_called_once()

    def test_desktop_helper_stops_waiting_on_lock_or_cancel(self):
        import cua_desktop as helper
        for locked in (True, False):
            stop = threading.Event()
            def pending(*args):
                if not locked:
                    stop.set()
                helper.c.set_last_error(536)
                return False
            with self.subTest(locked=locked), \
                    patch.object(self.cs, "desktop_open", side_effect=[True, not locked]), \
                    patch.object(helper.kernel, "ConnectNamedPipe", side_effect=pending) as connect, \
                    self.assertRaises(PermissionError):
                helper._accept(None, stop, helper.time.monotonic() + 30)
            connect.assert_called_once()

    def test_cancel_during_explorer_launch_ends_only_the_pending_launcher(self):
        import cua_desktop as helper
        stop = threading.Event()
        launcher = Mock()
        launcher.__enter__ = Mock(return_value=launcher)
        launcher.__exit__ = Mock(return_value=False)
        launcher.poll.return_value = None
        def pending(*args):
            stop.set()
            helper.c.set_last_error(536)
            return False
        with patch.object(helper, "_shell", return_value=Path("Windows")), \
                patch.object(helper.kernel, "ConnectNamedPipe", side_effect=pending) as connect, \
                patch.object(helper, "child_start", return_value=ExitStack()), \
                patch.object(self.cs, "desktop_open", return_value=True), \
                patch.object(rt, "driver_environment", return_value={}), \
                patch.object(helper.subprocess, "Popen", return_value=launcher) as start, \
                self.assertRaisesRegex(PermissionError, "desktop-stopped"):
            with helper._launch("a"*32, stop) as proc:
                helper._accept(None, stop, helper.time.monotonic()+50, launcher=proc)
        start.assert_called_once()
        launcher.terminate.assert_called_once()
        connect.assert_called_once()

    def test_shell_and_second_stream_failures_are_distinct(self):
        import cua_desktop as helper
        launcher = Mock()
        launcher.poll.return_value = None
        with self.assertRaisesRegex(TimeoutError, "shell-launch-timeout"):
            helper._accept(None, None, 0, launcher=launcher)
        with self.assertRaisesRegex(TimeoutError, "desktop-output-timeout"):
            helper._accept(None, None, 0, launcher=launcher, output=True)
        launcher.poll.return_value = 2
        with patch.object(self.cs, "desktop_open", return_value=True), \
                self.assertRaisesRegex(PermissionError, "shell-launch-failed"):
            helper._accept(None, None, helper.time.monotonic()+50, launcher=launcher)

    def test_authenticated_worker_uses_remaining_startup_budget_for_handshake(self):
        import time
        driver = Mock()
        driver.poll.return_value = None
        driver.startup_deadline = time.monotonic() + 16
        with patch.object(rt, "_handshake", return_value={}), patch.object(rt, "rpc_deadline") as limit:
            rt.initialize_app_driver(driver, catalog=True)
            self.assertGreater(limit.call_args.args[1], 14)
            self.assertLessEqual(limit.call_args.args[1], 16)
            driver.startup_deadline = time.monotonic() - 1
            with self.assertRaises(rt.HandshakeTimeout):
                rt.initialize_app_driver(driver, catalog=True)
            limit.assert_called_once()

    def test_no_split_token_and_restricted_loader_failure_use_verified_normal_user(self):
        st = self.st
        schema = {"name": "computer"}
        with patch.object(st, "check_limited_driver", side_effect=[
                PermissionError("No split UAC token"), rt.DriverStartupError(DLL_FAILED), schema]) as probe:
            self.assertEqual(st.prepare_worker(True, Path("cua-driver.exe")), ("safer", schema))
            self.assertEqual([c.args[1] for c in probe.call_args_list], ["linked", "restricted", "safer"])

    def test_normal_user_policy_rejects_original_and_unrestricted_tokens(self):
        st = self.st
        own, worker = st.w.HANDLE(10), st.w.HANDLE(11)
        with patch.object(st, "number", return_value=0), patch.object(st.adv, "SetTokenInformation") as change:
            for token in (own, st.w.HANDLE(), worker):
                with self.assertRaises(PermissionError):
                    st._validate_restricted(own, token)
            change.assert_not_called()

    def test_safer_uses_own_token_and_releases_handles_on_validation_failure(self):
        st = self.st
        own = st.w.HANDLE(10)
        def create(scope, level, flags, handle, reserved):
            self.assertEqual((scope, level, flags, reserved), (1, 0x20000, 1, None))
            handle._obj.value = 11
            return True
        def compute(level, source, handle, flags, reserved):
            self.assertEqual((level.value, source.value, flags, reserved), (11, 10, 0, None))
            handle._obj.value = 12
            return True
        @contextmanager
        def own_user(handle, access):
            self.assertEqual(handle, st.kernel.GetCurrentProcess())
            yield own
        with patch.object(st, "process_token", side_effect=own_user), \
                patch.object(st.adv, "SaferCreateLevel", side_effect=create), \
                patch.object(st.adv, "SaferComputeTokenFromLevel", side_effect=compute), \
                patch.object(st.adv, "SaferCloseLevel") as level_close, \
                patch.object(st.kernel, "CloseHandle") as token_close, \
                patch.object(st, "_validate_restricted", side_effect=PermissionError("different SID")):
            with self.assertRaises(PermissionError):
                with st.safer_token():
                    self.fail("Unverified user token escaped")
            level_close.assert_called_once()
            token_close.assert_called_once()
            self.assertEqual((level_close.call_args.args[0].value, token_close.call_args.args[0].value), (11, 12))

    def test_compatibility_path_cannot_outlive_revocation(self):
        stop = threading.Event()
        def launch(mode):
            if mode == "restricted":
                stop.set()
            raise rt.DriverStartupError(DLL_FAILED)
        try_launch = Mock(side_effect=launch)
        with self.assertRaises(PermissionError):
            self.st.launch_worker("restricted", try_launch, stop=stop)
        try_launch.assert_called_once_with("restricted")

    def test_safer_failure_retains_native_code_without_exposing_private_details(self):
        st = self.st
        with patch.object(st, "check_limited_driver", side_effect=[
                st.NoSplitToken("No split UAC token"), rt.DriverStartupError(DLL_FAILED),
                PermissionError("private user details")]) as probe:
            with self.assertRaises(rt.DriverStartupError) as ctx:
                st.prepare_worker(True, Path("cua-driver.exe"))
            details = ctx.exception.diagnostics("preflight", rt.VERSION)
            self.assertEqual(details["results"], {"linked": "no-split-token",
                             "restricted": "0xC0000142", "safer": "unavailable"})
            self.assertNotIn("private", str(details))
            self.assertEqual(probe.call_count, 3)
            prompt = self.cs.instructions(dict(remote="startup-failed", startupDiagnostics=details))
            self.assertIn("普通 Windows 用户", prompt)
            self.assertIn("SSH/SFTP", prompt)

    def test_restricted_policy_denial_does_not_attempt_safer(self):
        st = self.st
        for failure in (PermissionError("denied"), rt.DriverStartupError(0xC0000022),
                        rt.DriverStartupError(0xC0000135), rt.DriverStartupError(0xC000007B)):
            with patch.object(st, "check_limited_driver", side_effect=[PermissionError("no split"), failure]) as probe:
                with self.assertRaises(OSError):
                    st.prepare_worker(True, Path("cua-driver.exe"))
                self.assertEqual(probe.call_count, 2)

    def test_restricted_reconnect_switches_to_safer_and_never_replays_input(self):
        cs = self.cs
        target = Mock(pid=48)
        schema = {"name":"computer", "inputSchema":{"properties":{}}}
        with patch.object(cs, "account_sid", return_value="sid"), patch.object(rt, "_validate"), \
                patch.object(cs, "interact_reason", return_value=""), \
                patch.object(cs.standard, "limited_driver", side_effect=lambda *a,**kw: ExitStack()) as launch, \
                patch.object(rt, "initialize_app_driver", side_effect=[
                    rt.DriverStartupError(DLL_FAILED), rt.DriverStartupError(DLL_FAILED), schema, schema]), \
                patch.object(rt, "_spawn") as elevated, patch.object(rt, "driver_rpc") as commands, ExitStack() as stack:
            share = cs.Share("demo", lambda _:True)
            share.exe, share.stack = Path("cua-driver.exe"), stack
            share.process, share.control, share.worker_mode, share.can_control = target, True, "restricted", True
            with patch.object(share, "valid", return_value=True):
                share._connect(target, True)
                self.assertEqual(share.worker_mode, "safer")
                self.assertTrue(share.need_view)
                share._connect(target, True)
            self.assertEqual([c.args[2] for c in launch.call_args_list], ["restricted","restricted","safer","safer"])
            self.assertTrue(all(c.args[1] == target.pid for c in launch.call_args_list))
            commands.assert_not_called()
            elevated.assert_not_called()

    def test_only_dll_initialization_can_switch_after_a_native_failure(self):
        st = self.st
        exe = Path("cua-driver.exe")
        schema = {"name":"computer"}
        with patch.object(st, "check_limited_driver", side_effect=[rt.DriverStartupError(DLL_FAILED),schema]) as start:
            self.assertEqual(st.prepare_worker(True,exe), ("restricted",schema))
            self.assertEqual([call.args[1] for call in start.call_args_list], ["linked","restricted"])
        for code in (0xC0000022,0xC000007B,0xC0000135):
            with patch.object(st,"check_limited_driver",side_effect=rt.DriverStartupError(code)) as start:
                with self.assertRaises(rt.DriverStartupError) as ctx:
                    st.prepare_worker(True,exe)
                self.assertEqual(ctx.exception.status,code)
                start.assert_called_once()

    def test_failed_second_token_preserves_original_loader_error_and_keeps_pipe_closed(self):
        cs = self.cs
        with patch.object(cs, "account_sid", return_value="sid"), patch.object(rt,"_validate"), \
                patch.object(cs, "desktop_open", return_value=True), \
                patch.object(cs, "identity", return_value=("sid", True)), \
                patch.object(rt, "_runtime_lock", return_value=ExitStack()), \
                patch.object(rt, "check_stdio") as elevated, patch.object(cs, "create_pipe") as pipe, \
                patch.object(self.st, "check_limited_driver", side_effect=[
                    rt.DriverStartupError(DLL_FAILED),PermissionError("private profile path")]) as start:
            share = cs.Share("demo", lambda _: True)
            share._run()
            self.assertEqual(share.startup_status,DLL_FAILED)
            self.assertEqual(start.call_count,2)
            elevated.assert_not_called()
            pipe.assert_not_called()
            with patch.object(cs, "inventory", return_value={"installed":True}):
                details = cs.session_inventory("demo",share)
                self.assertNotIn("private profile path",str(details))
                self.assertNotIn("pipe",details)
                self.assertFalse(details["controlAllowed"])

    def test_retry_uses_fresh_user_environment_without_changing_parent(self):
        marker = "WBSM_CUA_PARENT_PROCESS_FIXTURE"
        with patch.dict(os.environ,{marker:"test"}):
            fresh = rt.driver_environment(fresh=True)
            self.assertNotIn(marker,fresh)
            self.assertEqual(fresh["DO_NOT_TRACK"],"1")
            self.assertTrue(any(k.casefold() == "systemroot" for k in fresh))
            self.assertTrue(any(k.casefold() == "userprofile" for k in fresh))
            self.assertEqual(os.environ[marker],"test")

    def test_revoked_during_preflight_stops_before_second_launch(self):
        cs, st = self.cs, self.st
        allowed = True
        def fail(*args, **kwargs):
            nonlocal allowed
            allowed = False
            raise rt.DriverStartupError(DLL_FAILED)
        with patch.object(cs, "account_sid", return_value="sid"), patch.object(rt, "_validate"), \
                patch.object(cs, "desktop_open", return_value=True), \
                patch.object(cs, "identity", return_value=("sid", True)), \
                patch.object(rt, "_runtime_lock", return_value=ExitStack()), \
                patch.object(st, "limited_driver", return_value=ExitStack()) as spawn, \
                patch.object(rt, "initialize_app_driver", side_effect=fail), \
                patch.object(rt, "check_stdio") as elevated, patch.object(cs, "create_pipe") as pipe:
            share = cs.Share("demo", lambda _: allowed)
            share._run()
            spawn.assert_called_once()
            self.assertEqual(share.state, "ended")
            self.assertIn("authorization changed", share.error)
            pipe.assert_not_called()
            elevated.assert_not_called()

    def test_stopping_before_switch_does_not_spawn_another_worker(self):
        stop = threading.Event()
        def stop_session(mode):
            stop.set()
            raise rt.DriverStartupError(DLL_FAILED)
        launch = Mock(side_effect=stop_session)
        with self.assertRaises(PermissionError):
            self.st.launch_worker("linked", launch, stop=stop)
        launch.assert_called_once_with("linked")

    def test_profile_unavailable_keeps_the_original_process_environment(self):
        with patch.dict(os.environ, {"WBSM_ENV_FIXTURE": "unchanged"}), \
                patch.object(rt, "_profile_environment", side_effect=PermissionError("profile denied")):
            env = rt.driver_environment(fresh=True)
            self.assertEqual(env["WBSM_ENV_FIXTURE"], "unchanged")
            self.assertEqual(env["DO_NOT_TRACK"], "1")

    def test_stop_interrupts_pending_handshake(self):
        stop, terminated = threading.Event(), threading.Event()
        driver = Mock()
        driver.terminate.side_effect = terminated.set
        def wait(_):
            stop.set()
            self.assertTrue(terminated.wait(1))
            return b""
        driver.stdout.readline.side_effect = wait
        with self.assertRaisesRegex(ValueError, "disconnected"):
            rt.initialize_app_driver(driver, stop=stop)
        driver.terminate.assert_called_once()

    def test_child_environment_keeps_paths_outside_bundle(self):
        bundle = r"C:\Temp\_MEI123"
        with patch.object(sys, "_MEIPASS", bundle, create=True), \
                patch.dict(os.environ, PATH=rf'C:\bin;"{bundle}";{bundle}\DLLs;{bundle}4', TCL_LIBRARY=bundle,
                           TK_LIBRARY=r"C:\outside"):
            env = rt.driver_environment()
            self.assertEqual(env["PATH"], rf"C:\bin;{bundle}4")
            self.assertEqual(env["TK_LIBRARY"], r"C:\outside")
            self.assertNotIn("TCL_LIBRARY", env)
            self.assertIn("TCL_LIBRARY", os.environ)

    def test_ordinary_process_probe_only_retries_a_native_initialization_failure(self):
        def process(code):
            child = Mock()
            child.communicate.return_value = (b"", None)
            child.returncode = code
            child.poll.return_value = code
            child.__enter__ = Mock(return_value=child)
            child.__exit__ = Mock(return_value=False)
            return child

        for status, count in ((DLL_FAILED, 2), (0xC0000135, 1), (0xC000007B, 1)):
            with patch.object(rt, "_spawn", side_effect=lambda *_: process(status)) as launch, \
                    patch.object(rt.time, "sleep"):
                with self.assertRaisesRegex(OSError, f"0x{status:08X}"):
                    rt.check_stdio(Path("cua-driver.exe"), 123)
                self.assertEqual(launch.call_count, count)

    def test_live_driver_retries_before_binding_and_never_replays_input(self):
        cs = self.cs
        target = Mock(pid=11)
        tries = []

        @contextmanager
        def driver(exe, pid, mode, **kwargs):
            tries.append([pid, mode, False])
            try:
                yield Mock()
            finally:
                tries[-1][2] = True

        with patch.object(cs, "account_sid", return_value="sid"), \
                patch.object(rt, "_validate"), patch.object(cs, "interact_reason", return_value=""), \
                patch.object(cs.standard, "limited_driver", side_effect=driver), \
                patch.object(rt, "initialize_app_driver", side_effect=[rt.DriverStartupError(DLL_FAILED),
                    {"name": "computer", "inputSchema": {"properties": {}}}]), \
                patch.object(rt, "driver_rpc") as commands, patch.object(rt.time, "sleep"), ExitStack() as stack:
            share = cs.Share("demo", lambda _: True)
            share.stack, share.worker_mode, share.can_control = stack, "restricted", True
            share.exe = Path("cua-driver.exe")
            with patch.object(share, "valid", return_value=True):
                share._connect(target, True)
            self.assertIs(share.process, target)
            self.assertEqual(tries, [[11, "restricted", True], [11, "restricted", False]])
            commands.assert_not_called()
        self.assertTrue(tries[-1][2])

    def test_no_retry_when_grant_was_revoked_during_startup(self):
        cs = self.cs
        def abort(*args, **kwargs):
            share.close()
            raise rt.DriverStartupError(DLL_FAILED)
        with patch.object(cs, "account_sid", return_value="sid"), \
                patch.object(rt, "_validate"), patch.object(cs, "interact_reason", return_value=""), \
                patch.object(cs.standard, "limited_driver", return_value=ExitStack()) as launch, \
                patch.object(rt, "initialize_app_driver", side_effect=abort), ExitStack() as stack:
            share = cs.Share("demo", lambda _: True)
            share.stack, share.worker_mode, share.can_control = stack, "linked", True
            share.exe = Path("cua-driver.exe")
            with patch.object(share, "valid", side_effect=lambda: not share.stop.is_set()):
                with self.assertRaises((OSError, ValueError)):
                    share._connect(Mock(pid=11), True)
            self.assertEqual(launch.call_count, 1)
            self.assertIsNone(share.process)

    def test_bound_application_rolls_forward_only_to_the_restricted_worker(self):
        cs = self.cs
        target = Mock(pid=48)
        launches = []
        @contextmanager
        def child(exe,pid,mode,**kwargs):
            launches.append((pid,mode,kwargs["inherit_desktop"]))
            yield Mock()
        schema = {"name":"computer","inputSchema":{"properties":{}}}
        for phase in ("bind","reconnect"):
            launches.clear()
            with patch.object(cs,"account_sid",return_value="sid"),patch.object(rt,"_validate"), \
                    patch.object(cs,"interact_reason",return_value=""), \
                    patch.object(cs.standard, "limited_driver", side_effect=child), \
                    patch.object(rt,"initialize_app_driver",side_effect=[
                        rt.DriverStartupError(DLL_FAILED),rt.DriverStartupError(DLL_FAILED),schema]), \
                    patch.object(rt,"_spawn") as elevated,patch.object(rt,"driver_rpc") as action, ExitStack() as stack:
                share = cs.Share("demo",lambda _:True)
                share.exe,share.stack,share.worker_mode,share.can_control=Path("cua-driver.exe"),stack,"linked",True
                if phase=="reconnect":
                    share.process,share.control=target,True
                with patch.object(share,"valid",return_value=True):
                    share._connect(target,True)
                self.assertEqual(launches,[(48,"linked",False),(48,"linked",True),(48,"restricted",False)])
                self.assertEqual(share.worker_mode,"restricted")
                self.assertTrue(share.need_view and share.control)
                self.assertIs(share.process,target)
                elevated.assert_not_called()
                action.assert_not_called()

    def test_frozen_launch_restores_process_globals_on_failure(self):
        import windows_launch as launch
        kernel = self.st.kernel
        def read():
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            kernel.GetDllDirectoryW(len(buf), buf)
            return buf.value, kernel.GetErrorMode()
        old_path, old_mode = read()
        with tempfile.TemporaryDirectory() as temp, patch.object(sys, "_MEIPASS", temp, create=True):
            try:
                self.assertTrue(kernel.SetDllDirectoryW(temp))
                kernel.SetErrorMode(0x8000)
                with self.assertRaisesRegex(ValueError, "fixture"):
                    with launch.child_start(quiet=True):
                        self.assertEqual(read(), ("", 0x8003))
                        raise ValueError("fixture")
                self.assertEqual(read(), (temp, 0x8000))
            finally:
                kernel.SetDllDirectoryW(old_path or None)
                kernel.SetErrorMode(old_mode)


if __name__ == "__main__":
    unittest.main()
