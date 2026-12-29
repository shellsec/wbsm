"""Checks for native capture of an isolated, opted-in Tk main window only.

Run this file directly with --live to exercise Windows Graphics Capture on the
test process's own synthetic GUI. No screenshots or permissions are persisted.
"""
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import struct
import sys
import threading
import unittest
from unittest.mock import Mock, patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wbsm_window_capture as native


def decode(data):
    width, height = struct.unpack_from(">II", data, 16)
    length = struct.unpack_from(">I", data, 33)[0]
    return width, height, zlib.decompress(data[41:41+length])


class NativeTests(unittest.TestCase):
    def test_encodes_bgra_rows_as_png_and_rejects_uniform_frames(self):
        row = b"\x01\x20\xff\xff" * 150 + b"\x80\x70\x60\xff" * 150
        data = native._encode(row * 120, 300, 120)
        width, height, rows = decode(data)
        self.assertEqual((width, height), (300, 120))
        self.assertEqual(rows[:4], b"\x00\xff\x20\x01")
        self.assertEqual(rows[-3:], b"\x60\x70\x80")
        with self.assertRaisesRegex(ValueError, "blank-image"):
            native._encode(b"\0\0\0\xff" * 200 * 120, 200, 120)
        with self.assertRaisesRegex(RuntimeError, "wbsm-wgc-empty"):
            native._encode(b"\0" * 200 * 120 * 4, 200, 120)

    def test_oversized_window_preserves_both_edges(self):
        row = b"\0\0\xff\xff" * 1600 + b"\xff\0\0\xff" * 1601
        width, height, rows = decode(native._encode(row * 320, 3201, 320))
        self.assertEqual((width, height), (1601, 160))
        self.assertEqual(rows[:4], b"\0\xff\0\0")
        self.assertEqual(rows[-3:], b"\0\0\xff")

    def test_no_driver_if_missing_authorization_or_wrong_window(self):
        with patch.object(native, "supported", return_value=True), patch.object(native, "_frame") as frame, \
                patch.object(native.cua_session, "_main_window", side_effect=PermissionError("wrong")) as check:
            with self.assertRaisesRegex(PermissionError, "missing"):
                native.capture_main(123, Mock(side_effect=PermissionError("missing")))
            check.assert_not_called()
            with self.assertRaisesRegex(PermissionError, "wrong"):
                native.capture_main(123, Mock())
            frame.assert_not_called()

    def test_check_grant_and_target_again_before_release(self):
        with patch.object(native, "supported", return_value=True), patch.object(native, "_frame", return_value=b"png"), \
                patch.object(native.cua_session, "_main_window", side_effect=[11, 11, 12]):
            with self.assertRaisesRegex(PermissionError, "revoked"):
                native.capture_main(123, Mock(side_effect=[None, PermissionError("revoked")]))
            with self.assertRaisesRegex(PermissionError, "changed"):
                native.capture_main(123, Mock())

    def test_worker_declines_changed_or_protected_frame_before_com(self):
        with patch.object(native, "supported", return_value=True), patch.object(c, "WinDLL") as dll, \
                patch.object(native.cua_session, "_main_window", side_effect=[11, 12, 11, 11]), \
                patch.object(native.cua_session.user, "GetWindowDisplayAffinity", return_value=0):
            with self.assertRaisesRegex(PermissionError, "changed"):
                native.capture_main(123, Mock())
            with self.assertRaisesRegex(PermissionError, "protected"):
                native.capture_main(123, Mock())
            dll.assert_not_called()

    def test_self_render_rejects_revocation_and_protected_frames(self):
        with patch.object(native, "supported", return_value=True), \
                patch.object(native.cua_session, "_main_window", return_value=11), \
                patch.object(native.cua_session.user, "GetWindowDisplayAffinity", return_value=0), \
                patch.object(native.cua_session.user, "PrintWindow") as paint:
            with self.assertRaisesRegex(PermissionError, "revoked"):
                native.capture_main(123, lambda: False, paint=True)
            with self.assertRaisesRegex(PermissionError, "protected"):
                native.capture_main(123, lambda: True, paint=True)
            paint.assert_not_called()

    def test_deadline_fails_closed_and_cannot_accumulate_workers(self):
        halt = threading.Event()
        try:
            with patch.object(native, "supported", return_value=True), patch.object(native, "_TIMEOUT", .05), \
                    patch.object(native, "_frame", side_effect=lambda *_: halt.wait(2)), \
                    patch.object(native.cua_session, "_main_window", return_value=11):
                with self.assertRaises(TimeoutError):
                    native.capture_main(123, Mock())
                with self.assertRaisesRegex(RuntimeError, "wbsm-wgc-busy"):
                    native.capture_main(123, Mock())
        finally:
            halt.set()
            self.assertTrue(native._active.acquire(timeout=2))
            native._active.release()


def live():
    import tkinter as tk
    root = tk.Tk()
    root.title("WBSM • WGC synthetic test")
    root.geometry("490x300+50+50")
    tk.Label(root, text="WBSM Windows Graphics Capture test", bg="#ff0000").pack(fill="both", expand=True)
    tk.Label(root, text="Synthetic content only", bg="#0000ff").pack(fill="both", expand=True)
    root.update()
    widget = root.winfo_id()
    hwnd = native.cua_session._main_window(widget)
    owner = w.DWORD()
    assert native.cua_session.user.GetWindowThreadProcessId(w.HWND(hwnd), c.byref(owner))
    assert owner.value == os.getpid()
    result = []

    def work():
        try:
            for paint in (False, True):
                authorized = Mock()
                data = native.capture_main(widget, authorized, paint=paint)
                width, height, rows = decode(data)
                assert width > 300 and height > 200
                assert rows.count(b"\xff\0\0" * 40) and rows.count(b"\0\0\xff" * 40)
                assert authorized.call_count >= 5
                print("Own synthetic frame:", "self-render" if paint else "WGC", width, height, len(data), "bytes, verified colors and authorization.")
            result.append(True)
        except BaseException as exc:
            result.append(exc)

    def poll():
        if result:
            root.quit()
        else:
            root.after(30, poll)

    root.after(600, threading.Thread(target=work, daemon=True).start)
    root.after(650, poll)
    root.after(23000, root.quit)
    root.mainloop()
    root.destroy()
    if not result:
        raise TimeoutError("Own GUI smoke timed out")
    if result[0] is not True:
        raise result[0]


if __name__ == "__main__":
    if sys.argv[1:] == ["--live"]:
        live()
    else:
        unittest.main()
