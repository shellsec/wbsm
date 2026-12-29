"""One-way, session-local GUI health. Never store a frame, credential or grant here.

Only the GUI writes this advisory heartbeat. No reader may use it as authority
for any operation. The mapping disappears when the GUI exits, including crashes.
"""
import json
import mmap
import time
import zlib

from management_client import instance_id

SIZE = 1024
FIELDS = {
    "listenerState": ("off", "starting", "ready", "retrying", "failed", "stopped"),
    "listenerReason": ("none", "enrollment-unavailable", "authorization-changed", "identity-unavailable",
                       "pipe-unavailable", "audit-unavailable", "listener-exited", "operation-finishing"),
    "windowGrant": ("not-configured", "not-granted", "keys-changed", "saved", "paused", "unknown"),
    "worker": ("idle", "starting", "capturing", "ready", "stopping", "closed"),
    "lastCapture": ("none", "cua", "native", "self-render", "failed"),
}


def _name(root):
    from cua_session import identity
    return "Local\\WBSM-GUI-Health-v1-" + instance_id(root) + "-" + identity()[0]


def _frame(manager):
    report = manager.listener_health()
    report["windowGrant"] = "not-configured"
    service = manager.service
    settings = manager.settings
    if settings:
        report["windowGrant"] = "not-granted"
        if isinstance(settings.get("sshWindowRevision"), str):
            from management_actions import ssh_window_allowed
            report["windowGrant"] = "saved" if ssh_window_allowed(settings) else "keys-changed"
            if report["windowGrant"] == "saved":
                if report["listenerState"] != "ready":
                    report["windowGrant"] = "unknown"  # persistent pause may not be loaded yet
                elif getattr(service, "window_paused", False) is True:
                    report["windowGrant"] = "paused"
    elif manager.fault:
        report["windowGrant"] = "unknown"
    report.update(worker="idle", lastCapture="none")
    if service and service.ops is not None:
        report.update(service.ops.window_health())
    # Strict fixed vocabulary in both directions. The writer never includes
    # raw fault strings, arbitrary status values, HWNDs, IDs or application data.
    data = {k: report[k] for k, allowed in FIELDS.items() if report.get(k) in allowed}
    if len(data) != len(FIELDS):
        raise ValueError("Unknown desktop health state")
    raw = json.dumps([time.monotonic(), data], separators=(",", ":")).encode("ascii")
    return (zlib.crc32(raw).to_bytes(4, "little") + raw).ljust(SIZE, b"\0")


def _decode(frame):
    raw = frame[4:].rstrip(b"\0")
    if not raw or zlib.crc32(raw) != int.from_bytes(frame[:4], "little"):
        return None
    try:
        stamp, data = json.loads(raw)
        if (type(stamp) not in (float, int) or not isinstance(data, dict) or
                set(data) != set(FIELDS) or any(data[k] not in allowed for k, allowed in FIELDS.items())):
            return None
        if not 0 <= time.monotonic() - stamp <= 15:
            return {"gui": "stale"}
        return dict(gui="reporting", **data)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return None


def read(root):
    result = {"instance": instance_id(root), "gui": "not-reporting"}
    try:
        with mmap.mmap(-1, SIZE, tagname=_name(root), access=mmap.ACCESS_READ) as view:
            # A concurrent tick can tear a frame. Only use a consistent copy.
            for _ in range(3):
                data = _decode(view[:])
                if data:
                    result.update(data)
                    break
    except (OSError, ValueError):
        result["gui"] = "unavailable"
    return result


class Monitor:
    """Lightweight Tk pulse; no task scheduling, network, or camera/capture work."""
    def __init__(self, manager):
        self.manager = manager
        self.view = None

    def tick(self, root):
        try:
            self.manager.supervise()
            if self.view is None:
                self.view = mmap.mmap(-1, SIZE, tagname=_name(self.manager.core.CONFIG_PATH.parent))
            self.view[:] = _frame(self.manager)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
            # Neither a broken diagnostic channel nor a transient registration
            # error should disable task management or cancel later recovery.
            pass
        finally:
            root.after(1500, self.tick, root)

    def close(self):
        if self.view is not None:
            self.view.close()
            self.view = None
