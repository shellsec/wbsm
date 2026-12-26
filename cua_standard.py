"""Launch PID-scoped Cua at standard integrity under the same desktop user."""
from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
import msvcrt
import os
import subprocess
import threading
import _winapi

import cua_runtime as runtime
from windows_launch import child_start

TOKEN_MODES = ("linked", "restricted", "safer")
LIMITED_MODES = TOKEN_MODES + ("desktop",)


class NoSplitToken(PermissionError):
    """The current logon does not provide a separate ordinary UAC token."""


class NonPrimaryToken(PermissionError):
    """The matching limited identity can be inspected but cannot launch a process."""


class DesktopStartupError(RuntimeError):
    """Keep a failed Explorer handshake out of the legacy attended-view fallback."""

    def __init__(self, results):
        self.results = dict(results)
        super().__init__("普通桌面进程启动失败 / Standard desktop worker unavailable")

    def diagnostics(self, stage, driver_version):
        return runtime.startup_report(stage, driver_version, list(self.results), self.results)


_DESKTOP_TIMEOUTS = ("shell-launch-timeout", "desktop-helper-timeout", "desktop-output-timeout")


kernel = c.WinDLL("kernel32", use_last_error=True)
adv = c.WinDLL("advapi32", use_last_error=True)
kernel.GetCurrentProcess.restype = w.HANDLE
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = [w.HANDLE]
adv.CreateRestrictedToken.argtypes = [
    w.HANDLE, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, c.c_void_p,
    w.DWORD, c.c_void_p, c.POINTER(w.HANDLE),
]


class SidAttributes(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("attributes", w.DWORD)]


def check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def info(token, kind, out):
    check(adv.GetTokenInformation(token, kind, c.byref(out), c.sizeof(out), c.byref(w.DWORD())))
    return out


def number(token, kind):
    return info(token, kind, w.DWORD()).value


def known_sid(kind):
    buf = c.create_string_buffer(68)
    check(adv.CreateWellKnownSid(kind, None, buf, c.byref(w.DWORD(len(buf)))))
    return buf


def standard(token):
    label = info(token, 25, c.create_string_buffer(128))  # TokenIntegrityLevel
    return (not number(token, 20) and not number(token, 26)  # not elevated, no UIAccess
            and bool(adv.EqualSid(c.c_void_p.from_buffer(label), known_sid(67))))


@contextmanager
def process_token(handle, access=8):
    token = w.HANDLE()
    check(adv.OpenProcessToken(w.HANDLE(handle), access, c.byref(token)))
    try:
        yield token
    finally:
        kernel.CloseHandle(token)


def same_session_user(own, token):
    user = info(own, 1, c.create_string_buffer(512))
    other = info(token, 1, c.create_string_buffer(512))
    return (number(own, 12) == number(token, 12)
            and adv.EqualSid(c.c_void_p.from_buffer(user), c.c_void_p.from_buffer(other)))


def _same_standard_user(own, token):
    return standard(token) and same_session_user(own, token)


def validate_worker(own, token):
    if number(token, 8) != 1 or not _same_standard_user(own, token):
        raise PermissionError("无法验证同账号、同会话的普通权限 / Invalid worker identity")


@contextmanager
def limited_token():
    with process_token(kernel.GetCurrentProcess()) as own:
        if number(own, 18) != 2:  # TokenElevationTypeFull
            raise NoSplitToken("No split UAC token")
        limited = info(own, 19, w.HANDLE())
        try:
            if number(limited, 18) != 3:
                raise PermissionError("No limited UAC token")
            if number(limited, 8) == 2 and _same_standard_user(own, limited):
                raise NonPrimaryToken("Linked token is not primary")
            validate_worker(own, limited)
            yield limited
        finally:
            kernel.CloseHandle(limited)


def _validate_restricted(own, token):
    """Only lower a high label on a filtered copy. Never modify the parent."""
    if not token.value or token.value == own.value or not number(token, 21):  # TokenHasRestrictions
        raise PermissionError("Expected a filtered token")
    level = info(token, 25, c.create_string_buffer(128))
    if adv.EqualSid(c.c_void_p.from_buffer(level), known_sid(68)):  # High -> Medium only
        medium = known_sid(67)
        label = SidAttributes(c.addressof(medium), 0x20)
        check(adv.SetTokenInformation(token, 25, c.byref(label),
                                     c.sizeof(label) + adv.GetLengthSid(medium)))
    validate_worker(own, token)


