"""Read access for a split-token user's own verified Cua installation.

Private Python staging folders grant SYSTEM, Administrators and OWNER RIGHTS.
A directory moved from one can retain those entries with the Administrators
group as its owner. That leaves the regular desktop of the installing user out.
"""
from contextlib import ExitStack, contextmanager
import ctypes as c
from ctypes import wintypes as w
import hashlib
from pathlib import Path
import re
import secrets
import stat
import sys
import time

import cua_runtime as rt
import cua_standard as st

kernel, adv = st.kernel, st.adv
kernel.CreateFileW.restype = w.HANDLE
kernel.LocalFree.argtypes = [w.HANDLE]
_READ = 0x120089          # FILE_GENERIC_READ
_READ_EXECUTE = 0x1200A9  # FILE_GENERIC_READ | FILE_GENERIC_EXECUTE


@contextmanager
def desktop_host(*, sample=False):
    """Stage only the bundled helper in a new, read/execute-only user directory."""
    import cua_session as cs
    sid, elevated = cs.identity()
    if (not elevated and not sample) or not re.fullmatch(r"S-1-[0-9-]+", sid):
        raise PermissionError("Unexpected desktop owner")
    with ExitStack() as sources:
        if sample and not getattr(sys, "frozen", False) and not hasattr(sys, "_MEIPASS"):
            # Source checkout only. Release builds always use the embedded pin.
            import tempfile
            import build_cua_host
            folder = sources.enter_context(tempfile.TemporaryDirectory(prefix="wbsm-cua-build-"))
            source = build_cua_host.build(folder)
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
        else:
            from _wbsm_cua_host import SHA256
            source = Path(sys._MEIPASS) / "cua-host" / "WBSM.CuaHost.exe"
            digest = SHA256
        if not rt._regular(source, stat.S_ISREG) or not 0 < source.stat().st_size < 1024 * 1024:
            raise PermissionError("desktop-host-corrupt")
        with _pin(source):
            payload = source.read_bytes()
            if hashlib.sha256(payload).hexdigest() != digest:
                raise PermissionError("desktop-host-corrupt")
            if not elevated:
                yield source
                return
    root = rt.home()
    folder = root / ("wbsm-cua-" + secrets.token_hex(16))
    app = folder / source.name
    with _pin(root, directory=True):
        # The elevated onefile extraction folder can be private. Never grant
        # access to it or change any permission on an existing profile folder.
        desc = w.HANDLE()
        sddl = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200A9;;;" + sid + ")"
        st.check(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(desc), None))
        try:
            sa = cs.Security(c.sizeof(cs.Security), desc, False)
            st.check(kernel.CreateDirectoryW(str(folder), c.byref(sa)))
        finally:
            kernel.LocalFree(desc)
        try:
            with _pin(folder, directory=True):
                out = app.open("xb")
                try:
                    with out:
                        out.write(payload)
                    with _pin(app):
                        if hashlib.sha256(app.read_bytes()).hexdigest() != digest:
                            raise PermissionError("desktop-host-corrupt")
                        yield app
                finally:
                    # Keep the parent directory pinned until our one file is gone.
                    # Windows may keep the image mapped briefly after process exit.
                    for _ in range(20):
                        try:
                            app.unlink(missing_ok=True)
                            break
                        except PermissionError:
                            time.sleep(.05)
                        except OSError:
                            break
        finally:
            # Never recurse or delete unrelated files.
            if rt._regular(folder, stat.S_ISDIR):
                try:
                    folder.rmdir()
                except OSError:
                    pass


def _staged_admin_acl(sddl):
    """Match only the exact inherited private staging ACL, never a custom policy."""
    owner, _, dacl = sddl.partition("D:")
    if owner != "O:BA" or not re.fullmatch(r"(?:AI)?(?:\(A;(?:OICI)?ID;FA;;;(?:SY|BA|OW)\)){3}", dacl):
        return False
    return all(f";;;{sid})" in dacl for sid in ("SY", "BA", "OW"))


@contextmanager
def _pin(path, directory=False, *, edit=False):
    # Pin names until the update is complete. No write/delete sharing on files.
    flags = 0x00200000 | (0x02000000 if directory else 0)  # OPEN_REPARSE_POINT, BACKUP_SEMANTICS
    access = 0x20080 | (0x40000 if edit else 0)  # READ_CONTROL | READ_ATTRIBUTES, optional WRITE_DAC
    handle = w.HANDLE(kernel.CreateFileW(str(path), access, 1, None, 3, flags, None))
    st.check(handle.value != w.HANDLE(-1).value)
    try:
        if (not rt._regular(path, stat.S_ISDIR if directory else stat.S_ISREG)
                or (not directory and path.stat().st_nlink != 1)):
            raise PermissionError("Unexpected Cua file or link")
        yield handle
    finally:
        kernel.CloseHandle(handle)


def _security(handle):
    descriptor, text = w.HANDLE(), w.LPWSTR()
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    error = adv.GetSecurityInfo(handle, 1, 5, None, None, None, None, c.byref(descriptor))
    if error:
        raise c.WinError(error)
    try:
        st.check(adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, 5, c.byref(text), None))
        try:
            return text.value
        finally:
            kernel.LocalFree(c.cast(text, w.HANDLE))
    finally:
        kernel.LocalFree(descriptor)


def _set_dacl(handle, sddl):
    desc, acl = w.HANDLE(), w.HANDLE()
    present = w.BOOL()
    st.check(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(desc), None))
    try:
        st.check(adv.GetSecurityDescriptorDacl(desc, c.byref(present), c.byref(acl), c.byref(w.BOOL())))
        if not present.value or not acl.value:
            raise PermissionError("Missing Cua file DACL")
        error = adv.SetSecurityInfo(handle, 1, 4, None, None, acl, None)
        if error:
            raise c.WinError(error)
    finally:
        kernel.LocalFree(desc)


def repair_staged_runtime():
    """No caller-supplied path, account or rights. Do not change the profile or SSH grants."""
    import cua_session as cs
    sid, elevated = cs.identity()
    if not elevated or not re.fullmatch(r"S-1-(?:5-21|12-1)-(?:[0-9]+-){3}[0-9]+", sid):
        return False
    root = rt.home()
    managed = rt.executable(root).parent
    if not rt._regular(root, stat.S_ISDIR) or not rt.installed_version(root):
        raise PermissionError("Unverified Cua installation")
    items = [(managed, _READ_EXECUTE), (root / "verified", _READ),
             (managed / "wbsm.json", _READ), *((managed / name, _READ_EXECUTE) for name in rt.FILES[:2])]
    with ExitStack() as stack:
        pending = []
        for path, rights in items:
            handle = stack.enter_context(_pin(path, directory=path == managed))
            original = _security(handle)
            if _staged_admin_acl(original):
                writable = stack.enter_context(_pin(path, directory=path == managed, edit=True))
                if _security(writable) != original:
                    raise PermissionError("Cua permissions changed during verification")
                dacl = original[original.index("D:"):]
                new = f"D:(A;;0x{rights:x};;;{sid})" + dacl[dacl.index("("):]
                pending.append((writable, dacl, new))
        if not pending:
            return False
        rt._validate(managed)
        if not rt.installed_version(root):
            raise PermissionError("Unverified Cua version")
        # Add only non-inheriting rights. Preserve every previous entry and
        # restore the original descriptors if any update fails.
        with ExitStack() as undo:
            for handle, original, new in pending:
                _set_dacl(handle, new)
                undo.callback(_set_dacl, handle, original)
            rt._validate(managed)
            undo.pop_all()
        return True
