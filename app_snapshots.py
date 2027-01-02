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
from window_picker import selection

MAX_GRANTS = 32
# Exclude credentials, browsers, shells, remote desktops and security clients.
# A local operator must still check content: names cannot classify every page.
_PRIVATE = re.compile(
    r"password|passkey|credential|authenticat|verification code|sign[\s-]?in|log[\s-]?in|"
    r"qr[\s-]?code|(?:^|\W)(?:mfa|otp|2fa|sso|ioa)(?:$|\W)|"
    r"登录|登陆|二维码|扫码|口令|密码|凭据|验证码|身份验证|安全认证|令牌|密钥", re.I)
# Avoid treating the end of "audio" or "studio" plus the next word's
# initial "A" as the name of a security client.
_SECURITY_CLIENT = re.compile(r"(?<!aud)(?<!stud)ioa", re.I)
_EXCLUDED = re.compile(
    r"keepass|bitwarden|1password|authenticator|credential|logonui|securityhealth|"
    r"chrome|msedge|firefox|brave|^opera(?:_gx)?\.exe$|iexplore|vivaldi|browser|webview|"
    r"mstsc|msrdc|rdclient|teamviewer|anydesk|rustdesk|todesk|sunlogin|"
    r"powershell|terminal|putty|conhost|^(?:pwsh|cmd|wscript|cscript|rundll32|"
    r"pythonw?\d*|javaw?|node|electron|mmc|explorer|taskmgr|regedit|wbsm|consent)\.exe$", re.I)
_NAME = re.compile(r"[\w .()+-]{1,72}\.exe", re.I)


