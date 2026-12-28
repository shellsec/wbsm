"""Tk-thread schedule coordinator. One durable cursor per task, separate from user config."""
from datetime import datetime, timedelta
from contextlib import closing
import json
from hashlib import sha256
import sqlite3

from schedule_engine import Plan, SECOND


class Cursor:
    def __init__(self, path, item, signature, now):
        self.path, self.ident, self.signature = path, item["id"], signature
        self.plan = p = Plan(item, now)
        self.active = False
        self.retry_at = None
        self.deferred = False
        self.attempt = self.count = 0
        with closing(sqlite3.connect(path, timeout=.3)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS slots(id INTEGER PRIMARY KEY, signature TEXT, next TEXT, count INTEGER)")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT next,count FROM slots WHERE id=? AND signature=?",
                             (self.ident, signature)).fetchone()
            self.next = p.slot(now.replace(microsecond=0))
            if row:
                self.count = row[1]
                if row[0] is None:
                    self.next = None
                else:
                    saved = datetime.fromisoformat(row[0])
                    if p.kind == "every_hours":
                        p.anchor = saved
                        p.start = saved
                    if saved >= now or p.catch:
                        self.next = saved
                    else:
                        self.next = p.slot(now.replace(microsecond=0))
            elif p.catch and p.kind in ("interval", "once"):
                self.next = p.slot(now, -1) or self.next
            self.save(db, self.next, self.count)

    def save(self, db, nxt, count):
        db.execute("INSERT OR REPLACE INTO slots VALUES (?,?,?,?)",
                   (self.ident, self.signature, nxt and nxt.isoformat(), count))

    def poll(self, now, busy):
        p = self.plan
        if now > p.end or now < p.start:
            return False
        if self.retry_at:
            if busy or now < self.retry_at:
                return False
            self.retry_at = None
            self.attempt += 1
            self.active = True
            return True
        if p.limit and self.count >= p.limit:
            return False
        if self.next and now >= self.next:
            if busy or self.active:
                if not p.skip:
                    self.deferred = True
                    return False  # defer one, never run concurrently
            # Consume before dispatch, including before a self-restart handoff.
            nxt = None if p.once else p.slot(now.replace(microsecond=0)+SECOND)
            due = (not self.active and not busy and
                   (p.catch or self.deferred or now-self.next < timedelta(seconds=2) or
                    (p.slot(now, -1) or datetime.min) >= now-timedelta(seconds=1)))
            with closing(sqlite3.connect(self.path, timeout=.3)) as db, db:
                changed = db.execute(
                    "UPDATE slots SET next=?,count=? WHERE id=? AND signature=? AND next=?",
                    (nxt and nxt.isoformat(), self.count+int(due), self.ident,
                     self.signature, self.next.isoformat())).rowcount
            self.deferred = False
            self.next = nxt
            if due and changed:
                self.count += 1
                self.attempt = 0
                self.active = True
                return True
        return False


def signature(item):
    return sha256(json.dumps({k:v for k,v in item.items() if k.startswith("schedule_")
                       or k in ("path", "script_type", "args", "work_dir", "cleanup_seal")},
                      sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def finish(app, item, success, now=None):
    c = getattr(app, "_plan_cursors", {}).get(item["id"])
    if not c or not c.active or c.signature != signature(item):
        return False
    c.active = False
    if not success and c.attempt < c.plan.retries and item.get("schedule_enabled"):
        c.retry_at = (now or datetime.now()) + timedelta(seconds=c.plan.delay)
        if hasattr(app, "status_var"):
            app.status_var.set(f"{item.get('name','')} · 重试 / Retry {c.attempt+1}/{c.plan.retries} · {c.retry_at:%H:%M:%S}")
        return True
    if c.plan.once and item.get("script_type") not in ("disk_cleanup", "restart_wbsm"):
        item["schedule_enabled"] = False
        app._save_config()
    return False


def tick(app, core, item, now):
    ident = item["id"]
    sig = signature(item)
    if not hasattr(app, "_plan_cursors"):
        app._plan_cursors = {}
    c = app._plan_cursors.get(ident)
    if not c or c.signature != sig:
        c = Cursor(core.CONFIG_PATH.with_suffix(".schedules.sqlite3"), item, sig, now)
        app._plan_cursors[ident] = c
    action = item.get("schedule_action", "start")
    busy = (item.get("_queued") or ident in getattr(app, "_disk_jobs", {}) or
            (item.get("script_type") == "restart_wbsm" and getattr(app, "_restart_pending", False)))
    if action in ("start", "启动") and not core.is_builtin_task(item):
        busy = busy or ident in getattr(app, "_task_active", {}) or (
            item.get("pid") and core.is_process_running(item["pid"]))
    if not c.poll(now, bool(busy)):
        return
    app._schedule_last_run[ident] = now.timestamp()
    label = {"start":"启动", "stop":"停止", "restart":"重启任务"}.get(action, action)
    args = (item, action, label, item["schedule_type"])
    delay = min(60, int(item.get("schedule_pre_delay", 0)))
    def dispatch(*values):
        if not c.active or app._plan_cursors.get(ident) is not c:
            return
        try:
            app._execute_schedule_action(*values)
        except Exception:
            finish(app, item, False)
            raise

    if delay > 0:
        app._defer_schedule(delay*1000, dispatch, *args)
    else:
        dispatch(*args)