@contextmanager
def restricted_token():
    """Drop privileges from our own token only, including on desktops without split UAC."""
    # The new handle inherits access rights. ADJUST_DEFAULT is needed to lower
    # a high integrity label on the restricted copy, never on the parent.
    with process_token(kernel.GetCurrentProcess(), 0x8B) as own:
        restricted = w.HANDLE()
        admins = known_sid(26)  # WinBuiltinAdministratorsSid
        deny = SidAttributes(c.addressof(admins), 0)
        # DISABLE_MAX_PRIVILEGE | LUA_TOKEN. Keep AppLocker and policy enforcement.
        check(adv.CreateRestrictedToken(own, 0x5, 1, c.byref(deny), 0, None, 0, None, c.byref(restricted)))
        try:
            _validate_restricted(own, restricted)
            yield restricted
        finally:
            kernel.CloseHandle(restricted)


@contextmanager
def safer_token():
    """Have Windows apply its normal-user policy to our own token. No policy changes."""
    level, filtered = w.HANDLE(), w.HANDLE()
    with process_token(kernel.GetCurrentProcess(), 0x8B) as own:
        # SAFER_SCOPEID_MACHINE, SAFER_LEVELID_NORMALUSER, SAFER_LEVEL_OPEN.
        check(adv.SaferCreateLevel(1, 0x20000, 1, c.byref(level), None))
        try:
            # Flags zero preserves software restriction policy enforcement.
            check(adv.SaferComputeTokenFromLevel(level, own, c.byref(filtered), 0, None))
        finally:
            adv.SaferCloseLevel(level)
        try:
            _validate_restricted(own, filtered)
            yield filtered
        finally:
            if filtered.value and filtered.value != own.value:
                kernel.CloseHandle(filtered)


def failure_detail(exc):
    code = getattr(exc, "winerror", None)
    return f"WinError {code}" if code else str(exc)[:120] or type(exc).__name__


def launch_worker(mode, launch, *, preflight=False, stop=None):
    """Only a native DLL initialization failure can reach SAFER. Never switch to elevated."""
    candidates = list(TOKEN_MODES[TOKEN_MODES.index(mode):]) if mode in TOKEN_MODES else [mode]
    failures = []
    results = {}
    native = None
    for index, candidate in enumerate(candidates):
        if stop is not None and stop.is_set():
            raise PermissionError("Cua session stopped")
        try:
            return candidate, launch(candidate)
        except runtime.DriverStartupError as exc:
            results[candidate or "attended-view"] = f"0x{exc.status:08X}"
            exc.results = dict(results)
            exc.modes = tuple(candidates[:index + 1])
            if exc.status != runtime.DLL_INIT_FAILED or candidate not in ("linked", "restricted"):
                raise
            native = exc
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            code = getattr(exc, "winerror", None)
            results[candidate or "attended-view"] = f"WinError {code}" if type(code) is int else "unavailable"
            if candidate == "desktop":
                if isinstance(exc, runtime.HandshakeTimeout):
                    results[candidate] = "desktop-mcp-timeout"
                elif isinstance(exc, TimeoutError) and str(exc) in _DESKTOP_TIMEOUTS:
                    results[candidate] = str(exc)
                elif isinstance(exc, TimeoutError):
                    results[candidate] = "timeout"
                elif isinstance(exc, PermissionError) and str(exc) == "shell-launch-failed":
                    results[candidate] = "shell-launch-failed"
                elif type(code) is not int:
                    results[candidate] = "identity-or-policy" if isinstance(exc, PermissionError) else "handshake"
                raise DesktopStartupError(results) from exc
            if isinstance(exc, NoSplitToken):
                results[candidate] = "no-split-token"
            if candidate == "linked" and isinstance(exc, NonPrimaryToken) and preflight:
                import cua_desktop
                results[candidate] = "non-primary-token"
                if cua_desktop.available():
                    # A real standard desktop takes precedence over synthesizing a token.
                    # Do not switch identities or retry policy refusals.
                    candidates[index + 1:] = ["desktop"]
            if native is not None:
                # A missing restricted token must not hide the original NTSTATUS
                # or make an attended share fall back to the elevated process.
                native.modes = tuple(candidates[:index + 1])
                native.results = dict(results)
                raise native from exc
            if not preflight:
                raise
            failures.append(f"{candidate}: {failure_detail(exc)}")
            if candidate != "linked":
                break
    raise PermissionError("Cua 普通权限验收失败 / Standard worker unavailable (" +
                          ", ".join(failures) + ")")


def prepare_worker(elevated, exe=None, *, stop=None, guard=None, before_retry=None):
    """Return the mode and, for a limited launch, the verified single-app schema."""
    if not elevated:
        with process_token(kernel.GetCurrentProcess()) as token:
            if standard(token):
                return "standard", None
        raise PermissionError("WBSM 权限不符合要求，请以普通用户运行 / Standard desktop required")
    def probe(mode):
        if exe is None:
            if mode == "desktop":
                return None
            factory = limited_token if mode == "linked" else restricted_token
            with factory():
                return None
        try:
            schema = check_limited_driver(exe, mode, stop=stop, guard=guard)
        except TimeoutError as exc:
            # Only the local catalog probe can be repeated. No client is connected yet.
            if (mode != "desktop" or before_retry is None
                    or not (isinstance(exc, runtime.HandshakeTimeout) or str(exc) in _DESKTOP_TIMEOUTS)):
                raise
            before_retry()
            schema = check_limited_driver(exe, mode, stop=stop, guard=guard)
        if not schema:
            raise ValueError("MCP handshake failed")
        return schema
    return launch_worker("linked", probe, preflight=True, stop=stop)


