"""Local, read-only consent for a single recognizable, non-sensitive app window.

No caller-supplied process, path, title, HWND or input is accepted. Titles stay
on the desktop. A stable title digest prevents following unrelated documents.
"""
from contextlib import ExitStack
import ctypes as c
from ctypes import wintypes as w
import hashlib
import os
from pathlib import Path
import re
import secrets

import cua_runtime as rt
import cua_session as cs
from management_client import APP_ID

MAX_GRANTS = 32
# Exclude credentials, browsers, shells, remote desktops and security clients.
# A local operator must still check content: names cannot classify every page.
_PRIVATE = re.compile(
    r"password|passkey|credential|authenticat|verification code|sign[\s-]?in|log[\s-]?in|"
    r"qr[\s-]?code|(?:^|\W)(?:mfa|otp|2fa|sso|ioa)(?:$|\W)|"
    r"登录|登陆|二维码|扫码|口令|密码|凭据|验证码|身份验证|安全认证|令牌|密钥", re.I)
_EXCLUDED = re.compile(
    r"ioa|keepass|bitwarden|1password|authenticator|credential|logonui|securityhealth|"
    r"chrome|msedge|firefox|brave|^opera(?:_gx)?\.exe$|iexplore|vivaldi|browser|webview|"
    r"mstsc|msrdc|rdclient|teamviewer|anydesk|rustdesk|todesk|sunlogin|"
    r"powershell|terminal|putty|conhost|^(?:pwsh|cmd|wscript|cscript|rundll32|"
    r"pythonw?\d*|javaw?|node|electron|mmc|explorer|taskmgr|regedit|wbsm|consent)\.exe$", re.I)
_NAME = re.compile(r"[\w .()+-]{1,72}\.exe", re.I)


def safe_name(name):
    return (isinstance(name, str) and bool(_NAME.fullmatch(name))
            and not _EXCLUDED.search(name) and not _PRIVATE.search(name))


def _windows():
    """Only windows on the interactive desktop. Keep every visible sibling."""
    frames = {}
    @c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(handle, unused):
        hwnd = w.HWND(handle)
        if cs.user.IsWindowVisible(hwnd):
            pid = w.DWORD()
            cs.user.GetWindowThreadProcessId(hwnd, c.byref(pid))
            if pid.value and pid.value != os.getpid():
                frames.setdefault(pid.value, []).append(handle)
        return True
    cs.checked(cs.user.EnumWindows(visit, 0))
    return frames


def _empty_helper(handle):
    """Ignore only a non-activating tool window that cannot display content."""
    hwnd = w.HWND(handle)
    style = cs.user.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
    tool = 0x08000080  # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
    if style & tool != tool or cs.user.IsIconic(hwnd) or cs.user.GetWindowTextLengthW(hwnd):
        return False
    bounds, cls = w.RECT(), c.create_unicode_buffer(128)
    return bool(cs.user.GetWindowRect(hwnd, c.byref(bounds))
                and (bounds.right == bounds.left or bounds.bottom == bounds.top)
                and cs.user.GetClassNameW(hwnd, cls, len(cls)) and cls.value != "#32770")


def _app_frames(handles):
    return [handle for handle in handles if not _empty_helper(handle)]


def _window(process, frames):
    if len(frames) != 1:
        raise RuntimeError("multiple-windows")
    handle = frames[0]
    hwnd = w.HWND(handle)
    title, cls = c.create_unicode_buffer(512), c.create_unicode_buffer(128)
    count = cs.user.GetWindowTextW(hwnd, title, len(title))
    reason = cs._window_unavailable(hwnd, title.value)
    if reason:
        raise RuntimeError(reason)
    pid = w.DWORD()
    cs.user.GetWindowThreadProcessId(hwnd, c.byref(pid))
    if _PRIVATE.search(title.value):
        raise PermissionError("protected")
    if (pid.value != process.pid or not process.is_running() or not cs.standard.standard_target(process.pid)
            or not cs.user.IsWindowEnabled(hwnd) or not cs.user.IsWindowVisible(hwnd)
            or not 0 < count < len(title)-1
            or not cs.user.GetClassNameW(hwnd, cls, len(cls)) or cls.value == "#32770"
            or cs.user.GetWindow(hwnd, 4)):  # GW_OWNER, e.g. an owned dialog
        raise PermissionError("restricted")
    return handle, cls.value, title.value


