"""Exercise the WBSM-only driver with disposable locks, bytes and fake pipes."""
import base64
from contextlib import ExitStack
import os
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import zlib

import cua_runtime as rt


def _reply(window=101):
    def chunk(name, content):
        return (struct.pack(">I", len(content)) + name + content
                + struct.pack(">I", zlib.crc32(name + content)))

    pixels = b"\x00" + b"\x12\x21\x33" * 50 + bytes(3 * 150)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 200, 100, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(pixels * 100)) + chunk(b"IEND", b""))
    meta = dict(window=window, source="Windows Graphics Capture", requested=0, attempted=0, completed=0)
    return {"result": {"_meta": {"ai.cua/live": meta},
                       "content": [{"type": "image", "data": base64.b64encode(png).decode()}]}}


class _Process:
    def __init__(self):
        self.code = None
        self.terminated = threading.Event()
        self.closed = threading.Event()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed.set()

    def poll(self):
        return self.code

    def terminate(self):
        self.code = 1
        self.terminated.set()


@unittest.skipUnless(os.name == "nt", "Windows desktop")
class WorkerTests(unittest.TestCase):
    def setUp(self):
        import wbsm_window_worker as module
        self.mod = module
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.root = root
        def replace(obj, name, **kwargs):
            return stack.enter_context(patch.object(obj, name, **kwargs))
        replace(module, "_POLL_SECONDS", new=.01)
        replace(module.cs, "_main_window", return_value=101)
        self.desktop = replace(module.cs, "desktop_open", return_value=True)
        replace(rt, "home", return_value=root)
        replace(rt, "supported", return_value=True)
        replace(rt, "installed", return_value=True)
        self.validate = replace(rt, "_validate")
        self.handshake = replace(rt, "initialize_app_driver")
        self.spawn = replace(rt, "_spawn", side_effect=lambda *a, **kw: _Process())
        self.rpc = replace(rt, "driver_rpc", return_value=_reply())
        self.worker = module.WindowWorker(15)
        self.authorize = Mock(return_value=None)
        stack.callback(self.worker.close)

    def wait_idle(self):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and self.worker.state() != "idle":
            time.sleep(.01)
        self.assertEqual(self.worker.state(), "idle")
        with rt._runtime_lock(self.root):
            pass

    def test_own_pid_only_two_requests_one_driver_and_real_lock(self):
        self.assertEqual(self.worker.state(), "idle")
        with patch.object(rt, "expected_version", return_value=rt.PREVIOUS_VERSION):
            for i in (3, 4):
                png = self.worker.capture(self.authorize)
                self.assertTrue(png.startswith(b"\x89PNG"))
                self.assertEqual(self.worker.state(), "ready")
                self.assertEqual(self.rpc.call_args.args[1], dict(
                    jsonrpc="2.0", id=i, method="tools/call", params=dict(name="computer", arguments=dict(
                        window=101, image_only=True, format="png", max_width=2560))))
        driver = self.rpc.call_args.args[0]
        self.spawn.assert_called_once_with(rt.executable(self.root), os.getpid(), fresh=True)
        self.handshake.assert_called_once()
        self.assertEqual(self.validate.call_count, 2)
        self.assertEqual(self.handshake.call_args.kwargs["version"], rt.PREVIOUS_VERSION)
        with self.assertRaises(rt.DriverBusy), rt._runtime_lock(self.root, usage="wbsm"):
            self.fail("Slot already in use")
        self.worker.close()
        self.worker.close()
        self.assertEqual(self.worker.state(), "closed")
        self.assertTrue(driver.closed.wait(1))
        with rt._runtime_lock(self.root):
            pass
        with self.assertRaises(PermissionError):
            self.worker.capture(self.authorize)

    def test_denial_and_lock_before_launch(self):
        with self.assertRaises(PermissionError):
            self.worker.capture(lambda: False)
        with patch.object(self.mod.cs, "_main_window", side_effect=RuntimeError("locked")):
            with self.assertRaisesRegex(RuntimeError, "locked"):
                self.worker.capture(self.authorize)
        self.validate.side_effect = ValueError("bad hash")
        with self.assertRaisesRegex(ValueError, "bad hash"):
            self.worker.capture(self.authorize)
        self.spawn.assert_not_called()
        self.wait_idle()

    def test_revoke_or_hwnd_change_during_capture_discards_bytes(self):
        def change_window(*_):
            self.mod.cs._main_window.return_value = 102
            return _reply()
        self.rpc.side_effect = change_window
        with self.assertRaisesRegex(PermissionError, "window-changed"):
            self.worker.capture(self.authorize)
        self.wait_idle()
        self.mod.cs._main_window.return_value = 101
        def revoke(*_):
            self.authorize.side_effect = PermissionError("revoked")
            return _reply()
        self.rpc.side_effect = revoke
        with self.assertRaisesRegex(PermissionError, "revoked"):
            self.worker.capture(self.authorize)
        self.wait_idle()

    def test_frame_errors_and_permission_failures_are_not_transport_failures(self):
        for reply in ({"error": {"code": 1}}, _reply(window=77), {"result": {}}):
            self.rpc.return_value = reply
            with self.assertRaises(rt.DriverFrameError):
                self.worker.capture(self.authorize)
            self.wait_idle()
        for failure in (PermissionError("denied"), rt.DriverStartupError(0xC0000022)):
            self.handshake.side_effect = failure
            with self.assertRaises(type(failure)):
                self.worker.capture(self.authorize)
            self.wait_idle()

    def test_transport_failure_is_identifiable_and_not_replayed(self):
        for failure in (BrokenPipeError(), rt.HandshakeTimeout(), rt.DriverStartupError(rt.DLL_INIT_FAILED)):
            self.handshake.side_effect = failure
            with self.assertRaises(self.mod.WorkerUnavailable):
                self.worker.capture(self.authorize)
            self.wait_idle()
        self.rpc.assert_not_called()
        self.handshake.side_effect = None
        self.rpc.side_effect = rt.DriverFrameError("driver-eof")
        with self.assertRaises(self.mod.WorkerUnavailable):
            self.worker.capture(self.authorize)
        self.rpc.assert_called_once()
        self.wait_idle()

    def test_worker_disposed_on_idle_lock_death_or_external_revocation(self):
        with patch.object(self.mod, "_IDLE_SECONDS", .03):
            self.worker.capture(self.authorize)
            self.wait_idle()
        self.worker.capture(self.authorize)
        self.desktop.return_value = False
        self.wait_idle()
        self.desktop.return_value = True
        self.worker.capture(self.authorize)
        self.rpc.call_args.args[0].code = 1
        self.wait_idle()
        self.worker.capture(self.authorize)
        self.authorize.side_effect = PermissionError()
        self.wait_idle()
        self.assertEqual(self.spawn.call_count, 4)

    def test_close_during_blocked_rpc_interrupts_and_never_returns_frame(self):
        def interrupted(process, _):
            self.worker.close()
            self.assertTrue(process.terminated.wait(2))
            raise BrokenPipeError()
        self.rpc.side_effect = interrupted
        with self.assertRaises(PermissionError):
            self.worker.capture(self.authorize)
        self.assertEqual(self.worker.state(), "closed")
        self.assertTrue(self.rpc.call_args.args[0].closed.is_set())
        with rt._runtime_lock(self.root):
            pass
