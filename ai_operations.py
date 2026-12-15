"""Persistent operation receipts for one WBSM installation."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4


class OperationConflict(ValueError):
    """An idempotency key was reused for a different operation."""


@contextmanager
def task_launch_guard(instance, task_id):
    """Acquire an instance-scoped, process-owned lock for task launch/stop."""
    if type(task_id) is not int or task_id < 1:
        raise ValueError("Invalid task ID.")
    directory = Path(instance) / "task-launch-locks"
    directory.mkdir(exist_ok=True)
    if not _plain_path(directory, stat.S_ISDIR):
        raise ValueError("The task lock root must be a regular directory.")
    database = directory / f"{task_id}.sqlite3"
    with closing(sqlite3.connect(database, timeout=0)) as connection:
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if str(error) != "database is locked":
                raise
            yield False
            return
        try:
            yield True
        finally:
            connection.rollback()


def _plain_path(path, kind):
    info = path.lstat()
    return kind(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


def create_artifact_directory(instance, run_id):
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("Invalid run ID.")
    root = Path(instance) / "run-artifacts"
    root.mkdir(exist_ok=True)
    if not _plain_path(root, stat.S_ISDIR):
        raise ValueError("The run artifact root must be a regular directory.")
    directory = root / run_id
    directory.mkdir()
    return directory


def file_digest(stream):
    checksum = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        checksum.update(chunk)
    return checksum.hexdigest()


@contextmanager
def reviewed_entry(path):
    """Keep the Windows entry file read-shared only while the approved task runs."""
    if not path:
        yield
        return
    path = Path(path)
    if not _plain_path(path, stat.S_ISREG) or path.resolve() != path.absolute():
        raise OperationConflict("Use a regular task entry file without links.")
    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes
        create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
        create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        create.restype = wintypes.HANDLE
        handle = create(str(path), 0x80000000, 1, None, 3, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        stream = os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb")
    else:
        stream = path.open("rb")
    with stream:
        yield


def entry_digest(parameters, database):
    if not isinstance(parameters, dict) or not parameters.get("path"):
        return None
    raw = str(parameters["path"]).strip()
    if re.match(r"^https?://", raw, re.I):
        return None
    path = Path(str(parameters.get("work_dir") or "").strip() or Path(database).parent) / raw
    try:
        with path.open("rb") as stream:
            return file_digest(stream)
    except OSError as error:
        raise OperationConflict("Task entry file missing or unreadable.") from error


def collect_run_artifacts(directory):
    """Index direct regular files only. Ignore links, junctions and subdirectories."""
    if not _plain_path(directory.parent, stat.S_ISDIR) or not _plain_path(directory, stat.S_ISDIR):
        raise ValueError("The run artifact directory was replaced.")
    artifacts = []
    for path in sorted(directory.iterdir()):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400:
            with path.open("rb") as stream:
                artifacts.append({"name": path.name, "size": info.st_size, "sha256": file_digest(stream)})
            if len(artifacts) == 101:
                break
    return artifacts


def _intent_digest(action, target, parameters, entry=None):
    if entry:
        parameters = {"configuration": parameters, "entrySha256": entry}
    intent = json.dumps(
        {"action": action, "target": target, "parameters": parameters},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(intent.encode("utf-8")).hexdigest()


def _audit_key(database, *, create=False):
    path = Path(database).with_suffix(".audit-key.sqlite3")
    if not create and not path.is_file():
        raise OperationConflict("Instance audit key is missing.")
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path if create else uri, uri=not create, timeout=10)) as connection, connection:
        if create:
            connection.execute("CREATE TABLE IF NOT EXISTS audit_key (id INTEGER PRIMARY KEY, secret BLOB NOT NULL)")
            connection.execute("INSERT OR IGNORE INTO audit_key VALUES (1, ?)", (secrets.token_bytes(32),))
        return connection.execute("SELECT secret FROM audit_key WHERE id = 1").fetchone()[0]


def _event_seal(key, operation_id, intent, previous, event):
    payload = json.dumps([operation_id, intent, previous, *event], ensure_ascii=False, separators=(",", ":"))
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _event_payload(connection, event):
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='operation_notes'").fetchone():
        row = connection.execute("SELECT note FROM operation_notes WHERE sequence=?", (event[0],)).fetchone()
        if row:
            return (*event, row[0])
    return event


def _verified_events(connection, operation_id, key, intent):
    rows = connection.execute("""
        SELECT e.sequence, e.actor, e.event, e.recorded_at, e.expires_at, s.seal
        FROM operation_events e LEFT JOIN operation_event_seals s USING (sequence)
        WHERE e.operation_id = ? ORDER BY e.sequence
    """, (operation_id,)).fetchall()
    previous = ""
    for row in rows:
        expected = _event_seal(key, operation_id, intent, previous, _event_payload(connection, tuple(row)[:-1]))
        if not isinstance(row[-1], str) or not hmac.compare_digest(expected, row[-1]):
            raise OperationConflict("Operation audit history failed integrity verification.")
        previous = expected
    return rows, previous


def _append_event(connection, operation_id, intent, key, previous, actor, event, recorded_at, expires_at=None, note=None):
    recorded_at = float(recorded_at)
    expires_at = float(expires_at) if expires_at is not None else None
    cursor = connection.execute("""
        INSERT INTO operation_events (operation_id, actor, event, recorded_at, expires_at)
        VALUES (?, ?, ?, ?, ?)
    """, (operation_id, actor, event, recorded_at, expires_at))
    sequence = cursor.lastrowid
    if note:
        connection.execute("CREATE TABLE IF NOT EXISTS operation_notes(sequence INTEGER PRIMARY KEY, note TEXT NOT NULL)")
        connection.execute("INSERT INTO operation_notes VALUES (?, ?)", (sequence, note))
    payload = _event_payload(connection, (sequence, actor, event, recorded_at, expires_at))
    seal = _event_seal(key, operation_id, intent, previous, payload)
    connection.execute("INSERT INTO operation_event_seals VALUES (?, ?)", (sequence, seal))


def _save_operation_result(connection, operation_id, result, key):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS operation_results (
            operation_id TEXT PRIMARY KEY,
            result_json TEXT NOT NULL,
            seal TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS operation_results_run_id
        ON operation_results (json_extract(result_json, '$.runId'))
    """)
    payload = json.dumps(result, ensure_ascii=False, allow_nan=False)
    seal = _event_seal(key, operation_id, "result", "", (payload,))
    connection.execute("""
        INSERT INTO operation_results VALUES (?, ?, ?)
        ON CONFLICT(operation_id) DO UPDATE SET result_json = excluded.result_json, seal = excluded.seal
    """, (operation_id, payload, seal))


