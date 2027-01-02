"""Local application consent editor and a cancellable, visible capture notice."""
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import app_snapshots as apps
from managed_dialog import ManagedDialog


class Notices:
    """Tk runs only on the main thread. A stalled or hidden desktop cannot approve a read."""
    def __init__(self):
        self.pending = queue.Queue(maxsize=1)

    def request(self, name, account):
        done, allowed = threading.Event(), threading.Event()
        try:
            self.pending.put_nowait((name, account, done, allowed, time.monotonic()+8))
        except queue.Full:
            raise RuntimeError("notice-unavailable") from None
        if not done.wait(9) or not allowed.is_set():
            raise RuntimeError("local-cancelled" if done.is_set() else "notice-unavailable")

    def poll(self, root):
        root.after(350, self.poll, root)
        try:
            name, account, done, allowed, deadline = self.pending.get_nowait()
        except queue.Empty:
            return
        if root.grab_current() or time.monotonic() >= deadline or not apps.cs.desktop_open():
            done.set()
            return
        box = tk.Toplevel(root)
        box.title("WBSM · 应用截图 / Snapshot")
        box.attributes("-topmost", True)
        box.resizable(False, False)
        def finish(ok=False):
            if ok and time.monotonic() < deadline and box.winfo_viewable() and not box.grab_current():
                allowed.set()
            done.set()
            box.destroy()
        box.protocol("WM_DELETE_WINDOW", finish)
        box.bind("<Escape>", lambda _: finish())
        line = ttk.Label(box, text=f"SSH · {account}   →   {name}", padding=12, wraplength=400)
        line.pack()
        btn = ttk.Button(box, command=finish)
        btn.pack(padx=12, pady=(0,12), fill="x")
        def tick(left):
            if not box.winfo_viewable() or time.monotonic() >= deadline or not apps.cs.desktop_open():
                finish()
            elif left:
                btn.configure(text=f"取消本次只读截图 / Cancel snapshot ({left}s)")
                box.after(1000, tick, left-1)
            else:
                finish(True)
        btn.configure(text="取消本次只读截图 / Cancel snapshot (4s)")
        box.update_idletasks()
        box.geometry(f"+{max(0,(box.winfo_screenwidth()-box.winfo_reqwidth())//2)}+60")
        box.after(200, tick, 4)


def _table(parent, headings, height=8):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True, pady=6)
    tree = ttk.Treeview(frame, columns=list(range(len(headings))), show="headings",
                        height=height, selectmode="extended")
    for i, (label, width) in enumerate(headings):
        tree.heading(i, text=label)
        tree.column(i, width=width)
    bar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    return tree


def _selection_buttons(bar, tree, tr, selectable=None):
    select = ttk.Button(bar, text=tr("全选", "Select all"),
                        command=lambda: tree.selection_set(selectable() if selectable else tree.get_children()))
    clear = ttk.Button(bar, text=tr("取消全选", "Clear selection"),
                       command=lambda: tree.selection_remove(tree.selection()))
    select.pack(side="left")
    clear.pack(side="left", padx=4)
    return select, clear


def _read_states(rows, replies):
    """Hash executables off the Tk thread. No Tk objects cross this boundary."""
    try:
        live = apps.summary({"appSnapshots": rows}, (), live=True)
        states = {r["grant"]: r["state"] for r in live}
    except (OSError, RuntimeError, ValueError, KeyError):
        states = {}
    replies.put(states)


def _state_label(state, tr):
    labels = {
        "ready": ("窗口就绪", "Window ready"),
        "keys-changed": ("公钥变更，需重新授权", "Keys changed · renew"),
        "app-changed": ("程序已更新，需重新授权", "App updated · renew"),
        "elevated": ("应用以管理员身份运行", "App running as administrator"),
        "picker-ended": ("需重新系统选窗", "Select again in Windows"),
        "picker-unavailable": ("系统选窗不可用", "Picker unavailable"),
        "picker-no-frame": ("系统未返回图像", "No window image"),
        "window-changed": ("标题或窗口已变化", "Window changed"),
        "not-open": ("应用未打开", "Not open"),
        "minimized": ("已最小化，请还原", "Minimized · restore"),
        "hidden": ("窗口不可见", "Hidden"),
        "multiple-windows": ("同名窗口无法区分", "Ambiguous window"),
        "desktop-locked": ("桌面锁定或已断开", "Desktop locked/offline"),
        "cua-not-installed": ("未安装 Cua", "Install Cua"),
        "restricted": ("应用受限或无法核验", "Restricted"),
        "checking": ("正在检查…", "Checking…"),
    }
    return tr(*labels.get(state, ("请刷新状态", "Refresh status")))