def can_interact(elevated):
    try:
        prepare_worker(elevated)
        return True
    except OSError:
        return False


def target_restriction(pid):
    """Explain an ordinary-window denial locally. No token or account data leaves the desktop."""
    handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return "cannot-verify"
    try:
        with process_token(handle) as token, process_token(kernel.GetCurrentProcess()) as own:
            try:
                validate_worker(own, token)
            except PermissionError:
                if not same_session_user(own, token):
                    return "different-session"
                if number(token, 20):  # TokenElevation
                    return "elevated"
                return "restricted"
            return ""
    except OSError:
        return "cannot-verify"
    finally:
        kernel.CloseHandle(handle)


def standard_target(pid):
    return target_restriction(pid) == ""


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
        self._termination_lock = threading.Lock()
        self._terminating = False

    def poll(self):
        if _winapi.WaitForSingleObject(self.handle, 0) != _winapi.WAIT_TIMEOUT:
            return _winapi.GetExitCodeProcess(self.handle)

    def terminate(self):
        # TerminateProcess is asynchronous. A second call during teardown can get ERROR_ACCESS_DENIED.
        with self._termination_lock:
            if self._terminating or self.poll() is not None:
                return
            try:
                _winapi.TerminateProcess(self.handle, 1)
                self._terminating = True
            except PermissionError:
                # The loader can already have closed stdio while the process
                # handle is not signaled yet. Preserve its actual exit status.
                if runtime.exit_status(self) is None:
                    raise


@contextmanager
def limited_driver(exe, pid, mode="linked", *, inherit_desktop=False, stop=None):
    """Only inherit the three stdio handles. Reject an unexpected child before any MCP I/O."""
    if mode == "desktop":
        import cua_desktop
        with cua_desktop.driver(exe, pid, stop=stop) as worker:
            yield worker
        return
    with ExitStack() as parent, ExitStack() as child:
        factory = {"linked": limited_token, "restricted": restricted_token, "safer": safer_token}[mode]
        token = child.enter_context(factory())
        r, w1 = os.pipe()
        read = child.enter_context(os.fdopen(r, "rb"))
        send = parent.enter_context(os.fdopen(w1, "wb", buffering=0))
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
                          desktop=None if inherit_desktop else r"WinSta0\Default",
                          stdin=handles[0], stdout=handles[1], stderr=handles[2], attributes=c.addressof(buf))
        env = runtime.driver_environment(fresh=inherit_desktop or mode == "safer", token=token)
        block = c.create_unicode_buffer("".join(f"{key}={env[key]}\0" for key in sorted(env, key=str.upper)))
        command = c.create_unicode_buffer(subprocess.list2cmdline([str(exe), "mcp", "--pid", str(pid)]))
        proc = ProcessInfo()
        flags = subprocess.CREATE_NO_WINDOW | 0x80000 | 0x400  # extended startup, Unicode
        with child_start(quiet=True):
            try:
                for h in handles:
                    os.set_handle_inheritable(h, True)
                check(adv.CreateProcessAsUserW(token, str(exe), command, None, None, True, flags, block,
                                               str(exe.parent), c.byref(startup), c.byref(proc)))
            finally:
                for h in handles:
                    os.set_handle_inheritable(h, False)
        kernel.CloseHandle(proc.thread)
        parent.callback(kernel.CloseHandle, proc.process)
        driver = Worker(proc.process, send, receive)
        try:
            child.close()
            try:
                with process_token(proc.process) as actual, process_token(kernel.GetCurrentProcess()) as own:
                    validate_worker(own, actual)
            except OSError as exc:
                code = runtime.exit_status(driver)
                if code:
                    raise runtime.DriverStartupError(code) from exc
                raise
            yield driver
        finally:
            driver.terminate()
            _winapi.WaitForSingleObject(proc.process, 3000)


def check_limited_driver(exe, mode="linked", *, stop=None, guard=None):
    """Query the catalog with the actual restricted worker, before opening the pipe."""
    def probe(retry):
        if guard:
            guard()
        with limited_driver(exe, os.getpid(), mode, inherit_desktop=retry, stop=stop) as driver:
            return runtime.initialize_app_driver(driver, catalog=True, stop=stop,
                                                 version=runtime.expected_version(exe))

    return runtime.start_with_retry(probe, stop=stop)
