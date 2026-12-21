"""Keep a running one-file installation readable, and identify only our own old files."""
import ctypes
from ctypes import wintypes
import hmac
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

import psutil
import cache_cleanup as cache
from ai_operations import _audit_key

MARKER = ".wbsm-runtime.json"
_handles = []
_NAME = re.compile(r"_MEI[a-zA-Z0-9_]+", re.I)


def protect(instance):
    root = Path(getattr(sys, "_MEIPASS", ""))
    if os.name != "nt" or not _NAME.fullmatch(root.name) or _handles:
        return
    # A read handle without FILE_SHARE_DELETE prevents ordinary cleanup tools
    # from unlinking a live resource. Windows releases it on process exit.
    try:
        if not cache.plain_path(root):
            return
        create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create.restype = wintypes.HANDLE
        files = {}
        for folder, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if cache.plain_path(Path(folder)/d)]
            for name in names:
                path = Path(folder)/name
                info = path.lstat()
                if info.st_file_attributes & 0x410 or info.st_nlink != 1:
                    continue
                handle = create(str(path), 0x80000000, 1, None, 3, 0x200000, None)
                if handle != wintypes.HANDLE(-1).value:
                    _handles.append(handle)
                    files[str(path.relative_to(root))] = identity(info)
        if not files or root.parent != Path(tempfile.gettempdir()):
            return
        key = _audit_key(Path(instance)/"disk-space.sqlite3", create=True)
        data = json.dumps([str(root), time.time(), os.getpid(), os.getppid(), files])
        with (root/MARKER).open("x", encoding="utf8") as out:
            json.dump([data, hmac.digest(key, data.encode(), "sha256").hex()], out)
    except Exception:
        # Read-only installs still run. Never reclaim an unsigned directory.
        return


def identity(st):
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def stale(instance, days):
    """No wildcard deletion. Only exact recorded files from an earlier boot."""
    root = Path(tempfile.gettempdir())
    try:
        if not cache.plain_path(root):
            return
        dirs = list(root.glob("_MEI*"))
        boot = psutil.boot_time()
        key = _audit_key(Path(instance)/"disk-space.sqlite3")
    except Exception:
        return
    for folder in dirs:
        try:
            marker = folder/MARKER
            if not _NAME.fullmatch(folder.name) or not cache.plain_path(folder):
                continue
            stat = marker.lstat()
            if stat.st_file_attributes & 0x410 or stat.st_nlink != 1 or stat.st_size > 2000000:
                continue
            data, seal = json.loads(marker.read_text(encoding="utf8"))
            if not hmac.compare_digest(hmac.digest(key, data.encode(), "sha256").hex(), seal):
                continue
            original, stamp, pid, parent, files = json.loads(data)
            if original != str(folder) or stamp >= min(boot, time.time()-days*86400):
                continue
            if psutil.pid_exists(pid) or psutil.pid_exists(parent):
                continue
            yield folder, files
        except (ValueError, TypeError, OSError, OverflowError):
            continue
