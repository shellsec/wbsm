"""Cua worker owned by the interactive WBSM GUI, scoped to its own main frame."""
import base64
from contextlib import ExitStack, contextmanager
import os
import threading
import time

import cua_runtime as rt
import cua_session as cs


class WorkerUnavailable(RuntimeError):
    """Driver transport/loader failure only. Never a permission or frame error."""


_IDLE_SECONDS = 6
_POLL_SECONDS = .25


class WindowWorker:
    """One private stdio driver for a short burst of authorized reads.

    No system service, inherited SSH session, public listener or client-supplied
    target. The live GUI passes its Tk widget once. No image is cached.
    """

    def __init__(self, widget):
        self._widget = widget
        self._gate = threading.Lock()
        self._closed = threading.Event()
        self._phase = "idle"
        self._driver = None
        self._cancel = None
        self._permit = None
        self._expires = 0
        self._stack = ExitStack()

    def state(self):
        return "closed" if self._closed.is_set() else self._phase

    def close(self):
        """Invalidate immediately, including while a worker is inside an RPC."""
        self._closed.set()
        cancel = self._cancel
        if cancel is not None:
            cancel.set()
        # Never wait on a GUI call from the GUI thread. A live capture has
        # both a cancellation-aware deadline and a final authorization gate.
        if self._gate.acquire(blocking=False):
            try:
                self._drop()
            finally:
                self._gate.release()

    def _drop(self):
        """Called with the gate held. ExitStack releases the runtime lock last."""
        self._phase = "stopping"
        if self._cancel is not None:
            self._cancel.set()
        self._driver = self._permit = self._cancel = None
        try:
            self._stack.close()
        finally:
            self._phase = "idle"

    @staticmethod
    def _terminate(driver):
        if driver.poll() is None:
            driver.terminate()

    def _watch(self, cancel):
        # One watcher per driver, never one per capture. It cannot access
        # frames. A revoked or disconnected desktop interrupts blocked RPCs.
        while not cancel.wait(_POLL_SECONDS):
            try:
                if self._closed.is_set() or not cs.desktop_open():
                    break
                if not self._gate.acquire(blocking=False):
                    continue
                try:
                    if self._cancel is not cancel:
                        return
                    if self._driver.poll() is not None or time.monotonic() >= self._expires:
                        break
                    if self._permit() is False:
                        break
                finally:
                    self._gate.release()
            except Exception:
                # An unavailable authorization source invalidates idle reuse.
                break
        cancel.set()
        with self._gate:
            if self._cancel is cancel:
                self._drop()

    def _window(self, authorize, expected=None):
        if self._closed.is_set() or authorize() is False:
            raise PermissionError("wbsm-window-revoked")
        if self._cancel is not None and self._cancel.is_set():
            raise PermissionError("wbsm-window-revoked")
        frame = cs._main_window(self._widget)
        if self._closed.is_set() or (self._cancel is not None and self._cancel.is_set()):
            raise PermissionError("wbsm-window-revoked")
        if expected is not None and frame != expected:
            raise PermissionError("wbsm-window-changed")
        return frame

    @contextmanager
    def _transport(self, hwnd, authorize):
        # Do not translate timeouts from enrollment, file checks or the GUI.
        # Only a failed driver can qualify for same-window native capture.
        try:
            yield
        except (BrokenPipeError, TimeoutError, rt.DriverStartupError, rt.DriverFrameError) as exc:
            if isinstance(exc, rt.DriverFrameError) and exc.reason != "driver-eof":
                raise
            if isinstance(exc, rt.DriverStartupError) and exc.status not in (
                    rt.DLL_INIT_FAILED, 0xC0000135, 0xC000007B):
                raise
            self._window(authorize, hwnd)
            if rt.exit_status(self._driver) in (5, 0xC0000022):
                raise PermissionError("cua-access-denied") from exc
            raise WorkerUnavailable("cua-worker-unavailable") from exc

    def _start(self, root, hwnd, authorize):
        self._phase = "starting"
        self._stack.enter_context(rt._runtime_lock(root, usage="wbsm"))
        exe = rt.executable(root)
        rt._validate(exe.parent)
        self._window(authorize, hwnd)
        self._cancel = threading.Event()
        self._driver = self._stack.enter_context(rt._spawn(exe, os.getpid(), fresh=True))
        self._stack.callback(self._terminate, self._driver)
        self._hwnd = hwnd
        self._id = 2
        threading.Thread(target=self._watch, args=(self._cancel,), daemon=True,
                         name="WBSM window lifetime").start()
        version = rt.expected_version(exe)
        with self._transport(hwnd, authorize):
            rt.initialize_app_driver(self._driver, version=version, stop=self._cancel)

    def _read(self, hwnd):
        self._phase = "capturing"
        self._id += 1
        with rt.rpc_deadline(self._driver, 20, self._cancel, "WBSM window"):
            response = rt.driver_rpc(self._driver, {
                "jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                "params": {"name": "computer", "arguments": {
                    "window": hwnd, "image_only": True, "format": "png", "max_width": 2560}},
            })
        if "error" in response:
            raise rt.DriverFrameError("tool-error")
        encoded = rt.check_wbsm_frame(response.get("result"), hwnd)
        return base64.b64decode(encoded, validate=True)

    def capture(self, authorize):
        """Return validated PNG bytes. Never retry a failed call on another target."""
        if not self._gate.acquire(timeout=.5):
            raise rt.DriverBusy("cua-runtime-busy")
        try:
            hwnd = self._window(authorize)
            root = rt.home()
            if not rt.supported() or not rt.installed(root):
                raise RuntimeError("cua-not-installed")
            if self._driver and (self._driver.poll() is not None or self._hwnd != hwnd
                                 or time.monotonic() >= self._expires):
                self._drop()
            if not self._driver:
                self._start(root, hwnd, authorize)
            else:
                # The child can consult its UIA companion on later requests.
                # Reuse the process, never an old file-integrity decision.
                rt._validate(rt.executable(root).parent)
            self._window(authorize, hwnd)
            with self._transport(hwnd, authorize):
                image = self._read(hwnd)
            self._window(authorize, hwnd)
            self._permit = authorize
            self._expires = time.monotonic() + _IDLE_SECONDS
            self._phase = "ready"
            return image
        except BaseException:
            self._drop()
            raise
        finally:
            self._gate.release()
