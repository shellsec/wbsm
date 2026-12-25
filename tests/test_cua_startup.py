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

    def test_failed_restricted_start_is_not_retried_in_elevated_view_mode(self):
        cs = self.cs
        with patch.object(cs, "account_sid", return_value="sid"), \
                patch.object(cs, "desktop_open", return_value=True), \
                patch.object(cs, "identity", return_value=("sid", True)), \
                patch.object(rt, "_runtime_lock", return_value=ExitStack()), patch.object(rt, "_validate"), \
                patch.object(rt, "check_stdio") as fallback, patch.object(cs, "create_pipe") as pipe, \
                patch.object(cs.standard, "check_limited_driver", side_effect=rt.DriverStartupError(DLL_FAILED)) as start:
            share = cs.Share("demo", lambda _: True)
            share._run()
            start.assert_called_once()
            fallback.assert_not_called()
            pipe.assert_not_called()
            self.assertEqual(share.state, "ended")
            self.assertEqual(share.startup_status, DLL_FAILED)
            self.assertIn("0xC0000142", share.error)
            with patch.object(cs, "inventory", side_effect=lambda _: dict(installed=True)):
                self.assertNotIn("startupError", cs.session_inventory("other", share))
                data = cs.session_inventory("demo", share)
                self.assertEqual(data["startupError"], "0xC0000142")
                self.assertFalse(data["controlAllowed"])
                self.assertIn("0xC0000142", cs.instructions(data))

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