def _picker_summary(available, selected, blocked, tr):
    reasons = {reason for _, reason in blocked}
    if available:
        text = tr(f"已选 {selected} / {available} 个可添加窗口，添加后请保存。",
                  f"{selected} of {available} available windows selected. Save after adding.")
    elif "elevated" in reasons:
        text = tr("当前可添加 0 个。", "0 available.")
    elif reasons == {"added"}:
        return tr("已全部添加。公钥或程序更新后，请返回授权列表，选中原授权并点「重新授权」。",
                  "Already added. If the keys or app changed, return to the grants list and choose Renew grant.")
    elif "security-client" in reasons:
        return tr("当前可添加 0 个。iOA 等安全客户端不支持远程截图，提升 WBSM 权限无效。其他应用请看上方的处理建议。",
                  "0 available. Elevating WBSM cannot enable snapshots of security clients such as iOA. See each row for other apps.")
    else:
        return tr("当前可添加 0 个。请查看上方原因，在当前桌面打开普通权限应用后点「刷新」。",
                  "0 available. Check the reasons above. Open a standard-user app on this desktop and select Refresh.")
    if "elevated" in reasons:
        text += "\n" + tr(
            "以管理员身份运行的应用不能添加普通截图授权。系统选窗不可用时，请先保存工作，再从普通用户会话以非管理员身份重新打开该应用，然后点「刷新」。",
            "Apps running as administrator need Windows picker for this session. For persistent snapshot grants, use a standard user session. Save your work, reopen the app without admin rights, then select Refresh.")
    return text


