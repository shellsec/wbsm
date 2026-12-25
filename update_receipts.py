"""Per-installation program update queue and receipts for the packaged desktop."""
from contextlib import closing, contextmanager
import os
import re
import sqlite3
import time
from uuid import uuid4


def database(exe):
    return exe.with_suffix(".update.sqlite3")


@contextmanager
def _store(exe, *, setup=False, lock=True):
    try:
        with closing(sqlite3.connect(database(exe), timeout=1 if lock else 0.1)) as db, db:
            db.row_factory = sqlite3.Row
            if lock:
                db.execute("BEGIN IMMEDIATE")
            if setup:
                db.execute("""CREATE TABLE IF NOT EXISTS manager(
                    id INTEGER PRIMARY KEY, pid INTEGER, created REAL, version TEXT)""")
                db.execute("""CREATE TABLE IF NOT EXISTS updates(
                    id TEXT PRIMARY KEY, previous TEXT, requested TEXT, target TEXT, state TEXT,
                    error TEXT, updated REAL, finished INTEGER DEFAULT 0)""")
            yield db
    except sqlite3.Error as exc:
        raise OSError("Update queue unavailable. Check the installation directory.") from exc


def _alive(manager, exe):
    if not manager:
        return False
    import psutil
    try:
        process = psutil.Process(manager["pid"])
        return (process.create_time() == manager["created"]
                and os.path.samefile(process.exe(), exe) and process.is_running())
    except (psutil.Error, OSError, ValueError):
        return False


def available(exe, version):
    if not database(exe).exists():
        return False
    with _store(exe, lock=False) as db:
        manager = db.execute("SELECT * FROM manager WHERE id=1").fetchone()
        return bool(manager and manager["version"] == version and _alive(manager, exe))


def register(exe, version, operation_id=None):
    """Only a restarted GUI with the expected version can complete an install."""
    import psutil
    pid = os.getpid()
    created = psutil.Process(pid).create_time()
    with _store(exe, setup=True) as db:
        previous = db.execute("SELECT * FROM manager WHERE id=1").fetchone()
        if previous and previous["pid"] != pid and _alive(previous, exe):
            return False
        db.execute("INSERT OR REPLACE INTO manager VALUES(1,?,?,?)", (pid, created, version))
        if operation_id and re.fullmatch("[0-9a-f]{32}", operation_id):
            db.execute("""UPDATE updates SET state='succeeded',finished=1,updated=?
                       WHERE id=? AND finished=0 AND state='installing' AND target=?""",
                       (time.time(), operation_id, version))
        db.execute("""UPDATE updates SET state='failed', error='interrupted',finished=1,updated=?
                   WHERE finished=0 AND (state != 'queued' OR previous != ?)""", (time.time(), version))
    return True


def enqueue(exe, version, requested, *, require_manager):
    with _store(exe, setup=True) as db:
        manager = db.execute("SELECT * FROM manager WHERE id=1").fetchone()
        if require_manager and (not manager or manager["version"] != version or not _alive(manager, exe)):
            raise RuntimeError("No running WBSM desktop for this installation.")
        now = time.time()
        db.execute("""UPDATE updates SET state='failed',error='queue_expired',finished=1
                   WHERE state='queued' AND updated<? AND finished=0""", (now - 300,))
        busy = db.execute("SELECT id FROM updates WHERE finished=0").fetchone()
        if busy:
            raise FileExistsError(busy["id"])
        op = uuid4().hex
        db.execute("""INSERT INTO updates(id,previous,requested,state,updated)
                     VALUES(?,?,?,'queued',?)""", (op, version, requested, now))
        db.execute("DELETE FROM updates WHERE rowid NOT IN (SELECT rowid FROM updates ORDER BY rowid DESC LIMIT 32)")
    return op


def claim(exe, version):
    if not database(exe).is_file():
        return None
    # The idle UI poll should not take a write lock or change the database.
    with _store(exe, lock=False) as db:
        manager = db.execute("SELECT pid FROM manager WHERE id=1").fetchone()
        if manager and manager["pid"] != os.getpid():
            return None
        row = db.execute("SELECT * FROM updates WHERE finished=0 AND state='queued'").fetchone()
        if not row:
            return None
        op, requested = row["id"], row["requested"]
        now = time.time()
        if (row["previous"] != version or now - row["updated"] > 300 or
                not isinstance(requested, str) or not re.fullmatch(r"latest|[0-9]+\.[0-9]+\.[0-9]+", requested)):
            db.execute("""UPDATE updates SET state='failed',error='queue_expired',finished=1
                       WHERE id=? AND state='queued'""", (op,))
            return None
        claimed = db.execute("""UPDATE updates SET state='checking',updated=?
                             WHERE id=? AND state='queued' AND finished=0""", (now, op))
        if not claimed.rowcount:
            return None
        return op, requested


def record(exe, operation_id, state, *, target=None, error=None):
    """Only fixed stage/error names are recorded. Never persist exception messages."""
    finished = int(state in ("failed", "current"))
    with _store(exe) as db:
        db.execute("""UPDATE updates SET state=?, target=COALESCE(?,target), error=?,updated=?,finished=?
                   WHERE id=? AND finished=0""", (state, target, error, time.time(), finished, operation_id))
