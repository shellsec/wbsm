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


class AppTab:
    def __init__(self, top, pane, saved, manager, account, revision, tr):
        self.top, self.manager, self.tr = top, manager, tr
        self.account, self.revision = account, revision
        self.sid = saved.get("sid")
        self.rows = [dict(row) for row in saved.get("appSnapshots", [])]
        self.known = {row["id"] for row in self.rows}
        ttk.Label(pane, text=tr(
            f"仅授权 {account} 通过 SSH 和本机 API 读取所选窗口。该账号所有已授权公钥共享权限。保存后关闭窗口或重启仍有效。每次截图前本机可取消。",
            f"Allow {account} and its SSH keys to read selected windows via the local API. Saved grants persist across restarts. Each read has a local cancel notice."),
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

    def draw(self):
        tr = self.tr
        self.tree.delete(*self.tree.get_children())
        paused = getattr(self.manager.service, "paused_apps", ())
        for row in self.rows:
            state = (tr("公钥变更，请重新添加", "Keys changed") if row["revision"] != self.revision else
                     tr("本机暂停", "Local pause") if row["paused"] else
                     tr("API 已暂停", "API paused") if row["id"] in paused else
                     tr("已授权", "Granted") if row["id"] in self.known else tr("待保存", "Unsaved"))
            self.tree.insert("", "end", iid=row["id"], values=(row["name"],row["id"],state))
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
            self.rows = [r for r in self.rows if r["id"] not in ids]
        else:
            for row in self.rows:
                if row["id"] in ids:
                    row["paused"] = paused
        self.draw()

    def policy(self, sid):
        if self.rows and (sid != self.sid or self.revision != apps.cs.grant_revision()):
            raise ValueError(self.tr("账号或公钥已变化，请重新打开授权窗口。", "Account or keys changed. Reopen management."))
        return self.rows

    def committed(self, disabled=False):
        if disabled:
            self.rows.clear()
        self.known = {r["id"] for r in self.rows}
        self.draw()

    def pick(self):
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
        blocked = set()
        select, clear = _selection_buttons(bar, tree, tr, lambda: tuple(items))
        reasons = {
            "added": tr("已添加，请返回查看", "Already added"),
            "minimized": tr("已最小化，请还原窗口", "Minimized · restore window"),
            "hidden": tr("不可见，请切回该桌面", "Hidden · show on this desktop"),
            "untitled": tr("窗口没有标题", "No window title"),
            "protected": tr("受保护或不支持的应用", "Protected or unsupported"),
            "security-client": tr("安全客户端不支持远程截图", "Security client · no remote snapshots"),
            "elevated": tr("已提权，请以普通权限打开该应用", "Reopen app as a standard user"),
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
            blocked.clear()
            try:
                entries = apps.candidates(blocked=blocked)
            except (OSError, RuntimeError, ValueError):
                entries = []
                blocked.add(("", "inventory-unavailable"))
            for entry in entries:
                name = Path(entry[2]).name
                if any(apps.matches_entry(r, entry) for r in self.rows):
                    blocked.add((name, "added"))
                else:
                    state = (tr("可添加，还原窗口后可截图", "Available · restore to capture")
                             if apps.cs.user.IsIconic(apps.w.HWND(entry[1])) else tr("可添加", "Available"))
                    iid = tree.insert("", "end", values=(name, state, entry[4]))
                    items[iid] = entry
            for name, reason in sorted(blocked, key=lambda row: (row[1] == "protected", row[0].casefold())):
                tree.insert("", "end", values=(name or "—",reasons.get(reason, reasons["cannot-verify"]),"—"),tags=("blocked",))
            if not items and not blocked:
                tree.insert("", "end", values=("—", tr("当前桌面未检测到应用窗口", "No app windows detected"),"—"), tags=("blocked",))
            select.configure(state="normal" if items else "disabled")
            add_all.configure(state="normal" if items else "disabled")
            update()

        def update(*_):
            invalid = tuple(i for i in tree.selection() if i not in items)
            if invalid:
                tree.selection_remove(invalid)
            n = len(tree.selection())
            if items:
                text = tr(f"已选 {n} / {len(items)} 个可添加窗口，添加后请保存。",f"{n} of {len(items)} available windows selected. Save after adding.")
            elif blocked and all(reason == "added" for _, reason in blocked):
                text = tr("已全部添加，返回授权列表即可查看。", "All apps already added. Return to the grants list.")
            elif any(reason == "security-client" for _, reason in blocked):
                text = tr("当前可添加 0 个。iOA 等安全客户端不支持远程截图，提升 WBSM 权限无效。其他应用请看上方的处理建议。",
                          "0 available. Elevating WBSM cannot enable snapshots of security clients such as iOA. See each row for other apps.")
            else:
                text = tr("当前可添加 0 个。请查看上方原因，在当前桌面打开普通权限应用后点「刷新」。",
                          "0 available. Check the reasons above. Open a standard-user app on this desktop and select Refresh.")
            summary.configure(text=text)
            clear.configure(state="normal" if n else "disabled")
            add.configure(state="normal" if n else "disabled")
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
        tree.bind("<<TreeviewSelect>>", update)
        refresh()
