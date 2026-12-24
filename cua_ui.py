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


def attach(dialog, connection, service, authorized, copy, handoff, display, endpoints=lambda: []):
    bar = ttk.Frame(dialog)
    bar.grid(row=8, column=0, sticky="ew", padx=8, pady=(0, 6))
    setup = ttk.Frame(bar)
    setup.pack(anchor="w")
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
        if busy:
            return
        ready = rt.installed(root)
        active = share and share.state != "ended"
        choices.clear()
        choices.update({f"{host}:{port}": (host, port) for host, port in endpoints()})
        picker.configure(values=list(choices))
        if not endpoint():
            picker.set(next(iter(choices), "—"))
        sync_remote_buttons()
        install.configure(text="检查 / Verify" if ready else "准备 Cua / Set up")
        select.configure(text="共享应用 / Share app" if ready else "共享应用（首次下载）/ Share app")
        available = rt.supported() and cs.desktop_open()
        online = connection.get("enabled") and service()=="Running" and choices
        for button, enabled in ((install, not active and rt.supported()), (offline, not active and rt.supported()),
                                (remove, not active and os.path.lexists(rt.executable(root).parent)),
                                (local, ready and not active), (select, available and not active and online), (end, active)):
            button.state(["!disabled" if enabled else "disabled"])
        if active:
            return
        status.set(f"Cua {rt.VERSION} · 已就绪 / Ready" if ready else
                   "首次使用自动准备 / On demand" if rt.supported() else "系统不支持 / Unsupported")
        if not available:
            hint.set("需要可用且已解锁的桌面 / Interactive desktop required")
        elif not online:
            hint.set("请启用账号并检查 SSH 地址和服务 / Check SSH access")
        else:
            hint.set("共享后复制 AI 接入信息 / Share, then copy AI connection")

    def operate(action):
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
                        choose()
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

    def monitor(current, previous=None):
        if current is not share:
            return
        phase = current.state
        if phase == "ended":
            update()
            display()
            if time.monotonic() >= share.deadline:
                hint.set("已到期，请重新共享 / Expired. Share again")
            else:
                hint.set("共享已结束 / Share ended")
            if share.error:
                messagebox.showerror(title,share.error,parent=dialog)
            return
        sync_remote_buttons()
        if phase != previous and phase in ("waiting", "connected"):
            display()
        state = {"starting":"准备 / Starting","waiting":"待接入 / Waiting","connected":"已连接 / Connected"}
        mode = "可操作 / Interact" if share.control else "只读 / View"
        status.set(f"{state[phase]} · {mode} · PID {share.process.pid} · {max(0,int(share.deadline-time.monotonic()))}s")
        if phase != previous or time.monotonic() >= copied_until:
            hint.set({"starting":"准备中 / Starting", "waiting":"限一次连接 / Single use",
                      "connected":"已接入 / In use"}[phase])
        dialog.after(300, lambda: monitor(current, phase))

    def choose():
        account = connection.get("account")
        try:
            if not endpoint() or not cs.desktop_open() or not authorized(account):
                raise ValueError("请解锁此桌面，确认远程账号和 SSH 服务已启用。\nUnlock this desktop and check SSH access.")
            cs.account_sid(account)
            if not rt.installed(root):
                operate("share")
                return
            options = cs.windows()
            if not options:
                raise ValueError("请先打开要共享的应用。/ Open an application to share first.")
            elevated = cs.identity()[1]
        except Exception as exc:
            messagebox.showerror(title,str(exc),parent=dialog)
            return
        win = tk.Toplevel(dialog)
        win.title("临时共享应用 / Share one app")
        win.transient(dialog)
        win.grab_set()
        ttk.Label(win,text=f"SSH · {account}   |   10 分钟 / minutes   |   一次连接 / One connection",
                  padding=10).pack(anchor="w")
        box = tk.Listbox(win,width=82,height=10,exportselection=False)
        for _, label in options:
            box.insert("end",label)
        box.pack(fill="both",expand=True,padx=10)
        allow = tk.BooleanVar(master=win)
        edit = ttk.Checkbutton(win,text="允许点击和输入 / Allow interaction",variable=allow)
        edit.pack(anchor="w",padx=10,pady=(8,0))
        if elevated:
            edit.state(["disabled"])
        ttk.Label(win,justify="left",wraplength=580,padding=10,text=(
            ("当前 WBSM 已提权，仅允许查看。使用普通权限启动 WBSM 才能操作。\n"
             "Elevated WBSM is view-only. Run as a standard user to interact.\n" if elevated else "")+
            "所选进程的所有窗口可能可见。此 SSH 账号的密钥共用权限，请勿共享终端、密码或敏感内容。\n"
            "All windows of this process may be visible to this SSH account. Do not share shells or secrets.\n"
            "锁屏、关闭远程运维或点击停止即结束。Lock the screen, close Remote Access or stop to end.")).pack(anchor="w")
        def grant():
            nonlocal share
            if not box.curselection():
                return
            proc, label = options[box.curselection()[0]]
            if allow.get() and not messagebox.askyesno(title,
                    f"{account} → {label}\n将以你的桌面权限操作此应用，可能修改或删除数据。继续？\n"
                    "Allow changes in this app under your desktop identity?",parent=win,default="no"):
                return
            try:
                if not proc.is_running() or not authorized(account):
                    raise ValueError("应用或账号已变化 / App or account changed")
                share = cs.Share(account,proc,allow.get(),authorized)
                share.start()
            except Exception as exc:
                messagebox.showerror(title,str(exc),parent=win)
                return
            win.destroy()
            update()
            monitor(share)
        row = ttk.Frame(win,padding=8)
        row.pack(fill="x")
        ttk.Button(row,text="取消 / Cancel",command=win.destroy).pack(side="right")
        confirm = ttk.Button(row,text="开始共享 / Share",command=grant,state="disabled")
        confirm.pack(side="right",padx=6)
        box.bind("<<ListboxSelect>>", lambda _: confirm.state(["!disabled" if box.curselection() else "disabled"]))

    def remote_config(as_command=False):
        nonlocal copied_until
        info = handoff()
        desktop = (info or {}).get("desktopEnvironment",{})
        config = desktop.get("codexCommand" if as_command else "mcpConfig")
        if config and desktop.get("remote") == "waiting":
            copy(config if as_command else json.dumps(config,ensure_ascii=False,indent=2))
            copied_until = time.monotonic() + 3
            hint.set("已复制 Codex 命令 / Copied" if as_command else "已复制远程 MCP / Copied")
        else:
            messagebox.showinfo(title,"请先共享应用并确认 SSH 地址，已连接的会话不能重复使用。\n"
                                "Share an app and check the SSH endpoint first. A connection is single-use.",parent=dialog)

    def button(row, text, command):
        b=ttk.Button(row,text=text,command=command)
        b.pack(side="left",padx=(0,5))
        return b
    ttk.Label(setup,text="Cua · 桌面 / Desktop").pack(side="left",padx=(0,6))
    install = button(setup,"",lambda:operate("install"))
    offline = button(setup,"离线 ZIP / ZIP",lambda:operate("zip"))
    local = button(setup,"本机配置 / Local MCP",lambda:operate("copy"))
    remove = button(setup,"卸载 Cua / Remove",lambda:operate("remove"))
    ttk.Label(setup,textvariable=status).pack(side="left")
    select = button(sharing,"",choose)
    picker = ttk.Combobox(sharing, width=21, state="disabled")
    picker.pack(side="left",padx=(0,5))
    picker.bind("<<ComboboxSelected>>", lambda _: display())
    codex = button(sharing,"复制 Codex 命令 / CLI",lambda:remote_config(True))
    remote = button(sharing,"复制远程 MCP / Copy SSH MCP",remote_config)
    end = button(sharing,"停止 / Stop",end_share)
    buttons = (install,offline,local,select,remote,codex,end,remove)
    ttk.Label(sharing,textvariable=hint).pack(side="left")
    dialog.bind("<Destroy>",lambda event:end_share() if event.widget==dialog else None,add="+")
    update()
    return update, end_share, lambda: share, endpoint
