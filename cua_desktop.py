"""Start the fixed Cua worker via the signed-in user's ordinary Explorer desktop.

The elevated UI still owns consent, the app snapshot and the external MCP pipe.
Only local, verified peers talk over fresh, one-use stdio pipes. No commands,
paths, credentials or environment blocks are accepted from that pipe.
"""
from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
import hashlib
import io
import msvcrt
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import sys
import time

if __name__ == "__main__" and not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import cua_runtime as rt
import cua_session as cs
import cua_standard as st
from windows_launch import child_start

kernel = st.kernel
user = cs.user
user.GetShellWindow.restype = w.HWND
kernel.CreateFileW.restype = kernel.CreateEventW.restype = kernel.OpenEventW.restype = w.HANDLE
# Include Explorer dispatch in one cold start budget. ShellExecute may still
# be waiting on the new process when the worker is ready to authenticate.
_STARTUP_TIMEOUT = 50
_TOTAL_STARTUP_TIMEOUT = 60
_REQUEST_TIMEOUT = 15
_PREFIX = "wbsm-desktop-worker-"


def _image(handle):
    buf = c.create_unicode_buffer(32768)
    size = w.DWORD(len(buf))
    st.check(kernel.QueryFullProcessImageNameW(handle, 0, buf, c.byref(size)))
    return os.path.normcase(buf.value)


@contextmanager
def _process(pid, *, wait=False):
    handle = w.HANDLE(kernel.OpenProcess(0x1000 | (0x100000 if wait else 0), False, pid))
    st.check(handle)
    try:
        yield handle
    finally:
        kernel.CloseHandle(handle)


def _shell():
    """Do not ask a different account's shell, a replacement shell or high-IL Explorer."""
    hwnd = user.GetShellWindow()
    pid = w.DWORD()
    if not hwnd or not user.GetWindowThreadProcessId(w.HWND(hwnd), c.byref(pid)):
        raise PermissionError("interactive-shell-unavailable")
    buf = c.create_unicode_buffer(32768)
    if not 0 < kernel.GetWindowsDirectoryW(buf, len(buf)) < len(buf):
        raise PermissionError("windows-directory-unavailable")
    windows = Path(buf.value)
    with _process(pid.value) as handle, st.process_token(handle.value) as shell, \
            st.process_token(kernel.GetCurrentProcess()) as own:
        if _image(handle) != os.path.normcase(str(windows / "explorer.exe")):
            raise PermissionError("unsupported-shell")
        st.validate_worker(own, shell)
    return windows


def available():
    try:
        _shell()
        return True
    except OSError:
        return False


# IShellWindows::FindWindowSW(SWC_DESKTOP, SWFO_NEEDDISPATCH) obtains the
# interactive Explorer instance, even with no File Explorer folder window open.
_LAUNCH = """
$ErrorActionPreference='Stop'
$windows=[Activator]::CreateInstance([Type]::GetTypeFromCLSID([guid]'9BA05972-F6A8-11CF-A442-00A0C90A8F39'))
$hwnd=0
$desktop=$windows.FindWindowSW(0,$null,8,[ref]$hwnd,1)
if (-not $desktop.Document.Application) {exit 2}
$show = if ($env:WBSM_CUA_SAMPLE -eq '1') {4} else {0}
$desktop.Document.Application.ShellExecute($env:WBSM_CUA_APP,$env:WBSM_CUA_ARGS,$env:WBSM_CUA_DIR,'open',$show)
"""


def _require_active(stop):
    if (stop is not None and stop.is_set()) or not cs.desktop_open():
        raise PermissionError("desktop-stopped")


