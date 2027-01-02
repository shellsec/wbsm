"""Attended desktop sharing controls for Remote Access."""
import json
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import app_snapshots
import cua_runtime as rt
import cua_session as cs
from managed_dialog import ManagedDialog


def attach(dialog, connection, service, authorized, copy, handoff, display, endpoints,
           *, extras, endpoint_row, tr, manager=None, open_snapshots=None):
    bar = ttk.LabelFrame(dialog, text=tr("Computer Use · AI 桌面操作", "Computer Use"), padding=(8, 5))
    bar.grid(row=8, column=0, sticky="ew", padx=12, pady=(0, 10))
    options = ttk.LabelFrame(extras, text=tr("Computer Use · 高级设置", "Computer Use · Advanced"), padding=(6, 3))
    options.pack(fill="x", pady=3)
    setup = ttk.Frame(options)
    setup.pack(anchor="w", pady=3)
    drivers = ttk.Frame(options)
    drivers.pack(anchor="w", pady=3)
    sharing = ttk.Frame(bar)
    sharing.pack(anchor="w", pady=(3, 0))
    status = dialog.variable()
    hint = dialog.variable()
    targets = dialog.variable()
    configured_use = dialog.variable(tk.BooleanVar, False)
    view_only = dialog.variable(tk.BooleanVar, False)
    root = rt.home()
    share = None
    busy = False
    title = tr("Computer Use · AI 桌面操作", "Computer Use")
    choices = {}
    copied_until = 0
    auto_copied = False
    setup_failure = None
    setup_generation = 0
    driver_ready_at_refresh = False

    def show_targets(apps, counts=None, *, active=False):
        # Only display executable names locally. Never send this inventory or
        # window titles to the clipboard, HTTP status, or the remote AI.
        target_label.pack(anchor="w", before=hint_label, pady=(3, 0))
        if not apps:
            info = counts or {}
            targets.set(tr(f"可共享应用 0 个 · 已最小化 {info.get('minimized', 0)} · 权限受限或已退出 {info.get('restricted', 0)}",
                           f"No eligible apps · minimized {info.get('minimized', 0)} · restricted or closed {info.get('restricted', 0)}"))
            return
        names = set()
        for proc in apps.values():
            try:
                name = proc.name()
            except (OSError, cs.psutil.Error):
                continue
            if isinstance(name, str) and name.isprintable():
                names.add(name[:48])
        prefix = tr("本次可选", "This grant") if active else tr("可共享应用", "Eligible apps")
        targets.set(f"{prefix} ({len(apps)})  " + " · ".join(sorted(names)[:5]) + (" …" if len(names)>5 else ""))

    def endpoint():
        return choices.get(picker.get())

    def failure_details():
        if setup_failure:
            return setup_failure
        if share and share.account == connection.get("account"):
            if startup := cs.startup_failure(share):
                return startup
            if isinstance(getattr(share, "capture_diagnostics", None), dict):
                return share.capture_diagnostics

    def copy_diagnostic():
        details = failure_details()
        if not details:
            return
        try:
            copy(json.dumps(details, ensure_ascii=False, indent=2))
        except tk.TclError:
            hint.set(tr("剪贴板正忙，请重试。", "Clipboard busy. Please retry."))
            return
        hint.set(tr("已复制 Cua 诊断，不含账号、地址或连接命令。", "Copied Cua diagnostics without account, address or connection commands."))

    def startup_notice(details):
        phase = {
            "verify": tr("驱动校验", "Driver verification"),
            "preflight": tr("启动验收", "Startup check"),
            "bind": tr("绑定应用", "App binding"),
            "reconnect": tr("重新连接", "Reconnection"),
            "recover": tr("恢复连接", "Recovery"),
        }.get(details.get("stage"), "Cua")
        diagnostic.pack(side="left", padx=(0,5))
        if details.get("stage") in ("capture", "input", "sample-window"):
            code = details.get("reason", "capture")
            status.set(tr("取图未通过", "Capture failed") if details.get("stage") != "input" else
                       tr("操作结果未知", "Action outcome unknown"))
            hint.set(tr(f"请保持普通窗口可见并点「复制诊断」（{code}）。不要重复点击或输入。",
                        f"Keep the window visible and copy diagnostics ({code}). Do not replay input."))
            return
        desktop = details.get("results", {}).get("desktop")
        if desktop:
            status.set({
                "shell-launch-timeout": tr("资源管理器启动超时", "Explorer launch timed out"),
                "shell-launch-failed": tr("资源管理器启动失败", "Explorer launch failed"),
                "desktop-helper-timeout": tr("普通桌面进程接入超时", "Desktop worker timed out"),
                "desktop-output-timeout": tr("桌面返回通道超时", "Desktop output timed out"),
                "desktop-mcp-timeout": tr("Cua 驱动握手超时", "Cua handshake timed out"),
                "identity-or-policy": tr("桌面身份或权限校验失败", "Desktop identity or policy check failed"),
            }.get(desktop, tr("普通桌面启动失败", "Desktop launch failed")))
            hint.set(tr(f"{phase}未通过（{desktop}）。请确认同一用户的桌面已解锁、资源管理器正常运行，或点「复制诊断」。",
                        f"{phase} failed ({desktop}). Unlock the same user's desktop and check File Explorer, or copy diagnostics."))
            return
        status.set(tr("启动失败 · 0xC0000142", "Start failed · 0xC0000142"))
        if details.get("results", {}).get("linked") == "non-primary-token":
            hint.set(tr("当前登录的关联令牌不能启动程序，未找到同一用户的普通权限资源管理器。请用普通用户打开 WBSM。",
                        "No eligible Explorer desktop for this user. Open WBSM as a standard user."))
            return
        if details.get("results", {}).get("linked") == "no-split-token":
            hint.set(tr("当前登录没有配对的普通权限令牌，兼容启动也失败。请在普通 Windows 用户桌面打开 WBSM 和目标应用，或点「复制诊断」。",
                        "No linked standard token. Compatibility launch also failed. Open WBSM and the app in a standard Windows user session or click Copy diagnostics."))
            return
        hint.set(tr(f"{phase}时 Windows DLL 初始化失败。请点「复制诊断」。SSH/SFTP 不受影响。",
                    f"{phase} failed during Windows DLL initialization. Click Copy diagnostics. SSH/SFTP are unaffected."))

    def sync_remote_buttons():
        waiting = (share and share.state == "waiting" and not share.stop.is_set()
                   and endpoint()
                   and service() == "Running" and connection.get("enabled")
                   and connection.get("account") == share.account)
        for b in (remote, codex):
            b.state(["!disabled" if waiting else "disabled"])
        if waiting and not codex.winfo_manager():
            codex.pack(side="left", before=end, padx=(0,5))
        elif not waiting:
            codex.pack_forget()
        editable = waiting or not share or share.state == "ended"
        picker.configure(state="readonly" if editable and len(choices)>1 else "disabled")

    def update():
        nonlocal auto_copied, copied_until, driver_ready_at_refresh
        if busy:
            return
        diagnostic.pack_forget()
        ready = rt.installed(root)
        active = share and share.state != "ended"
        previous_endpoint = endpoint()
        choices.clear()
        choices.update({f"{host}:{port}": (host, port) for host, port in endpoints()})
        picker.configure(values=list(choices))
        if not endpoint():
            picker.set(next(iter(choices), "—"))
        if previous_endpoint != endpoint():
            auto_copied, copied_until = False, 0
        if len(choices) > 1:
            single.pack_forget()
            picker.pack(side="left")
        else:
            picker.pack_forget()
            single.configure(text=picker.get() if connection else "")
            single.pack(side="left")
        version = rt.installed_version(root) if ready else None
        supported = rt.supported()
        available = supported and cs.desktop_open()
        online = bool(connection.get("enabled") and service()=="Running" and choices)
        can_start = available and online and not active
        version_current = ready and version == rt.VERSION
        permission = tr("本次查看", "viewing") if view_only.get() else tr("本次控制", "control")
        direct.configure(text=tr("临时查看", "Temporary view") if view_only.get()
                         else tr("临时控制", "Temporary control"))
        # Driver maintenance and screenshot permissions never start a control session.
        label = (tr("检查 Cua", "Verify Cua") if version_current else
                 tr("仅更新 Cua", "Update only") if ready else tr("仅安装 Cua", "Install only"))
        install.configure(text=f"{label} {rt.VERSION}")
        configured = bool(connection.get("enabled") and connection.get("account"))
        if open_snapshots:
            driver_ready_at_refresh = ready
            enabled = configured and snapshots_enabled()
            configured_use.set(enabled)
            snapshots.state(["!disabled" if configured and not active and (enabled or can_start) else "disabled"])
            permissions.state(["!disabled" if configured and not active else "disabled"])
        if manager and manager.active() and can_start:
            delegated.configure(text=tr(f"允许 API 启动{permission}", f"Allow API to start {permission}"))
            delegated.pack(side="left", padx=(0,5))
            delegated.state(["!disabled"])
        else:
            delegated.pack_forget()
        if active or (configured and (service() == "Running" or open_snapshots)):
            bar.grid()
        else:
            bar.grid_remove()
        if active:
            direct.pack_forget()
            end.pack(side="left", padx=(0,5))
        else:
            codex.pack_forget()
            end.pack_forget()
            if configured and service() == "Running":
                direct.pack(side="left", padx=(0,5))
            else:
                direct.pack_forget()
        sync_remote_buttons()
        for button, enabled in ((install, not active and supported), (offline, not active and supported),
                                (remove, not active and os.path.lexists(rt.executable(root).parent)),
                                (local, ready and not active), (select, available and not active and online),
                                (read_only, supported and not active),
                                (direct, available and not active and online), (end, active)):
            button.state(["!disabled" if enabled else "disabled"])
        if active:
            return
        targets.set("")
        target_label.pack_forget()
        # Saved scope is distinct from a live session. Opening this dialog does
        # not need to enumerate the desktop or take a frame.
        scope = saved_scope()
        status.set(tr("驱动已就绪", "Driver ready") if ready else
                   tr("未安装驱动", "Driver not installed") if supported else tr("系统不支持", "Unsupported"))
        if scope:
            status.set(status.get() + " · " + scope)
        if not supported:
            hint.set(tr("需要 Windows 10 / Server 2016 或更高版本（x64 / ARM64）", "Requires Windows 10 / Server 2016 or later (x64 / ARM64)."))
        elif not available:
            hint.set(tr("请先解锁目标机桌面，再点刷新。", "Unlock the target desktop and refresh."))
        elif not online:
            hint.set(tr("请检查 SSH 地址和端口。", "Check the SSH address and port."))
        elif details := failure_details():
            startup_notice(details)
        elif open_snapshots:
            if not scope:
                hint.set(tr("勾选后按需安装组件，在权限设置中保存截图窗口。临时控制在「更多设置」。",
                            "Check to set up snapshots and save windows in Permissions. Temporary control is under More."))
            elif not configured_use.get():
                hint.set(tr("应用截图已关闭，原授权清单已保留。管理员窗口需重新选窗。",
                            "App snapshots off. Saved grants retained. Elevated windows need a new Windows selection."))
            elif not ready:
                hint.set(tr("截图配置已保存。普通应用需要在「更多设置」安装 Cua。",
                            "Settings saved. Install Cua under More for standard apps."))
            else:
                hint.set(tr("已保存只读截图设置，可关闭此窗口。临时键鼠操作在「更多设置」。",
                            "Read-only snapshot settings saved. You can close this window. Temporary input is under More."))
        elif view_only.get():
            hint.set(tr("临时查看仅共享一个普通应用，不允许点击或输入。", "Temporary view shares one app without input."))
        else:
            hint.set(tr("临时控制允许 AI 查看、点击和输入一个普通应用。",
                        "Temporary control allows viewing, clicking and typing in one standard app."))

    def snapshots_enabled():
        policy = getattr(manager, "settings", None)
        return (isinstance(policy, dict) and policy.get("account") == connection.get("account")
                and app_snapshots.computer_use_enabled(policy))

    def saved_scope():
        policy = getattr(manager, "settings", None)
        if not isinstance(policy, dict) or policy.get("account") != connection.get("account"):
            return ""
        rows = policy.get("appSnapshots", [])
        if not rows:
            return ""
        paused = getattr(manager.service, "paused_apps", ())
        n = sum(1 for row in rows if row.get("paused") or row["id"] in paused)
        label = tr(f"已保存截图授权 {len(rows)} 项", f"{len(rows)} saved for snapshots")
        if not manager.active():
            return label + tr(" · 管理未就绪", " · Management offline")
        return label + (tr(f" · 暂停 {n} 项", f" · {n} paused") if n else "")

    def save_switch(enabled):
        try:
            if ((enabled and not saved_scope())
                    or not manager.set_computer_use(connection["account"], enabled)):
                open_snapshots(enable=enabled)
            else:
                display()
        except (ValueError, RuntimeError, OSError) as exc:
            messagebox.showerror(title, str(exc), parent=dialog)
        finally:
            update()

    def toggle_computer_use():
        # The switch reflects committed policy only. Cancelling first setup must leave it off.
        requested = configured_use.get()
        configured_use.set(snapshots_enabled())
        if (requested == configured_use.get() or busy or (share and share.state != "ended")
                or not connection.get("enabled") or not connection.get("account")
                or dialog.grab_current() not in (None, dialog)):
            return
        if requested:
            if (not cs.desktop_open() or service() != "Running" or not endpoint()
                    or not rt.supported() or rt.installed(root) != driver_ready_at_refresh):
                update()
                return
            if not driver_ready_at_refresh:
                operate("snapshots")
                return
        save_switch(requested)

    def permissions_page():
        if (not busy and open_snapshots and not (share and share.state != "ended")
                and connection.get("enabled") and connection.get("account")
                and dialog.grab_current() in (None, dialog)):
            open_snapshots()

    def operate(action, apps=None, revision=None):
        nonlocal busy
        account = connection.get("account")
        generation = setup_generation
        policy = getattr(manager, 'settings', None)
        if action == "snapshots":
            if (busy or (share and share.state != "ended") or not account or driver_ready_at_refresh
                    or not connection.get("enabled") or not cs.desktop_open() or not endpoint()
                    or service() != "Running" or not rt.supported() or rt.installed(root)):
                update()
                return
        selected_endpoint = endpoint()
        selected_view = view_only.get()
        start_after = action == "share" or apps is not None
        cancelled = False
        archive = None
        if action == "remove" and not messagebox.askyesno(title,
            "请先关闭 Cua 客户端。仅卸载 WBSM 管理的 Cua Driver？\n"
            "Close Cua clients first. Remove only the WBSM-managed Cua Driver?",parent=dialog):
            return
        if action == "zip":
            name = filedialog.askopenfilename(parent=dialog,title=rt.artifact()["name"]+".zip",
                                              filetypes=[("Official Cua ZIP", "*.zip")])
            if not name:
                return
            archive = Path(name)
        busy = True
        diagnostic.pack_forget()
        for button in buttons:
            button.state(["disabled"])
        status.set(tr("正在准备…", "Preparing…"))
        reports = queue.Queue()

        def run():
            try:
                if action == "remove":
                    rt.uninstall(root)
                elif action == "copy":
                    reports.put(("config",json.dumps(rt.local_config(root),ensure_ascii=False,indent=2)))
                    return
                else:
                    rt.install(root, lambda phase, detail: reports.put(("progress",f"{phase} · {detail}")),archive)
                reports.put(("done", None))
            except rt.DriverStartupError as exc:
                if exc.status == rt.DLL_INIT_FAILED:
                    reports.put(("startup", exc.diagnostics("verify", rt.VERSION)))
                else:
                    reports.put(("error", str(exc)))
            except Exception as exc:
                reports.put(("error",str(exc)))

        def poll():
            nonlocal busy, share, setup_failure, cancelled
            if (start_after or action == "snapshots") and (
                    generation != setup_generation or not cs.desktop_open()
                    or account != connection.get("account") or not connection.get("enabled")
                    or selected_endpoint != endpoint() or service() != "Running"
                    or (action == "snapshots" and policy is not getattr(manager, "settings", None))
                    or (start_after and selected_view != view_only.get())):
                cancelled = True
            while not reports.empty():
                kind, value = reports.get_nowait()
                if kind == "progress":
                    status.set(value[-39:])
                    continue
                busy = False
                if kind == "startup":
                    setup_failure = value
                elif kind == "done":
                    setup_failure = None
                    if share and share.state == "ended":
                        share = None
                update()
                if kind == "config":
                    copy(value)
                    status.set("已复制本机配置 / Copied local MCP")
                elif kind == "startup":
                    return
                elif kind == "error":
                    messagebox.showerror(title,value,parent=dialog)
                elif start_after:
                    if not cancelled and selected_endpoint == endpoint() and rt.installed(root):
                        enable(apps=apps, revision=revision)
                    else:
                        hint.set(tr("本次共享已取消或环境已变化，未启用桌面。", "Share cancelled or setup changed. Desktop remains off."))
                else:
                    display()
                    if action == "snapshots":
                        if not cancelled and rt.installed(root) and dialog.grab_current() in (None, dialog):
                            save_switch(True)
                        else:
                            hint.set(tr("未打开权限设置，请核对环境后重试。",
                                                            "Setup changed. Review Permissions and try again."))
                return
            dialog.after(120,poll)
        threading.Thread(target=run,daemon=True).start()
        dialog.after(120,poll)

    def end_share():
        nonlocal setup_generation
        setup_generation += 1
        if share:
            share.close()

    def prompt(current, req):
        win = ManagedDialog(dialog)
        win.title("确认应用访问 / Approve app access")
        win.transient(dialog)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=14)
        body.pack()
        remaining = win.variable()
        ttk.Label(body, textvariable=remaining).pack(anchor="w")
        label = "".join(ch for ch in req.label if ch.isprintable())
        ttk.Label(body, text=label, padding=(0,10), wraplength=480).pack(anchor="w")
        text = ("请求点击和输入，可能更改数据。/ Interaction requested. Changes are possible."
                if req.control else "请求查看和截图。/ View and screenshot requested.")
        ttk.Label(body, text=text, wraplength=480).pack(anchor="w")
        if req.reason:
            ttk.Label(body, text=req.reason, wraplength=480, foreground="#9c4100").pack(anchor="w")
        ttk.Label(body, padding=(0,10), wraplength=480, text=(
            "该进程的所有窗口都可能可见。请勿授权终端、密码或敏感窗口。\n"
            "All windows of this app may be visible. Never approve shells or sensitive windows.")).pack(anchor="w")
        row = ttk.Frame(body)
        row.pack(fill="x")

        def decide(choice):
            req.decide(choice)
            win.destroy()

        reject = ttk.Button(row,text="拒绝 / Deny",command=lambda:decide(None))
        reject.pack(side="left")
        reject.focus_set()
        if req.control and not req.reason:
            ttk.Button(row,text="允许点击和输入 / Allow interaction",
                       command=lambda:decide("interact")).pack(side="right")
        ttk.Button(row,text="仅查看 / View only",command=lambda:decide("view")).pack(side="right",padx=6)
        win.protocol("WM_DELETE_WINDOW",lambda:decide(None))
        win.bind("<Escape>",lambda _:decide(None))
        win.lift()

        def tick():
            seconds = req.deadline - time.monotonic()
            if (current is not share or current.stop.is_set() or req.done.is_set() or seconds <= 0
                    or not req.process.is_running()):
                decide(None)
                return
            remaining.set(f"SSH · {current.account}   |   {int(seconds)+1}s  后自动拒绝 / Auto-deny")
            win.after(200,tick)
        tick()

    def monitor(current, previous=None):
        nonlocal auto_copied
        if current is not share:
            return
        phase = current.state
        if phase == "ended":
            update()
            display()
            if cs.startup_failure(current):
                return
            if current.enrollment_changed is True:
                status.set(tr("公钥授权已变化", "Key enrollment changed"))
                hint.set(tr("本次桌面授权已结束，请核对公钥后重新授权。", "Share ended. Review the SSH keys before sharing again."))
                return
            if current.permission_denied is True:
                status.set(tr("桌面权限不足", "Permission denied"))
                hint.set(tr("请解锁当前桌面，用同一用户以普通权限打开 WBSM 和目标应用。无需关闭 UAC。",
                            "Unlock the desktop. Run WBSM and the app as the same standard user. Leave UAC enabled."))
                return
            status.set(tr("临时控制已结束", "Temporary session ended"))
            if current.error:
                messagebox.showerror(title,current.error,parent=dialog)
            return
        req, process = current.request, current.process
        if process is not None and current.test_window is not True and (not previous or process != previous[1]):
            show_targets({process.pid:process}, active=True)
        if req and not req.done.is_set() and not req.shown:
            req.shown = True
            prompt(current, req)
        sync_remote_buttons()
        if phase == "armed":
            mode = (tr("测试窗口 · 仅查看", "Test window · View only") if current.test_window is True
                    else tr("仅查看", "View only") if current.view_only else tr("可操作", "Control"))
            status.set(tr(f"已授权 · 等待 API 启动 · {mode}", f"Authorized · Waiting for API · {mode}"))
            hint.set(tr("可用 desktop.start 自动安装并启用。本窗口关闭、锁屏或停止控制即撤销。",
                        "Use desktop.start to install and start. Close this window, lock or stop to revoke."))
            dialog.after(250, lambda:monitor(current))
            return
        sample = current.test_window is True
        details = failure_details()
        snapshot = (phase, process, current.control, current.recovering is True, bool(details))
        if details:
            diagnostic.pack(side="left", padx=(0,5))
        else:
            diagnostic.pack_forget()
        if snapshot != previous and phase in ("waiting", "connected"):
            display()
            if (phase == "waiting" and current.preapproved is True and not current.has_connected
                    and current.delegated is not True):
                auto_copied = remote_config(True, automatic=True)
        state = {"starting":tr("准备中", "Starting"),"waiting":tr("待接入", "Waiting"),"connected":tr("已连接", "Connected")}
        seconds = 0
        if phase == "starting" and isinstance(getattr(current, "startup_started", None), (int, float)):
            seconds = max(0, int(time.monotonic() - current.startup_started))
            if current.startup_attempt == 2:
                state["starting"] = tr("重试中", "Retrying")
            state["starting"] += f" · {seconds}s"
        if process is None:
            mode = tr("等待确认", "Approval") if req else (
                tr("仅查看", "View only") if not current.can_control else
                tr("本次已授权", "Authorized") if current.preapproved is True else
                tr("按应用授权", "Per app"))
        else:
            mode = tr("可操作", "Control") if current.control else tr("只读", "View only")
        if phase == "waiting" and current.has_connected:
            state["waiting"] = tr("待重连", "Reconnect")
        if sample:
            mode = tr("测试窗口 · 仅查看", "Test window · View only")
            if phase == "starting":
                state["starting"] = tr("正在验证截图", "Testing capture") + f" · {seconds}s"
        status.set(f"{state[phase]} · {mode}" if phase != "starting" else state[phase])
        if time.monotonic() >= copied_until or (snapshot != previous and (phase != "waiting" or current.has_connected)):
            if details:
                startup_notice(details)
            elif sample and phase in ("waiting", "connected"):
                hint.set(tr("测试截图已验证。当前只共享测试窗口，可用 computer({}) 取图。要换应用请停止后重新授权。",
                            "Test capture verified. Only the test window is shared. Use computer({}) or stop and grant an open app."))
            elif phase == "waiting":
                if not endpoint():
                    hint.set(tr("请核对 SSH 地址和端口", "Check SSH endpoint"))
                elif current.has_connected:
                    hint.set(tr("可在开发机重新运行原命令，或点「停止控制」结束授权。",
                                "Run the same command on the controller or click Stop control."))
                elif current.delegated is True:
                    hint.set(tr("已就绪，控制端通过 desktop.info 取得接入信息。", "Ready. Use desktop.info on the controller."))
                elif current.preapproved is True:
                    hint.set(tr("在开发机 PowerShell 运行本次命令，保持本窗口打开。",
                                "Run the command in PowerShell on your controller and keep this window open.")
                             if auto_copied else tr("请复制 Codex 命令，在开发机 PowerShell 运行。", "Copy the command and run it on your controller."))
                else:
                    hint.set(tr("复制命令后在本机确认应用。", "Approve the requested app here.") if current.can_control else
                             tr("仅能查看应用。", "View only."))
            elif process is None and phase == "connected":
                hint.set(tr("请在本机确认应用。", "Approve the app here.") if req else
                         tr("等待 AI 查找应用。", "Waiting for the AI to find the app."))
            elif current.recovering is True:
                hint.set(tr("驱动中断。让 AI 用 computer({}) 重新查看原应用，先核对结果，勿重复操作。",
                            "Worker interrupted. Use computer({}) to check the app before any further input."))
            elif process is not None:
                hint.set(tr("客户端断开后可重连此应用。点「停止控制」结束授权，SSH/SFTP 继续运行。",
                            "Reconnect to this app after disconnecting. Stop control ends the grant and leaves SSH running.")
                         if current.preapproved else tr("关闭窗口仅结束桌面控制，SSH/SFTP 继续运行。",
                                                       "Closing this window stops desktop control only."))
            else:
                hint.set(tr("正在验证桌面和 Cua 驱动，首次启动可能较慢。可随时停止。",
                            "Checking the desktop and Cua driver. First launch may take longer. Stop at any time."))
        dialog.after(250,lambda:monitor(current,snapshot))

    def enable(*, direct_control=False, apps=None, revision=None, defer=False):
        nonlocal share, auto_copied, copied_until, setup_failure
        if busy or (share and share.state != "ended"):
            return
        account = connection.get("account")
        try:
            if revision is None:
                revision = cs.grant_revision()
            elif revision != cs.grant_revision():
                raise ValueError("准备期间公钥授权已变化，请核对后重新授权。/ SSH keys changed during setup. Review and share again.")
            if not endpoint() or not cs.desktop_open() or not authorized(account) or service() != "Running":
                raise ValueError("请解锁此桌面，确认远程账号和 SSH 服务已启用。\nUnlock this desktop and check SSH access.")
            counts = {}
            if direct_control:
                apps = cs.session_apps(counts=counts)
            elif apps is not None:
                # Recheck the original candidates after setup without adding
                # applications that opened while the installer was running.
                visible = cs.session_apps(counts=counts)
                apps = {pid:p for pid,p in apps.items() if visible.get(pid) == p}
            if not defer and not rt.installed(root):
                operate("share", apps, revision)
                return
            if not cs.psutil:
                raise ValueError("缺少 psutil / Install psutil")
            if apps == {}:
                status.set(tr("未共享 · 无可用窗口", "Not shared · No eligible window"))
                show_targets(apps, counts)
                hint.set(tr("临时控制需要可见的普通权限窗口。管理员窗口截图请在权限设置里使用系统选窗。",
                            "Open a visible standard app for temporary access. For elevated snapshots use Permissions and Windows picker."))
                return
            if apps:
                show_targets(apps, active=True)
            else:
                targets.set("")
            auto_copied = False
            copied_until = 0
            current = cs.Share(account, authorized, apps=apps, view_only=view_only.get(), revision=revision)
            if defer:
                service_at_grant = manager.service
                def still_current():
                    return (manager.service is service_at_grant and manager.active()
                            and service_at_grant.ops.enrollment_current())
                current.arm(still_current)
            else:
                current.start()
            share = current
            setup_failure = None
        except Exception as exc:
            messagebox.showerror(title,str(exc),parent=dialog)
            return
        update()
        monitor(share)

    def remote_config(as_command=False, *, automatic=False):
        nonlocal auto_copied, copied_until
        info = handoff()
        desktop = (info or {}).get("desktopEnvironment",{})
        config = desktop.get("codexCommand" if as_command else "mcpConfig")
        if config and desktop.get("remote") == "waiting":
            try:
                copy(config if as_command else json.dumps(config,ensure_ascii=False,indent=2))
            except tk.TclError:
                hint.set("剪贴板正忙，请重试 / Clipboard busy")
                return False
            copied_until = time.monotonic() + 3
            auto_copied = as_command
            hint.set(tr("命令已复制。在开发机 PowerShell 粘贴并回车，保持本窗口打开。",
                        "Command copied. Paste in PowerShell on your controller and keep this window open.")
                     if as_command else tr("已复制远程 MCP 配置。", "Remote MCP configuration copied."))
            return True
        elif not automatic:
            messagebox.showinfo(title, tr("请确认已启用桌面控制并选好 SSH 地址，同时只允许一个客户端接入。",
                                          "Enable desktop control and check the SSH endpoint. Only one client can connect at a time."),
                                parent=dialog)

    def button(row, text, command):
        b=ttk.Button(row,text=text,command=command)
        b.pack(side="left",padx=(0,5))
        return b
    read_only = ttk.Checkbutton(setup, text=tr("仅查看", "View only"), variable=view_only, command=update)
    read_only.pack(side="left", padx=(0,5))
    select = button(setup,tr("启用桌面操作（逐次确认）", "Ask per app"),enable)
    install = button(drivers,"",lambda:operate("install"))
    offline = button(drivers,tr("仅安装离线 ZIP", "Install ZIP only"),lambda:operate("zip"))
    local = button(drivers,tr("本机配置", "Local MCP"),lambda:operate("copy"))
    remove = button(drivers,tr("卸载 Cua", "Remove Cua"),lambda:operate("remove"))
    remote = button(drivers,tr("复制远程 MCP", "Copy SSH MCP"),remote_config)
    if open_snapshots:
        snapshots = ttk.Checkbutton(sharing, text=tr("启用 Computer Use", "Enable Computer Use"),
                                    variable=configured_use, command=toggle_computer_use)
        snapshots.pack(side="left", padx=(0,5))
        permissions = button(sharing, tr("权限设置", "Permissions"), permissions_page)
    actions = ttk.Frame(sharing)
    actions.pack(side="left")
    single = ttk.Label(endpoint_row)
    picker = ttk.Combobox(endpoint_row, width=22, state="disabled")
    def selected(_):
        nonlocal auto_copied, copied_until
        auto_copied, copied_until = False, 0
        display()
    picker.bind("<<ComboboxSelected>>", selected)
    direct = button(setup, "", lambda:enable(direct_control=True))
    codex = button(actions,tr("复制 Codex 命令", "Copy Codex command"),lambda:remote_config(True))
    end = button(actions,tr("停止控制", "Stop control"),end_share)
    diagnostic = ttk.Button(actions, text=tr("复制诊断", "Copy diagnostics"), command=copy_diagnostic)
    delegated = ttk.Button(setup, command=lambda:enable(direct_control=True, defer=True))
    buttons = (install,offline,local,select,direct,remote,codex,end,remove,read_only,delegated)
    if open_snapshots:
        buttons += (snapshots, permissions)
    single_status = ttk.Label(sharing, textvariable=status, wraplength=250)
    single_status.pack(side="left", padx=(4,0))
    target_label = ttk.Label(bar, textvariable=targets, wraplength=535)
    hint_label = ttk.Label(bar, textvariable=hint, wraplength=535)
    hint_label.pack(anchor="w", pady=(4,0))
    dialog.bind("<Destroy>",lambda event:end_share() if event.widget==dialog else None,add="+")
    update()
    return update, end_share, lambda: share, endpoint