def _title_id(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file(path):
    source = Path(path)
    if not source.is_absolute() or str(source).startswith("\\") or not safe_name(source.name):
        raise PermissionError("restricted")
    info = source.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _digest(path):
    before = _file(path)
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for piece in iter(lambda:stream.read(1024*1024), b""):
            digest.update(piece)
    if _file(path) != before:
        raise PermissionError("app-changed")
    return digest.hexdigest()


def candidates(*, blocked=None):
    """Local picker only. Ineligible rows never carry a title, path or window handle."""
    def reject(name, reason):
        if blocked is not None:
            blocked.add((name, reason))

    if not cs.psutil:
        reject("", "inventory-unavailable")
        return []
    if not cs.desktop_open():
        reject("", "desktop-locked")
        return []
    try:
        eligible = cs.session_apps()
        owner = cs.psutil.Process().username().casefold()
    except cs.psutil.Error:
        reject("", "inventory-unavailable")
        return []
    groups = {}
    for pid, handles in _windows().items():
        frames = _app_frames(handles)
        if not frames:
            continue
        try:
            proc = eligible.get(pid) or cs.psutil.Process(pid)
            if proc.username().casefold() != owner:
                continue
            name = proc.name()
            if not safe_name(name):
                if any(cs.user.GetWindowTextLengthW(w.HWND(h)) for h in frames):
                    reject(name, "protected")
                continue
            path = proc.exe()
            groups.setdefault(os.path.normcase(path), []).append((proc, path, frames))
        except cs.psutil.Error:
            reject("", "cannot-verify")
    entries = []
    for group in groups.values():
        proc, path, frames = group[0]
        name = Path(path).name
        if len(group) != 1 or len(frames) != 1:
            reject(name, "multiple-windows")
            continue
        try:
            _file(path)
            hwnd, cls, title = _window(proc, frames)
            if eligible.get(proc.pid) != proc:
                reject(name, "restricted")
                continue
            entries.append((proc, hwnd, path, cls, title))
        except (cs.psutil.Error, OSError, ValueError, RuntimeError) as exc:
            reason = str(exc)
            reject(name, reason if reason in {"protected", "minimized", "hidden", "untitled", "restricted"}
                   else "cannot-verify")
    return sorted(entries, key=lambda item: item[2].casefold())


def enroll(entry, revision):
    proc, hwnd, path, cls, title = entry
    if (not cs.desktop_open() or revision != cs.grant_revision()
            or proc.exe() != path or _window(proc, _app_frames(_windows().get(proc.pid, []))) != (hwnd, cls, title)):
        raise PermissionError("Application changed. Refresh the list.")
    if not isinstance(revision, str) or not safe_name(Path(path).name):
        raise PermissionError("restricted")
    saved = dict(id=secrets.token_hex(8), name=Path(path).name, path=path, sha256=_digest(path),
                 titleId=_title_id(title), windowClass=cls, revision=revision, paused=False)
    if resolve(saved)[:2] != (proc, hwnd):
        raise PermissionError("window-changed")
    return saved


def authorized(policy, grant):
    entries = [x for x in policy.get("appSnapshots", []) if x.get("id") == grant]
    if len(entries) != 1 or not isinstance(grant,str) or not APP_ID.fullmatch(grant):
        raise PermissionError("No such approved application.")
    entry = entries[0]
    if (not safe_name(entry.get("name")) or Path(entry["path"]).name != entry["name"]
            or entry.get("paused") is not False or not isinstance(entry.get("revision"),str)
            or entry.get("revision") != cs.grant_revision()):
        raise PermissionError("Application paused or authorization changed.")
    return entry


def resolve(entry, *, verify_binary=False):
    if not cs.desktop_open():
        raise RuntimeError("desktop-locked")
    matches = []
    for pid, frames in _windows().items():
        try:
            process = cs.psutil.Process(pid)
            if process.name().casefold() != entry["name"].casefold():
                continue
            if os.path.normcase(process.exe()) != os.path.normcase(entry["path"]):
                continue
            frames = _app_frames(frames)
            if frames:
                matches.append((process, frames))
        except cs.psutil.Error:
            continue
    if not matches:
        raise RuntimeError("not-open")
    if len(matches) != 1:
        raise RuntimeError("multiple-windows")
    process, frames = matches[0]
    try:
        hwnd, cls, title = _window(process, frames)
        if cls != entry["windowClass"] or _title_id(title) != entry["titleId"]:
            raise RuntimeError("window-changed")
        stamp = _file(entry["path"])
        if verify_binary and _digest(entry["path"]) != entry["sha256"]:
            raise RuntimeError("app-changed")
        return process, hwnd, stamp
    except cs.psutil.Error:
        raise RuntimeError("not-open") from None


def summary(policy, paused, *, live=False):
    rows = []
    if not policy.get("appSnapshots"):
        return rows
    try:
        revision = cs.grant_revision()
    except OSError:
        revision = None
    installed = live and rt.installed(rt.home())
    for item in policy.get("appSnapshots", []):
        if not safe_name(item.get("name")):
            continue
        state = "saved"
        try:
            if not isinstance(revision, str) or item.get("revision") != revision:
                state = "keys-changed"
            elif item.get("paused"):
                state = "local-pause"
            elif item["id"] in paused:
                state = "paused"
            elif live:
                resolve(item, verify_binary=True)
                state = "ready" if installed else "cua-not-installed"
        except (ValueError, RuntimeError, OSError) as exc:
            state = str(exc) if str(exc) in STATES else "restricted"
        rows.append(dict(grant=item["id"], app=item["name"], state=state))
    return rows


STATES = {"saved", "ready", "paused", "local-pause", "keys-changed", "window-changed", "app-changed",
          "desktop-locked", "minimized", "hidden", "untitled", "multiple-windows", "not-open",
          "restricted", "cua-not-installed", "cua-runtime-busy", "local-cancelled", "notice-unavailable"}


def capture(entry, authorize, notice, stop):
    """One explicitly requested, visible, exact-window Cua read, no input or fallback."""
    authorize()
    target = resolve(entry, verify_binary=True)
    process, hwnd, _ = target
    root = rt.home()
    if not rt.supported() or not rt.installed(root):
        raise RuntimeError("cua-not-installed")

    def verify():
        authorize()
        if stop.is_set() or resolve(entry) != target:
            raise PermissionError("window-changed")

    with rt._runtime_lock(root, usage="share"), ExitStack() as stack:
        exe = rt.executable(root)
        rt._validate(exe.parent)
        verify()
        mode, _ = cs.standard.prepare_worker(cs.identity()[1], exe, stop=stop)
        verify()
        if mode in cs.standard.LIMITED_MODES:
            driver = stack.enter_context(cs.standard.limited_driver(exe, process.pid, mode, stop=stop))
        elif mode == "standard":
            driver = stack.enter_context(rt._spawn(exe, process.pid, fresh=True))
            stack.callback(driver.terminate)
        else:
            raise PermissionError("restricted")
        rt.initialize_app_driver(driver, version=rt.expected_version(exe), stop=stop)
        verify()
        # Do not capture if the local user cannot see the notice or cancels it.
        notice(entry["name"])
        verify()
        with rt.rpc_deadline(driver, 20, stop, "Approved application"):
            reply = rt.driver_rpc(driver, {
                "jsonrpc":"2.0", "id":3, "method":"tools/call",
                "params":{"name":"computer","arguments":{
                    "window":hwnd, "image_only":True, "format":"png", "max_width":2560}}})
        verify()
        if "error" in reply:
            raise RuntimeError("app-capture-failed")
        return rt.check_wbsm_frame(reply.get("result"), hwnd), target