@contextmanager
def _launch(ticket, stop, *, host=None, sample=False):
    _require_active(stop)
    direct = sample and not cs.identity()[1]
    windows = Path(os.environ["SystemRoot"]) if direct else _shell()
    if sample and host is None:
        raise PermissionError("missing-sample-host")
    args = ["--internal-cua-desktop", str(os.getpid()), ticket]
    if host is not None:
        # A venv's sys.executable may be a redirector, not the image that owns this pipe.
        owner = (_image(w.HANDLE(kernel.GetCurrentProcess())) if sample else sys.executable)
        args = [str(os.getpid()), ticket, hashlib.sha256(Path(owner).read_bytes()).hexdigest()]
        if sample:
            args.append("sample")
    elif not getattr(sys, "frozen", False):
        args = ["-I", "-S", "-B", str(Path(__file__).resolve()), *args]
    cmd = windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    env = rt.driver_environment(fresh=True)
    env.update(WBSM_CUA_APP=str(host) if host is not None else sys.executable, WBSM_CUA_ARGS=subprocess.list2cmdline(args),
               WBSM_CUA_DIR=str(windows / "System32"), WBSM_CUA_SAMPLE="1" if sample else "0")
    command = [str(host), *args] if direct else [str(cmd), "-NoLogo", "-NoProfile", "-NonInteractive",
                                                 "-STA", "-Command", _LAUNCH]
    with child_start(quiet=not direct):
        proc = subprocess.Popen(command, cwd=cmd.parent, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    with proc:
        try:
            # Do not wait for ShellExecute to return before accepting the child.
            # Only verified local pipe peers may receive the PID below.
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()


def _pipe_file(handle):
    try:
        fd = msvcrt.open_osfhandle(handle.value, os.O_BINARY | os.O_RDWR)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    return os.fdopen(fd, "r+b", buffering=0)


@contextmanager
def _peer(pipe, parent_pid=None, *, host=None, sample=False):
    pid = w.DWORD()
    get_pid = kernel.GetNamedPipeServerProcessId if parent_pid else kernel.GetNamedPipeClientProcessId
    st.check(get_pid(pipe, c.byref(pid)))
    if not pid.value or (parent_pid and pid.value != parent_pid):
        raise PermissionError("wrong-desktop-peer")
    with _process(pid.value, wait=not parent_pid) as handle:
        expected = os.path.normcase(str(host)) if host is not None else _image(w.HANDLE(kernel.GetCurrentProcess()))
        if _image(handle) != expected:
            raise PermissionError("unexpected-desktop-image")
        with st.process_token(handle.value) as peer, st.process_token(kernel.GetCurrentProcess()) as own:
            elevated, worker = (peer, own) if parent_pid else (own, peer)
            if not st.number(elevated, 20) and not (sample and host and not parent_pid and st.standard(own)):
                raise PermissionError("invalid-desktop-owner")
            st.validate_worker(elevated, worker)
        yield handle


def _stop_name(ticket):
    return "Local\\" + _PREFIX + ticket


class _DesktopWorker(st.Worker):
    """A local cancellation event ends only the helper's own scoped Cua process."""
    def __init__(self, handle, stream, reader, event):
        super().__init__(handle.value, stream, reader)
        self.event = event

    def terminate(self):
        kernel.SetEvent(self.event)


def _accept(pipe, stop, deadline, *, launcher=None, output=False):
    while time.monotonic() < deadline:
        _require_active(stop)
        if launcher is not None and launcher.poll() not in (None, 0):
            raise PermissionError("shell-launch-failed")
        if not kernel.ConnectNamedPipe(pipe, None):
            err = c.get_last_error()
            if err == 535:  # ERROR_PIPE_CONNECTED
                st.check(kernel.SetNamedPipeHandleState(pipe, c.byref(w.DWORD(0)), None, None))
                return
            if err != 536:  # ERROR_PIPE_LISTENING
                raise c.WinError(err)
        if stop is None:
            time.sleep(.1)
        elif stop.wait(.1):
            raise PermissionError("desktop-stopped")
    if output:
        raise TimeoutError("desktop-output-timeout")
    if launcher is not None and launcher.poll() is None:
        raise TimeoutError("shell-launch-timeout")
    raise TimeoutError("desktop-helper-timeout")


@contextmanager
def sample_window(stop):
    """Only a locally selected empty scope may create this private, view-only window."""
    import cua_access
    ticket = secrets.token_hex(16)
    sid, elevated = cs.identity()
    with ExitStack() as stack:
        host = stack.enter_context(cua_access.desktop_host(sample=True))
        pipe = cs.create_pipe(_PREFIX + ticket, sid)
        stream = stack.enter_context(_pipe_file(pipe))
        deadline = time.monotonic() + _STARTUP_TIMEOUT
        launcher = stack.enter_context(_launch(ticket, stop, host=host, sample=True))
        _accept(pipe, stop, deadline, launcher=launcher)
        peer = stack.enter_context(_peer(pipe, host=host, sample=True))
        pid = kernel.GetProcessId(peer)
        if not pid or (not elevated and pid != launcher.pid):
            raise PermissionError("unexpected-sample-process")
        cancel = w.HANDLE(kernel.OpenEventW(2, False, _stop_name(ticket)))
        st.check(cancel)
        stack.callback(kernel.CloseHandle, cancel)
        try:
            while time.monotonic() < deadline:
                _require_active(stop)
                count = w.DWORD()
                st.check(kernel.PeekNamedPipe(pipe, None, 0, None, c.byref(count), None))
                if count.value:
                    if stream.read(1) != b"\x01":
                        raise PermissionError("invalid-sample-ready")
                    process = cs.psutil.Process(pid)
                    if (kernel.WaitForSingleObject(peer, 0) != 258 or not st.standard_target(pid)
                            or not process.is_running()):
                        raise PermissionError("invalid-sample-process")
                    yield process
                    return
                stop.wait(.06)
            raise TimeoutError("sample-window-timeout")
        finally:
            kernel.SetEvent(cancel)
            kernel.WaitForSingleObject(peer, 3000)


@contextmanager
def driver(exe, pid, *, stop=None):
    """The only request to the helper is a PID (zero = check the helper itself)."""
    if exe != rt.executable(rt.home()) or not cs.desktop_open():
        raise PermissionError("invalid-desktop-environment")
    sid, elevated = cs.identity()
    if not elevated:
        raise PermissionError("ordinary-desktop-required")
    rt._validate(exe.parent)
    if pid == os.getpid():
        # The caller holds the runtime lock during preflight. Recheck Explorer
        # before handling older administrator-installed files, never on input.
        import cua_access
        _shell()
        cua_access.repair_staged_runtime()
    ticket = secrets.token_hex(16)
    with ExitStack() as stack:
        host = None
        if getattr(sys, "frozen", False):
            import cua_access
            host = stack.enter_context(cua_access.desktop_host())
        pipe = cs.create_pipe(_PREFIX + ticket, sid)
        stream = stack.enter_context(_pipe_file(pipe))
        # A synchronous pending read on a duplex Windows pipe can block a
        # concurrent write to the same file object. Keep the two streams distinct.
        reply = cs.create_pipe(_PREFIX + ticket + "-out", sid)
        output = stack.enter_context(_pipe_file(reply))
        started = time.monotonic()
        deadline = started + _STARTUP_TIMEOUT
        launcher = stack.enter_context(_launch(ticket, stop, host=host))
        _accept(pipe, stop, deadline, launcher=launcher)
        _accept(reply, stop, deadline, launcher=launcher, output=True)
        worker = stack.enter_context(_peer(pipe, host=host))
        writer = stack.enter_context(_peer(reply, host=host))
        if not kernel.GetProcessId(worker) or kernel.GetProcessId(worker) != kernel.GetProcessId(writer):
            raise PermissionError("mismatched-desktop-streams")
        event = w.HANDLE(kernel.OpenEventW(2, False, _stop_name(ticket)))  # EVENT_MODIFY_STATE
        st.check(event)
        stack.callback(kernel.CloseHandle, event)
        result = _DesktopWorker(worker, stream, stack.enter_context(io.BufferedReader(output)), event)
        try:
            if not cs.desktop_open() or (stop is not None and stop.is_set()):
                raise PermissionError("desktop-stopped")
            data = struct.pack("<I", 0 if pid == os.getpid() else pid)
            if stream.write(data) != len(data):
                raise BrokenPipeError("incomplete-desktop-request")
            # The ordinary worker still needs to validate the binary, start
            # Cua and negotiate its tool catalog. This is not a tool-call retry.
            result.startup_deadline = started + _TOTAL_STARTUP_TIMEOUT
            yield result
        finally:
            result.terminate()
            kernel.WaitForSingleObject(worker, 3000)


def _request(pipe, stream):
    until = time.monotonic() + _REQUEST_TIMEOUT
    count = w.DWORD()
    while time.monotonic() < until:
        st.check(kernel.PeekNamedPipe(pipe, None, 0, None, c.byref(count), None))
        if count.value >= 4:
            return struct.unpack("<I", stream.read(4))[0]
        time.sleep(.04)
    raise TimeoutError("desktop-request-timeout")


def _connect(stack, name, parent_pid):
    # The server can check our identity but cannot impersonate us.
    pipe = w.HANDLE(kernel.CreateFileW("\\\\.\\pipe\\" + _PREFIX + name,
                    0xC0000000, 0, None, 3, 0x110000, None))
    st.check(pipe.value != w.HANDLE(-1).value)
    stream = stack.enter_context(_pipe_file(pipe))
    owner = stack.enter_context(_peer(pipe, parent_pid))
    return pipe, stream, owner


def _run(parent_pid, ticket):
    if not cs.desktop_open() or cs.identity()[1]:
        raise PermissionError("invalid-desktop-worker")
    with ExitStack() as stack:
        c.set_last_error(0)
        cancel = w.HANDLE(kernel.CreateEventW(None, True, False, _stop_name(ticket)))
        st.check(cancel)
        exists = c.get_last_error() == 183
        stack.callback(kernel.CloseHandle, cancel)
        if exists:
            raise PermissionError("desktop-event-in-use")
        pipe, stream, owner = _connect(stack, ticket, parent_pid)
        _, output, _ = _connect(stack, ticket + "-out", parent_pid)
        pid = _request(pipe, stream) or os.getpid()
        exe = rt.executable(rt.home())
        rt._validate(exe.parent)
        if not st.standard_target(pid) or not cs.desktop_open() or kernel.WaitForSingleObject(cancel, 0) != 258:
            raise PermissionError("desktop-target-ineligible")
        with child_start(quiet=True):
            proc = subprocess.Popen([str(exe), "mcp", "--pid", str(pid)], stdin=stream, stdout=output,
                                    stderr=subprocess.DEVNULL, cwd=exe.parent,
                                    env=rt.driver_environment(fresh=True),
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        with proc:
            try:
                if not st.standard_target(proc.pid):
                    raise PermissionError("desktop-worker-invalid")
                code = w.DWORD()
                while proc.poll() is None:
                    if (kernel.WaitForSingleObject(cancel, 100) != 258
                            or not kernel.GetExitCodeProcess(owner, c.byref(code)) or code.value != 259
                            or not cs.desktop_open()):
                        break
                return c.c_int32(proc.returncode or 0).value
            finally:
                if proc.poll() is None:
                    proc.terminate()


def main(args):
    if (len(args) != 3 or args[0] != "--internal-cua-desktop" or
            not re.fullmatch(r"[1-9][0-9]{0,9}", args[1]) or int(args[1]) > 0xFFFFFFFF or
            not re.fullmatch("[0-9a-f]{32}", args[2])):
        return 2
    try:
        return _run(int(args[1]), args[2])
    except (OSError, ValueError, struct.error):
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
