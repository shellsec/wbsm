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


def attach(dialog, connection, service, authorized, copy, handoff, display):
    bar = ttk.Frame(dialog)
    bar.grid(row=9, column=0, sticky="ew", padx=8, pady=(0, 6))
    status = tk.StringVar(master=dialog)
    root = rt.home()
    share = None
    busy = False
    title = "桌面自动化 / Cua Driver"

    def update():
        if busy:
            return
        ready = rt.installed(root)
        active = share and share.state != "ended"
        remote.state(["!disabled" if active and share.state=="waiting" else "disabled"])
        install.configure(text="检查 / Verify" if ready else "安装 Cua / Install Cua")
        for button, enabled in ((install, not active and rt.supported()), (offline, not active and rt.supported()),
                                (remove, not active and os.path.lexists(rt.executable(root).parent)),
                                (local, ready), (select, ready and not active and connection.get("enabled")
                                 and service()=="Running"), (end, active)):
            button.state(["!disabled" if enabled else "disabled"])
        if active:
            return
        if ready:
            reason = "本机就绪 / Local"
            if not cs.desktop_open():
                reason = "桌面不可用 / Unavailable"
                select.state(["disabled"])
            elif not connection.get("enabled") or service() != "Running":
                reason = "仅本机 / SSH off"
            status.set(f"Cua {rt.VERSION} · {reason}")
        else:
            status.set("未安装 / Not installed" if rt.supported() else "系统不支持 / Unsupported")

    def operate(action):
        nonlocal busy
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
                else:
                    display()
                return
            dialog.after(120,poll)
        threading.Thread(target=run,daemon=True).start()
        dialog.after(120,poll)

    def end_share():
        if share:
            share.close()

    def monitor():
        phase = share.state
        if phase == "ended":
            update()
            display()
            status.set("共享已结束 / Ended")
            if share.error:
                messagebox.showerror(title,share.error,parent=dialog)
            return
        remote.state(["!disabled" if phase=="waiting" else "disabled"])
        state = {"starting":"准备 / Starting","waiting":"待接入 / Waiting","connected":"已连接 / Connected"}
        status.set(f"{state[phase]} · PID {share.process.pid} · {max(0,int(share.deadline-time.monotonic()))}s")
        dialog.after(300,monitor)

    def choose():
        account = connection.get("account")
        try:
            if not cs.desktop_open() or not authorized(account):
                raise ValueError("请解锁此桌面，确认远程账号和 SSH 服务已启用。\nUnlock this desktop and check SSH access.")
            cs.account_sid(account)
            options = cs.windows()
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
            monitor()
        row = ttk.Frame(win,padding=8)
        row.pack(fill="x")
        ttk.Button(row,text="取消 / Cancel",command=win.destroy).pack(side="right")
        ttk.Button(row,text="开始共享 / Share",command=grant).pack(side="right",padx=6)

    def remote_config():
        info = handoff()
        config = (info or {}).get("desktopEnvironment",{}).get("mcpConfig")
        if config:
            copy(json.dumps(config,ensure_ascii=False,indent=2))
        else:
            messagebox.showinfo(title,"请先共享应用并确认 SSH 地址，已连接的会话不能重复使用。\n"
                                "Share an app and check the SSH endpoint first. A connection is single-use.",parent=dialog)

    def button(text, command):
        b=ttk.Button(bar,text=text,command=command)
        b.pack(side="left",padx=(0,5))
        return b
    install = button("",lambda:operate("install"))
    offline = button("离线 ZIP / ZIP",lambda:operate("zip"))
    local = button("本机配置 / Local MCP",lambda:operate("copy"))
    select = button("共享应用 / Share app",choose)
    remote = button("复制远程 MCP / Copy SSH MCP",remote_config)
    end = button("停止 / Stop",end_share)
    remove = button("卸载 Cua / Remove",lambda:operate("remove"))
    buttons = (install,offline,local,select,remote,end,remove)
    ttk.Label(bar,textvariable=status).pack(side="left")
    dialog.bind("<Destroy>",lambda event:end_share() if event.widget==dialog else None,add="+")
    update()
    return update, end_share, lambda: share
