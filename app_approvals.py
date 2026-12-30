"""Short-lived requests for an independently authenticated desktop owner.

The management service authenticates the requester and owner separately and
serializes policy changes. This queue is per enrollment and never persisted.
Only the owner review response includes a title, never an application path.
"""
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import PureWindowsPath
import secrets
import threading
import time

import app_snapshots as apps
from management_client import APP_REQUEST, IDENT, valid_app_args, verify


_TTL = 600
_LIMIT = 8


@dataclass
class _Pending:
    app: str
    account: str
    sid: str
    revision: str
    deadline: float
    expires: int
    challenge: str = field(default="", repr=False)
    binding: bytes = b""
    api_proof: str = field(default="", repr=False)
    api_deadline: float = 0.

    def check_time(self):
        if time.monotonic() >= self.deadline or time.time() >= self.expires:
            raise PermissionError("request-expired")

    def check_policy(self, policy):
        self.check_time()
        try:
            valid = (self.account == policy["account"] and self.sid == policy["sid"]
                     and self.sid == apps.cs.account_sid(self.account)
                     and self.revision == apps.cs.grant_revision())
        except Exception:
            valid = False
        if not valid:
            raise PermissionError("enrollment-changed")
        rows = policy.get("appSnapshots", [])
        if not isinstance(rows, list) or len(rows) >= apps.MAX_GRANTS:
            raise RuntimeError("grant-limit")
        for row in rows:
            if not isinstance(row, dict) or not apps.safe_name(row.get("name")):
                raise PermissionError("invalid-grant")
            # Never issue a second grant around a stale or paused one.
            if row["name"].casefold() == self.app.casefold():
                raise PermissionError("already-granted")
        self.check_time()
        return rows


def _check_id(ident):
    if not isinstance(ident, str) or not IDENT.fullmatch(ident):
        raise ValueError("invalid-request-id")


def _target(request):
    """Produce a fresh grant and a non-reversible binding, never a screenshot."""
    blocked = set()
    name = request.app.casefold()
    try:
        matches = [e for e in apps.candidates(blocked=blocked)
                   if PureWindowsPath(e[2]).name.casefold() == name]
    except Exception:
        raise RuntimeError("inventory-unavailable") from None
    restrictions = {reason for n, reason in blocked if n.casefold() == name}
    if not matches and restrictions == {"elevated"}:
        raise PermissionError("app-elevated")
    if len(matches) > 1 or restrictions:
        raise PermissionError("ambiguous-or-restricted")
    if not matches:
        raise RuntimeError("app-unavailable")
    entry = matches[0]
    proc, hwnd, _, _, title = entry
    # Reject control characters and invisible direction changes rather than
    # displaying a different title from the one being approved.
    if not title.strip() or not title.isprintable() or len(title) > 510:
        raise PermissionError("unsafe-title")
    try:
        grant = apps.enroll(entry, request.revision)
        # The local picker permits minimized windows, a remote review does not.
        if apps.resolve(grant)[:2] != (proc, hwnd):
            raise PermissionError
        fields = [proc.pid, proc.create_time(), hwnd, grant["path"], grant["windowClass"],
                  grant["titleId"], grant["sha256"], grant["revision"]]
        binding = hashlib.sha256(json.dumps(fields, allow_nan=False).encode()).digest()
    except Exception:
        raise PermissionError("window-unavailable") from None
    return grant, title, binding


