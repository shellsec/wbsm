"""Scope Windows process-wide loader and error mode changes to child creation."""
from contextlib import contextmanager
import ctypes
import sys
import threading


_launch_lock = threading.RLock()
_NO_STARTUP_DIALOGS = 0x0001 | 0x0002  # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX


@contextmanager
def child_start(*, quiet=False):
    """Only surround CreateProcess/Popen. Never hold the lock while waiting for a child."""
    if sys.platform != "win32":
        yield
        return
    with _launch_lock:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        previous = None
        if getattr(sys, "_MEIPASS", None):
            # A frozen process's private DLL directory can break non-bundled executables.
            directory = ctypes.create_unicode_buffer(32768)
            length = kernel.GetDllDirectoryW(len(directory), directory)
            if length >= len(directory):
                raise OSError("DLL search directory too long")
            if length:
                if not kernel.SetDllDirectoryW(None):
                    raise ctypes.WinError(ctypes.get_last_error())
                previous = directory.value
        try:
            if quiet:
                # Child processes inherit the process mode, not a thread-only override.
                original = kernel.SetErrorMode(kernel.GetErrorMode() | _NO_STARTUP_DIALOGS)
            try:
                yield
            finally:
                if quiet:
                    kernel.SetErrorMode(original)
        finally:
            if previous is not None and not kernel.SetDllDirectoryW(previous):
                raise ctypes.WinError(ctypes.get_last_error())
