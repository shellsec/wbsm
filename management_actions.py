"""The exact maintenance operations delegated by the local WBSM owner."""
import base64
import ctypes
import json
import os
from pathlib import Path
import re
import stat
import sys
import threading
import time

import app_snapshots
import management_client as wire
import browser_runtime
import cua_runtime
import cua_session
import program_update
import remote_access as ra
import runtime_checks
from wbsm_window_worker import WindowWorker, WorkerUnavailable
from management_client import WINDOW_CAPTURE, SSH_WINDOW_CAPTURE, WINDOW_ACTIONS
from version import __version__


def _legacy_window_renderer():
    # Windows 10 1903/1909 has the original WGC HWND implementation. The
    # installed driver and WGC can both fail on these virtual displays.
    return sys.platform == "win32" and 18362 <= sys.getwindowsversion().build < 19041


# READ denotes no change to user configuration. Network checks can still take time.
READ = {"ssh.keys", "ssh.logs", "directories.list", "api.verify", "desktop.info",
        "desktop.verify", "browser.info", "program.check"}
BASE = {"browser.start", "browser.stop", "desktop.install", "desktop.stop", "api.start",
        "api.restart", "api.stop", "api.sync"}
ADMIN = {"browser.install", "browser.verify", "ssh.start", "ssh.restart", "ssh.startup", "ssh.audit"}
REQUIRES_ADMIN = ADMIN | {"ssh.keys", "directories.list", "ssh.logs", "ssh.forwarding", "ssh.port",
                          "ssh.key.add", "ssh.key.revoke", "directory.grant", "directory.revoke"}
OPTIONAL = {
    "keys": {"ssh.key.add", "ssh.key.revoke"},
    "forwarding": {"ssh.forwarding"},
    "directories": {"directory.grant", "directory.revoke"},
    "ports": {"ssh.port"},
    "updates": {"program.update"},
}
PARAMS = {
    "directory.grant": {"path", "permission"}, "directory.revoke": {"path"},
    "ssh.key.add": {"publicKey"}, "ssh.key.revoke": {"fingerprint"},
    "ssh.port": {"port", "previousPort"}, "ssh.forwarding": {"enabled", "targets"},
    "ssh.startup": {"enabled"}, "ssh.audit": {"enabled"},
}