class Queue:
    def __init__(self):
        self._lock = threading.Lock()
        self._pending = {}
        self._spent = {}

    def _expire(self):
        now, wall = time.monotonic(), time.time()
        self._pending = {i: r for i, r in self._pending.items()
                         if r.deadline > now and r.expires > wall}
        self._spent = {i: t for i, t in self._spent.items() if t > now}

    def _get(self, request_id):
        _check_id(request_id)
        request = self._pending.get(request_id)
        if request is None:
            raise PermissionError("request-unavailable")
        request.check_time()
        return request

    def request(self, policy, app, request_id):
        _check_id(request_id)
        if not valid_app_args(APP_REQUEST, {"app": app}) or not apps.safe_name(app):
            raise ValueError("invalid-app")
        with self._lock:
            self._expire()
            if request_id in self._pending or request_id in self._spent:
                raise RuntimeError("request-replayed")
            if any(r.app.casefold() == app.casefold() for r in self._pending.values()):
                raise RuntimeError("already-pending")
            if len(self._pending) >= _LIMIT or len(self._spent) >= 256:
                raise RuntimeError("request-limit")
            try:
                account, sid, revision = policy["account"], policy["sid"], apps.cs.grant_revision()
                if (not isinstance(account, str) or not account or not account.isprintable()
                        or not isinstance(sid, str) or not sid or not isinstance(revision, str)):
                    raise ValueError
            except Exception:
                raise PermissionError("invalid-enrollment") from None
            expires = int(time.time()) + _TTL
            self._pending[request_id] = _Pending(app, account, sid, revision,
                                                 time.monotonic() + _TTL, expires)
            return dict(requestId=request_id, app=app, state="pending", expiresAt=expires)

    def review(self, policy, request_id):
        with self._lock:
            request = self._get(request_id)
            request.challenge, request.binding = "", b""
            request.api_proof, request.api_deadline = "", 0.
            request.check_policy(policy)
            grant, title, binding = _target(request)
            request.check_policy(policy)
            request.challenge = secrets.token_hex(16)
            request.binding = binding
            return dict(requestId=request_id, app=request.app, state="review",
                        expiresAt=request.expires, account=request.account, windowTitle=title,
                        sha256=grant["sha256"], challenge=request.challenge)

    def owner_consent(self, policy, request_id, challenge, instance):
        """Only the independent desktop owner may commit a review to the local API."""
        with self._lock:
            request = self._get(request_id)
            if (request.api_deadline or not request.challenge
                    or not secrets.compare_digest(request.challenge, challenge)):
                raise PermissionError("review-required")
            request.check_policy(policy)
            request.api_deadline = min(request.deadline, time.monotonic() + 30)
            request.api_proof = f"wbsm-o1-{instance}-{secrets.token_urlsafe(32)}"
            # Retire the SSH review challenge. Only this pending decision can
            # use the replacement, which never leaves the desktop process.
            request.challenge = secrets.token_hex(16)
            return request.api_proof

    def take_consent(self, request_id, signed):
        """Consume before applying. Re-review, denial and expiry invalidate the proof."""
        with self._lock:
            request = self._get(request_id)
            if not request.api_proof or time.monotonic() >= request.api_deadline:
                raise PermissionError("review-required")
            proof = request.api_proof
            if verify(proof, b"consent:", signed) != {"id": request_id}:
                raise PermissionError("Invalid consent.")
            request.api_proof = ""
            return proof, request.challenge

    def decide(self, policy, request_id, decision, challenge, save):
        if decision not in ("approve", "deny"):
            raise ValueError("invalid-decision")
        with self._lock:
            request = self._get(request_id)
            if decision == "approve" and (not isinstance(challenge, str) or not IDENT.fullmatch(challenge)
                                          or not secrets.compare_digest(request.challenge, challenge)):
                raise PermissionError("review-required")
            # Consume before expensive checks or persistence. An ambiguous write
            # failure must not let the same approval mutate the policy twice.
            del self._pending[request_id]
            self._spent[request_id] = request.deadline
            if decision == "deny":
                return dict(requestId=request_id, state="denied")
            request.check_policy(policy)
            grant, _, binding = _target(request)
            if binding != request.binding:
                raise PermissionError("window-changed")
            rows = request.check_policy(policy)
            if any(r.get("id") == grant["id"] for r in rows):
                raise RuntimeError("grant-id-conflict")
            try:
                if save([dict(row) for row in rows] + [grant]) is False:
                    raise RuntimeError("save-failed")
            except Exception:
                raise RuntimeError("save-failed") from None
            return dict(requestId=request_id, state="approved", grant=grant["id"])
