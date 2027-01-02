"""Instance-specific management mailbox. No TCP socket and no shell commands."""
from collections import OrderedDict
from contextlib import closing, contextmanager
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

import management_client as wire
import app_approvals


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
        try:
            data = self.file.read_bytes()
        except FileNotFoundError:
            return None
        settings = json.loads(protect(data, decrypt=True))
        if wire.key_instance(settings["key"]) != self.instance:
            raise ValueError("Management key belongs to a different WBSM.")
        return settings

    @contextmanager
    def _writer(self):
        # Serialise approvals with local edits, also across GUI processes.
        self.folder.mkdir(parents=True, exist_ok=True)
        with (self.folder / "access.lock").open("a+b") as guard:
            if os.name == "nt":
                import msvcrt
                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            yield

    def save(self, policy, *, rotate=False, expected=...):
        with self._writer():
            previous = self.read() if not rotate or expected is not ... else None
            if expected is not ... and previous != expected:
                raise ValueError("授权已变化，请重新打开管理窗口。 / Scope changed. Reopen management.")
            return self._write(policy, None if rotate else previous)

    def _write(self, policy, previous):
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
        with self._writer():
            self.file.unlink(missing_ok=True)


def error(status, message):
    return {"status": status, "error": message}


def _digest(action, args):
    raw = json.dumps([action, args], sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _window_peer(pipe):
    """The enrolled SSH user can call management, but cannot read window frames directly."""
    if pipe is None:
        return False
    import cua_desktop as desktop
    import cua_standard as st
    try:
        pid = w.DWORD()
        st.check(st.kernel.GetNamedPipeClientProcessId(pipe, c.byref(pid)))
        own = st.kernel.GetCurrentProcess()
        with desktop._process(pid.value) as other:
            if desktop._image(other) != desktop._image(w.HANDLE(own)):
                return False
            with st.process_token(own) as left, st.process_token(other.value) as right:
                return bool(st.same_session_user(left, right))
    except OSError:
        return False


def _account_peer(pipe, expected_sid, *, separate_session=False):
    """Read only the Windows identity of the last local pipe writer."""
    if pipe is None:
        return False
    import cua_session as pipes
    token = w.HANDLE()
    if not pipes.adv.ImpersonateNamedPipeClient(pipe):
        return False
    try:
        # Identification SQOS. Only open the token for a query. Do no I/O
        # and perform no work on behalf of the client while impersonating.
        opened = pipes.adv.OpenThreadToken(w.HANDLE(-2), 8, True, c.byref(token))
    finally:
        if not pipes.adv.RevertToSelf():
            # Terminate this pipe listener rather than continue as the peer.
            raise RuntimeError("Failed to restore pipe worker identity.")
    if not opened:
        return False
    try:
        size, buf = w.DWORD(), c.create_string_buffer(512)
        if not (pipes.adv.GetTokenInformation(token, 1, buf, len(buf), c.byref(size))
                and pipes.sid_text(c.c_void_p.from_buffer(buf).value) == expected_sid):
            return False
        if separate_session:
            # Do not accept a GUI child (task or API worker) as an owner
            # reviewing an application from an independent login session.
            local, peer = w.DWORD(), w.DWORD()
            if (not pipes.kernel.ProcessIdToSessionId(os.getpid(), c.byref(local))
                    or not pipes.adv.GetTokenInformation(token, 12, c.byref(peer), c.sizeof(peer), c.byref(size))
                    or peer.value == local.value or not local.value):
                return False
        return True
    finally:
        pipes.kernel.CloseHandle(token)


_OWNER_RECORD = re.compile(
    rb"wbsm-owner-(?:(review|deny)-v1:([0-9a-f]{32})|approve-v1:([0-9a-f]{32}):([0-9a-f]{32})|revoke-v1:([0-9a-f]{16}))"
)
_OWNER_CONSENT = re.compile(rb"wbsm-owner-consent-v1:([0-9a-f]{32}):([0-9a-f]{32})")


def _owner_peer(pipe, delegate_sid):
    """Only the Windows owner of this GUI can decide. Never the deployment SID."""
    import cua_session
    owner = cua_session.identity()[0]
    if not owner or owner in (delegate_sid, "S-1-5-18", "S-1-5-19", "S-1-5-20"):
        return False
    return _account_peer(pipe, owner, separate_session=True)


class Service:
    """One short authenticated exchange per connection. Slow work runs separately."""

    def __init__(self, settings, database, operations=None, *, operations_factory=None, save_apps=None,
                 before_ready=None):
        self.key = settings["key"]
        self.name = wire.PIPE_PREFIX + wire.key_instance(self.key)
        self.sid = settings["sid"]
        self.db = database
        self.ops = operations
        self._operations_factory = operations_factory
        self._save_apps = save_apps
        self._before_ready = before_ready
        self._app_requests = app_approvals.Queue()
        self._cleanup_lock = threading.Lock()
        self._operations_closed = False
        self.stopped = threading.Event()
        self.closed = False
        self.ready = threading.Event()
        self.fault = None
        self.fault_code = None
        self.ready_at = None
        self.thread = None
        self.lock = threading.RLock()
        self.active = None
        self.results = OrderedDict()
        self._frame = None
        self._frame_deadline = 0
        self._expiry = None
        self._ticket = None
        self._ticket_app = None
        self.paused_apps = frozenset()
        self.window_paused = False
        self.progress = ""
        self.last_event = ""

    def _prepare(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, action TEXT, digest TEXT, "
                       "state TEXT, started INTEGER, finished INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS requests (nonce TEXT PRIMARY KEY, expires INTEGER)")
            # A pause can only restrict an existing local grant. It survives a
            # listener restart and is independent of management-key access.
            db.execute("CREATE TABLE IF NOT EXISTS ssh_window_pause (id INTEGER PRIMARY KEY CHECK(id=1))")
            db.execute("CREATE TABLE IF NOT EXISTS app_pauses (grant_id TEXT PRIMARY KEY)")
            self.paused_apps = frozenset(row[0] for row in db.execute("SELECT grant_id FROM app_pauses"))
            self.window_paused = bool(db.execute("SELECT 1 FROM ssh_window_pause").fetchone())
            db.execute("UPDATE receipts SET state='interrupted',finished=? WHERE state='running'",
                       (int(time.time()),))

    def start(self):
        self.thread = threading.Thread(target=self._listen, name="WBSM management", daemon=True)
        try:
            self.thread.start()
        except RuntimeError as exc:
            self.fault, self.fault_code = str(exc)[:240], "listener-exited"
            self.stopped.set()
            self.ready.set()
            self._close_operations()

    def close(self):
        self.closed = True
        self.stopped.set()
        self._close_operations()
        # A readiness check can be waiting on the Tk window thread. Never
        # block that same thread behind the request lock. The listener's
        # finally block discards the frame when an exchange is still active.
        if not self.lock.acquire(blocking=False):
            return
        try:
            self._ticket = None
            self._clear_frame()
        finally:
            self.lock.release()
        if (self.ready.is_set() and self.thread and self.thread.is_alive()
                and self.thread is not threading.current_thread()):
            self.thread.join(1)

    def _close_operations(self):
        # The GUI and listener can observe shutdown concurrently. Never close a
        # replacement listener's worker or hold a service lock during shutdown.
        with self._cleanup_lock:
            if self._operations_closed or self.ops is None:
                return
            self._operations_closed = True
            release = getattr(self.ops, "close", None)
        if callable(release):
            try:
                release()
            except Exception as exc:
                self.fault = str(exc)[:240]

    def _clear_frame(self):
        if self._expiry:
            self._expiry.cancel()
        self._frame = self._expiry = None
        self._frame_deadline = 0

    def _expire_frame(self, ident):
        with self.lock:
            if self._frame and self._frame[0] == ident:
                self._clear_frame()

    def _window_part(self, db, args, ssh=False):
        """Never persist images or expose them in operation results or history."""
        if (set(args) != {"id", "offset"} or not isinstance(args["id"], str)
                or not wire.IDENT.fullmatch(args["id"]) or type(args["offset"]) is not int):
            return error(400, "Invalid main window request.")
        ident, offset = args["id"], args["offset"]
        row = self._find(db, ident)
        app = self._ticket_app if (ssh and self._ticket and self._ticket[3] == wire.APP_CAPTURE) else None
        expected = wire.APP_CAPTURE if app else (wire.SSH_WINDOW_CAPTURE if ssh else wire.WINDOW_CAPTURE)
        if not row or row[1] != expected:
            return error(404, "Unknown window request.")
        if row[2] == "running":
            return {"status": 202}
        if row[2] != "succeeded":
            return self._receipt(row, True)
        self.ops.validate(row[1], {"grant": app} if app else {})
        if not self._frame or self._frame[:2] != (ident, offset):
            return error(409, "Window image expired or already delivered.")
        try:
            if app:
                self.ops.check_app_delivery(app)
            else:
                self.ops.check_window_delivery()
        except (PermissionError, OSError, RuntimeError, ValueError):
            self._clear_frame()
            return error(403, "The approved window is no longer available.")
        now = time.monotonic()
        if (now >= self._frame_deadline or self.stopped.is_set()
                or (ssh and (not self._ticket or self._ticket[2] != ident or now >= self._ticket[1]))):
            self._clear_frame()
            return error(409, "Window image expired or already delivered.")
        data = self._frame[2]
        chunk = data[offset:offset + wire.WINDOW_PART_SIZE]
        end = offset + len(chunk)
        if end == len(data):
            self._clear_frame()
        else:
            self._frame = (ident, end, data)
        return dict(operationId=ident, offset=offset, data=chunk, last=end == len(data))

    def _listen(self):
        handle = None
        stage = "identity-unavailable"
        try:
            import cua_session as pipes
            if self._operations_factory is not None:
                self.ops = self._operations_factory()
            if self.stopped.is_set():
                return
            # Recheck the exact saved enrollment and current account SID on
            # every start. Never create a listener from stale in-memory grants.
            self.ops.check_identity()
            if self.stopped.is_set():
                return
            stage = "pipe-unavailable"
            handle = pipes.create_pipe(self.name, self.sid, owner_sid=pipes.identity()[0])
            if self.stopped.is_set():
                return
            stage = "audit-unavailable"
            self._prepare()
            stage = "listener-exited"
            if self._before_ready and not self.stopped.is_set():
                # The GUI may resume its own Windows selection only after
                # identity, exclusive pipe ownership and saved pauses are known.
                self._before_ready(self)
            self.ready_at = time.monotonic()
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
            self.fault_code = ("authorization-changed" if stage == "identity-unavailable"
                               and isinstance(exc, PermissionError) else stage)
        finally:
            if handle:
                pipes.kernel.CloseHandle(handle)
            self.stopped.set()
            self.ready.set()
            self._close_operations()
            with self.lock:
                self._ticket = None
                self._clear_frame()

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
                response = self.handle(bytes(record).partition(b"\n")[0], pipe=handle) + b"\n"
            except PermissionError:
                response = b"denied\n"
            if self.stopped.is_set():
                return
            if not kernel.WriteFile(handle, response, len(response), c.byref(n), None) or n.value != len(response):
                return
            # DisconnectNamedPipe discards unread bytes. Wait for the reader to close
            # without letting a stalled process block the server indefinitely.
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not self.stopped.wait(.015):
                if not kernel.PeekNamedPipe(handle, None, 0, None, c.byref(n), None):
                    break
            return

    def _issue_ticket(self, pipe, *, check_only=False, purpose=wire.WINDOW_CAPTURE, app=None):
        if self.stopped.is_set() or not _account_peer(pipe, self.sid):
            return b"denied"
        try:
            self.ops.check_identity()
            if purpose in wire.APP_ACTIONS:
                self.ops.validate(purpose, wire.app_proof_args(purpose, app))
                if purpose == wire.APP_CAPTURE and app in self.paused_apps:
                    return b"paused"
            else:
                self.ops.validate(wire.SSH_WINDOW_CAPTURE, {})
        except (PermissionError, ValueError, OSError):
            return b"scope-denied"
        busy = self.active or self._frame or (self._ticket and self._ticket[1] > time.monotonic())
        if check_only:
            state, shared = self.ops.window_readiness()
            if state not in wire.WINDOW_STATES or shared not in wire.SHARE_STATES:
                return b"unavailable off"
            if self.window_paused:
                state = "paused"
            return (("busy" if busy else state) + " " + shared).encode("ascii")
        if self.window_paused and purpose == wire.WINDOW_CAPTURE:
            return b"paused"
        if busy:
            return b"busy"
        key = "wbsm-w1-" + wire.key_instance(self.key) + "-" + secrets.token_urlsafe(32)
        self._ticket_app = app
        self._ticket = (key, time.monotonic() + 30, None, purpose)
        return key.encode("ascii")

    def handle(self, record, *, pipe=None):
        if record.startswith(wire.OWNER_APPLY_PREFIX):
            with self.lock:
                return self._apply_consent(record[len(wire.OWNER_APPLY_PREFIX):], pipe)
        if record.startswith(b"wbsm-owner-"):
            match = _OWNER_RECORD.fullmatch(record)
            consent = _OWNER_CONSENT.fullmatch(record)
            if not (match or consent) or not _owner_peer(pipe, self.sid):
                return b"denied"
            with self.lock:
                if consent:
                    try:
                        if self.stopped.is_set() or not self._save_apps:
                            return b"denied"
                        self.ops.check_identity()
                        self.ops.validate(wire.APP_LIST, {})
                        proof = self._app_requests.owner_consent(
                            self.ops.policy, consent[1].decode(), consent[2].decode(), wire.key_instance(self.key))
                        result = {"proof": proof}
                    except (ValueError, RuntimeError, OSError, KeyError):
                        return b"denied"
                else:
                    result = self._owner_decision(match)
            return json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if record.startswith(wire.APP_REQUEST_PREFIX):
            name = record[len(wire.APP_REQUEST_PREFIX):].decode("ascii", errors="replace")
            if not wire.valid_app_args(wire.APP_REQUEST, {"app": name}):
                return b"denied"
            with self.lock:
                return self._issue_ticket(pipe, purpose=wire.APP_REQUEST, app=name)
        match = wire.APP_PROOF.fullmatch(record)
        if match:
            purpose = "desktop.apps." + match[1].decode("ascii")
            app = None if match[2] == b"-" else match[2].decode("ascii")
            if not wire.valid_app_args(purpose, {"grant": app} if app else {}):
                return b"denied"
            with self.lock:
                return self._issue_ticket(pipe, purpose=purpose, app=app)
        if record in (wire.WINDOW_ISSUE, wire.WINDOW_CHECK, *wire.WINDOW_SWITCHES):
            with self.lock:
                return self._issue_ticket(pipe, check_only=record == wire.WINDOW_CHECK,
                                          purpose=wire.WINDOW_SWITCHES.get(record, wire.WINDOW_CAPTURE))
        ssh = record.startswith(wire.WINDOW_PREFIX)
        if ssh:
            with self.lock:
                ticket = self._ticket
                if not ticket or time.monotonic() >= ticket[1] or not _window_peer(pipe):
                    raise PermissionError("Invalid window ticket.")
            key = ticket[0]
            record = record[len(wire.WINDOW_PREFIX):]
        else:
            key = self.key
        body = wire.verify(key, b"request:", record)
        nonce = body.get("nonce")
        if not isinstance(nonce, str) or not wire.IDENT.fullmatch(nonce):
            raise ValueError("Invalid nonce.")
        with self.lock:
            if ssh:
                if self._ticket is not ticket or time.monotonic() >= ticket[1]:
                    raise PermissionError("Expired window ticket.")
                if (ticket[2] is None and body.get("action") == ticket[3]
                        and body.get("args") == wire.app_proof_args(ticket[3], self._ticket_app)
                        and isinstance(body.get("id"), str)
                        and wire.IDENT.fullmatch(body["id"])):
                    if ticket[3] in (wire.WINDOW_CAPTURE, wire.APP_CAPTURE):
                        self._ticket = (key, time.monotonic() + 100, body["id"], ticket[3])
                        if ticket[3] == wire.WINDOW_CAPTURE:
                            body["action"] = wire.SSH_WINDOW_CAPTURE
                elif not (ticket[2] and body.get("action") == wire.WINDOW_PART
                          and isinstance(body.get("args"), dict) and body["args"].get("id") == ticket[2]):
                    raise PermissionError("Window ticket cannot be reused.")
            elif body.get("action") in (wire.SSH_WINDOW_CAPTURE, *wire.WINDOW_CONTROLS, *wire.APP_ACTIONS):
                raise PermissionError("Use the enrolled SSH account.")
            try:
                result = self._dispatch(body, pipe, ssh=ssh)
            except (ValueError, TypeError, KeyError):
                result = error(400, "Invalid operation or arguments.")
            except PermissionError as exc:
                result = error(403, str(exc))
            except (OSError, sqlite3.Error):
                result = error(503, "Cannot verify WBSM state or write the audit trail.")
            if ssh and (body["action"] in (*wire.WINDOW_CONTROLS, wire.APP_LIST, wire.APP_REQUEST, *wire.APP_CONTROLS)
                        or result.get("error") or result.get("last") is True):
                if self._frame and self._frame[0] == ticket[2]:
                    self._clear_frame()
                self._ticket = None
        reply = wire.sign(key, b"response:", dict(result, nonce=nonce))
        if len(reply) > wire.MAX_RESPONSE:
            reply = wire.sign(key, b"response:", dict(error(413, "Use a smaller result page."), nonce=nonce))
        return reply

    def _apply_consent(self, record, pipe):
        """Only the same-instance EXE worker can deliver a reviewed owner decision."""
        target, _, signed = record.partition(b":")
        if not re.fullmatch(rb"[a-f0-9]{32}", target) or not _window_peer(pipe):
            return b"denied"
        ident = target.decode("ascii")

        try:
            proof, challenge = self._app_requests.take_consent(ident, signed)
        except (OSError, ValueError, RuntimeError, RecursionError):
            return b"denied"
        result = self._record_owner_decision("approve", ident, challenge)
        return wire.sign(proof, b"consent-result:", result)

    def _owner_decision(self, match):
        """Direct decisions require an independently authenticated owner login."""
        op, request_id, approve_id, challenge, revoke_id = (
            item.decode("ascii") if item else None for item in match.groups())
        op = op or ("revoke" if revoke_id else "approve")
        return self._record_owner_decision(op, request_id or approve_id or revoke_id, challenge)

    def _record_owner_decision(self, op, target, challenge):
        if self.stopped.is_set() or not self._save_apps:
            return {"error": "owner-unavailable"}
        if (self.active or self._frame) and op not in ("deny", "revoke"):
            return {"error": "busy"}
        action = "desktop.apps." + op
        audit_id = secrets.token_hex(16)
        stamp = int(time.time())
        try:
            self.ops.check_identity()
            with closing(sqlite3.connect(self.db, timeout=.5)) as db, db:
                if op != "revoke":
                    prior = self._find(db, target)
                    if not prior or prior[1:3] != (wire.APP_REQUEST, "succeeded"):
                        return {"error": "request-unavailable"}
                # Reserve the audit record before any durable mutation. Never put
                # a title, path, challenge, screenshot or credential in history.
                db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,NULL)",
                           (audit_id, action, _digest(action, {"id": target}), "running", stamp))
                db.commit()
                try:
                    result = self._apply_owner_decision(op, target, challenge)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                    code = str(exc)
                    if code in {"unknown-request", "request-replayed", "review-required", "request-expired",
                                "request-unavailable", "request-not-found"}:
                        reason = "request-unavailable"
                    elif code in {"enrollment-changed", "already-granted", "grant-limit", "invalid-grant"}:
                        reason = "authorization-changed"
                    elif code == "app-elevated" and op == "review":
                        reason = "app-elevated"
                    elif code in {"app-unavailable", "window-unavailable", "window-changed",
                                  "ambiguous-or-restricted", "inventory-unavailable", "unsafe-title"}:
                        reason = "window-unavailable"
                    else:
                        reason = "grant-unavailable" if op == "revoke" else "approval-failed"
                    result = {"error": reason}
                db.execute("UPDATE receipts SET state=?,finished=? WHERE id=?",
                           ("failed" if "error" in result else "succeeded", int(time.time()), audit_id))
                return result
        except (sqlite3.Error, ValueError, RuntimeError, OSError):
            return {"error": "owner-unavailable"}

    def _apply_owner_decision(self, op, target, challenge):
        policy = self.ops.policy

        def save(rows):
            self.ops.check_identity()
            if self.stopped.is_set():
                raise PermissionError("enrollment-changed")
            if op != "revoke":
                self.ops.validate(wire.APP_LIST, {})
                if rows[-1]["id"] in self.paused_apps:
                    raise PermissionError("invalid-grant")
                rows[-1]["viaController"] = True
            self._save_apps(self, policy, rows)

        if op == "revoke":
            current = policy.get("appSnapshots", [])
            keep = [r for r in current if r["id"] != target or r.get("viaController") is not True]
            if len(keep) + 1 != len(current):
                raise ValueError("grant-unavailable")
            save(keep)
            if self._ticket_app == target:
                self._ticket = None
                self._clear_frame()
            return {"grant": target, "state": "revoked"}
        if op != "deny":
            self.ops.validate(wire.APP_LIST, {})
        if op == "review":
            return self._app_requests.review(policy, target)
        return self._app_requests.decide(policy, target, op, challenge, save)

    def _dispatch(self, body, pipe, *, ssh=False):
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
            if not ssh and action in (*wire.WINDOW_ACTIONS, wire.WINDOW_PART) and not _window_peer(pipe):
                return error(403, "Use the API worker of this WBSM instance in the same Windows session.")
            if action in wire.APP_ACTIONS:
                if not ssh or not wire.valid_app_args(action, args):
                    return error(403, "Scoped application proof required.")
                if action == wire.APP_CAPTURE and args["grant"] in self.paused_apps:
                    return error(409, "Application snapshots paused.")
            if action == wire.WINDOW_PART:
                return self._window_part(db, args, ssh)
            if action == "status" and not args:
                status = dict(self.ops.status(), instance=wire.key_instance(self.key),
                              activeOperation=self.active, progress=self.progress)
                if isinstance(status.get("desktop"), dict):
                    status["desktop"]["sshWindowPaused"] = self.window_paused and bool(
                        status["desktop"].get("sshWindowGranted"))
                return status
            if action == "history" and not args:
                rows = db.execute("SELECT id,action,state,started,finished FROM receipts ORDER BY rowid DESC LIMIT 50")
                return {"operations": [self._receipt(row) for row in rows]}
            if action == "operation" and set(args) == {"id"} and wire.IDENT.fullmatch(args["id"]):
                row = self._find(db, args["id"])
                return self._receipt(row, True) if row else error(404, "Unknown operation ID.")
            digest = _digest(action, args)
            prior = self._find(db, ident)
            if prior:
                if action in (*wire.WINDOW_CONTROLS, *wire.APP_ACTIONS):
                    return error(409, "Operation already received. Check SSH window state.")
                if prior[5] != digest:
                    return error(409, "Operation ID already used with different arguments.")
                return self._receipt(prior, True)
            if action in (*wire.WINDOW_ACTIONS, *wire.WINDOW_CONTROLS, *wire.APP_ACTIONS) and self._frame:
                return error(409, "A WBSM window image is still in transit.")
            switch = action in wire.WINDOW_CONTROLS
            if switch and (not ssh or args):
                return error(403, "SSH window proof required.")
            if action == wire.SSH_WINDOW_CAPTURE and self.window_paused:
                return error(409, "SSH snapshots paused.")
            interrupt = (self.active and action == "desktop.stop" and
                         self._find(db, self.active)[1] in ("desktop.install","desktop.start",*wire.WINDOW_ACTIONS))
            if self.active and not interrupt:
                return dict(error(409, "Wait for the current operation."), activeOperation=self.active)
            try:
                self.ops.validate(wire.SSH_WINDOW_CAPTURE if switch else action, args)
            except (ValueError, PermissionError) as exc:
                db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                           (ident, action, digest, "denied", now, now))
                return dict(error(403 if isinstance(exc, PermissionError) else 400, str(exc)), operationId=ident)
            db.execute("DELETE FROM receipts WHERE finished<?", (now - 90 * 86400,))
            if action == wire.APP_LIST:
                return {"applications": self.ops.app_summary(self.paused_apps)}
            if action == wire.APP_REQUEST:
                if not self._save_apps:
                    return error(403, "Controller approval is unavailable.")
                try:
                    result = self._app_requests.request(self.ops.policy, args["app"], ident)
                except RuntimeError:
                    return error(409, "A request or grant already exists or the queue is full.")
                db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                           (ident, action, digest, "succeeded", now, now))
                return result
            if switch or action in wire.APP_CONTROLS:
                paused = action.endswith(".pause")
                if switch:
                    db.execute("INSERT OR IGNORE INTO ssh_window_pause VALUES(1)" if paused
                               else "DELETE FROM ssh_window_pause")
                else:
                    grant = args["grant"]
                    db.execute("INSERT OR IGNORE INTO app_pauses VALUES(?)" if paused
                               else "DELETE FROM app_pauses WHERE grant_id=?", (grant,))
                    self.ops.validate(action, args)
                db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                           (ident, action, digest, "succeeded", now, now))
                # Waiting for SQLite or the identity check may outlive the
                # listener. Raising rolls back both the receipt and change.
                self.ops.check_identity()
                if (self.stopped.is_set() or not self._ticket or
                        time.monotonic() >= self._ticket[1] or self._ticket[3] != action):
                    raise PermissionError("SSH window authorization expired.")
                db.commit()
                if switch:
                    changed = self.window_paused != paused
                    self.window_paused = paused
                else:
                    changed = (grant in self.paused_apps) != paused
                    self.paused_apps = self.paused_apps | {grant} if paused else self.paused_apps - {grant}
                self.last_event = action
                return dict(operationId=ident, state="paused" if paused else "enabled", changed=changed)
            if interrupt:
                # Revocation must not sit behind a download or a long preflight.
                # Do not replace the in-flight operation or enqueue a second worker.
                session = self.ops.share()
                db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                           (ident, action, digest, "succeeded", now, now))
                if session and session.account.casefold() == self.ops.account.casefold():
                    session.close()
                return self._receipt(self._find(db, ident))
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
        frame = None
        try:
            self.ops.check_identity()
            self.ops.validate(action, args)
            if self.stopped.is_set():
                raise PermissionError("Management disabled.")
            if action in (wire.SSH_WINDOW_CAPTURE, wire.APP_CAPTURE):
                def lease():
                    ticket = self._ticket
                    return bool(not self.stopped.is_set() and ticket and ticket[2] == ident
                                and time.monotonic() < ticket[1])
                if not lease():
                    raise PermissionError("Expired window ticket.")
                result = self.ops.run(action, args, self._progress, lease=lease)
            else:
                result = self.ops.run(action, args, self._progress)
            if action in (*wire.WINDOW_ACTIONS, wire.APP_CAPTURE):
                if not isinstance(result, str) or not 0 < len(result) <= wire.MAX_WINDOW_DATA:
                    raise ValueError("Invalid main window frame.")
                frame = result
                target = "app-" + args["grant"] if action == wire.APP_CAPTURE else "wbsm-main-window"
                result = {"target": target, "mimeType": "image/png"}
            data = {"result": result}
            # Do not leave a successful but unreadable receipt for a broken adapter.
            json.dumps(data, allow_nan=False)
            state = "succeeded"
        except Exception as exc:
            if action in (*wire.WINDOW_ACTIONS, wire.APP_CAPTURE):
                import cua_runtime
                reason = str(exc)
                if isinstance(exc, cua_runtime.DriverFrameError):
                    known = {"blank-image", "invalid-image", "no-image", "tool-error",
                             "wrong-window", "driver-eof", "frame-too-large"}
                    data = error(503, exc.reason if exc.reason in known else "driver-frame-error")
                elif isinstance(exc, TimeoutError):
                    data = error(503, "capture-timeout")
                elif isinstance(exc, cua_runtime.DriverStartupError):
                    data = error(503, "driver-start-failed")
                elif action == wire.APP_CAPTURE:
                    from app_snapshots import STATES
                    data = error(403 if isinstance(exc, PermissionError) else 409,
                                 reason if reason in STATES else "Application unavailable. Check the grant and Cua.")
                elif isinstance(exc, PermissionError):
                    data = error(403, "WBSM window authorization changed or was revoked.")
                elif reason in {"interactive-desktop-required", "wbsm-window-not-visible",
                                "wbsm-dialog-open", "cua-not-installed", "cua-runtime-busy",
                                "wbsm-window-size", "wbsm-window-resized", "wbsm-window-too-large"}:
                    data = error(409, reason)
                elif reason.startswith("wbsm-render-"):
                    data = error(503, "wbsm-render-failed")
                elif reason.startswith("wbsm-wgc-"):
                    data = error(503, "wbsm-wgc-failed")
                else:
                    data = error(503, "WBSM window capture failed. Check Cua and the visible main window.")
            else:
                message = str(exc) if isinstance(exc, (ValueError, OSError, RuntimeError)) else type(exc).__name__
                data = error(403 if isinstance(exc, PermissionError) else 422, message[:600])
            state = "failed"
        with self.lock:
            try:
                abandoned = (action in (wire.SSH_WINDOW_CAPTURE, wire.APP_CAPTURE) and
                             (not self._ticket or self._ticket[2] != ident or time.monotonic() >= self._ticket[1]))
                if frame and (self.stopped.is_set() or abandoned):
                    data = error(403, "WBSM window authorization changed or was revoked.")
                    state = "failed"
                with closing(sqlite3.connect(self.db)) as db, db:
                    db.execute("UPDATE receipts SET state=?,finished=? WHERE id=?",
                               (state, int(time.time()), ident))
                if frame and state == "succeeded" and not self.stopped.is_set():
                    self._frame = (ident, 0, frame)
                    self._frame_deadline = time.monotonic() + 60
                    self._expiry = threading.Timer(60, self._expire_frame, (ident,))
                    self._expiry.daemon = True
                    self._expiry.start()
                self.results[ident] = data
                if len(self.results) > 64:
                    self.results.popitem(last=False)
            except sqlite3.Error:
                self.fault = "Cannot update management audit history. Check disk space."
                self.fault_code = "audit-unavailable"
                self.stopped.set()
            finally:
                self.last_event = action + " · " + state
                self.active = None
                self.progress = ""