def _release_task_claim(connection, operation_id):
    connection.execute("DELETE FROM operation_task_claims WHERE operation_id = ?", (operation_id,))


def record_running_operation(database, operation_id, result):
    with closing(sqlite3.connect(database, timeout=10)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        state = connection.execute("SELECT status FROM operations WHERE id = ?", (operation_id,)).fetchone()
        if state != ("executing",):
            raise OperationConflict("Operation is no longer executing.")
        _save_operation_result(connection, operation_id, result, _audit_key(database))
        _release_task_claim(connection, operation_id)


def reserve_operation(database, *, actor, request_key, action, target, parameters):
    """Persist a receipt before the caller attempts any side effect."""
    if not actor or not 1 <= len(request_key) <= 128:
        raise ValueError("An actor and a request key of 1–128 characters are required.")
    entry = entry_digest(parameters, database) if action in {"start", "restart"} else None
    digest = _intent_digest(action, target, parameters, entry)
    operation_id = uuid4().hex
    with closing(sqlite3.connect(database, timeout=10)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY,
                actor TEXT NOT NULL,
                request_key TEXT NOT NULL,
                intent_digest TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                UNIQUE (actor, request_key)
            )
        """)
        connection.execute("CREATE TABLE IF NOT EXISTS reviewed_entries (id TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        cursor = connection.execute("""
            INSERT INTO operations VALUES (?, ?, ?, ?, ?, ?, 'reserved', ?)
            ON CONFLICT(actor, request_key) DO NOTHING
        """, (operation_id, actor, request_key, digest, action, target, time.time()))
        row = connection.execute("""
            SELECT id, intent_digest, status FROM operations WHERE actor = ? AND request_key = ?
        """, (actor, request_key)).fetchone()
        if cursor.rowcount and entry:
            connection.execute("INSERT INTO reviewed_entries VALUES (?, ?)", (operation_id, entry))
        if row[1] != digest:
            raise OperationConflict("The request key already identifies a different operation.")
        return {"operationId": row[0], "status": row[2]}, cursor.rowcount == 1


def transition_operation(database, operation_id, *, actor, event, expires_at=None, parameters=None,
                         result=None, worker=None, note=None):
    """Change status and record the event in the same database transaction.

    Callers must authenticate the actor and authorize the requested event.
    """
    transitions = {
        "request_approval": ("reserved", "pending_approval"),
        "approve": ("pending_approval", "approved"),
        "reject": ("pending_approval", "rejected"),
        "invalidate": ("approved", "invalidated"),
        "claim": ("approved", "executing"),
        "claim_without_approval": ("reserved", "executing"),
        "succeed": ("executing", "succeeded"),
        "fail": ("executing", "failed"),
    }
    expected, desired = transitions[event]
    with closing(sqlite3.connect(database, timeout=10)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS operation_events (
                sequence INTEGER PRIMARY KEY,
                operation_id TEXT NOT NULL,
                actor TEXT NOT NULL,
                event TEXT NOT NULL,
                recorded_at REAL NOT NULL,
                expires_at REAL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS operation_task_claims (
                target TEXT PRIMARY KEY,
                operation_id TEXT NOT NULL UNIQUE
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS operation_event_seals (
                sequence INTEGER PRIMARY KEY, seal TEXT NOT NULL
            )
        """)
        row = connection.execute(
            "SELECT actor, status, action, target, intent_digest FROM operations WHERE id = ?", (operation_id,),
        ).fetchone()
        if row is None or row[1] != expected:
            return None
        if event not in {"approve", "reject"} and actor != row[0]:
            return None
        if event in {"approve", "reject"} and actor == row[0]:
            return None
        if parameters is not None and row[2] in {"start", "restart"}:
            entry = entry_digest(parameters, database)
        else:
            entry = None
        if parameters is not None and _intent_digest(row[2], row[3], parameters, entry) != row[4]:
            raise OperationConflict("Task configuration or entry file changed. Submit a new request.")
        now = time.time()
        if event == "request_approval" and (expires_at is None or not now < expires_at < float("inf")):
            raise ValueError("Approval must have a future expiration.")
        key = _audit_key(database, create=expected == "reserved")
        events, previous = _verified_events(connection, operation_id, key, row[4])
        if expected == "reserved" and events:
            raise OperationConflict("Operation already has audited changes.")
        if expected == "executing" and (not events or events[-1][2] not in {"claim", "claim_without_approval"}):
            raise OperationConflict("Operation has no verified execution claim.")
        if expected in {"pending_approval", "approved"}:
            # A status flag alone never authorizes execution.
            history = [entry[1:5] for entry in events]
            required = ["request_approval"] if expected == "pending_approval" else ["request_approval", "approve"]
            if [entry[1] for entry in history] != required or history[0][0] != row[0] or history[0][3] is None:
                raise OperationConflict("Approval event history does not match operation status.")
            deadline = history[0][3]
            if expected == "approved" and (history[1][0] == row[0] or not history[0][2] <= history[1][2] < deadline):
                raise OperationConflict("The approval event is invalid.")
            if now >= deadline:
                desired = "expired"
                event = "expire"
        if desired == "executing":
            claim = connection.execute("""
                INSERT INTO operation_task_claims (target, operation_id)
                VALUES (?, ?) ON CONFLICT(target) DO NOTHING
            """, (row[3], operation_id))
            if claim.rowcount != 1:
                return None
            if worker is not None:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS operation_workers (
                        operation_id TEXT PRIMARY KEY, pid INTEGER NOT NULL, created_at REAL NOT NULL
                    )
                """)
                connection.execute("INSERT INTO operation_workers VALUES (?, ?, ?)", (operation_id, *worker))
        connection.execute("UPDATE operations SET status = ? WHERE id = ?", (desired, operation_id))
        if note is not None and (not isinstance(note, str) or len(note) > 500):
            raise ValueError("Note exceeds 500 characters.")
        if event == "request_approval":
            entry = connection.execute("SELECT sha256 FROM reviewed_entries WHERE id=?", (operation_id,)).fetchone()
            if entry:
                note = "SHA256 " + entry[0]
        _append_event(connection, operation_id, row[4], key, previous, actor, event, now,
                      expires_at if event == "request_approval" else None, note=note)
        if result is not None:
            _save_operation_result(connection, operation_id, result, key)
        if expected == "executing":
            _release_task_claim(connection, operation_id)
        return desired


def recover_interrupted_operations(database, worker_is_running):
    """Close receipts only when their original worker is definitively gone."""
    if not Path(database).is_file():
        return 0
    with closing(sqlite3.connect(database, timeout=10)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'operation_workers'").fetchone():
            return 0
        workers = connection.execute("""
            SELECT operations.id, pid, operation_workers.created_at, operations.intent_digest
            FROM operations JOIN operation_workers ON operations.id = operation_workers.operation_id
            WHERE operations.status = 'executing'
        """).fetchall()
        interrupted = 0
        for operation_id, pid, created_at, intent in workers:
            if worker_is_running(pid, created_at) is not False:
                continue
            key = _audit_key(database)
            events, previous = _verified_events(connection, operation_id, key, intent)
            if not events or events[-1][2] not in {"claim", "claim_without_approval"}:
                raise OperationConflict("Operation has no verified execution claim.")
            connection.execute("UPDATE operations SET status = 'interrupted' WHERE id = ?", (operation_id,))
            _append_event(connection, operation_id, intent, key, previous, "system:recovery",
                          "worker_interrupted", time.time())
            _release_task_claim(connection, operation_id)
            interrupted += 1
        return interrupted


def list_reviewable_operations(database):
    path = Path(database)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as connection:
        connection.row_factory = sqlite3.Row
        has_events = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operation_events'").fetchone()
        if not has_events:
            return []
        return [dict(row) for row in connection.execute("""
            WITH reviewed AS (
                SELECT o.id AS operationId, o.actor, o.action, o.target, o.created_at,
                    CASE WHEN o.status IN ('pending_approval','approved') AND e.expires_at <= ?
                         THEN 'expired' ELSE o.status END AS status
                FROM operations o LEFT JOIN operation_events e
                  ON e.operation_id=o.id AND e.event='request_approval'
            )
            SELECT * FROM reviewed WHERE status IN ('pending_approval','approved','executing')
            OR operationId IN (SELECT id FROM operations ORDER BY created_at DESC LIMIT 250)
            ORDER BY status IN ('pending_approval','approved') DESC, created_at DESC
        """, (time.time(),))]


def read_operation(database, operation_id=None, *, actor=None, run_id=None, _connection=None, _key=None):
    """Read a receipt by operation or run ID, restricted to its owner if supplied."""
    if (operation_id is None) == (run_id is None):
        raise ValueError("Provide exactly one operation ID or run ID.")
    try:
        connection = _connection or sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    except sqlite3.OperationalError:
        if not Path(database).exists():
            return None
        raise
    from contextlib import nullcontext
    with (nullcontext(connection) if _connection else closing(connection)):
        if not _connection:
            connection.execute("BEGIN")
        connection.row_factory = sqlite3.Row
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'",
        )}
        if "operations" not in tables:
            return None
        if run_id is not None:
            if "operation_results" not in tables:
                return None
            match = connection.execute("""
                SELECT operation_id FROM operation_results WHERE json_extract(result_json, '$.runId') = ?
            """, (run_id,)).fetchone()
            if match is None:
                return None
            operation_id = match[0]
        row = connection.execute("""
            SELECT id AS operationId, actor, action, target, status, created_at, intent_digest
            FROM operations WHERE id = ?
        """, (operation_id,)).fetchone()
        if row is None or (actor is not None and row["actor"] != actor):
            return None
        receipt = dict(row)
        intent = receipt.pop("intent_digest")
        if "reviewed_entries" in tables:
            entry = connection.execute("SELECT sha256 FROM reviewed_entries WHERE id=?", (operation_id,)).fetchone()
            if entry:
                receipt["entrySha256"] = entry[0]
        receipt["events"] = []
        if receipt["status"] != "reserved":
            if not {"operation_events", "operation_event_seals"} <= tables:
                raise OperationConflict("Operation audit seals are missing.")
            events, _ = _verified_events(connection, operation_id, _key or _audit_key(database), intent)
            expected = {
                "pending_approval": {"request_approval"}, "approved": {"approve"},
                "rejected": {"reject"}, "invalidated": {"invalidate"}, "expired": {"expire"},
                "executing": {"claim", "claim_without_approval"}, "succeeded": {"succeed"},
                "failed": {"fail"}, "interrupted": {"worker_interrupted"},
            }
            if not events or events[-1][2] not in expected.get(receipt["status"], set()):
                raise OperationConflict("Operation status does not match its audit history.")
            if events[0][1] != receipt["actor"]:
                raise OperationConflict("Requester does not match signed audit history.")
            if receipt["status"] in {"pending_approval", "approved"} and time.time() >= events[0][4]:
                receipt["status"] = "expired"
            fields = ("sequence", "actor", "event", "recorded_at", "expires_at")
            receipt["events"] = [dict(zip(fields, event)) for event in events]
            if "operation_notes" in tables:
                for event in receipt["events"]:
                    note = connection.execute("SELECT note FROM operation_notes WHERE sequence=?", (event["sequence"],)).fetchone()
                    if note:
                        event["note"] = note[0]
            signed = receipt["events"][0].get("note", "")
            if (signed.startswith("SHA256 ") or "entrySha256" in receipt) and signed != "SHA256 " + receipt.get("entrySha256", ""):
                raise OperationConflict("Entry digest does not match signed request.")
        if "operation_results" in tables:
            result = connection.execute(
                "SELECT result_json, seal FROM operation_results WHERE operation_id = ?", (operation_id,),
            ).fetchone()
            if result:
                expected_seal = _event_seal(_key or _audit_key(database), operation_id, "result", "", (result[0],))
                if not hmac.compare_digest(expected_seal, result[1]):
                    raise OperationConflict("Operation result failed integrity verification.")
                receipt["result"] = json.loads(result[0])
        return receipt


def running_task_receipt(database, task_id):
    path = Path(database)
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'operation_results'").fetchone():
            return None
        row = connection.execute("""
            SELECT result_json FROM operations JOIN operation_results ON id = operation_id
            WHERE target = ? AND status IN ('executing', 'interrupted')
            ORDER BY created_at DESC LIMIT 1
        """, (str(task_id),)).fetchone()
        return json.loads(row[0]) if row else None


def run_index(database, history, *, actor=None, task_id=None, status=None, trigger=None,
              since=None, until=None, offset=0, limit=100, _all=False):
    """Merge desktop history and signed operations. Never include raw commands or log contents."""
    if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
        raise ValueError("Invalid pagination")
    if task_id is not None and (type(task_id) is not int or task_id < 1):
        raise ValueError("Invalid task ID")
    if any(v is not None and (not isinstance(v, str) or len(v) > 64) for v in (trigger, status)):
        raise ValueError("Invalid filter")
    if any(v is not None and (type(v) not in (int, float) or not 0 <= v < 253402300800) for v in (since, until)):
        raise ValueError("Invalid time")
    if since is not None and until is not None and until < since:
        raise ValueError("Invalid time range")
    rows = []

    def add(row):
        if task_id is not None and str(task_id) != str(row["task_id"]):
            return
        if (status and row["status"] != status) or (trigger and row["trigger"] != trigger):
            return
        when = row["start_time"] or 0
        if (since is not None and when < since) or (until is not None and when > until):
            return
        rows.append(row)

    for ident, records in history.items():
        for record in records:
            if not isinstance(record, dict):
                continue
            row = {field: record.get(field) for field in (
                "run_id", "task_name", "start_time", "stop_time", "duration", "status", "exit_code", "trigger")}
            add(dict(row, task_id=ident, operation_id=None, artifact_count=0))
    if Path(database).is_file() and (not trigger or trigger == "ai-approval"):
        with closing(sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            query = "SELECT id FROM operations WHERE (? IS NULL OR actor=?) AND (? IS NULL OR target=?)"
            key = _audit_key(database) if Path(database).with_suffix(".audit-key.sqlite3").is_file() else None
            for (ident,) in db.execute(query, (actor, actor, task_id, str(task_id))):
                receipt = read_operation(database, ident, actor=actor, _connection=db, _key=key)
                result = receipt.get("result") or {}
                start = result.get("startedAt")
                end = result.get("finishedAt")
                state = {"executing": "running", "succeeded": "success"}.get(receipt["status"], receipt["status"])
                add(dict(task_id=int(receipt["target"]), task_name=result.get("taskName"),
                         operation_id=ident, action=receipt["action"], run_id=result.get("runId"),
                         status=state, trigger="ai-approval", start_time=start or receipt["created_at"],
                         stop_time=end, duration=end-start if start and end else None,
                         exit_code=result.get("exitCode"), artifact_count=len(result.get("artifacts", []))))
    rows.sort(key=lambda r: (r["start_time"] or 0, r["run_id"] or r["operation_id"] or ""), reverse=True)
    return {"total": len(rows), "offset": offset, "items": rows if _all else rows[offset:offset+limit]}
