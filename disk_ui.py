"""Editor for scheduled cleanup and local review of remote requests."""
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import disk_space as ds


def size(value):
    if value is None:
        return "—"
    for unit in ("B","KiB","MiB","GiB","TiB"):
        if abs(value)<1024 or unit=="TiB":
            return f"{value:.1f} {unit}"
        value /= 1024


def stamp(value):
    return time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(value))


def review_requests(app, core):
    """Only remote plans need a local decision. Never run on a timer."""
    from disk_automation import summary
    t = app._task_text
    jobs = app._disk_jobs = getattr(app, "_disk_jobs", {})
    if "review" in jobs:
        return
    try:
        pending = ds.history(core, pending=True)
    except Exception as exc:
        app._set_execution_status(str(exc))
        return
    if not pending:
        app._set_execution_status(t("暂无待审批的远程清理请求", "No pending remote cleanup requests"))
        return
    for plan in pending:
        details = "\n".join(f'{r["path"]}  ({size(r["size"])})' for r in plan["rows"])
        answer = messagebox.askyesnocancel(
            t("远程清理审批", "Remote cleanup approvals"),
            f'{plan["actor"]}\n{stamp(plan["stamp"])} · {plan["drive"]} · {size(plan["size"])}\n'
            + t("批准并永久删除下列目录中的过期缓存？选「否」拒绝申请。",
                "Approve permanent removal of stale caches? No rejects this request."),
            detail=details, parent=app.root)
        if answer is None:
            return
        if not answer:
            try:
                ds.transition(core,plan["id"],plan["actor"],"pending_approval","rejected")
                app._set_execution_status(t("已拒绝远程清理请求","Remote cleanup rejected"))
            except Exception as exc:
                app._set_execution_status(str(exc))
            continue
        stop = jobs["review"] = threading.Event()
        out = queue.SimpleQueue()
        def work():
            try:
                out.put(ds.execute(core,plan,ds.Walk(stop,budget=600)))
            except Exception as exc:
                out.put(exc)
        def finish():
            try:
                result = out.get_nowait()
            except queue.Empty:
                app.root.after(150, finish)
                return
            jobs.pop("review",None)
            message = str(result) if isinstance(result,Exception) else summary(app,result).replace("\n"," · ")
            app._set_execution_status(message)
            app._append_disk_cleanup_log(message)
        app._set_execution_status(t("正在执行远程清理请求…","Processing remote cleanup…"))
        threading.Thread(target=work,daemon=False).start()
        app.root.after(150, finish)
        return


class CleanupEditor(ttk.LabelFrame):
    """Embedded in Basic. The normal Schedule tab controls calendar triggers."""
    def __init__(self, parent, dialog, core, initial):
        import disk_automation as auto
        self.dialog, self.core = dialog, core
        self.t = t = lambda zh,en: zh if dialog._current_language.startswith("zh") else en
        super().__init__(parent,text=t("自动清理 · 在「定时」页设置执行时间","Cleanup · Set times on the Schedule tab"),padding=6)
        try:
            p = auto.validate(initial.get("cleanup_policy"))
        except (TypeError,ValueError):
            p = auto.one_click()
        self.fields = {}
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top,text=t("一键清理","One-click cleanup")).pack(side="left",padx=4)
        self.fields["drive"] = tk.StringVar(self,p["drive"])
        ttk.Combobox(top,textvariable=self.fields["drive"],values=[d["drive"] for d in ds.inventory()],
                     width=5,state="readonly").pack(side="left")
        ttk.Label(self,text=t("0 天表示立即清理已关闭应用的可重建缓存。临时文件、系统归档和备份仍有保护期。",
            "0 days clears rebuildable caches of closed apps immediately. Minimum ages still apply to temporary files, archives and backups."),
            wraplength=420).pack(anchor="w",pady=4)
        for parts in ((("days",t("保留天数","Retain days")),("low",t("低空间 GiB","Low GiB"))),
                      (("alert",t("告警 GiB","Alert GiB")),("cooldown",t("低空间冷却(小时)","Cooldown (h)")))):
            row = ttk.Frame(self)
            row.pack(fill="x")
            for k,label in parts:
                ttk.Label(row,text=label).pack(side="left",padx=3)
                self.fields[k] = tk.StringVar(self,str(p[k]))
                ttk.Entry(row,textvariable=self.fields[k],width=6).pack(side="left",padx=3)
        for k,label in (("only_low",t("定时到点时，仅在低空间下清理","Only run scheduled cleanup when low")),
                        ("monitor",t("独立监测剩余空间，低于阈值自动清理和告警","Monitor independently for low space and alerts"))):
            self.fields[k] = tk.BooleanVar(self,p[k])
            ttk.Checkbutton(self,text=label,variable=self.fields[k]).pack(anchor="w")
        ttk.Label(self,foreground="#b54900",text=t("保存后到点直接永久删除，包括满 30 天的 WPS 备份。系统盘还会关闭休眠、混合睡眠和快速启动。","Saving schedules permanent cleanup including WPS backups over 30 days old. On the system drive this disables hibernation, hybrid sleep and Fast Startup."),
                  wraplength=425).pack(anchor="w")

    def policy(self):
        import disk_automation as auto
        try:
            p = {k:v.get() for k,v in self.fields.items()}
            for k in ("days","low","alert","cooldown"):
                p[k] = int(p[k])
            return auto.validate(dict(p,categories=auto.one_click(p["drive"])["categories"]))
        except (TypeError,ValueError):
            messagebox.showwarning(self["text"],self.t(
                "保留 0–3650 天，冷却 1–720 小时，告警值应在 1 和低空间阈值之间。",
                "Retain 0–3650 days, cooldown 1–720 hours, alert 1 to low threshold."),parent=self.dialog)

    def confirm(self):
        return self.policy()
