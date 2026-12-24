"""Attended desktop sharing controls for Remote Access."""
import json
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import cua_runtime as rt
import cua_session as cs


def attach(dialog, connection, service, authorized, copy, handoff, display, endpoints=lambda: [], *, extras=None):
    bar = ttk.Frame(dialog)
    bar.grid(row=8, column=0, sticky="ew", padx=8, pady=(0, 6))
    setup = ttk.Frame(extras if extras is not None else bar)
    setup.pack(anchor="w", pady=3)
    sharing = ttk.Frame(bar)
    sharing.pack(anchor="w", pady=(3, 0))
    status = tk.StringVar(master=dialog)
    hint = tk.StringVar(master=dialog)
    root = rt.home()
    share = None
    busy = False
    title = "桌面自动化 / Cua Driver"
    choices = {}
    copied_until = 0
    auto_copied = False

    def endpoint():
        return choices.get(picker.get())

    def sync_remote_buttons():
        waiting = (share and share.state == "waiting" and not share.stop.is_set()
                   and time.monotonic() < share.deadline and endpoint()
                   and service() == "Running" and connection.get("enabled")
                   and connection.get("account") == share.account)
        for b in (remote, codex):
            b.state(["!disabled" if waiting else "disabled"])
        editable = waiting or not share or share.state == "ended"
        picker.configure(state="readonly" if editable and len(choices)>1 else "disabled")

    def update():
        nonlocal auto_copied, copied_until
        if busy:
            return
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
            picker.pack(side="left", before=actions, padx=(0,5))
        else:
            picker.pack_forget()
        sync_remote_buttons()
        install.configure(text="检查 / Verify" if ready else "准备 Cua / Set up")
        supported = rt.supported()
        available = supported and cs.desktop_open()
        online = connection.get("enabled") and service()=="Running" and choices
        if active:
            direct.pack_forget()
            codex.pack(side="left", padx=(0,5))
            end.pack(side="left", padx=(0,5))
        else:
            codex.pack_forget()
            end.pack_forget()
            direct.pack(side="left", padx=(0,5))
        for button, enabled in ((install, not active and rt.supported()), (offline, not active and rt.supported()),
                                (remove, not active and os.path.lexists(rt.executable(root).parent)),
                                (local, ready and not active), (select, available and not active and online),
                                (direct, available and not active and online), (end, active)):
            button.state(["!disabled" if enabled else "disabled"])
        if active:
            return
        status.set(f"Cua {rt.VERSION} · 已就绪 / Ready" if ready else
                   "首次使用自动准备 / On demand" if rt.supported() else "系统不支持 / Unsupported")
        if not supported:
            hint.set("需要 Windows 10 / Server 2016 或更高版本（x64 / ARM64）")
        elif not available:
            hint.set("需要可用且已解锁的桌面 / Interactive desktop required")
        elif not online:
            hint.set("请启用账号并检查 SSH 地址和服务 / Check SSH access")
        else:
            hint.set(f"授权 {connection.get('account')} 在 10 分钟内查看和操作一个已打开的普通应用，无需再次确认。\n"
                     "Allow control of one open app for 10 minutes without another prompt.")

    def operate(action, apps=None):
        nonlocal busy
        account = connection.get("account")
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
        for button in buttons:
            button.state(["disabled"])
        status.set("处理中 / Working…")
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
            except Exception as exc:
                reports.put(("error",str(exc)))

        def poll():
            nonlocal busy
            while not reports.empty():
                kind, value = reports.get_nowait()
                if kind == "progress":
                    status.set(value[-39:])
                    continue
                busy = False
                update()
                if kind == "config":
                    copy(value)
                    status.set("已复制本机配置 / Copied local MCP")
                elif kind == "error":
                    messagebox.showerror(title,value,parent=dialog)
                elif action == "share":
                    if account == connection.get("account") and endpoint():
                        enable(apps=apps)
                    else:
                        messagebox.showinfo(title, "SSH 接入已变化，请重新共享。/ SSH access changed. Share again.", parent=dialog)
                else:
                    display()
                return
            dialog.after(120,poll)
        threading.Thread(target=run,daemon=True).start()
        dialog.after(120,poll)

    def end_share():
        if share:
            share.close()

    def prompt(current, req):
        win = tk.Toplevel(dialog)
        win.title("确认应用访问 / Approve app access")
        win.transient(dialog)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=14)
        body.pack()
        remaining = tk.StringVar(master=win)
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
            seconds = min(req.deadline, current.deadline)-time.monotonic()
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
            status.set("已到期，请重新启用 / Expired" if time.monotonic() >= current.deadline
                       else "桌面操作已结束 / Session ended")
            if current.error:
                messagebox.showerror(title,current.error,parent=dialog)
            return
        req, process = current.request, current.process
        if req and not req.done.is_set() and not req.shown:
            req.shown = True
            prompt(current, req)
        sync_remote_buttons()
        snapshot = (phase, process, current.control)
        if snapshot != previous and phase in ("waiting", "connected"):
            display()
            if phase == "waiting" and current.preapproved is True:
                auto_copied = remote_config(True, automatic=True)
        state = {"starting":"准备中 / Starting","waiting":"待接入 / Waiting","connected":"已连接 / Connected"}
        if process is None:
            mode = "等待确认 / Approval" if req else (
                "本次已授权" if current.preapproved is True else
                "按应用授权 / Per app" if current.can_control else "仅查看 / View only")
        else:
            mode = ("可操作" if current.control else "只读") + f" · PID {process.pid}"
        status.set(f"{state[phase]} · {mode} · {max(0,int(current.deadline-time.monotonic()))}s")
        if snapshot != previous or time.monotonic() >= copied_until:
            if phase == "waiting":
                if not endpoint():
                    hint.set("请核对 SSH 地址和端口 / Check SSH endpoint")
                elif current.preapproved is True:
                    hint.set("在开发机 PowerShell 运行本次命令。保持本窗口打开。/ Run on controller, keep this window open."
                             if auto_copied else "请点「复制 Codex 命令」，在开发机终端运行。")
                else:
                    hint.set("复制命令后在本机确认应用 / Approve per app" if current.can_control else
                             "需普通权限才能操作 / View only")
            elif process is None and phase == "connected":
                hint.set("在本机确认应用 / Approve here" if req else "等待 AI 查找应用 / Finding app")
            elif process is not None:
                hint.set("授权一个应用 / One app only")
            else:
                hint.set("准备中 / Starting")
        dialog.after(250,lambda:monitor(current,snapshot))

    def enable(*, direct_control=False, apps=None):
        nonlocal share, auto_copied
        if busy or (share and share.state != "ended"):
            return
        account = connection.get("account")
        try:
            if not endpoint() or not cs.desktop_open() or not authorized(account):
                raise ValueError("请解锁此桌面，确认远程账号和 SSH 服务已启用。\nUnlock this desktop and check SSH access.")
            if direct_control:
                apps = cs.session_apps()
                if not apps:
                    raise ValueError("请先打开要控制的普通权限应用。管理员应用请在更多设置中逐次确认查看。\n"
                                     "Open a standard-user application first.")
            if not rt.installed(root):
                operate("share", apps)
                return
            if not cs.psutil:
                raise ValueError("缺少 psutil / Install psutil")
            auto_copied = False
            share = cs.Share(account, authorized, apps=apps)
            share.start()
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
            if as_command:
                auto_copied = True
            hint.set("命令已复制，在开发机终端粘贴并回车 / Paste on controller" if as_command else "已复制远程 MCP / Copied")
            return True
        elif not automatic:
            messagebox.showinfo(title,"请先启用桌面操作并确认 SSH 地址，已连接的会话不能重复使用。\n"
                                "Enable desktop and check the SSH endpoint first. A connection is single-use.",parent=dialog)

    def button(row, text, command):
        b=ttk.Button(row,text=text,command=command)
        b.pack(side="left",padx=(0,5))
        return b
    ttk.Label(sharing,text="Cua · 桌面 / Desktop").pack(side="left",padx=(0,6))
    select = button(setup,"启用桌面操作（逐次确认）/ Ask first",enable)
    install = button(setup,"",lambda:operate("install"))
    offline = button(setup,"离线 ZIP / ZIP",lambda:operate("zip"))
    local = button(setup,"本机配置 / Local MCP",lambda:operate("copy"))
    remove = button(setup,"卸载 Cua / Remove",lambda:operate("remove"))
    remote = button(setup,"复制远程 MCP / Copy SSH MCP",remote_config)
    actions = ttk.Frame(sharing)
    actions.pack(side="left")
    picker = ttk.Combobox(sharing, width=21, state="disabled")
    def selected(_):
        nonlocal auto_copied, copied_until
        auto_copied, copied_until = False, 0
        display()
    picker.bind("<<ComboboxSelected>>", selected)
    direct = button(actions,"允许本次控制并复制 Codex 命令 / Allow & copy",lambda:enable(direct_control=True))
    codex = button(actions,"复制 Codex 命令 / CLI",lambda:remote_config(True))
    end = button(actions,"停止 / Stop",end_share)
    buttons = (install,offline,local,select,direct,remote,codex,end,remove)
    ttk.Label(sharing,textvariable=status).pack(side="left")
    ttk.Label(bar,textvariable=hint,wraplength=680).pack(anchor="w", pady=(3,0))
    dialog.bind("<Destroy>",lambda event:end_share() if event.widget==dialog else None,add="+")
    update()
    return update, end_share, lambda: share, endpoint
