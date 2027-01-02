"""Local opt-in and ongoing visibility for this instance's delegated operations."""
import ctypes
from contextlib import closing
import os
import json
import secrets
import sqlite3
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from management_client import WINDOW_ACTIONS, APP_CAPTURE
from app_snapshot_ui import AppTab, Notices
import app_snapshots
from management_service import Enrollment, Service
from management_actions import (Operations, approved_directory, approved_targets, custom_api,
                                confirmed_default_api, approvals_required, ssh_window_allowed)
import cua_session
import remote_access as ra
from managed_dialog import ManagedDialog
from secret_ui import show_secret
from window_share import discard_ticket, keep_selected


class Management:
    _RETRY_DELAYS = (1, 2, 4, 8, 16, 30)
    _STABLE_SECONDS = 60

    def __init__(self, core, maintenance, *, data=None, api_settings=None, main_widget=None,
                 restart_snapshot=None):
        self.core = core
        self.main_widget = main_widget
        self.maintenance = maintenance
        self.api_settings = api_settings
        self.store = Enrollment(core.CONFIG_PATH.parent, data)
        self._policy_lock = threading.RLock()
        self._restart_snapshot = restart_snapshot if main_widget else None
        self._restart_lock = None
        self.share = lambda: None
        self.notices = Notices()
        self.settings = None
        self.service = None
        self.fault = ""
        self._closed = False
        self._retries = 0
        self._retry_at = None
        try:
            self.settings = self.store.read()
            if self.settings:
                self._start()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            self.fault = str(exc)

    def _start(self):
        # Capture this policy, never a later edit or another instance's policy.
        settings = self.settings
        def operations():
            ops = Operations(self.core, settings, lambda: self.share(), self.maintenance,
                              enrollment_current=lambda: self.store.read() == settings,
                              main_widget=self.main_widget)
            ops.app_notice = lambda name: self.notices.request(name, settings["account"])
            return ops
        self.service = Service(settings, self.store.database, operations_factory=operations,
                               save_apps=self._replace_apps,
                               before_ready=self._resume_selection if self.main_widget else None)
        self.service.start()

    def _resume_selection(self, service):
        # Run on the listener thread before accepting requests. A failed
        # listener startup may retry, but a consumed ticket never does.
        with self._policy_lock:
            if self._closed or service is not self.service or service.stopped.is_set():
                return
            snapshot, self._restart_snapshot = self._restart_snapshot, None
            keep = keep_selected(self.settings)
            if not snapshot and not keep:
                # Only the GUI owning the instance pipe may clear abandoned
                # tickets. A second GUI must not consume the first one's handoff.
                discard_ticket(self.store)
                return
            try:
                if keep:
                    service.ops.check_identity()
                    if not custom_api(self.core.read_api_server_launch_settings()):
                        discard_ticket(self.store)
                        return
                app_snapshots.selection.reconnect(self.store, self.settings, snapshot=snapshot,
                                                   paused=service.paused_apps, keep=keep)
            except (OSError, EOFError, ValueError, TypeError, KeyError, RuntimeError, ImportError,
                    AttributeError, OverflowError):
                # A stale picker handoff must never prevent unrelated management operations.
                discard_ticket(self.store)
                app_snapshots.selection.close()

    def _replace_apps(self, service, policy, rows):
        # The listener holds its operation lock. Do not call Tk or restart the
        # listener here. Refuse a racing GUI save instead of waiting on it.
        if not self._policy_lock.acquire(blocking=False):
            raise RuntimeError("Scope change in progress.")
        try:
            if (self._closed or service is not self.service or service.stopped.is_set()
                    or self.settings is not policy):
                raise PermissionError("Management enrollment changed.")
            saved = self.store.save(dict(policy, appSnapshots=rows), expected=policy)
            policy["appSnapshots"] = saved["appSnapshots"]
        finally:
            self._policy_lock.release()

    def listener_health(self):
        """Safe for diagnostics. No DPAPI, file or pipe access and no raw errors."""
        service = self.service
        reason = "none"
        if self._closed:
            state = "stopped"
        elif self.fault:
            state, reason = "failed", "enrollment-unavailable"
        elif not service:
            state = "off"
        elif self.active():
            state = "ready"
        elif not service.stopped.is_set():
            state = "starting"
        elif service.closed or not service.fault_code:
            state = "stopped"
        else:
            reason = service.fault_code
            if reason == "authorization-changed" or self._retries >= len(self._RETRY_DELAYS):
                state = "failed"
            else:
                state = "retrying"
                if service.active:
                    reason = "operation-finishing"
        return dict(listenerState=state, listenerReason=reason, listenerRetries=self._retries)

    def supervise(self):
        """Tk timer. Restart only failed listeners, never an operation or a grant."""
        service = self.service
        if not service or self._closed:
            return
        now = time.monotonic()
        if service.ready_at is not None and now - service.ready_at >= self._STABLE_SECONDS:
            self._retries = 0
        if self.listener_health()["listenerState"] != "retrying":
            return
        # Never mark an in-flight receipt interrupted while the old operation is
        # still completing. A fresh service does not reuse tickets or frames.
        if service.active or service.thread.is_alive():
            return
        if self._retry_at is None:
            self._retry_at = now + self._RETRY_DELAYS[self._retries]
        elif now >= self._retry_at:
            self._retry_at = None
            self._retries += 1
            self._start()

    def configure(self, settings, *, rotate=False, expected_apps=None):
        with self._policy_lock:
            if expected_apps is not None and (self.settings or {}).get("appSnapshots", []) != expected_apps:
                raise ValueError("应用授权已变化，请重新打开远程管理。 / App grants changed. Reopen management.")
            previous = self.settings or {}
            if ("computerUseEnabled" in previous and "computerUseEnabled" not in settings
                    and previous.get("account") == settings.get("account")
                    and previous.get("sid") == settings.get("sid")):
                settings = dict(settings, computerUseEnabled=previous["computerUseEnabled"] is True)
            self._configure(settings, rotate)

    def set_computer_use(self, account, enabled):
        """Local GUI switch. False asks the GUI to open the grant editor."""
        if type(enabled) is not bool:
            raise ValueError("请选择开启或关闭。 / Choose on or off.")
        with self._policy_lock:
            policy, service = self.settings, self.service
            if (not account or not policy or self.fault or account != policy.get("account")
                    or not policy.get("sid") or not policy.get("key") or not policy.get("appSnapshots")):
                return False
            if enabled:
                if not self.active():
                    return False
                try:
                    service.ops.check_identity()
                except PermissionError:
                    return False
                if not app_snapshots.has_saved_application(policy):
                    # Re-enabling cannot revive a Windows selection closed by disabling.
                    if (not app_snapshots.selection.transferable(policy, ())
                            or not custom_api(self.core.read_api_server_launch_settings())):
                        return False
                    picker = next(row for row in policy["appSnapshots"] if row.get("systemPicker") is True)
                    try:
                        app_snapshots.authorized(policy, picker["id"])
                        app_snapshots.resolve(picker, verify_binary=True)
                    except (OSError, RuntimeError, ValueError):
                        return False
            updated = dict(policy, computerUseEnabled=enabled)
            if service and not service.lock.acquire(blocking=False):
                # A readiness request may be waiting for Tk. The normal scope
                # save stops the old listener without blocking behind its lock.
                self._configure(updated, False)
                return True
            try:
                saved = self.store.save(updated, expected=policy)
                # Keep the live Operations policy and the saved enrollment identical.
                # No new key, no listener restart and no changes to per-app pauses.
                policy["computerUseEnabled"] = saved["computerUseEnabled"]
                if not enabled:
                    self._restart_snapshot = None
                    if service and service._ticket and service._ticket_app:
                        ticket = service._ticket
                        service._ticket = service._ticket_app = None
                        if ticket[3] == APP_CAPTURE and service._frame and service._frame[0] == ticket[2]:
                            service._clear_frame()
                    app_snapshots.selection.close()
                return True
            finally:
                if service:
                    service.lock.release()

    def _configure(self, settings, rotate):
        if (self.service and self.service.active and
                self.service.last_event not in (*WINDOW_ACTIONS, APP_CAPTURE)):
            raise RuntimeError("请等待当前操作完成。 / Wait for the active operation.")
        saved = self.store.save(settings, rotate=rotate, expected=... if self.fault else self.settings)
        self._stop_listener()
        self.settings, self.fault = saved, ""
        app_snapshots.selection.commit(saved)
        self._closed = False
        try:
            self._start()
        except (ValueError, OSError) as exc:
            self.fault = str(exc)
            raise

    def reserve_restart(self):
        """Keep new requests out between the last idle check and GUI shutdown."""
        service = self.service
        if not self.main_widget or not self.active():
            return True
        if service.active:
            return False
        if not app_snapshots.selection.transferable(self.settings, service.paused_apps):
            return True
        if self._restart_lock or not service.lock.acquire(blocking=False):
            return False
        if service.active or (service._frame and time.monotonic() < service._frame_deadline):
            service.lock.release()
            return False
        self._restart_lock = service.lock
        return True

    def cancel_restart(self):
        if self._restart_lock:
            self._restart_lock.release()
            self._restart_lock = None

    def close(self, *, restart=False, exiting_gui=False):
        try:
            # Reopen only the original, visibly shared, locally confirmed window.
            # Disabling management, a crash or a listener shutdown cannot opt in.
            keep = bool((restart or exiting_gui) and keep_selected(self.settings))
            transfer = restart or keep
            if transfer and not self._restart_lock:
                self.reserve_restart()
            if transfer and self._restart_lock and self.main_widget and self.active() and not self.service.active:
                if keep and not custom_api(self.core.read_api_server_launch_settings()):
                    return
                # Publish the ticket while still owning the instance pipe.
                # A fast replacement must not arrive before it is ready.
                app_snapshots.selection.detach(self.store, self.settings, snapshot=restart or None,
                                              paused=self.service.paused_apps, keep=keep)
        except (OSError, EOFError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            pass  # End the selection normally when the transfer fails.
        finally:
            try:
                self._stop_listener()
            finally:
                app_snapshots.selection.close()

    def _stop_listener(self):
        self._closed = True
        self._restart_snapshot = None
        self._retry_at = None
        self._retries = 0
        if self.service:
            self.service.stopped.set()
            self.cancel_restart()
            self.service.close()
            self.service = None

    def disable(self):
        with self._policy_lock:
            self.close()
            self.store.clear()
            self.settings, self.fault = None, ""
            self._closed = False

    def active(self):
        return bool(self.service and self.service.ready.is_set() and not self.service.stopped.is_set())

    def ssh_window_granted(self, account):
        return bool(account and self.active() and self.settings and self.settings.get("account") == account
                    and ssh_window_allowed(self.settings))

    def ssh_window_state(self, account):
        if self.ssh_window_granted(account):
            return "paused" if self.service.window_paused else "saved"
        if (self.active() and self.settings and self.settings.get("account") == account
                and isinstance(self.settings.get("sshWindowRevision"), str)):
            return "keys-changed"
        return "not-granted"

    def handoff(self, account):
        if not self.active() or self.settings["account"] != account:
            return None
        window = self.ssh_window_state(account)
        applications = app_snapshots.summary(self.settings, getattr(self.service,"paused_apps", ()))
        return {"instance": self.store.instance, "transport": "SSH", "keyEnvironment": "WBSM_MANAGEMENT_KEY",
                "wbsmWindowGranted": self.settings.get("wbsmWindow") is True,
                "computerUseEnabled": app_snapshots.computer_use_enabled(self.settings),
                "sshWindowGranted": window in ("saved", "paused"),
                "sshWindowState": window,
                **({"appSnapshots": applications} if applications else {}),
                "enrollCommand": "python remote_cli.py <alias> --enroll -",
                "statusCommand": "python remote_cli.py <alias> --manage status",
                "operationsCommand": "python remote_cli.py <alias> --manage history",
                "desktopHealthCommand": "python remote_cli.py <alias> --desktop-health",
                "desktopCommand": "python remote_cli.py <alias> --desktop",
                "mcpTool": "manage_remote_access", "keyIncluded": False}

    def history(self):
        if not self.store.database.exists():
            return []
        uri = self.store.database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as db:
            return db.execute("SELECT started,action,state,id FROM receipts ORDER BY rowid DESC LIMIT 50").fetchall()

    def prepare_api(self):
        """Only on explicit local request, only for an idle local API with no custom key."""
        core = self.core
        if self.api_settings is None or self.api_settings.get("access_scope", "local") != "local":
            raise PermissionError("请在 API 鉴权设置中单独配置。 / Use API authentication settings.")
        if self.maintenance() or not core.HAS_PSUTIL or core.find_api_server_pids():
            raise PermissionError("API 正在运行或暂时不可修改。 / Stop the API or finish maintenance first.")
        current = core.read_api_server_launch_settings()
        if confirmed_default_api(current) or current["api_key"] not in ("", "change-me-in-production", None):
            raise PermissionError("保留已确认的密钥。 / Existing API key preserved.")
        config = json.loads(core.API_CONFIG_PATH.read_text("utf-8-sig")) if core.API_CONFIG_PATH.exists() else {}
        if not isinstance(config, dict) or config.get("access_scope", "local") != "local":
            raise PermissionError("请检查现有 API 配置。 / Check API settings.")
        auth = {"enabled": True, "key": secrets.token_urlsafe(32), "default_key_confirmed": False}
        if not core.save_api_config(dict(config, auth=auth)):
            raise OSError("无法保存 API 配置。 / Cannot save API settings.")
        self.api_settings["auth"] = auth


def show(manager, parent, account, tr, changed, *, snapshots=False, enable_snapshots=False):
    saved = manager.settings or {}
    if saved.get("account") != account:
        saved = {}
    top = ManagedDialog(parent)
    top.transient(parent)
    top.protocol("WM_DELETE_WINDOW", top.destroy)
    top.grab_set()
    top.title(tr("远程管理", "Remote management"))
    body = ttk.Frame(top, padding=12)
    body.pack(fill="both", expand=True)
    title = top.variable()
    note = top.variable()
    ttk.Label(body, textvariable=title, font=("", 10, "bold")).pack(anchor="w", pady=(0, 7))
    tabs = ttk.Notebook(body)
    tabs.pack(fill="both", expand=True)
    basic, tunnel, directories, history = [ttk.Frame(tabs, padding=10) for _ in range(4)]
    for pane, label in [(basic, tr("管理范围", "Scope")), (tunnel, tr("中转与端口", "Forwarding & ports")),
                        (directories, tr("工作目录", "Folders")), (history, tr("操作记录", "History"))]:
        tabs.add(pane, text=label)

    applications = ttk.Frame(tabs, padding=10)
    tabs.add(applications, text=tr("应用截图", "App snapshots"))

    def label(pane, zh, en):
        ttk.Label(pane, text=tr(zh, en), wraplength=535, justify="left").pack(anchor="w", pady=(0, 7))

    admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    label(basic, "授权后，持有管理密钥的运维人员可经 SSH 或已鉴权的本机 API/MCP 管理本实例。退出 WBSM 时暂停，重新打开后恢复。",
          "With the management key, use SSH or the authenticated local API/MCP to manage this instance. Exiting WBSM pauses access until you reopen it.")
    label(basic, "可查询状态和记录、管理本机 API、准备浏览器和 Cua。管理员模式还允许启停审计、查看 SSH 日志与授权、启动和重启 SSH。控制桌面仍需本机授权。",
          "Inspect status and history, manage the local API and prepare browser and Cua components. Administrator mode also permits SSH logs, audit settings, grant lists and SSH start/restart. Desktop control needs a separate local grant.")
    if not admin:
        label(basic, "当前为普通权限。需要系统权限的操作不会弹出提权请求，启动管理员版 WBSM 后才可用。",
              "Standard user session. System actions require WBSM running as administrator. No remote elevation prompts.")
    if approvals_required(manager.core.CONFIG_PATH.parent) or manager.maintenance():
        label(basic, "维护模式或审批策略已限制为只读。", "Maintenance mode or approval policy currently permits reads only.")
    def prepare_api():
        if not messagebox.askyesno(top.title(), tr(
                "启用本机 API 鉴权并生成新的 API Key？原来使用默认密钥的调用需要更新。不会启动 API。",
                "Enable local API authentication and replace the default key? Existing clients need the new key. This does not start the API."),
                parent=top, default="no"):
            return
        try:
            manager.prepare_api()
            api_button.state(["disabled"])
            note.set(tr("已保存独立 API Key，可在「设置 → API / MCP 鉴权」复制。", "API key saved. Copy it in Settings → API / MCP authentication."))
        except (ValueError, OSError) as exc:
            note.set(str(exc))

    settings = manager.core.read_api_server_launch_settings()
    if confirmed_default_api(settings):
        label(basic, "已确认使用默认 API Key。请通过 SSH 访问本机 API。远程管理仍需管理密钥。",
              "Default API key confirmed. Use the local API via SSH. Management still needs the management key.")
    elif not custom_api(settings):
        label(basic, "请在鉴权设置中确认默认 API Key，或生成专用密钥。SSH 管理不依赖 API。",
              "Confirm the default key in authentication settings or generate a key. SSH management works independently.")
        api_button = ttk.Button(basic, text=tr("生成本机 API Key", "Generate local API key"), command=prepare_api)
        api_button.pack(anchor="w", pady=(0, 6))
    keys = top.variable(tk.BooleanVar, bool(saved.get("keys")))
    updates = top.variable(tk.BooleanVar, bool(saved.get("updates")))
    main_view = top.variable(tk.BooleanVar, saved.get("wbsmWindow") is True)
    ssh_view = top.variable(tk.BooleanVar, ssh_window_allowed(saved))
    try:
        revision = cua_session.grant_revision()
    except OSError:
        revision = None
    use = top.variable(tk.BooleanVar, enable_snapshots or saved.get("computerUseEnabled", True) is True)
    ttk.Checkbutton(applications, text=tr("启用应用截图", "Enable app snapshots"),
                    variable=use).pack(anchor="w", pady=(0, 4))
    label(applications, "关闭后保留应用名单和暂停状态，Windows 系统选窗共享会结束。",
          "Turning off retains grants and pauses, and ends active Windows picker sharing.")
    app_tab = AppTab(top, applications, saved, manager, account, revision, tr)
    if snapshots:
        tabs.select(applications)
    ttk.Checkbutton(basic, text=tr("允许添加和撤销 SSH 公钥（保留最后一把）", "Allow SSH key changes (keep the last key)"),
                    variable=keys).pack(anchor="w")
    ttk.Checkbutton(basic, text=tr("允许请求 WBSM 官方更新", "Allow official WBSM update requests"),
                    variable=updates).pack(anchor="w")
    ttk.Checkbutton(basic, text=tr("允许 SSH 账号通过 API 截取本实例主窗口（仅查看）",
                                   "Allow SSH account + local API to view this WBSM window"),
                    variable=ssh_view).pack(anchor="w", pady=(5, 0))
    ttk.Checkbutton(basic, text=tr("允许管理密钥通过 API 截取本实例主窗口（仅查看）",
                                   "Allow management key + API to view this WBSM window"),
                    variable=main_view).pack(anchor="w")
    label(basic, "两种方式均需 API 主密钥。SSH 授权适用于该账号的所有登录，可远程暂停和恢复，重启保留暂停。公钥变更需重新授权。截图含任务、地址和日志。取消勾选并保存可撤销。",
          "Both need the primary API key. All logins to this SSH account can pause and resume snapshots. A pause survives restarts. Key changes require fresh consent. Images may show tasks, addresses and logs. Uncheck and save to revoke.")
    label(tunnel, "允许中转的目标，每行一个主机名或 IPv4 和端口，如 linux.example.com:22。留空禁止远程调整转发。保存管理范围不会立即修改 SSH。",
          "Enter one allowed host:port per line, e.g. linux.example.com:22. Leave empty to disallow remote forwarding changes. Saving this scope does not modify SSH.")
    targets = tk.Text(tunnel, height=6, width=54, wrap="none")
    targets.pack(fill="x")
    targets.insert("1.0", "\n".join(saved.get("forwarding", [])))

    def existing():
        try:
            values = ra._saved_targets()
            targets.delete("1.0", "end")
            targets.insert("1.0", "\n".join(values))
        except (OSError, ValueError) as exc:
            note.set(str(exc))

    ttk.Button(tunnel, text=tr("填入现有中转目标", "Use saved destinations"), command=existing).pack(anchor="w", pady=3)
    label(tunnel, "可切换的 SSH 入口端口，用逗号分隔。留空禁止远程改端口。切换前需先确认网络可达。",
          "Allowed SSH listener ports, comma-separated. Leave empty to prevent port changes. Verify the network route first.")
    ports = ttk.Entry(tunnel)
    ports.pack(fill="x")
    ports.insert(0, ", ".join(map(str, saved.get("ports", []))))
    label(directories, "仅委托下列具体目录。保存范围不会更改现有文件权限。移出列表会阻止后续远程变更，已有授权请在「授权目录」撤销。",
          "Delegate only these exact folders. Saving this list does not change file permissions. Removing a folder blocks future remote changes. Revoke existing access under Directory Access.")
    grants = list(saved.get("directories", []))
    table = ttk.Treeview(directories, columns=("path", "mode"), show="headings", height=6)
    table.heading("path", text=tr("目录", "Folder"))
    table.heading("mode", text=tr("最高权限", "Maximum access"))
    table.column("path", width=350)
    table.column("mode", width=130)
    table.pack(fill="both", expand=True)
    controls = ttk.Frame(directories)
    controls.pack(fill="x", pady=5)

    def draw():
        table.delete(*table.get_children())
        for i, item in enumerate(grants):
            mode = tr("允许修改", "Modify") if item["permission"] == "modify" else tr("只读", "Read only")
            table.insert("", "end", iid=str(i), values=(item["path"], mode))

    def add(permission):
        try:
            selected = ra._pick_grant_directories(top)
            if not selected:
                return
            items = [approved_directory(path, manager.core.CONFIG_PATH.parent) for path in selected]
            new = {os.path.normcase(item["path"]): item for item in grants}
            for item in items:
                new[os.path.normcase(item["path"])] = dict(item, permission=permission)
            if len(new) > 100:
                raise ValueError("最多 100 个目录 / Up to 100 folders")
            grants[:] = new.values()
            draw()
        except (ValueError, OSError) as exc:
            note.set(str(exc))
        finally:
            top.grab_set()

    def remove():
        for idx in sorted(map(int, table.selection()), reverse=True):
            grants.pop(idx)
        draw()

    draw()
    for name, command in [(tr("添加只读目录", "Add read only"), lambda: add("read")),
                          (tr("添加可修改目录", "Add modify"), lambda: add("modify")),
                          (tr("移出列表", "Remove"), remove)]:
        ttk.Button(controls, text=name, command=command).pack(side="left", padx=(0, 5))
    events = ttk.Treeview(history, columns=("time", "action", "state", "id"), show="headings", height=8)
    for key, heading, width in [("time", tr("时间", "Time"), 130), ("action", tr("操作", "Operation"), 140),
                                ("state", tr("状态", "State"), 100), ("id", tr("编号", "ID"), 120)]:
        events.heading(key, text=heading)
        events.column(key, width=width)
    events.pack(fill="both", expand=True)

    def refresh(event=None):
        if tabs.index("current") != 3:
            return
        events.delete(*events.get_children())
        try:
            for ts, action, state, ident in manager.history():
                events.insert("", "end", iid=ident, values=(time.strftime("%m-%d %H:%M:%S", time.localtime(ts)),
                                                            action, state, ident[:12]))
        except sqlite3.Error as exc:
            note.set(str(exc))

    def copy_value(value):
        top.clipboard_clear()
        top.clipboard_append(value)

    ttk.Button(history, text=tr("刷新", "Refresh"), command=refresh).pack(side="left")
    ttk.Button(history, text=tr("复制操作编号", "Copy operation ID"),
               command=lambda: events.selection() and copy_value(events.selection()[0])).pack(side="left", padx=6)
    tabs.bind("<<NotebookTabChanged>>", refresh)
    ttk.Label(body, textvariable=note, wraplength=535, justify="left").pack(anchor="w", pady=(6, 3))
    label(body, "点「关闭窗口」或右上角 × 只关窗口，已保存的授权和密钥继续有效。未保存的修改会丢失。",
          "Close window or × keeps saved permissions and keys active. Unsaved changes are discarded.")
    bar = ttk.Frame(body)
    bar.pack(fill="x")

    observed = None

    def current_state():
        return dict(manager.listener_health(), window=manager.ssh_window_state(account),
                    app_pauses=getattr(manager.service, "paused_apps", ()))

    def display():
        nonlocal observed
        observed = current_state()
        state = (tr("正在恢复", "Retrying") if observed["listenerState"] == "retrying" else
                 tr("已开启", "On") if manager.active() else
                 tr("未就绪", "Not ready") if manager.settings else tr("未开启", "Off"))
        window = {"saved": tr("SSH 主窗口已授权", "SSH window granted"),
                  "paused": tr("SSH 主窗口已暂停", "SSH snapshots paused"),
                  "keys-changed": tr("SSH 公钥需复核", "Recheck SSH keys")
                  }.get(observed["window"], tr("SSH 主窗口未授权", "No SSH window grant"))
        title.set(f"{account}   ·   {state}   ·   {window}   ·   {manager.store.instance[:10]}")
        for control in (view, copy):
            control.state(["!disabled"] if key_available() else ["disabled"])
        off.state(["!disabled"] if manager.settings or manager.fault else ["disabled"])
        rotate.state(["!disabled"] if manager.settings else ["disabled"])
        save.configure(text=tr("保存范围", "Save scope") if manager.settings else tr("启用远程管理", "Enable management"))
        problem = manager.fault or (manager.service and manager.service.fault)
        if problem:
            note.set(problem)

    def observe():
        health = current_state()
        if observed != health:
            if observed and observed["app_pauses"] != health["app_pauses"]:
                app_tab.draw()
                changed()
            if observed and observed["window"] != health["window"] and health["window"] in ("paused", "saved"):
                note.set(tr("主窗口截图已暂停，远程恢复后可用。", "SSH snapshots paused until resumed.")
                         if health["window"] == "paused" else tr("SSH 主窗口截图已授权。", "SSH snapshots authorized."))
            elif health["window"] == "keys-changed":
                note.set(tr("公钥已变更或无法核实。请核对公钥后重新打开本窗口并授权。",
                            "SSH keys changed or could not be verified. Review the keys and reopen this dialog to grant access."))
            elif observed and observed["window"] != health["window"]:
                note.set(tr("SSH 主窗口截图未授权或通道不可用。", "No active SSH window grant or listener unavailable."))
            if observed and health["listenerState"] == "ready" and health["listenerRetries"] and observed["listenerState"] != "ready":
                note.set(tr("远程管理通道已恢复。上次操作未自动重发，请先检查回执。",
                            "Management reconnected. Check the last receipt. No request was replayed."))
                changed()
            display()
        top.after(1000, observe)

    def finish():
        if manager.service and not manager.service.ready.is_set():
            top.after(80, finish)
            return
        if manager.active() and app_tab.rows and not app_snapshots.computer_use_enabled(manager.settings):
            note.set(tr("应用截图已关闭，原授权名单和暂停状态已保存。",
                        "App snapshots off. Saved the application list and individual pauses."))
        elif manager.active() and not app_tab.rows and snapshots:
            note.set(tr("尚未添加应用，Computer Use 未启用。", "No applications saved. Computer Use is off."))
        elif manager.active() and any(r.get("systemPicker") for r in app_tab.rows) and not (
                app_snapshots.selection.transferable(manager.settings, getattr(manager.service, "paused_apps", ()))):
            note.set(tr("配置已保存。管理员窗口未在共享，需截图时请选中该行，点「重新授权」并完成系统选窗。",
                        "Settings saved. Elevated window not shared. To take snapshots, select its row, renew and pick it in Windows."))
        elif manager.active() and app_tab.rows:
            n = len(app_tab.rows)
            note.set(tr(f"已保存 {n} 个应用的截图设置。可关闭远程运维，已授权窗口就绪后无需逐次确认。",
                        f"Saved snapshot settings for {n} apps. You can close Remote Access. Ready windows need no further confirmation."))
        elif manager.ssh_window_state(account) == "paused":
            note.set(tr("已保存授权。主窗口截图仍暂停，可远程恢复。", "Grant saved. SSH snapshots remain paused until resumed."))
        elif manager.ssh_window_granted(account):
            note.set(tr("截图已授权。点「关闭窗口」，再关闭「远程运维」，只保留 WBSM 主窗口可见。",
                        "Snapshots enabled. Click Close window, then close Remote Access. Keep the WBSM main window visible."))
        elif manager.active():
            note.set(tr("远程管理已开启，SSH 主窗口截图未授权。需要管理密钥时请单独复制并妥善保管。",
                        "Management enabled without SSH window access. If needed, copy and store the management key separately."))
        display()
        changed()

    def apply(renew=False):
        if renew and not messagebox.askyesno(top.title(), tr("重置后旧管理密钥将失效。继续？",
                "Reset the management key and invalidate the old one?"), parent=top, default="no"):
            return
        try:
            values = approved_targets([v.strip() for v in targets.get("1.0", "end").splitlines() if v.strip()])
            ports_text = [p.strip() for p in ports.get().replace("，", ",").split(",") if p.strip()]
            if len(ports_text) > 32 or any(not p.isascii() or not p.isdecimal() or not 1 <= int(p) <= 65535 for p in ports_text):
                raise ValueError(tr("请输入不超过 32 个有效端口。", "Enter up to 32 valid ports."))
            fresh = ra._load_connection_info(identity_only=True)
            if fresh.get("enabled") is not True or account != fresh.get("account"):
                raise ValueError(tr("请先启用 SSH 并刷新账号。", "Enable SSH and refresh the account."))
            for item in grants:
                if approved_directory(item["path"], manager.core.CONFIG_PATH.parent)["identity"] != item["identity"]:
                    raise ValueError(tr("目录已变化，请重新选择。", "A directory changed. Select it again."))
            if ssh_view.get() and (not isinstance(revision, str) or revision != cua_session.grant_revision()):
                raise ValueError(tr("公钥授权已变化或无法核对，请重新打开远程管理。", "SSH enrollment changed or unavailable. Reopen Remote management."))
            sid = cua_session.account_sid(account)
            if any(r.get("keepSharing") is True and r["id"] not in app_tab.known for r in app_tab.rows):
                if not use.get() or not custom_api(manager.core.read_api_server_launch_settings()):
                    raise ValueError(tr("保留共享需要启用 Computer Use 和自定义 API 密钥鉴权。",
                                        "Enable Computer Use and custom API key authentication to keep sharing."))
            scope = {}
            if app_tab.rows or not use.get() or "computerUseEnabled" in saved:
                scope["computerUseEnabled"] = use.get()
            manager.configure(dict(account=account, sid=sid, keys=keys.get(), appSnapshots=app_tab.policy(sid), **scope,
                                   updates=updates.get(), forwarding=values, ports=sorted(set(map(int, ports_text))),
                                   directories=grants, wbsmWindow=main_view.get(),
                                   sshWindowRevision=revision if ssh_view.get() else None),
                              rotate=renew or bool(manager.fault), expected_apps=app_tab.original)
            app_tab.committed()
            note.set(tr("正在检查管理通道…", "Checking management channel…"))
            finish()
        except (ValueError, RuntimeError, OSError) as exc:
            note.set(str(exc))
            display()

    def key_available():
        return manager.active() and manager.settings and manager.settings.get("account") == account

    def view_key():
        if key_available():
            show_secret(top, tr, tr("管理密钥", "Management key"), manager.settings["key"],
                        copy_key, revealed=True)

    def copy_key():
        if key_available():
            copy_value(manager.settings["key"])
            note.set(tr("管理密钥已复制。请存入控制端的安全环境变量，勿粘贴到聊天。", "Copied. Use a secret environment variable. Do not paste into chat."))

    def disable():
        if messagebox.askyesno(tr("停用远程管理", "Disable remote management"), tr(
                "要停用远程管理并作废管理密钥吗？本实例的管理授权、应用及主窗口截图授权将被移除。SSH/SFTP 不受影响，已开始的操作可能继续完成。\n\n只想关闭窗口？请选择「否」，再点「关闭窗口」或右上角 ×。",
                "Disable management and revoke its key? This removes management, app and main-window snapshot grants for this instance. SSH/SFTP stays unchanged. In-flight work may finish.\n\nTo keep access, choose No, then Close window or ×."),
                default="no", parent=top):
            try:
                manager.disable()
                app_tab.committed(disabled=True)
                note.set(tr("远程管理已关闭，旧密钥已失效。", "Management disabled and key revoked."))
                finish()
            except OSError as exc:
                note.set(str(exc))

    view = ttk.Button(bar, text=tr("查看管理密钥", "View key"), command=view_key)
    copy = ttk.Button(bar, text=tr("复制管理密钥", "Copy key"), command=copy_key)
    rotate = ttk.Button(bar, text=tr("重置密钥", "Reset key"), command=lambda: apply(True))
    off = ttk.Button(bar, text=tr("停用管理并作废密钥", "Disable and revoke key"), command=disable)
    save = ttk.Button(bar, command=apply)
    for btn in (view, copy, rotate, off):
        btn.pack(side="left", padx=(0, 6))
    ttk.Button(bar, text=tr("关闭窗口", "Close window"), command=top.destroy).pack(side="right", padx=(6, 0))
    save.pack(side="right", padx=(10, 0))
    if snapshots:
        note.set(tr("请核对「管理范围」。选择窗口后，点「保存范围」或「启用远程管理」完成授权。",
                    "Review Scope. After selecting windows, choose Save scope or Enable management to grant access."))
    else:
        note.set(tr("修改勾选项后请保存。Cua 应用共享和本工具主窗口截图分别授权。",
                    "Save changes to apply them. App sharing and WBSM window snapshots use separate grants."))
    display()
    top.after(1000, observe)
    return top