def approved_directory(value, root):
    """Pin exact folders, never a caller-controlled suffix, link or drive root."""
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z]:[\\/][^:*?<>|\0]+", value):
        raise ValueError("Select a local folder, not a drive or network path.")
    path = Path(value)
    if ".." in path.parts or any(part.endswith((".", " ")) for part in path.parts[1:]):
        raise ValueError("Use an absolute directory without aliases.")
    protected = [Path(root).resolve(), Path(os.environ["SystemRoot"]), Path(os.environ["ProgramData"]),
                 Path(os.environ["LOCALAPPDATA"]) / "WindowsBatchScriptManager"]
    protected.extend(Path(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)") if k in os.environ)
    if path == Path(path.anchor) or any(path.is_relative_to(p) or p.is_relative_to(path) for p in protected):
        raise PermissionError("Choose a working directory outside Windows, application and WBSM directories.")
    for folder in (path, *path.parents):
        attrs = folder.lstat()
        if not stat.S_ISDIR(attrs.st_mode) or attrs.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("Choose a regular folder without junctions or links.")
    attrs = path.stat()
    if not attrs.st_ino:
        raise PermissionError("Cannot identify this folder.")
    return {"path": str(path), "identity": [attrs.st_dev, attrs.st_ino]}


def approved_targets(values):
    if not isinstance(values, list) or len(values) > 32:
        raise ValueError("Expected up to 32 approved host:port destinations.")
    result = []
    for value in values:
        if not isinstance(value, str) or value.count(":") != 1:
            raise ValueError("Use host:port.")
        target = ra._forward_target(*value.split(":"))
        if target in result:
            raise ValueError("Duplicate destination.")
        result.append(target)
    return result


def approvals_required(root):
    if os.environ.get("WBSM_REQUIRE_TASK_APPROVAL") == "1":
        return True
    try:
        data = json.loads((root / "api_config.json").read_text("utf-8-sig"))
        return not isinstance(data, dict) or data.get("require_task_approval") is True
    except FileNotFoundError:
        return False
    except (ValueError, OSError):
        return True


def custom_api(settings):
    key = settings.get("api_key") or ""
    return (settings.get("auth_enabled") is True and len(key) >= 16 and not any(c.isspace() for c in key)
            and key != "change-me-in-production")


def confirmed_default_api(settings):
    return (settings.get("auth_enabled") is True and settings.get("default_key_confirmed") is True
            and settings.get("api_key") == "change-me-in-production")


def _page(rows, args):
    offset = args.get("offset", 0)
    result = {"total": len(rows), "offset": offset}
    part = []
    for item in rows[offset:offset + 32]:
        if len(json.dumps(part + [item], ensure_ascii=False).encode()) > 35000:
            break
        part.append(item)
    if offset + len(part) < len(rows):
        if not part:
            raise ValueError("Single record too large.")
        result["nextOffset"] = offset + len(part)
    return part, result


def ssh_window_allowed(policy):
    """A saved management-key grant never implicitly delegates to all SSH logins."""
    saved = policy.get("sshWindowRevision")
    if not isinstance(saved, str):
        return False
    try:
        return saved == cua_session.grant_revision()
    except OSError:
        return False


class Operations:
    def __init__(self, core, policy, share=lambda: None, maintenance=lambda: False,
                 enrollment_current=lambda: True, main_widget=None):
        self.core, self.policy, self.share = core, policy, share
        self.root = core.CONFIG_PATH.parent.resolve()
        self.account = policy["account"]
        self.maintenance = maintenance
        self.enrollment_current = enrollment_current
        self.main_widget = main_widget
        self._window_worker = WindowWorker(main_widget)
        self._last_capture = "none"
        self._captured_hwnd = None
        self._app_stop = threading.Event()
        self._app_target = None
        self.app_notice = None

    def close(self):
        self._app_stop.set()
        self._window_worker.close()

    def app_summary(self, paused):
        return app_snapshots.summary(self.policy, paused, live=True)

    def check_app_delivery(self, grant):
        entry = app_snapshots.authorized(self.policy, grant)
        if self._app_stop.is_set() or self._app_target != app_snapshots.resolve(entry):
            raise PermissionError("window-changed")

    def window_health(self):
        return dict(worker=self._window_worker.state(), lastCapture=self._last_capture)

    def check_window_delivery(self):
        if (not self._captured_hwnd or self._window_worker.state() == "closed"
                or self._captured_hwnd != cua_session._main_window(self.main_widget)):
            raise PermissionError("wbsm-window-changed")

    def check_identity(self):
        if not self.enrollment_current():
            raise PermissionError("Management enrollment changed or was revoked.")
        info = ra._load_connection_info(identity_only=True)
        if (info.get("enabled") is not True or info.get("account") != self.account
                or cua_session.account_sid(self.account) != self.policy["sid"]):
            raise PermissionError("SSH enrollment changed or was disabled. Management suspended.")
        return info

    def window_readiness(self):
        """Snapshot for an already-authorized account. Never start Cua or bind an app."""
        state = "ready"
        try:
            if not cua_runtime.installed(cua_runtime.home()):
                state = "cua-not-installed"
            else:
                cua_session._main_window(self.main_widget)
        except (OSError, RuntimeError, ValueError) as exc:
            state = str(exc)
        session = self.share()
        shared = "off"
        if (session and session.account.casefold() == self.account.casefold()
                and not session.stop.is_set() and session.state in {"armed", "starting", "waiting", "connected"}):
            shared = session.state
        return state, shared

    def available(self):
        actions = set(READ)
        if not self.maintenance() and not approvals_required(self.root):
            actions.update(BASE | ADMIN)
            if self.main_widget and cua_runtime.supported():
                if self.policy.get("wbsmWindow") is True:
                    actions.add(WINDOW_CAPTURE)
                if ssh_window_allowed(self.policy):
                    actions.add(SSH_WINDOW_CAPTURE)
            for scope, names in OPTIONAL.items():
                if self.policy.get(scope):
                    actions.update(names)
        if not ctypes.windll.shell32.IsUserAnAdmin():
            actions.difference_update(REQUIRES_ADMIN)
        session = self.share()
        if not cua_runtime.supported():
            actions.difference_update({"desktop.install", "desktop.verify"})
        elif session and session.state != "ended":
            if ("desktop.install" in actions and session.account.casefold() == self.account.casefold()
                    and session.preapproved and not session.stop.is_set()
                    and session.state in {"armed", "waiting", "connected"} and session.valid()):
                actions.add("desktop.start")
            if session.state != "armed":
                actions.discard("desktop.install")
        if not program_update.installed_executable():
            actions.discard("program.update")
        return actions

    def status(self):
        info = self.check_identity()
        settings = self.core.read_api_server_launch_settings()
        desktop = cua_session.session_inventory(self.account, self.share())
        return {"version": __version__, "host": info["host"], "account": self.account,
                "administrator": bool(ctypes.windll.shell32.IsUserAnAdmin()),
                "maintenance": self.maintenance(), "approvalRequired": approvals_required(self.root),
                "actions": sorted(self.available()), "sshService": ra._service_status(),
                "ports": ra._connection_ports(info), "forwarding": ra._forward_status(info),
                "allowedTargets": self.policy.get("forwarding", []), "allowedPorts": self.policy.get("ports", []),
                "allowedDirectories": [{"path": d["path"], "permission": d["permission"]}
                                       for d in self.policy.get("directories", [])],
                "api": {"port": settings["port"], "customAuthentication": custom_api(settings),
                        "defaultKeyConfirmed": confirmed_default_api(settings)},
                "browser": ra._browser_handoff(self.account)["status"],
                "desktop": {"installed": desktop["installed"], "version": desktop["version"],
                            "wbsmWindowGranted": self.policy.get("wbsmWindow") is True,
                            "sshWindowGranted": SSH_WINDOW_CAPTURE in self.available(),
                            "controlAllowed": desktop["controlAllowed"], "permission": desktop.get("permission"),
                            "canReconnect": desktop.get("canReconnect", False),
                            "needsObservation": desktop.get("needsObservation", False),
                            "state": ("not-shared" if desktop["remote"] == "requires-local-share" else desktop["remote"]),
                            "interactiveDesktop": desktop.get("interactiveDesktop", False),
                            **{k: desktop[k] for k in ("startupAttempt", "startupDiagnostics", "testWindow",
                                                        "captureVerified", "captureDiagnostics") if k in desktop}}}

    def validate(self, action, args):
        if action in wire.APP_ACTIONS:
            if (not wire.valid_app_args(action, args) or not self.main_widget or self._app_stop.is_set()
                    or self.maintenance() or approvals_required(self.root)):
                raise PermissionError("Application snapshots unavailable in this session.")
            if action == wire.APP_REQUEST:
                if not app_snapshots.safe_name(args["app"]):
                    raise PermissionError("Application ineligible for a snapshot request.")
            elif action != wire.APP_LIST:
                entry = app_snapshots.authorized(self.policy, args["grant"])
                if (action == wire.APP_CAPTURE and entry.get("systemPicker") is True
                        and not custom_api(self.core.read_api_server_launch_settings())):
                    raise PermissionError("A custom API key is required for Windows picker grants.")
            return
        if action not in self.available():
            raise PermissionError("Action not available in the current Windows session or management scope.")
        if action in ("ssh.keys", "directories.list", "ssh.logs"):
            offset = args.get("offset", 0)
            if set(args) - {"offset"} or type(offset) is not int or not 0 <= offset <= 100000:
                raise ValueError("Provide an optional non-negative offset.")
            return
        if action == "ssh.forwarding" and set(args) == {"enabled"}:
            pass
        elif set(args) != PARAMS.get(action, set()):
            raise ValueError("Unexpected or missing arguments for " + action)
        if "enabled" in args and type(args["enabled"]) is not bool:
            raise ValueError("enabled must be a boolean.")
        if action == "ssh.forwarding":
            if not args["enabled"] and "targets" in args:
                raise ValueError("Disable forwarding without changing the saved targets.")
            if args["enabled"]:
                targets = approved_targets(args.get("targets", self.policy["forwarding"]))
                if not targets or not set(targets).issubset(self.policy["forwarding"]):
                    raise PermissionError("Use only allowedTargets from management status.")
        if action == "ssh.port":
            if not all(type(v) is int and 1 <= v <= 65535 for v in args.values()):
                raise ValueError("Specify the current and new port.")
            if args["port"] not in self.policy["ports"]:
                raise PermissionError("Port outside the authorized list.")
        if action.startswith("directory."):
            path = args["path"]
            grant = next((g for g in self.policy["directories"] if isinstance(path, str)
                          and g["path"].casefold() == path.casefold()), None)
            if grant is None or args.get("permission", "read") not in {"read", grant["permission"]}:
                raise PermissionError("Directory or permission exceeds the local grant.")
            if approved_directory(path, self.root)["identity"] != grant["identity"]:
                raise PermissionError("The approved directory has been replaced.")
        if action == "ssh.key.revoke" and not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", args["fingerprint"]):
            raise ValueError("Expected an SSH public key fingerprint.")
        if action == "ssh.key.add" and not isinstance(args["publicKey"], str):
            raise ValueError("Provide one SSH public key line.")

    def _configure(self, action, **args):
        # Never bring up a local UAC dialog on behalf of a remote request.
        result = ra._configure(dict(action=action, account=self.account, expectedSid=self.policy["sid"], **args),
                               elevate=False, timeout=90)
        if result.get("error"):
            raise RuntimeError(result["error"])
        return result

    def _ssh(self, action, args):
        if action in ("ssh.keys", "ssh.key.revoke"):
            if action == "ssh.key.revoke":
                data = self._configure("key-revoke", **args, keepOne=True)
            else:
                data = self._configure("key-list-for-copy")
            rows = [{k: row.get(k) for k in ("fingerprint", "comment")} for row in data["keys"]]
            part, page = _page(rows, args)
            return dict(page, keys=part)
        if action == "ssh.key.add":
            return ra.import_ssh_key(self.account, args["publicKey"], expected_sid=self.policy["sid"])
        if action in ("ssh.logs", "ssh.audit"):
            result = self._configure("ssh-audit") if action == "ssh.logs" else self._configure("sftp-audit", **args)
            events = [{"source": "OpenSSH", "message": item} for item in result.get("events", [])]
            events.extend({"source": f["name"], "message": line}
                          for f in result.get("files", []) for line in f.get("lines", []))
            rows, page = _page(events, args)
            return dict(events=rows, sftpAudit=result.get("sftpAudit"), eventError=result.get("eventError"), **page)
        if action == "directories.list":
            result = self._configure("list-directories")
            rows, page = _page(result.pop("directories"), args)
            return dict(result, directories=rows, **page)
        if action.startswith("directory."):
            name = "grant-directory" if action.endswith(".grant") else "revoke-directory"
            result = self._configure(name, **args)
            return dict(args, existingRule=bool(result.get("directoryGrantConflict")),
                        directories=result.get("directories", []))
        if action == "ssh.startup":
            return self._configure("service-startup", startWithApp=args["enabled"])
        if action in ("ssh.start", "ssh.restart"):
            ports = ra._connection_ports(self.check_identity())
            if not ports:
                raise ValueError("Check the enrolled SSH ports before starting the service.")
            result = self._configure("service-" + action.split(".")[1])
            return self._verified_ssh(result, ports, action == "ssh.restart")
        if action == "ssh.port":
            current = ra._connection_ports(self.check_identity())
            if current != [args["previousPort"]]:
                raise ValueError("SSH port changed. Refresh status first.")
            if current != [args["port"]]:
                self._configure("port", **args)
            ports = ra._connection_ports(self.check_identity())
            if ports != [args["port"]]:
                raise RuntimeError("The requested port is not active.")
            return {"ports": ports}
        if action == "ssh.forwarding":
            original = ra._saved_targets()
            if set(original) - set(self.policy["forwarding"]):
                raise PermissionError("Local destinations changed. Do not overwrite another administrator's policy.")
            enabled = args["enabled"]
            options = {}
            if enabled:
                targets = approved_targets(args.get("targets", self.policy["forwarding"]))
                options = dict(targets=targets, previous=original)
            current = ra._forward_status(self.check_identity())
            if ((not enabled and current.get("mode") == "disabled") or
                    (enabled and current.get("mode") == "approved" and current.get("targets") == targets)):
                return {"forwarding": current, "changed": False}
            applied = self._configure("forwarding", enabled=enabled, **options)["forwarding"]
            return {"forwarding": applied, "changed": True, "reconnect": True}
        raise ValueError("Unknown SSH operation.")

    def _verified_ssh(self, result, ports, restarted, timeout=10):
        """Check the listener owner, not just SCM state or a free-standing TCP probe."""
        if result.get("serviceStatus") != "Running":
            raise RuntimeError("OpenSSH did not report Running. Check ssh.logs before retrying.")
        ps = self.core.psutil
        deadline = time.monotonic() + timeout
        while True:
            try:
                service = ps.win_service_get("sshd")
                pid = service.pid()
                if pid and service.status() == "running":
                    proc = ps.Process(pid)
                    query = getattr(proc, "net_connections", None) or proc.connections
                    listeners = {item.laddr.port for item in query(kind="tcp") if item.status == ps.CONN_LISTEN}
                    if set(ports) <= listeners and service.pid() == pid and proc.is_running():
                        return dict(serviceStatus="Running", ports=ports, listeningPorts=sorted(listeners),
                                    verified=True, reconnect=restarted, pid=pid)
            except (ps.Error, OSError):
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError("OpenSSH reported Running but its listening ports could not be verified. "
                                   "Check ssh.logs and service status before retrying.")
            time.sleep(.25)

    def _api(self, action):
        core = self.core
        if not core.HAS_PSUTIL:
            raise RuntimeError("Install psutil to verify API ownership.")
        settings = core.read_api_server_launch_settings()
        port = settings["port"]
        pids = core.find_api_server_pids()
        if len(pids) > 1:
            raise RuntimeError("Multiple API processes found for this instance.")
        if action == "api.verify":
            healthy = bool(pids) and runtime_checks.check_started(core, core.psutil.Process(pids[0]), port)
            return {"running": bool(pids), "healthy": healthy, "port": port}
        if not (custom_api(settings) or confirmed_default_api(settings)):
            raise PermissionError("Enable authentication with a custom or explicitly confirmed default API key.")
        if action == "api.sync":
            outcome = runtime_checks.update_api(core, None, "local")
            state = outcome.get("status")
            if state not in {"updated", "current"}:
                reason = outcome.get("reason", state)
                raise RuntimeError(f"API sync not applied ({reason}). Existing script and settings preserved.")
            # A restarted API returns a Popen object. Only serialize its public PID.
            result = {k: v for k, v in outcome.items() if k != "process"}
            if outcome.get("process") is not None:
                result["pid"] = outcome["process"].pid
            return result
        if action == "api.start" and pids:
            state = self._api("api.verify")
            if not state["healthy"]:
                raise RuntimeError("An API process exists but failed verification. Check api.verify before restarting.")
            return state
        script = core.ensure_api_server_script_path()
        target = self.root / core.API_SERVER_SCRIPT_NAME
        bundled = Path(getattr(core.sys, "_MEIPASS", self.root)) / target.name
        if not script or Path(script) != target or runtime_checks.component(target, bundled)["status"] != "current":
            raise PermissionError("Only the current bundled API can be started. Run api.sync for an older stock copy.")
        if pids:
            cmd = core.psutil.Process(pids[0]).cmdline()
            if (len(cmd) < 2 or Path(cmd[1]).resolve() != target
                    or cmd[2:] != core.api_server_launch_args("local", settings)):
                raise PermissionError("Only the standard local API startup configuration can be restarted remotely.")
            if core.find_api_server_pids() != pids:
                raise RuntimeError("API process changed. Check status first.")
            core.stop_api_server_processes(None)
            if core.find_api_server_pids():
                raise RuntimeError("Could not stop the API.")
        if action == "api.stop":
            return {"running": False, "port": port}
        process = core.start_api_server("local")
        if not process or not runtime_checks.check_started(core, process, port):
            raise RuntimeError("Local API not healthy. Check the Python runtime and port owner.")
        return {"running": True, "healthy": True, "port": port, "pid": process.pid}

    def _browser(self, action, report):
        root = ra._browser_root()
        if action == "browser.install":
            browser_runtime.install_online(root, lambda path, exe: ra._probe_browser(path, exe, self.account),
                                           report, account=self.account)
        elif action == "browser.verify":
            record = browser_runtime.active_runtime(root)
            if not record or record.get("account") != self.account:
                raise RuntimeError("Install a verified browser for the current SSH account first.")
            runtime = root / record["directory"]
            ra._probe_browser(runtime, runtime / record["browser"], self.account)
        elif action in {"browser.start", "browser.stop"}:
            browser_runtime.toggle_captures(root, self.account, enabled=action == "browser.start")
        info = ra._browser_handoff(self.account)
        return {k: v for k, v in info.items() if k != "skill"}

    def _desktop(self, action, report):
        root, session = cua_runtime.home(), self.share()
        if session and session.account.casefold() != self.account.casefold():
            session = None
        if action in ("desktop.install", "desktop.start"):
            armed = session is not None and session.state == "armed"
            if action == "desktop.start" and not (
                    session and session.preapproved and session.state in ("armed","waiting","connected")
                    and session.valid()):
                raise PermissionError("No current application grant. Installation alone cannot grant desktop access.")
            if action == "desktop.install":
                if session and session.state not in ("ended", "armed"):
                    raise RuntimeError("Stop the Cua share before updating the driver.")
                cua_runtime.install(root, report)
            elif armed and not cua_runtime.installed(root):
                cua_runtime.install(root, report)
            if armed:
                # Never apply an earlier request to a grant created during a download.
                self.check_identity()
                if self.share() is not session or not session.valid() or "desktop.start" not in self.available():
                    raise PermissionError("Desktop grant expired or changed during setup.")
                if not cua_runtime.installed(root):
                    raise RuntimeError("The installed Cua driver could not be verified.")
                report("desktop.preflight")
                session.activate()
                deadline = time.monotonic() + 150
                while session.state == "starting" and not session.stop.wait(.15):
                    if time.monotonic() >= deadline:
                        session.close()
                        raise RuntimeError("Cua startup timed out. Read desktop.info before retrying.")
                if (self.share() is not session or session.state not in ("waiting","connected")
                        or not session.valid()):
                    raise RuntimeError("Cua did not become ready. Check desktop.info for startup diagnostics.")
        elif action == "desktop.verify":
            cua_runtime.verify(cua_runtime.executable(root).parent)
        elif action == "desktop.stop" and session:
            session.close()
        desktop = cua_session.session_inventory(self.account, session)
        if action == "desktop.info" and desktop.get("interactiveDesktop") and not desktop.get("testWindow"):
            # Only aggregate counts for a management owner. No names or titles.
            counts = {}
            try:
                eligible = cua_session.session_apps(counts=counts)
            except (OSError, RuntimeError):
                desktop["applicationDiscovery"] = "unavailable"
            else:
                counts["eligible"] = len(eligible)
                if session and session.preapproved and session.state in ("armed", "waiting", "connected"):
                    counts["availableInGrant"] = sum(session.apps.get(pid) == proc for pid, proc in eligible.items())
                desktop["applicationCounts"] = counts
        if desktop["remote"] == "waiting" and session.state == "waiting" and not session.stop.is_set():
            desktop["pipe"] = session.name
        return desktop

    def run(self, action, args, report, *, lease=None):
        if action == wire.APP_CAPTURE:
            def check():
                if not (lease and lease() and self.app_notice):
                    raise PermissionError("notice-unavailable")
                self.check_identity()
                self.validate(action, args)

            check()
            entry = app_snapshots.authorized(self.policy, args["grant"])
            self._app_target = None
            try:
                png, self._app_target = app_snapshots.capture(entry, check, self.app_notice, self._app_stop)
            except cua_runtime.DriverBusy:
                raise RuntimeError("cua-runtime-busy") from None
            return png
        if action in WINDOW_ACTIONS:
            def authorize():
                if self._window_worker.state() == "closed" or (action == SSH_WINDOW_CAPTURE and not (lease and lease())):
                    raise PermissionError("Management stopped.")
                self.check_identity()
                self.validate(action, args)
            authorize()
            report("desktop.wbsm.capture")
            self._last_capture = "failed"
            self._captured_hwnd = None
            try:
                hwnd = cua_session._main_window(self.main_widget)
                paint = _legacy_window_renderer()
                backend = "self-render" if paint else "cua"
                if not paint:
                    try:
                        png = self._window_worker.capture(authorize)
                    except WorkerUnavailable:
                        backend = "native"
                if backend != "cua":
                    # Never retry a denied capture or read a different target.
                    import wbsm_window_capture as native
                    authorize()
                    if hwnd != cua_session._main_window(self.main_widget):
                        raise PermissionError("wbsm-window-changed")
                    root = cua_runtime.home()
                    if not cua_runtime.installed(root):
                        raise RuntimeError("cua-not-installed")
                    with cua_runtime._runtime_lock(root, usage="wbsm"):
                        cua_runtime._validate(cua_runtime.executable(root).parent)
                        report("desktop.wbsm." + backend)
                        png = native.capture_main(self.main_widget, authorize, paint=paint)
                authorize()
                if hwnd != cua_session._main_window(self.main_widget):
                    raise PermissionError("wbsm-window-changed")
                self._last_capture = backend
                self._captured_hwnd = hwnd
                return base64.b64encode(png).decode("ascii")
            except cua_runtime.DriverBusy:
                raise RuntimeError("cua-runtime-busy") from None
        if action.startswith("api."):
            return self._api(action)
        if action.startswith(("ssh.", "director")):
            return self._ssh(action, args)
        if action.startswith("browser."):
            return self._browser(action, report)
        if action.startswith("desktop."):
            return self._desktop(action, report)
        if action == "program.check":
            release = program_update.check_release(__version__)
            return {"installed": __version__, "latest": release.version if release else __version__}
        if action == "program.update":
            operation = program_update.request_update(program_update.installed_executable(), __version__, "latest")
            return {"requested": "latest", "installed": __version__, "state": "queued", "operation_id": operation}
        raise ValueError("Unsupported management operation.")
