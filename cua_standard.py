"""Run the PID-scoped Cua worker with the desktop user's limited UAC token only."""
from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
import msvcrt
import os
import subprocess
import json
import threading
import _winapi

import cua_runtime as runtime

kernel = c.WinDLL("kernel32", use_last_error=True)
adv = c.WinDLL("advapi32", use_last_error=True)
kernel.GetCurrentProcess.restype = w.HANDLE
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = [w.HANDLE]


def check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def info(token, kind, out):
    check(adv.GetTokenInformation(token, kind, c.byref(out), c.sizeof(out), c.byref(w.DWORD())))
    return out


def number(token, kind):
    return info(token, kind, w.DWORD()).value


def standard(token):
    label = info(token, 25, c.create_string_buffer(128))  # TokenIntegrityLevel
    medium = c.create_string_buffer(64)
    length = w.DWORD(len(medium))
    check(adv.CreateWellKnownSid(67, None, medium, c.byref(length)))  # WinMediumLabelSid
    return (not number(token, 20) and not number(token, 26)  # not elevated, no UIAccess
            and bool(adv.EqualSid(c.c_void_p.from_buffer(label), medium)))


@contextmanager
def process_token(handle):
    token = w.HANDLE()
    check(adv.OpenProcessToken(w.HANDLE(handle), 8, c.byref(token)))  # TOKEN_QUERY
    try:
        yield token
    finally:
        kernel.CloseHandle(token)


@contextmanager
def limited_token():
    # Only the limited half of our own split token. Never borrow another process's token.
    with process_token(kernel.GetCurrentProcess()) as own:
        if number(own, 18) != 2:  # TokenElevationTypeFull
            raise PermissionError("No split UAC token")
        limited = info(own, 19, w.HANDLE())
        try:
            user = info(own, 1, c.create_string_buffer(512))
            other = info(limited, 1, c.create_string_buffer(512))
            if not (number(limited, 8) == 1 and number(limited, 18) == 3 and standard(limited)
                    and number(own, 12) == number(limited, 12)
                    and adv.EqualSid(c.c_void_p.from_buffer(user), c.c_void_p.from_buffer(other))):
                raise PermissionError("Expected this user's limited desktop token")
            yield limited
        finally:
            kernel.CloseHandle(limited)


def can_interact(elevated):
    try:
        if elevated:
            with limited_token():
                return True
        with process_token(kernel.GetCurrentProcess()) as token:
            return standard(token)
    except OSError:
        return False


def standard_target(pid):
    handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        with process_token(handle) as token:
            return standard(token)
    except OSError:
        return False
    finally:
        kernel.CloseHandle(handle)


class Startup(c.Structure):
    _fields_ = [("size", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR),
                ("title", w.LPWSTR), ("geometry", w.DWORD * 7), ("flags", w.DWORD),
                ("show", w.WORD), ("reserved_size", w.WORD), ("reserved2", c.c_void_p),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE),
                ("attributes", c.c_void_p)]


class ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class Worker:
    def __init__(self, handle, stdin, stdout):
        self.handle, self.stdin, self.stdout = handle, stdin, stdout

    def poll(self):
        if _winapi.WaitForSingleObject(self.handle, 0) != _winapi.WAIT_TIMEOUT:
            return _winapi.GetExitCodeProcess(self.handle)

    def terminate(self):
        if self.poll() is None:
            try:
                _winapi.TerminateProcess(self.handle, 1)
            except PermissionError:
                if self.poll() is None:
                    raise


@contextmanager
def limited_driver(exe, pid):
    """Only inherit the three stdio handles. Reject an unexpected child before any MCP I/O."""
    with ExitStack() as parent, ExitStack() as child:
        token = child.enter_context(limited_token())
        r, w1 = os.pipe()
        read = child.enter_context(os.fdopen(r, "rb"))
        send = parent.enter_context(os.fdopen(w1, "wb"))
        r, w1 = os.pipe()
        receive = parent.enter_context(os.fdopen(r, "rb"))
        write = child.enter_context(os.fdopen(w1, "wb"))
        err = child.enter_context(open(os.devnull, "wb"))
        handles = (w.HANDLE * 3)(*(msvcrt.get_osfhandle(f.fileno()) for f in (read, write, err)))
        size = c.c_size_t()
        kernel.InitializeProcThreadAttributeList(None, 1, 0, c.byref(size))
        buf = c.create_string_buffer(size.value)
        check(kernel.InitializeProcThreadAttributeList(buf, 1, 0, c.byref(size)))
        child.callback(kernel.DeleteProcThreadAttributeList, buf)
        check(kernel.UpdateProcThreadAttribute(buf, 0, 0x20002, handles, c.sizeof(handles), None, None))
        startup = Startup(size=c.sizeof(Startup), flags=subprocess.STARTF_USESTDHANDLES,
                          stdin=handles[0], stdout=handles[1], stderr=handles[2], attributes=c.addressof(buf))
        env = dict(os.environ, **runtime.ENV)
        block = c.create_unicode_buffer("".join(f"{key}={env[key]}\0" for key in sorted(env, key=str.upper)))
        command = c.create_unicode_buffer(subprocess.list2cmdline([str(exe), "mcp", "--pid", str(pid)]))
        proc = ProcessInfo()
        for h in handles:
            os.set_handle_inheritable(h, True)
        flags = subprocess.CREATE_NO_WINDOW | 0x80000 | 0x400  # extended startup, Unicode
        check(adv.CreateProcessAsUserW(token, str(exe), command, None, None, True, flags, block,
                                       str(exe.parent), c.byref(startup), c.byref(proc)))
        kernel.CloseHandle(proc.thread)
        parent.callback(kernel.CloseHandle, proc.process)
        driver = Worker(proc.process, send, receive)
        try:
            child.close()
            with process_token(proc.process) as actual:
                if not standard(actual):
                    raise PermissionError("Cua did not start at standard integrity")
            yield driver
        finally:
            driver.terminate()
            _winapi.WaitForSingleObject(proc.process, 3000)


def check_limited_driver(exe):
    """Prove the child can launch and talk over its restricted handles before offering input."""
    with limited_driver(exe, os.getpid()) as driver:
        timer = threading.Timer(10, driver.terminate)
        timer.start()
        try:
            request = dict(jsonrpc="2.0", id=1, method="initialize",
                           params=dict(protocolVersion="2025-06-18", capabilities={},
                                       clientInfo=dict(name="WBSM", version="1")))
            driver.stdin.write((json.dumps(request)+"\n").encode())
            driver.stdin.flush()
            info = json.loads(driver.stdout.readline(65536))["result"]["serverInfo"]
            return info.get("name") == "cua-driver" and info.get("version") == runtime.VERSION
        finally:
            timer.cancel()
            timer.join()