def name_restriction(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        return "protected"
    if _SECURITY_CLIENT.search(name):
        return "security-client"
    if _EXCLUDED.search(name) or _PRIVATE.search(name):
        return "protected"
    return ""


def safe_name(name):
    return not name_restriction(name)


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


def _window(process, frames, *, for_picker=False):
    return _check_frame(process, frames, for_picker=for_picker, system_choice=False)


def _system_window(process, handle):
    # Metadata only. The picker itself is the sole source of pixels for this route.
    return _check_frame(process, [handle], for_picker=False, system_choice=True)


def _check_frame(process, frames, *, for_picker, system_choice):
    if len(frames) != 1:
        raise RuntimeError("multiple-windows")
    handle = frames[0]
    hwnd = w.HWND(handle)
    title, cls = c.create_unicode_buffer(512), c.create_unicode_buffer(128)
    count = cs.user.GetWindowTextW(hwnd, title, len(title))
    reason = cs._window_unavailable(hwnd, title.value, for_picker=for_picker)
    if reason:
        raise RuntimeError(reason)
    pid = w.DWORD()
    cs.user.GetWindowThreadProcessId(hwnd, c.byref(pid))
    if _PRIVATE.search(title.value):
        raise PermissionError("protected")
    if (pid.value != process.pid or not process.is_running() or not cs.user.IsWindowVisible(hwnd)
            or not 0 < count < len(title)-1 or not cs.user.GetClassNameW(hwnd, cls, len(cls))):
        raise PermissionError("cannot-verify")
    restriction = cs.standard.target_restriction(process.pid)
    if system_choice:
        # target_restriction only returns elevated after comparing both session and SID.
        if restriction != "elevated":
            raise PermissionError("window-changed")
    elif restriction:
        raise PermissionError(restriction)
    if not cs.user.IsWindowEnabled(hwnd) or cls.value == "#32770" or cs.user.GetWindow(hwnd, 4):
        raise PermissionError("dialog")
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


def _distinct_windows(matches):
    """Keep exact, unambiguous titles, including across separate Notepad processes."""
    by_title = {}
    for proc, frames in matches:
        for handle in frames:
            title = c.create_unicode_buffer(512)
            count = cs.user.GetWindowTextW(w.HWND(handle), title, len(title))
            if count and count < len(title)-1 and title.value.strip():
                by_title.setdefault(_title_id(title.value), []).append((proc, handle))
    return by_title


def matches_entry(saved, entry):
    return (saved["path"].casefold() == entry[2].casefold()
            and saved["windowClass"] == entry[3] and saved["titleId"] == _title_id(entry[4]))


def candidates(*, blocked=None, system_choices=None):
    """Only the local picker passes a separate list for explicit OS selection."""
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
        eligible = cs.session_apps(for_picker=True)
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
            restriction = name_restriction(name)
            if restriction:
                if any(cs.user.GetWindowTextLengthW(w.HWND(h)) for h in frames):
                    reject(name, restriction)
                continue
            path = proc.exe()
            groups.setdefault(os.path.normcase(path), []).append((proc, path, frames))
        except cs.psutil.Error:
            reject("", "cannot-verify")
    entries = []
    for group in groups.values():
        path = group[0][1]
        name = Path(path).name
        if len(group) == 1 and len(group[0][2]) == 1:
            targets = [(group[0][0], group[0][2][0], None)]
        else:
            distinct = _distinct_windows((p, frames) for p, _, frames in group)
            targets = [(rows[0][0], rows[0][1], key) for key, rows in distinct.items() if len(rows) == 1]
            if not targets or len(targets) < len(distinct):
                reject(name, "multiple-windows")
        for proc, handle, key in targets:
            try:
                _file(path)
                hwnd, cls, title = _window(proc, [handle], for_picker=True)
                if key and key != _title_id(title):
                    reject(name, "cannot-verify")
                    continue
                if eligible.get(proc.pid) != proc:
                    reject(name, "restricted")
                    continue
                entries.append((proc, hwnd, path, cls, title))
            except (cs.psutil.Error, OSError, ValueError, RuntimeError) as exc:
                reason = str(exc)
                if reason == "elevated" and system_choices is not None:
                    try:
                        hwnd, cls, title = _system_window(proc, handle)
                        if not key or key == _title_id(title):
                            system_choices.append((proc, hwnd, path, cls, title))
                            continue
                    except (cs.psutil.Error, OSError, ValueError, RuntimeError) as failure:
                        reason = str(failure)
                reject(name, reason if reason in {"protected", "minimized", "hidden", "untitled", "restricted",
                                                  "dialog", "different-session", "elevated"}
                       else "cannot-verify")
    return sorted(entries, key=lambda item: item[2].casefold())


def enroll(entry, revision):
    proc, hwnd, path, cls, title = entry
    if (not cs.desktop_open() or revision != cs.grant_revision()
            or proc.exe() != path
            or _window(proc, [hwnd], for_picker=True) != (hwnd, cls, title)):
        raise PermissionError("Application changed. Refresh the list.")
    if not isinstance(revision, str) or not safe_name(Path(path).name):
        raise PermissionError("restricted")
    saved = dict(id=secrets.token_hex(8), name=Path(path).name, path=path, sha256=_digest(path),
                 titleId=_title_id(title), windowClass=cls, revision=revision, paused=False, exactWindow=True)
    if resolve(saved, for_picker=True)[:2] != (proc, hwnd):
        raise PermissionError("window-changed")
    return saved


def pick_system_window(parent, entry, revision, *, account=None, keep=False):
    """Only called from the local picker's own button. Never issued by a remote request."""
    proc, hwnd, path, cls, title = entry
    if (not cs.desktop_open() or not isinstance(revision, str) or revision != cs.grant_revision()
            or not safe_name(Path(path).name) or proc.exe() != path
            or _system_window(proc, hwnd) != (hwnd, cls, title)):
        raise PermissionError("window-changed")
    row = dict(id=secrets.token_hex(8), name=Path(path).name, path=path, sha256=_digest(path),
               titleId=_title_id(title), windowClass=cls, revision=revision, paused=False,
               exactWindow=True, systemPicker=True)
    if keep is True:
        row["keepSharing"] = True
    selection.choose(parent, row, proc, hwnd, title, account=account)
    try:
        if (cs.grant_revision() != revision
                or resolve(row, verify_binary=True)[:2] != (proc, hwnd)):
            raise PermissionError("window-changed")
        return row
    except Exception:
        selection.close(row["id"])
        raise


def computer_use_enabled(policy):
    """Pre-switch enrollments keep their individually approved applications."""
    return bool(policy and policy.get("appSnapshots") and policy.get("computerUseEnabled", True) is True)


def _saved_grant(policy, grant):
    entries = [x for x in policy.get("appSnapshots", []) if x.get("id") == grant]
    if len(entries) != 1 or not isinstance(grant,str) or not APP_ID.fullmatch(grant):
        raise PermissionError("No such approved application.")
    entry = entries[0]
    if (not safe_name(entry.get("name")) or Path(entry["path"]).name != entry["name"]
            or type(entry.get("paused")) is not bool or not isinstance(entry.get("revision"), str)
            or entry.get("revision") != cs.grant_revision()):
        raise PermissionError("Application paused or authorization changed.")
    return entry


def has_saved_application(policy):
    """A global switch may reuse an existing ordinary grant, never create or renew it."""
    for row in policy.get("appSnapshots", ()):
        if row.get("systemPicker") is True:
            continue  # A closed Windows selection requires a new local picker.
        try:
            entry = _saved_grant(policy, row["id"])
            if entry["titleId"] and entry["windowClass"] and _digest(entry["path"]) == entry["sha256"]:
                return True
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return False


def authorized(policy, grant):
    if not computer_use_enabled(policy):
        raise PermissionError("local-pause")
    entry = _saved_grant(policy, grant)
    if entry["paused"]:
        raise PermissionError("Application paused or authorization changed.")
    return entry


def resolve(entry, *, verify_binary=False, for_picker=False):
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
    if len(matches) == 1 and len(matches[0][1]) == 1:
        process, frames = matches[0]
    else:
        # Preserve the single-window rule for grants from older versions.
        if entry.get("exactWindow") is not True:
            raise RuntimeError("multiple-windows")
        found = _distinct_windows(matches).get(entry["titleId"], [])
        if len(found) != 1:
            raise RuntimeError("multiple-windows" if found else "window-changed")
        process, handle = found[0]
        frames = [handle]
    try:
        if entry.get("systemPicker") is True:
            selection.verify(entry, process, frames[0])
            hwnd, cls, title = _system_window(process, frames[0])
        else:
            hwnd, cls, title = _window(process, frames, for_picker=for_picker)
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
    enabled = computer_use_enabled(policy)
    try:
        revision = cs.grant_revision() if enabled else None
    except OSError:
        revision = None
    installed = enabled and live and rt.installed(rt.home())
    for item in policy.get("appSnapshots", []):
        if not safe_name(item.get("name")):
            continue
        state = "saved"
        try:
            if not enabled:
                state = "local-pause"
            elif not isinstance(revision, str) or item.get("revision") != revision:
                state = "keys-changed"
            elif item.get("paused"):
                state = "local-pause"
            elif item["id"] in paused:
                state = "paused"
            elif live:
                resolve(item, verify_binary=True)
                state = "ready" if installed or item.get("systemPicker") is True else "cua-not-installed"
        except (ValueError, RuntimeError, OSError) as exc:
            state = str(exc) if str(exc) in STATES else "restricted"
        rows.append(dict(grant=item["id"], app=item["name"], state=state))
    return rows


STATES = {"saved", "ready", "paused", "local-pause", "keys-changed", "window-changed", "app-changed", "elevated",
          "picker-ended", "picker-unavailable", "picker-no-frame",
          "desktop-locked", "minimized", "hidden", "untitled", "multiple-windows", "not-open",
          "restricted", "cua-not-installed", "cua-runtime-busy", "local-cancelled", "notice-unavailable"}


def capture(entry, authorize, notice, stop):
    """One requested, visible window read. Never fall back to a different backend or target."""
    authorize()
    target = resolve(entry, verify_binary=True)
    process, hwnd, _ = target
    def verify():
        authorize()
        if stop.is_set() or resolve(entry) != target:
            raise PermissionError("window-changed")

    if entry.get("systemPicker") is True:
        verify()
        notice(entry["name"])
        verify()
        _, cls, title = _system_window(process, hwnd)
        if cls != entry["windowClass"] or _title_id(title) != entry["titleId"]:
            raise PermissionError("window-changed")
        raw = selection.frame(entry, process, hwnd, title)
        verify()
        return rt.checked_window_png(raw), target

    root = rt.home()
    if not rt.supported() or not rt.installed(root):
        raise RuntimeError("cua-not-installed")
    with rt._runtime_lock(root, usage="app"), ExitStack() as stack:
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
