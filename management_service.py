"""Instance-specific management mailbox. No TCP socket and no shell commands."""
from collections import OrderedDict
from contextlib import closing
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time

import management_client as wire


def protect(data, *, decrypt=False):
    """Use DPAPI with the current Windows user's key, never machine-wide scope."""
    class Blob(c.Structure):
        _fields_ = [("length", w.DWORD), ("buffer", c.c_void_p)]

    raw = c.create_string_buffer(data)
    original, result = Blob(len(data), c.addressof(raw)), Blob()
    crypt = c.WinDLL("crypt32", use_last_error=True)
    convert = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not convert(c.byref(original), None, None, None, None, 1, c.byref(result)):
        raise c.WinError(c.get_last_error())
    try:
        return c.string_at(result.buffer, result.length)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(result.buffer))


class Enrollment:
    """The key is per Windows user and per installation. No secret in the handoff."""

    def __init__(self, root, data=None):
        self.instance = wire.instance_id(root)
        self.folder = (Path(data or os.environ["LOCALAPPDATA"]) /
                       "WindowsBatchScriptManager" / "Management" / self.instance)
        self.file = self.folder / "access.dpapi"
        self.database = self.folder / "history.sqlite3"

    def read(self):
        if not self.file.exists():
            return None
        settings = json.loads(protect(self.file.read_bytes(), decrypt=True))
        if wire.key_instance(settings["key"]) != self.instance:
            raise ValueError("Management key belongs to a different WBSM.")
        return settings

    def save(self, policy, *, rotate=False):
        previous = self.read() if not rotate else None
        if previous and (previous["account"], previous["sid"]) != (policy["account"], policy["sid"]):
            previous = None
        key = previous["key"] if previous else f"wbsm-m1-{self.instance}-{secrets.token_urlsafe(32)}"
        # The edit dialog can stay open after Save. Its working lists must not
        # change the current policy until the next successful save.
        payload = json.dumps(dict(policy, key=key)).encode()
        settings = json.loads(payload)
        blob = protect(payload)
        self.folder.mkdir(parents=True, exist_ok=True)
        pending = self.file.with_suffix("." + secrets.token_hex(8) + ".tmp")
        try:
            pending.write_bytes(blob)
            os.replace(pending, self.file)
        finally:
            pending.unlink(missing_ok=True)
        return settings

    def clear(self):
        self.file.unlink(missing_ok=True)


def error(status, message):
    return {"status": status, "error": message}