class AppTab:
    def __init__(self, top, pane, saved, manager, account, revision, tr):
        self.top, self.manager, self.tr = top, manager, tr
        self.account, self.revision = account, revision
        self.sid = saved.get("sid")
        self.rows = [dict(row) for row in saved.get("appSnapshots", [])]
        self.original = [dict(row) for row in self.rows]
        self.known = {row["id"] for row in self.rows}
        self.states = {}
        self.pending_scan = False
        self.replacements = {}
        top.bind("<Destroy>", self._discard_choice, add="+")
        ttk.Label(pane, text=tr(
            f"允许 {account} 的已授权 SSH 公钥通过本机 API 只读截图。每次取图前可在本机取消。普通授权重启后保留。系统选窗仅在原窗口仍共享时，才可在 WBSM 自行重启或升级后 120 秒内重连。首次选窗可勾选退出后保留共享。",
            f"Allow {account} and its SSH keys to request snapshots via the local API. You can cancel each capture locally. Ordinary grants survive restarts. During a built-in restart or update, WBSM has 120 seconds to reconnect if the selected window is still shared. You can opt to keep sharing when selecting the window."),
            wraplength=530, justify="left").pack(anchor="w")
        self.tree = _table(pane, [(tr("应用", "App"),195),(tr("授权编号", "Grant"),150),(tr("状态", "State"),150)])
        selection = ttk.Frame(pane)
        selection.pack(fill="x", pady=(0, 6))
        _selection_buttons(selection, self.tree, tr)
        count = ttk.Label(selection)
        count.pack(side="left")
        def show_count(*_):
            n = len(self.tree.selection())
            count.configure(text=tr(f"已选 {n} 个", f"{n} selected"))
        self.tree.bind("<<TreeviewSelect>>", show_count)
        show_count()
        self.refresh_btn = ttk.Button(selection, text=tr("刷新状态", "Refresh status"), command=self.refresh)
        self.refresh_btn.pack(side="right")
        ttk.Button(selection, text=tr("重新授权", "Renew grant"), command=self.renew).pack(side="right", padx=4)
        pane.bind("<Map>", lambda _: self.refresh(), add="+")
        bar = ttk.Frame(pane)
        bar.pack(fill="x")
        for label, callback in [(tr("添加应用…", "Add apps…"), self.pick),
                                (tr("暂停选中", "Pause"),lambda:self.edit(True)),
                                (tr("恢复选中", "Resume"),lambda:self.edit(False)),
                                (tr("撤销选中", "Revoke"),lambda:self.edit(None))]:
            ttk.Button(bar, text=label, command=callback).pack(side="left", padx=(0,4))
        self.hint = ttk.Label(pane, wraplength=530)
        self.hint.pack(anchor="w", pady=6)
        self.draw()

    def _discard_choice(self, event):
        if event.widget is self.top:
            for row in self.rows:
                if row.get("systemPicker") and row["id"] not in self.known:
                    apps.selection.close(row["id"])

    def _state(self, row):
        tr = self.tr
        if row["id"] not in self.known:
            return tr("待保存 · 暂停", "Unsaved · paused") if row["paused"] else tr("待保存", "Unsaved")
        if row["id"] in getattr(self.manager.service, "paused_apps", ()):
            return tr("API 已暂停", "API paused")
        if row["paused"]:
            return tr("本机暂停", "Local pause")
        if (self.manager.settings or {}).get("computerUseEnabled", True) is not True:
            return tr("总开关已关闭", "Snapshots off")
        if row["revision"] != self.revision:
            return _state_label("keys-changed", tr)
        return _state_label(self.states.get(row["id"]), tr)

    def refresh(self):
        if self.pending_scan:
            return
        rows = [dict(r) for r in self.rows if r["id"] in self.known and not r["paused"]]
        if not rows:
            return
        self.pending_scan = True
        self.refresh_btn.state(["disabled"])
        replies = queue.SimpleQueue()
        def render():
            for row in self.rows:
                self.tree.set(row["id"], 2, self._state(row))
        def poll():
            try:
                self.states = replies.get_nowait()
            except queue.Empty:
                self.top.after(100, poll)
                return
            self.pending_scan = False
            self.refresh_btn.state(["!disabled"])
            render()
            if {r["id"] for r in rows} != {r["id"] for r in self.rows if r["id"] in self.known and not r["paused"]}:
                self.refresh()
        self.states = {r["id"]: "checking" for r in rows}
        render()
        threading.Thread(target=_read_states, args=(rows, replies), daemon=True).start()
        self.top.after(100, poll)

    def renew(self):
        """Rebind exactly one existing window with explicit local approval, never in bulk."""
        tr = self.tr
        ids = self.tree.selection()
        if len(ids) != 1 or ids[0] not in self.known:
            self.hint.configure(text=tr("请选择一个已保存的授权。", "Select one saved grant."))
            return
        ident = ids[0]
        if ident in getattr(self.manager.service, "paused_apps", ()):
            self.hint.configure(text=tr("该授权已由 API 暂停，请先通过 API 恢复。", "Resume the API pause first."))
            return
        old = next(r for r in self.rows if r["id"] == ident)
        if old.get("systemPicker"):
            self.pick(reselect=old)
            return
        try:
            if (self.sid != apps.cs.account_sid(self.account) or not isinstance(self.revision, str)
                    or self.revision != apps.cs.grant_revision()):
                self.hint.configure(text=tr("账号或公钥已变化，请重新打开远程管理。", "Account or keys changed. Reopen management."))
                return
            matches = [e for e in apps.candidates() if apps.matches_entry(old, e)]
            if len(matches) != 1:
                self.hint.configure(text=tr("找不到唯一的原窗口。请打开原应用和原文档，标题变化时请另行添加。",
                                            "Open the original app and document. Add a changed title separately."))
                return
            entry = matches[0]
            if not messagebox.askyesno(tr("重新授权", "Renew grant"), tr(
                    f"为 {self.account} 及其当前全部 SSH 公钥重新授权只读截图？\n\n{entry[2]}\n{entry[4]}\n\n保存后将以新的授权编号替换 {ident}，保留本机暂停设置。请确认应用来源和窗口内容。",
                    f"Renew read-only snapshots for {self.account} and all current SSH keys?\n\n{entry[2]}\n{entry[4]}\n\nSaving replaces {ident} with a new ID and preserves local pause. Verify the app and window contents."),
                    parent=self.top, default="no"):
                return
            new = apps.enroll(entry, self.revision)
            if (self.revision != apps.cs.grant_revision() or ident in getattr(self.manager.service, "paused_apps", ())
                    or new["id"] in self.known or not apps.matches_entry(new, entry)):
                raise PermissionError("changed")
        except (OSError, ValueError, RuntimeError, apps.cs.psutil.Error):
            self.hint.configure(text=tr("无法核验窗口或授权已变化，原授权未更改。请刷新。",
                                        "Cannot verify app or grant changed. Original grant preserved. Refresh."))
            return
        new["paused"] = old["paused"]
        self.replacements[new["id"]] = ident
        self.rows[self.rows.index(old)] = new
        self.draw()
        self.tree.selection_set(new["id"])
        self.hint.configure(text=tr("已重新核验窗口。请保存范围，新编号将在保存后生效。",
                                    "Window verified. Save scope to apply the new grant ID."))

    def draw(self):
        tr = self.tr
        self.tree.delete(*self.tree.get_children())
        for row in self.rows:
            suffix = tr(" · 系统", " · Windows") if row.get("systemPicker") else (
                tr(" · 控制端", " · Controller") if row.get("viaController") else "")
            if row.get("keepSharing") is True:
                suffix = tr(" · 保留共享", " · Keep sharing")
            self.tree.insert("", "end", iid=row["id"], values=(row["name"] + suffix,
                                                               row["id"],self._state(row)))
        self.hint.configure(text=tr(f"共 {len(self.rows)} 个应用。修改后请保存。本机暂停只能在这里恢复，API 暂停需通过 API 恢复。",
                                    f"{len(self.rows)} apps. Save to apply. Resume a pause where it was set (here or API)."))
        if not self.rows and not self.known:
            self.hint.configure(text=tr("这里显示已添加的应用。请点「添加应用」查看可选窗口，修改后请保存。",
                                        "This list shows your grants. Choose Add apps to see available windows. Save to apply."))

    def edit(self, paused):
        ids = self.tree.selection()
        if paused is None:
            if len(ids)>1 and not messagebox.askyesno("WBSM",self.tr(
                    f"撤销选中的 {len(ids)} 个应用授权？保存范围后生效。",
                    f"Revoke {len(ids)} grants? Save the scope to apply."),parent=self.top,default="no"):
                return
            for row in self.rows:
                if row["id"] in ids and row.get("systemPicker") and row["id"] not in self.known:
                    apps.selection.close(row["id"])
            self.rows = [r for r in self.rows if r["id"] not in ids]
        else:
            for row in self.rows:
                if row["id"] in ids:
                    row["paused"] = paused
        self.draw()

    def policy(self, sid):
        if self.rows and (sid != self.sid or self.revision != apps.cs.grant_revision()):
            raise ValueError(self.tr("账号或公钥已变化，请重新打开授权窗口。", "Account or keys changed. Reopen management."))
        paused = getattr(self.manager.service, "paused_apps", ())
        if any(self.replacements.get(r["id"]) in paused for r in self.rows):
            raise ValueError(self.tr("原授权已由 API 暂停。请重新打开远程管理并核对状态。",
                                     "Original grant paused via API. Reopen management and review."))
        return self.rows

    def committed(self, disabled=False):
        if disabled:
            self.rows.clear()
        for previous in self.original:
            if previous.get("systemPicker") and not any(r["id"] == previous["id"] for r in self.rows):
                apps.selection.close(previous["id"])
        self.original = [dict(row) for row in self.rows]
        self.known = {r["id"] for r in self.rows}
        self.replacements.clear()
        self.draw()
        self.refresh()

    def _pick_native(self, child, entry, previous, close, *, keep=False):
        """Keep Tk pumping while Windows shows its own consent dialog on an STA."""
        tr = self.tr
        parent = int(str(child.wm_frame()), 0)
        revision = self.revision
        result = queue.SimpleQueue()
        cancelled = threading.Event()

        def discard(*_):
            cancelled.set()
            try:
                row, _ = result.get_nowait()
            except queue.Empty:
                return
            if row:
                apps.selection.close(row["id"])

        def select():
            try:
                row = apps.pick_system_window(parent, entry, revision, account=self.account, keep=keep)
            except Exception as exc:
                result.put((None, str(exc)))
            else:
                result.put((row, ""))
            if cancelled.is_set():
                discard()

        def poll():
            try:
                row, reason = result.get_nowait()
            except queue.Empty:
                child.after(120, poll)
                return
            close()
            if row is None:
                self.hint.configure(text=tr(
                    "本机无法启用 Windows 选窗。请检查系统版本、图形支持和 x64 软件包。",
                    "Windows picker unavailable. Check the OS, graphics support and x64 package.")
                    if reason == "picker-unavailable" else tr(
                    "未添加。选择已取消或系统无法验证同一窗口。请还原该窗口后重试，或改用普通权限应用。",
                    "No grant added. Selection cancelled or Windows could not verify this exact window. Restore it or use a standard app."))
                return
            if previous:
                row["paused"] = previous["paused"]
                self.replacements[row["id"]] = self.replacements.get(previous["id"], previous["id"])
                self.rows[self.rows.index(previous)] = row
            else:
                self.rows.append(row)
            self.draw()
            self.tree.selection_set(row["id"])
            self.hint.configure(text=tr("已选定当前窗口。请保存范围，并保持目标窗口和共享提示窗打开。点「停止共享」后须重新选窗。",
                                        "Save the scope. Keep the selected window and sharing indicator open. After Stop sharing, select again."))

        child.bind("<Destroy>", lambda e: discard() if e.widget is child else None, add="+")
        # Prevent a second action in the same dialog while the picker owns the operation.
        def disable_actions(widget):
            if isinstance(widget, (ttk.Button, ttk.Checkbutton)):
                widget.configure(command="", state="disabled")
            for control in widget.winfo_children():
                disable_actions(control)
        disable_actions(child)
        threading.Thread(target=select, daemon=True).start()
        child.after(120, poll)

    def pick(self, reselect=None):
        tr = self.tr
        sid = apps.cs.account_sid(self.account)
        if not isinstance(self.revision, str) or (self.rows and self.sid != sid):
            messagebox.showerror("WBSM",tr("请核对账号后重新授权。","Check the account and reauthorize."),parent=self.top)
            return
        self.sid = sid
        child = ManagedDialog(self.top)
        child.transient(self.top)
        child.title(tr("添加应用截图授权", "Add snapshot grants"))
        child.grab_set()
        def close():
            child.destroy()
            self.top.grab_set()
        child.protocol("WM_DELETE_WINDOW", close)
        panel = ttk.Frame(child, padding=12)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, wraplength=650, justify="left", text=tr(
            "「添加全部」会跳过灰色项，只添加当前列表里的普通应用。请核对名单，排除含敏感信息的窗口。WBSM 主窗口请在「管理范围」中授权。",
            "Add all skips gray rows and only includes apps listed now. Review the list for sensitive windows. For WBSM itself, use Scope.")).pack(anchor="w")
        tree = _table(panel, [(tr("应用", "App"),180), (tr("状态 / 处理建议", "Status / Next step"),245),
                              (tr("当前标题（仅本机）", "Title (local only)"),240)],10)
        tree.tag_configure("blocked", foreground="#666666")
        summary = ttk.Label(panel, wraplength=650)
        summary.pack(anchor="w", pady=4)
        bar = ttk.Frame(panel)
        bar.pack(fill="x")
        items = {}
        system_items = {}
        keep = child.variable(tk.BooleanVar, False)
        remember = ttk.Checkbutton(panel, variable=keep, text=tr(
            "WBSM 退出后保留此窗口共享", "Keep sharing this window when WBSM exits"))
        remembered_target = None
        blocked = set()
        select, clear = _selection_buttons(bar, tree, tr, lambda: tuple(items))
        reasons = {
            "added": tr("已添加，返回列表可重新授权", "Already added · renew in grants"),
            "minimized": tr("已最小化，请还原窗口", "Minimized · restore window"),
            "hidden": tr("不可见，请切回该桌面", "Hidden · show on this desktop"),
            "untitled": tr("窗口没有标题", "No window title"),
            "protected": tr("受保护或不支持的应用", "Protected or unsupported"),
            "security-client": tr("安全客户端不支持远程截图", "Security client · no remote snapshots"),
            "elevated": tr("正在以管理员身份运行", "Running as administrator"),
            "different-session": tr("账号或桌面会话不同", "Different user or desktop session"),
            "dialog": tr("请关闭弹窗，返回应用主窗口", "Close dialog and show main window"),
            "multiple-windows": tr("同名窗口无法区分，请保留一个", "Keep one window per title"),
            "restricted": tr("需同一用户的普通权限主窗口", "Requires a standard-user main window"),
            "cannot-verify": tr("无法核实应用，请刷新", "Cannot verify app · refresh"),
            "desktop-locked": tr("请解锁并连接当前桌面", "Unlock and connect this desktop"),
            "inventory-unavailable": tr("无法读取应用列表，请重试", "Cannot read apps · retry"),
        }

        def refresh():
            tree.delete(*tree.get_children())
            items.clear()
            system_items.clear()
            blocked.clear()
            choices = []
            try:
                entries = apps.candidates(blocked=blocked, system_choices=choices)
            except (OSError, RuntimeError, ValueError):
                entries = []
                blocked.add(("", "inventory-unavailable"))
            for entry in entries:
                if reselect:
                    continue
                name = Path(entry[2]).name
                if any(apps.matches_entry(r, entry) for r in self.rows):
                    blocked.add((name, "added"))
                else:
                    state = (tr("可添加，还原窗口后可截图", "Available · restore to capture")
                             if apps.cs.user.IsIconic(apps.w.HWND(entry[1])) else tr("可添加", "Available"))
                    iid = tree.insert("", "end", values=(name, state, entry[4]))
                    items[iid] = entry
            for entry in choices:
                if reselect and not apps.matches_entry(reselect, entry):
                    continue
                name = Path(entry[2]).name
                iid = tree.insert("", "end", values=(name, tr("管理员 · 需系统选窗", "Admin · Windows picker"), entry[4]))
                system_items[iid] = entry
            for name, reason in sorted(blocked, key=lambda row: (row[1] == "protected", row[0].casefold())):
                tree.insert("", "end", values=(name or "—",reasons.get(reason, reasons["cannot-verify"]),"—"),tags=("blocked",))
            if not items and not blocked and not system_items:
                tree.insert("", "end", values=("—", tr("当前桌面未检测到应用窗口", "No app windows detected"),"—"), tags=("blocked",))
            select.configure(state="normal" if items else "disabled")
            add_all.configure(state="normal" if items else "disabled")
            update()

        def update(*_):
            invalid = tuple(i for i in tree.selection() if i not in items and i not in system_items)
            if invalid:
                tree.selection_remove(invalid)
            n = len(tree.selection())
            has_system = any(i in system_items for i in tree.selection())
            nonlocal remembered_target
            target = tree.selection()[0] if n == 1 and has_system else None
            if target != remembered_target:
                keep.set(False)
                remembered_target = target
                if target is not None:
                    remember.pack(before=bar, anchor="w", pady=(0, 4))
                else:
                    remember.pack_forget()
            if system_items:
                summary.configure(text=tr(
                    f"普通窗口 {len(items)} 个。管理员窗口一次仅限一个。选中后点「系统选窗」，在共享提示窗中再点「系统选窗」，然后在 Windows 中选择同一窗口。",
                    f"{len(items)} ordinary windows. Select one admin window, click Windows picker, then Select in Windows in the sharing dialog. Choose the same window."))
            else:
                summary.configure(text=_picker_summary(len(items), n, blocked, tr))
            clear.configure(state="normal" if n else "disabled")
            add.configure(state="normal" if n and not has_system else "disabled")
            pick_one.configure(state="normal" if n == 1 and has_system else "disabled")
            add_all.configure(state="normal" if items and not has_system else "disabled")

        def choose_system():
            selected = tree.selection()
            if len(selected) != 1 or selected[0] not in system_items:
                return
            entry = system_items[selected[0]]
            previous = next((r for r in self.rows if r.get("systemPicker")), None)
            if previous and previous["id"] in getattr(self.manager.service, "paused_apps", ()):
                messagebox.showwarning("WBSM", tr("请先核对 API 暂停状态。", "Review the API pause first."), parent=child)
                return
            if (not previous and len(self.rows) >= apps.MAX_GRANTS) or any(
                    apps.matches_entry(r, entry) for r in self.rows if not r.get("systemPicker")):
                messagebox.showwarning("WBSM", tr("授权已满或已存在。请先核对保存的授权。", "Grant limit or duplicate. Review saved grants first."), parent=child)
                return
            persist = keep.get()
            if previous and previous.get("paused"):
                messagebox.showwarning("WBSM", tr("请先在应用列表恢复此授权。", "Resume this grant in the app list first."), parent=child)
                return
            if persist:
                from management_actions import custom_api
                if not custom_api(self.manager.core.read_api_server_launch_settings()):
                    messagebox.showwarning("WBSM", tr("保留共享需要启用 API 鉴权并设置自定义密钥。",
                                                      "Enable API authentication with a custom key to keep sharing."), parent=child)
                    return
                lifetime = tr(
                    "WBSM 退出后保留此窗口共享。退出期间不能取图。重开或升级后可重连同一共享，无需再次选窗。",
                    "Keep sharing this window when WBSM exits. No captures while closed. Reopening or updating WBSM can reconnect to the same live share without another selection.")
            else:
                lifetime = tr(
                    "仅当原窗口仍在共享时，WBSM 自行重启或升级才可在 120 秒内重连。正常退出 WBSM 会结束共享。",
                    "Only a built-in restart or update lets WBSM reconnect within 120 seconds if the original window is still shared. A normal exit ends sharing.")
            prompt = tr(
                f"允许 {self.account} 的已授权 SSH 公钥通过 API 读取这个窗口的图像？\n\n{entry[2]}\n{entry[4]}\n\n"
                "请排除敏感内容。继续会结束上次系统选窗。只选此窗口，不能选择屏幕。保存范围后生效。\n\n"
                f"{lifetime}\n关闭目标窗口或共享提示窗、停止共享、锁屏、断开会话或注销都会结束共享。",
                f"Allow the SSH keys for {self.account} to read this window via the API?\n\n{entry[2]}\n{entry[4]}\n\n"
                "Check for sensitive data. Continuing ends the previous selection. Choose this window only, never a screen. Save the scope to apply.\n\n"
                f"{lifetime}\nSharing ends if you close the target or indicator, select Stop sharing, lock, disconnect or sign out.")
            if messagebox.askyesno(child.title(), prompt, parent=child, default="no"):
                self._pick_native(child, entry, previous, close, keep=persist)

        def accept(all_available=False):
            selected = list(items.values()) if all_available else [items[i] for i in tree.selection() if i in items]
            if not selected:
                return
            remaining = apps.MAX_GRANTS - len(self.rows)
            if len(selected) > remaining:
                messagebox.showwarning("WBSM",tr(f"还可添加 {remaining} 个应用。请减少选择或先撤销旧授权。",
                                                f"Room for {remaining} more apps. Select fewer or revoke old grants."),parent=child)
                return
            names = ", ".join(Path(entry[2]).name for entry in selected)
            if len({entry[2].casefold() for entry in selected}) < len(selected):
                names = "\n".join(f"{Path(entry[2]).name} · {entry[4]}" for entry in selected)
            if not messagebox.askyesno(child.title(),tr(
                    f"为 {self.account} 添加 {len(selected)} 个窗口的长期只读截图授权？\n\n{names}\n\n相同标题下的内容也可能变化。请确认窗口不会显示隐私、验证码或凭据。保存后生效。",
                    f"Add {len(selected)} persistent read-only grants for {self.account}?\n\n{names}\n\nContent may change under the same title. Confirm no private data, codes or credentials will be shown. Save to apply."),
                    parent=child, default="no"):
                return
            new, skipped = [], []
            for entry in selected:
                try:
                    new.append(apps.enroll(entry, self.revision))
                except (OSError, ValueError, RuntimeError, apps.cs.psutil.Error):
                    skipped.append(Path(entry[2]).name)
            try:
                current = apps.cs.grant_revision()
            except OSError:
                current = None
            if self.revision != current:
                messagebox.showwarning("WBSM",tr("无法核对原公钥，未添加任何应用。请重新打开授权窗口。",
                                                "Cannot verify keys. No apps added. Reopen management."),parent=child)
                return
            if skipped:
                names = ", ".join(skipped)
                messagebox.showwarning("WBSM",tr(f"已添加 {len(new)} 个，以下应用已变化或无法核实，已跳过。\n{names}",
                                                f"Added {len(new)}. Skipped changed or unverifiable apps.\n{names}"),parent=child)
            if not new:
                refresh()
                return
            self.rows.extend(new)
            self.draw()
            close()
        ttk.Button(bar,text=tr("刷新","Refresh"),command=refresh).pack(side="left")
        ttk.Button(bar,text=tr("取消","Cancel"),command=close).pack(side="right")
        add = ttk.Button(bar,text=tr("添加选中","Add selected"),command=accept)
        add.pack(side="right",padx=5)
        add_all = ttk.Button(bar, text=tr("添加全部", "Add all"), command=lambda: accept(True))
        add_all.pack(side="right")
        pick_one = ttk.Button(bar, text=tr("系统选窗", "Windows picker"), command=choose_system, state="disabled")
        pick_one.pack(side="right", padx=4)
        tree.bind("<<TreeviewSelect>>", update)
        refresh()
