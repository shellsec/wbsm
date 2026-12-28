"""Shared advanced settings for the task editor, including built-in tasks."""
import tkinter as tk
from tkinter import ttk
from datetime import datetime, timedelta

from schedule_engine import UNITS, Plan, number

ZH = ("秒", "分钟", "小时", "天", "周", "月")


def labels(lang):
    return {"interval": "每 N 秒/分钟/小时/天/周/月" if lang["schedule_type_daily"] == "每天" else "Every N (interval)",
            "cron": "Cron (高级)" if lang["schedule_type_daily"] == "每天" else "Cron (advanced)"}


def summary(item, lang):
    o = item.get("schedule_options") or {}
    if item.get("schedule_type") == "cron":
        return "Cron " + str(o.get("cron", ""))
    if item.get("schedule_type") == "interval":
        unit = o.get("unit", "days")
        n = item.get("schedule_interval", 5)
        if lang["schedule_type_daily"] == "每天":
            return f"每 {n} {dict(zip(UNITS, ZH)).get(unit, unit)}"
        return f"Every {n} {unit}"
    return item.get("schedule_time", "")


class Options:
    def __init__(self, d, initial):
        self.d = d
        f = d.frame_schedule
        o = initial.get("schedule_options") or {}
        self.zh = d._lang["schedule_type_daily"] == "每天"
        self.units = ZH if self.zh else tuple(UNITS)
        self.unit = tk.StringVar(f, dict(zip(UNITS, self.units)).get(o.get("unit","days"), self.units[3]))
        default = (datetime.now()+timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:00")
        self.anchor = tk.StringVar(f, o.get("anchor", default))
        self.cron = tk.StringVar(f, o.get("cron","0 9 * * 1-5"))
        self.catch = tk.BooleanVar(f, o.get("catch_up", False))
        self.skip = tk.BooleanVar(f, o.get("skip_running", True))
        self.retries = tk.StringVar(f, str(o.get("retries", 0)))
        self.delay = tk.StringVar(f, str(o.get("retry_delay", 60)))
        self.rule = ttk.Frame(f)
        self.rule.grid(row=2, column=0, columnspan=4, sticky="w", padx=20)
        r = self.interval = ttk.Frame(self.rule)
        ttk.Label(r, text="每" if self.zh else "Every").pack(side="left")
        ttk.Entry(r, textvariable=d.var_schedule_interval, width=6).pack(side="left", padx=4)
        ttk.Combobox(r, values=self.units, textvariable=self.unit, state="readonly", width=8).pack(side="left")
        ttk.Label(r, text="首次执行" if self.zh else "First run").pack(side="left", padx=6)
        ttk.Entry(r, textvariable=self.anchor, width=22).pack(side="left")
        r = self.expression = ttk.Frame(self.rule)
        ttk.Label(r, text="Cron").pack(side="left")
        ttk.Entry(r, textvariable=self.cron, width=22).pack(side="left", padx=6)
        ttk.Label(r, text="分 时 日 月 星期 (0/7 周日)" if self.zh else "min hour day month weekday (0/7 Sun)").pack(side="left")
        r = ttk.Frame(f)
        r.grid(row=9, column=0, columnspan=4, sticky="w", padx=20, pady=4)
        ttk.Checkbutton(r, text="错过补跑一次" if self.zh else "Catch up once", variable=self.catch).pack(side="left")
        ttk.Checkbutton(r, text="运行中跳过" if self.zh else "Skip if busy", variable=self.skip).pack(side="left", padx=5)
        ttk.Label(r, text="失败重试" if self.zh else "Retries").pack(side="left")
        ttk.Entry(r, textvariable=self.retries, width=4).pack(side="left", padx=3)
        ttk.Label(r, text="次，间隔" if self.zh else "Delay").pack(side="left")
        ttk.Entry(r, textvariable=self.delay, width=6).pack(side="left", padx=3)
        ttk.Label(r, text="秒" if self.zh else "s").pack(side="left")
        d._schedule_next_preview.grid_configure(row=10, columnspan=4)
        d._schedule_next_preview.configure(justify="left", wraplength=435)
        self.remote = tk.BooleanVar(f, initial.get("schedule_remote", False))
        self.remote_check = ttk.Checkbutton(f, variable=self.remote, text=(
            "允许 API/MCP 调整本清理任务的定时计划" if self.zh else "Allow API/MCP to reschedule this cleanup"))
        self.remote_check.grid(row=11, column=0, columnspan=4, sticky="w", padx=20)
        self.remote_check.grid_remove()
        self.clock_labels = [w for w in f.grid_slaves(row=1) if isinstance(w, ttk.Label)]
        # The multi-time hint already includes HH:MM. Avoid stacking two labels.
        for w in self.clock_labels[:]:
            if int(w.grid_info()["column"]) == 2 and w != d._schedule_multi_time_hint:
                w.grid_remove()
                self.clock_labels.remove(w)
        for v in (self.unit, self.anchor, self.cron, self.catch, self.skip, self.retries, self.delay,
                  d.var_schedule_month, d.var_schedule_quarter, d.var_schedule_once_date,
                  d.var_schedule_valid_from, d.var_schedule_valid_until, d.var_schedule_max_runs):
            v.trace_add("write", lambda *_: d._update_schedule_next_preview())

    def show(self, label, clock):
        if self.d._type_reverse_map.get(self.d.var_task_type.get()) == "disk_cleanup":
            self.remote_check.grid()
        else:
            self.remote_check.grid_remove()
        self.interval.pack_forget()
        self.expression.pack_forget()
        for widget in self.clock_labels:
            widget.grid() if clock else widget.grid_remove()
        names = labels(self.d._lang)
        if label == names["interval"]:
            self.interval.pack()
        if label == names["cron"]:
            self.expression.pack()

    def apply(self, item):
        if item.get("script_type") == "disk_cleanup" and self.remote.get():
            item["schedule_remote"] = True
        else:
            item.pop("schedule_remote", None)
        kind = item["schedule_type"]
        retries = number(self.retries.get(), 0, 100, "重试 / retries")
        delay = number(self.delay.get(), 1, 86400, "间隔 / retry delay")
        opts = dict(catch_up=self.catch.get(), skip_running=self.skip.get(), retries=retries, retry_delay=delay)
        if kind == "interval":
            item["schedule_interval"] = number(self.d.var_schedule_interval.get(),1,99999999,"间隔 / interval")
            opts.update(unit=tuple(UNITS)[self.units.index(self.unit.get())], anchor=self.anchor.get().strip())
        elif kind == "cron":
            opts["cron"] = self.cron.get().strip()
        elif kind == "every_hours" and (retries or self.catch.get() or not self.skip.get()):
            old = self.d._feature_initial.get("schedule_options") or {}
            if self.d._feature_initial.get("schedule_type") == kind and old.get("anchor"):
                opts["anchor"] = old["anchor"]
        elif not (retries or self.catch.get() or not self.skip.get()):
            item.pop("schedule_options", None)
            return
        item["schedule_options"] = opts
        Plan(item, datetime.now())