def _digest(action, args):
    raw = json.dumps([action, args], sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


class Service:
    """One short authenticated exchange per connection. Slow work runs separately."""

    def __init__(self, settings, database, operations):
        self.key = settings["key"]
        self.name = wire.PIPE_PREFIX + wire.key_instance(self.key)
        self.sid = settings["sid"]
        self.db = database
        self.ops = operations
        self.stopped = threading.Event()
        self.ready = threading.Event()
        self.fault = None
        self.thread = None
        self.lock = threading.RLock()
        self.active = None
        self.results = OrderedDict()
        self.progress = ""
        self.last_event = ""

    def _prepare(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, action TEXT, digest TEXT, "
                       "state TEXT, started INTEGER, finished INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS requests (nonce TEXT PRIMARY KEY, expires INTEGER)")
            db.execute("UPDATE receipts SET state='interrupted',finished=? WHERE state='running'",
                       (int(time.time()),))

    def start(self):
        self.thread = threading.Thread(target=self._listen, name="WBSM management", daemon=True)
        self.thread.start()

    def close(self):
        self.stopped.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(1)

    def _listen(self):
        import cua_session as pipes
        handle = None
        try:
            handle = pipes.create_pipe(self.name, self.sid, owner_sid=pipes.identity()[0])
            self._prepare()
            self.ready.set()
            while not self.stopped.wait(.05):
                if pipes.kernel.ConnectNamedPipe(handle, None):
                    continue
                code = c.get_last_error()
                if code == 536:
                    continue
                if code == 535:
                    try:
                        self._exchange(pipes.kernel, handle)
                    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error):
                        pass  # An abandoned, malformed or unverified client never closes the service.
                elif code not in (232, 109):
                    raise c.WinError(code)
                pipes.kernel.DisconnectNamedPipe(handle)
        except Exception as exc:
            self.fault = str(exc)[:240]
        finally:
            if handle:
                pipes.kernel.CloseHandle(handle)
            self.stopped.set()
            self.ready.set()

    def _exchange(self, kernel, handle):
        buf, n = c.create_string_buffer(8192), w.DWORD()
        record = bytearray()
        deadline = time.monotonic() + 3
        while not self.stopped.is_set() and time.monotonic() < deadline:
            if not kernel.ReadFile(handle, buf, len(buf), c.byref(n), None):
                if c.get_last_error() != 232:
                    return
                if not kernel.PeekNamedPipe(handle, None, 0, None, c.byref(n), None):
                    return
                self.stopped.wait(.015)
                continue
            record.extend(buf.raw[:n.value])
            if len(record) > wire.MAX_REQUEST + 1:
                return
            if b"\n" not in record:
                continue
            try:
                response = self.handle(bytes(record).partition(b"\n")[0]) + b"\n"
            except PermissionError:
                response = b"denied\n"
            if not kernel.WriteFile(handle, response, len(response), c.byref(n), None) or n.value != len(response):
                return
            # DisconnectNamedPipe discards unread bytes. Wait for the reader to close
            # without letting a stalled process block the server indefinitely.
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not self.stopped.wait(.015):
                if not kernel.PeekNamedPipe(handle, None, 0, None, c.byref(n), None):
                    break
            return

    def handle(self, record):
        body = wire.verify(self.key, b"request:", record)
        nonce = body.get("nonce")
        if not isinstance(nonce, str) or not wire.IDENT.fullmatch(nonce):
            raise ValueError("Invalid nonce.")
        with self.lock:
            try:
                result = self._dispatch(body)
            except (ValueError, TypeError, KeyError):
                result = error(400, "Invalid operation or arguments.")
            except PermissionError as exc:
                result = error(403, str(exc))
            except (OSError, sqlite3.Error):
                result = error(503, "Cannot verify WBSM state or write the audit trail.")
        reply = wire.sign(self.key, b"response:", dict(result, nonce=nonce))
        if len(reply) > wire.MAX_RESPONSE:
            reply = wire.sign(self.key, b"response:", dict(error(413, "Use a smaller result page."), nonce=nonce))
        return reply

    def _dispatch(self, body):
        now = int(time.time())
        if type(body["time"]) is not int or abs(now - body["time"]) > wire.CLOCK_SKEW:
            return error(400, "Check the clocks on both machines. Request expired.")
        ident, action, args = body["id"], body["action"], body["args"]
        if not wire.IDENT.fullmatch(ident) or not wire.ACTION.fullmatch(action) or not isinstance(args, dict):
            return error(400, "Invalid management request.")
        if self.stopped.is_set():
            return error(403, "Management disabled.")
        self.ops.check_identity()
        with closing(sqlite3.connect(self.db, timeout=.5)) as db, db:
            db.execute("DELETE FROM requests WHERE expires<?", (now,))
            inserted = db.execute("INSERT OR IGNORE INTO requests VALUES(?,?)",
                                  (body["nonce"], body["time"] + wire.CLOCK_SKEW))
            if not inserted.rowcount:
                return error(409, "Request already received.")
            if action == "status" and not args:
                return dict(self.ops.status(), instance=wire.key_instance(self.key),
                            activeOperation=self.active, progress=self.progress)
            if action == "history" and not args:
                rows = db.execute("SELECT id,action,state,started,finished FROM receipts ORDER BY rowid DESC LIMIT 50")
                return {"operations": [self._receipt(row) for row in rows]}
            if action == "operation" and set(args) == {"id"} and wire.IDENT.fullmatch(args["id"]):
                row = self._find(db, args["id"])
                return self._receipt(row, True) if row else error(404, "Unknown operation ID.")
            digest = _digest(action, args)
            prior = self._find(db, ident)
            if prior:
                if prior[5] != digest:
                    return error(409, "Operation ID already used with different arguments.")
                return self._receipt(prior, True)
            interrupt = (self.active and action == "desktop.stop" and
                         self._find(db, self.active)[1] in ("desktop.install","desktop.start"))
            if self.active and not interrupt:
                return dict(error(409, "Wait for the current operation."), activeOperation=self.active)
            try:
                self.ops.validate(action, args)
            except (ValueError, PermissionError) as exc:
                db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                           (ident, action, digest, "denied", now, now))
                return dict(error(403 if isinstance(exc, PermissionError) else 400, str(exc)), operationId=ident)
            if interrupt:
                # Revocation must not sit behind a download or a long preflight.
                # Do not replace the in-flight operation or enqueue a second worker.
                session = self.ops.share()
                db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                           (ident, action, digest, "succeeded", now, now))
                if session and session.account.casefold() == self.ops.account.casefold():
                    session.close()
                return self._receipt(self._find(db, ident))
            db.execute("DELETE FROM receipts WHERE finished<?", (now - 90 * 86400,))
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,NULL)", (ident, action, digest, "running", now))
        self.active = ident
        self.last_event = action
        threading.Thread(target=self._execute, args=(ident, action, args),
                         name="WBSM " + action, daemon=True).start()
        return {"operationId": ident, "state": "running", "action": action, "status": 202}

    @staticmethod
    def _find(db, ident):
        return db.execute("SELECT id,action,state,started,finished,digest FROM receipts WHERE id=?", (ident,)).fetchone()

    def _receipt(self, row, include=False):
        value = dict(zip(("operationId", "action", "state", "started", "finished"), row))
        if include and row[0] in self.results:
            value.update(self.results[row[0]])
        elif row[2] == "running":
            value.update(status=202, progress=self.progress)
        elif include and row[2] != "succeeded":
            value.update(error(409, "Check the operation and current state before retrying."))
        elif include:
            value["resultExpired"] = True
        return value

    def _progress(self, phase, _detail=""):
        self.progress = str(phase)[:64]

    def _execute(self, ident, action, args):
        try:
            self.ops.check_identity()
            self.ops.validate(action, args)
            if self.stopped.is_set():
                raise PermissionError("Management disabled.")
            data = {"result": self.ops.run(action, args, self._progress)}
            # Do not leave a successful but unreadable receipt for a broken adapter.
            json.dumps(data, allow_nan=False)
            state = "succeeded"
        except Exception as exc:
            message = str(exc) if isinstance(exc, (ValueError, OSError, RuntimeError)) else type(exc).__name__
            data = error(403 if isinstance(exc, PermissionError) else 422, message[:600])
            state = "failed"
        with self.lock:
            try:
                with closing(sqlite3.connect(self.db)) as db, db:
                    db.execute("UPDATE receipts SET state=?,finished=? WHERE id=?",
                               (state, int(time.time()), ident))
                self.results[ident] = data
                if len(self.results) > 64:
                    self.results.popitem(last=False)
            except sqlite3.Error:
                self.fault = "Cannot update management audit history. Check disk space."
                self.stopped.set()
            finally:
                self.last_event = action + " · " + state
                self.active = None
                self.progress = ""
