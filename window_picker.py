"""Local Windows picker consent. An enrollment record is never a live capture item."""
import ctypes as c
from ctypes import wintypes as w
import hashlib
from pathlib import Path
import sys
import threading


class Selection:
    """One native item, held only by this GUI process. No programmatic item creation."""

    def __init__(self):
        self._dll = None
        self._lock = threading.RLock()
        self._choice = threading.Lock()
        self._binding = None
        self._generation = 0

    def _load(self):
        if self._dll is not None:
            return self._dll
        if not getattr(sys, "frozen", False) or c.sizeof(c.c_void_p) != 8:
            raise RuntimeError("picker-unavailable")
        try:
            from _wbsm_picker_hash import SHA256
            path = Path(sys._MEIPASS) / "window-picker" / "WBSM.WindowPicker.dll"
            if hashlib.sha256(path.read_bytes()).hexdigest() != SHA256:
                raise RuntimeError("picker-unavailable")
            dll = c.WinDLL(str(path), winmode=0x800)  # System32 dependencies only
            for fn, args in (
                    (dll.WbsmSupported, []), (dll.WbsmActive, [w.HWND]),
                    (dll.WbsmPick, [w.HWND, w.HWND, w.LPCWSTR]),
                    (dll.WbsmGrab, [w.HWND, w.LPCWSTR, c.c_void_p, w.UINT, c.POINTER(w.UINT)]),
                    (dll.WbsmClose, [])):
                fn.restype, fn.argtypes = c.c_int, args
            self._dll = dll
            return dll
        except (AttributeError, ImportError, OSError):
            raise RuntimeError("picker-unavailable") from None

    @staticmethod
    def _identity(row):
        return tuple(row[k] for k in ("id", "name", "path", "sha256", "titleId", "windowClass", "revision"))

    def readiness(self):
        """Report platform support only. Never open the picker or choose a window."""
        try:
            return "available" if self._load().WbsmSupported() == 1 else "graphics-unavailable"
        except (RuntimeError, OSError):
            return "component-unavailable"

    def choose(self, parent, row, proc, hwnd, title):
        """Local UI only. Do not block authorization checks during the system dialog."""
        if not self._choice.acquire(blocking=False):
            raise RuntimeError("picker-busy")
        try:
            with self._lock:
                dll = self._load()
                if dll.WbsmSupported() != 1:
                    raise RuntimeError("picker-unavailable")
                self.close()
                generation = self._generation
            picked = dll.WbsmPick(parent, hwnd, title)
            with self._lock:
                if generation != self._generation or picked != 1 or dll.WbsmActive(hwnd) != 1:
                    self.close()
                    raise RuntimeError("picker-unconfirmed")
                self._binding = (self._identity(row), proc, hwnd)
        finally:
            self._choice.release()

    def verify(self, row, proc, hwnd):
        with self._lock:
            if (self._binding is None or row.get("systemPicker") is not True
                    or self._binding != (self._identity(row), proc, hwnd)
                    or self._dll.WbsmActive(hwnd) != 1):
                raise PermissionError("picker-ended")

    def frame(self, row, proc, hwnd, title):
        with self._lock:
            self.verify(row, proc, hwnd)
            dll, generation = self._dll, self._generation
        # Keep Close responsive even when a graphics driver stalls.
        pixels = c.create_string_buffer(3_750_000)  # 5 MB base64 transport
        count = w.UINT()
        received = dll.WbsmGrab(hwnd, title, pixels, len(pixels), c.byref(count))
        with self._lock:
            if generation != self._generation:
                raise PermissionError("picker-ended")
            self.verify(row, proc, hwnd)
            if received != 1 or not 0 < count.value <= len(pixels):
                raise RuntimeError("picker-no-frame")
            return pixels[:count.value]

    def close(self, grant=None):
        with self._lock:
            if grant is not None and (not self._binding or self._binding[0][0] != grant):
                return
            self._generation += 1
            self._binding = None
            if self._dll is not None:
                self._dll.WbsmClose()


selection = Selection()
