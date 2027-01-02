"""Local client for the visible Windows picker owner. No listener or startup task."""
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

from windows_launch import child_start


def _host():
    from _wbsm_picker_hash import HOST_SHA256
    binary = Path(sys._MEIPASS) / "window-picker" / "WBSM.WindowShare.exe"
    if hashlib.sha256(binary.read_bytes()).hexdigest() != HOST_SHA256:
        raise RuntimeError("picker-unavailable")
    return binary, HOST_SHA256


def _verified_path(*, install=False):
    """A onefile extraction directory disappears during update. Never launch a stale copy."""
    source, digest = _host()
    folder = Path(os.environ["LOCALAPPDATA"]) / "WindowsBatchScriptManager" / "WindowShare" / digest
    path = folder / source.name
    if not folder.is_absolute() or folder.resolve() != folder:
        raise PermissionError("picker-unavailable")
    if install and not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        temp = folder / (secrets.token_hex(16) + ".tmp")
        try:
            with temp.open("xb") as out:
                out.write(source.read_bytes())
            try:
                temp.rename(path)  # Windows rename refuses to replace an existing name
            except FileExistsError:
                pass
        finally:
            temp.unlink(missing_ok=True)
    if (path.resolve(strict=True) != path or path.stat().st_size != source.stat().st_size
            or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
        raise PermissionError("picker-unavailable")
    return path


def _server(handle, record):
    from cua_desktop import _image, _process, st, kernel
    pid = w.DWORD()
    st.check(kernel.GetNamedPipeServerProcessId(w.HANDLE(handle), c.byref(pid)))
    if not pid.value or pid.value != record["pid"]:
        raise PermissionError("picker-ended")
    with _process(pid.value) as process, st.process_token(process.value) as peer, \
            st.process_token(kernel.GetCurrentProcess()) as own:
        if (not st.same_session_user(own, peer) or st.number(own, 20) != st.number(peer, 20)
                or _image(process) != os.path.normcase(str(_verified_path()))):
            raise PermissionError("picker-ended")


def _connect(record, *, starting=False):
    import _winapi as win
    from multiprocessing.connection import PipeConnection

    if (not re.fullmatch("[0-9a-f]{32}", record["pipe"])
            or not re.fullmatch("[0-9a-f]{64}", record["proof"])):
        raise PermissionError("picker-ended")
    name = "\\\\.\\pipe\\wbsm-window-share-" + record["pipe"]
    deadline = time.monotonic() + (8 if starting else 1)
    while True:
        try:
            handle = win.CreateFile(name, win.GENERIC_READ | win.GENERIC_WRITE,
                                    0, 0, win.OPEN_EXISTING,
                                    win.FILE_FLAG_OVERLAPPED | 0x100000, 0)  # anonymous SQOS
            break
        except OSError as exc:
            if exc.winerror not in (2, 231) or time.monotonic() >= deadline:
                raise
            time.sleep(0.04)
    stream = PipeConnection(handle)
    try:
        win.SetNamedPipeHandleState(handle, win.PIPE_READMODE_MESSAGE, None, None)
        _server(handle, record)
        stream.send_bytes(record["proof"].encode("ascii"))
        if not stream.poll(185 if starting else 3) or stream.recv_bytes(1) != b"R":
            raise PermissionError("picker-unconfirmed")
        return stream
    except BaseException:
        stream.close()
        raise


class WindowShare:
    """A single local client. Saving a grant activates reads, disconnect normally revokes it."""

    def __init__(self, record, stream):
        self.record = record
        self.stream = stream
        self.lock = threading.Lock()
        self.saved = False

    @classmethod
    def pick(cls, row, proc, hwnd, title, account):
        if not account or not title or any("\0" in s for s in (title, account, row["name"])):
            raise RuntimeError("picker-unavailable")
        record = dict(pipe=secrets.token_hex(16), proof=secrets.token_hex(32), account=account,
                      target=proc.pid, hwnd=hwnd, grant=row["id"], version=1)
        fields = ["WBSM1", str(os.getpid()), str(hwnd), record["pipe"], record["proof"],
                  row["name"], account, title, ""]
        config = "\0".join(fields).encode("utf-16le")
        if len(config) >= 4096:
            raise RuntimeError("picker-unavailable")
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA")
               if k in os.environ}
        import _winapi as win
        exe = _verified_path(install=True)
        # Hold a read-only, non-replaceable reference across CreateProcess.
        file = win.CreateFile(str(exe), win.GENERIC_READ, 1, 0, win.OPEN_EXISTING, 0, 0)
        try:
            if _verified_path() != exe:
                raise PermissionError("picker-unavailable")
            with child_start():
                process = subprocess.Popen([str(exe)], cwd=Path(env["SYSTEMROOT"]) / "System32",
                                           env=env, stdin=subprocess.PIPE,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            win.CloseHandle(file)
        record["pid"] = process.pid
        c.windll.user32.AllowSetForegroundWindow(process.pid)
        try:
            with process.stdin:
                process.stdin.write(config)
            stream = _connect(record, starting=True)
        except (OSError, EOFError, ValueError):
            raise RuntimeError("picker-unconfirmed") from None
        return cls(record, stream)

    def _receive(self, limit, deadline):
        if not self.stream.poll(max(0, deadline - time.monotonic())):
            raise TimeoutError("picker-ended")
        return self.stream.recv_bytes(limit)

    def _ack(self, request, expected=b"Y"):
        self.stream.send_bytes(request)
        if self._receive(1, time.monotonic() + 2) != expected:
            raise PermissionError("picker-ended")

    def check(self, *, commit=False):
        with self.lock:
            try:
                self._ack(b"S" if commit else b"?")
                self.saved |= commit
                return True
            except (OSError, EOFError, ValueError):
                self.close()
                return False

    def frame(self):
        with self.lock:
            if not self.saved:
                raise PermissionError("picker-ended")
            try:
                deadline = time.monotonic() + 15
                self.stream.send_bytes(b"F")
                size = self._receive(4, deadline)
                count = int.from_bytes(size, "little")
                if len(size) != 4 or count > 3_750_000:
                    raise ValueError("picker-no-frame")
                if not count:
                    raise RuntimeError("picker-no-frame")
                data = bytearray()
                while len(data) < count:
                    part = self._receive(min(32768, count - len(data)), deadline)
                    if not part:
                        raise ValueError("picker-no-frame")
                    data.extend(part)
                return bytes(data)
            except (OSError, EOFError, ValueError):
                self.close()
                raise PermissionError("picker-ended") from None

    def close(self):
        self.stream.close()

    def detach(self, store, policy, *, snapshot=None):
        """Only called for a controlled GUI restart. No screenshot or target title on disk."""
        from management_service import protect
        if not self.saved or not self.lock.acquire(blocking=False):
            return False
        path = store.folder / "window-share.dpapi"
        temp = store.folder / (secrets.token_hex(16) + ".tmp")
        try:
            payload = dict(self.record, expires=time.time() + 120, scope=_scope(store, policy))
            if snapshot:
                # Bind the one-use ticket to this restart only. Never write a
                # credential, target, or Windows handle into the task snapshot.
                payload.update(version=2, snapshot=snapshot)
            with temp.open("xb") as out:
                out.write(protect(json.dumps(payload).encode()))
            self._ack(b"H", b"H")
            self.stream.send_bytes(b"D")
            self.close()
            os.replace(temp, path)
            return True
        finally:
            self.lock.release()
            temp.unlink(missing_ok=True)


def _scope(store, policy):
    # Includes the instance, management key, account SID, key revision and exact saved grants.
    return hashlib.sha256(json.dumps([store.instance, policy], sort_keys=True).encode()).hexdigest()


def discard_ticket(store):
    try:
        (store.folder / "window-share.dpapi").unlink(missing_ok=True)
    except OSError:
        pass  # The native owner still expires it. Never disturb a new selection.


def take_ticket(store, policy, *, snapshot=None):
    """Consume at most once. The original owner process enforces its own monotonic deadline."""
    from management_service import protect
    path = store.folder / "window-share.dpapi"
    consumed = store.folder / (secrets.token_hex(16) + ".tmp")
    try:
        path.rename(consumed)
    except FileNotFoundError:
        return None
    try:
        with consumed.open("rb") as inp:
            data = inp.read(8193)
        if len(data) > 8192:
            return None
        ticket = json.loads(protect(data, decrypt=True))
        if not isinstance(ticket, dict) or ticket.get("scope") != _scope(store, policy):
            return None
        # v1.3.110 issued v1 tickets without a snapshot name. The GUI still
        # requires a successfully consumed restart snapshot for that upgrade.
        version = ticket.get("version")
        if type(version) is not int or not (
                (version == 1 and "snapshot" not in ticket)
                or (version == 2 and snapshot and ticket.get("snapshot") == snapshot)):
            return None
        now = time.time()
        if (type(ticket.get("expires")) not in (int, float)
                or not now < ticket["expires"] <= now + 120
                or any(type(ticket.get(k)) is not int or not 0 < ticket[k] <= maximum
                       for k, maximum in (("pid", 0xffffffff), ("target", 0xffffffff),
                                          ("hwnd", 0xffffffffffffffff)))
                or any(not isinstance(ticket.get(k), str) or not ticket[k]
                       for k in ("account", "grant", "pipe", "proof"))):
            return None
        return ticket
    finally:
        consumed.unlink(missing_ok=True)
