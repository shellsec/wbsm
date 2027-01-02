"""Local Windows picker consent. An enrollment record is never a live capture item."""
import ctypes as c
from ctypes import wintypes as w
import hashlib
from pathlib import Path
import sys
import threading


class Selection:
    """One native item. A restart can reconnect to its visible owner, never recreate it."""

    def __init__(self, *, independent=False):
        self._independent = independent
        self._peer = None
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
        return (row["id"], row["name"], row["path"], row["sha256"], row["titleId"],
                row["windowClass"], row["revision"], row.get("keepSharing") is True)

    def readiness(self):
        """Report platform support only. Never open the picker or choose a window."""
        try:
            if self._independent:
                from window_share import _host
                _host()
            return "available" if self._load().WbsmSupported() == 1 else "graphics-unavailable"
        except (RuntimeError, OSError, ImportError, AttributeError):
            return "component-unavailable"

    def choose(self, parent, row, proc, hwnd, title, *, account=None):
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
            peer = None
            if self._independent:
                from window_share import WindowShare
                peer = WindowShare.pick(row, proc, hwnd, title, account)
                confirmed = peer.check()
            else:
                confirmed = dll.WbsmPick(parent, hwnd, title) == 1 and dll.WbsmActive(hwnd) == 1
            with self._lock:
                if generation != self._generation or not confirmed:
                    if peer:
                        peer.close()
                    self.close()
                    raise RuntimeError("picker-unconfirmed")
                self._peer = peer
                self._binding = (self._identity(row), proc, hwnd)
        finally:
            self._choice.release()

    def verify(self, row, proc, hwnd):
        with self._lock:
            if (self._binding is None or row.get("systemPicker") is not True
                    or self._binding != (self._identity(row), proc, hwnd)
                    or not (self._peer.check() if self._independent and self._peer else
                            not self._independent and self._dll.WbsmActive(hwnd) == 1)):
                raise PermissionError("picker-ended")

    def frame(self, row, proc, hwnd, title):
        with self._lock:
            self.verify(row, proc, hwnd)
            dll, generation, peer = self._dll, self._generation, self._peer
        # Keep Close responsive even when a graphics driver stalls.
        if peer:
            data = peer.frame()
            with self._lock:
                if generation != self._generation:
                    raise PermissionError("picker-ended")
                self.verify(row, proc, hwnd)
                return data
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
            if self._peer:
                self._peer.close()
                self._peer = None
            if self._dll is not None:
                self._dll.WbsmClose()

    def _matches(self, policy, paused=()):
        if (not self._peer or not self._binding or not policy
                or policy.get("computerUseEnabled", True) is not True):
            return False
        rows = [row for row in policy.get("appSnapshots", []) if row.get("systemPicker") is True]
        record = self._peer.record
        return (len(rows) == 1 and rows[0].get("paused") is False
                and rows[0].get("exactWindow") is True and rows[0]["id"] not in paused
                and (record.get("keepSharing") is True) == (rows[0].get("keepSharing") is True)
                and record["account"] == policy["account"] and record["grant"] == rows[0]["id"]
                and (record["target"], record["hwnd"]) == (self._binding[1].pid, self._binding[2])
                and self._binding[0] == self._identity(rows[0]))

    def commit(self, policy):
        with self._lock:
            if not policy or policy.get("computerUseEnabled", True) is not True:
                self.close()  # Also invalidate a selection still in the system dialog.
            elif self._peer and (not self._matches(policy) or not self._peer.check(commit=True)):
                self.close()

    def transferable(self, policy, paused):
        """Fast idle check. Detach rechecks the desktop, key and stored policy."""
        with self._lock:
            return bool(self._peer and self._peer.saved and self._matches(policy, paused))

    def detach(self, store, policy, *, snapshot=None, paused=(), keep=False):
        import app_snapshots as apps
        with self._lock:
            if not self.transferable(policy, paused) or not apps.cs.desktop_open():
                return False
            row = apps.authorized(policy, self._peer.record["grant"])
            if (row.get("keepSharing") is True) != keep:
                return False
            if policy == store.read() and self._peer.detach(store, policy, snapshot=snapshot, keep=keep):
                self._peer = self._binding = None
                self._generation += 1
                return True
            return False

    def reconnect(self, store, policy, *, snapshot=None, paused=(), keep=False):
        """Cold starts and previous-version grants never start a picker or a companion."""
        import app_snapshots as apps
        from window_share import WindowShare, _connect, take_ticket
        with self._lock:
            if not self._independent or self._binding:
                return False
            ticket = take_ticket(store, policy, snapshot=snapshot, keep=keep)
            if (not ticket or not apps.computer_use_enabled(policy)
                    or ticket["account"] != policy["account"] or ticket["grant"] in paused
                    or not apps.cs.desktop_open() or policy != store.read()):
                return False
            row = apps.authorized(policy, ticket["grant"])
            if (row.get("systemPicker") is not True or row.get("exactWindow") is not True
                    or (row.get("keepSharing") is True) != keep
                    or (ticket.get("keepSharing") is True) != keep):
                return False
            try:
                process = apps.cs.psutil.Process(ticket["target"])
            except apps.cs.psutil.Error:
                return False
            self._peer = WindowShare(ticket, _connect(ticket))
            try:
                self._binding = (self._identity(row), process, ticket["hwnd"])
                if (self._matches(policy, paused) and apps.resolve(row, verify_binary=True)[:2] == self._binding[1:]
                        and policy == store.read() and apps.cs.desktop_open()
                        and apps.authorized(policy, ticket["grant"]) == row and self._peer.check(commit=True)):
                    return True
            except BaseException:
                self.close()
                raise
            self.close()
            return False


selection = Selection(independent=True)
