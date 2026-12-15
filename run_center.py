"""Desktop view of task runs and operations for this instance."""
import json
import os
import queue
import threading
import time
import tkinter as tk
from datetime import datetime, timedelta
from tkinter import ttk, messagebox
from uuid import uuid4

from ai_operations import read_operation, reserve_operation, transition_operation, run_index


def show(app, core, legacy):
    tr = app._task_text
    root = core.CONFIG_PATH.parent
    db = root / "ai_operations.sqlite3"
    dialog = tk.Toplevel(app.root)
    dialog.title(tr("运行记录", "Run history"))
    dialog.geometry("1020x650")
    dialog.minsize(810, 490)
    filters = ttk.Frame(dialog, padding=8)
    filters.pack(fill="x")
    names = {str(task["id"]): task.get("name", "") for task in app.items}
    all_label = tr("全部", "All")

    labels = {
        "manual": tr("手动", "Manual"), "schedule": tr("定时", "Schedule"),
        "ai-approval": tr("AI 审批", "AI review"), "chain": tr("串联", "Chain"),
        "pending_approval": tr("待审批", "Pending approval"), "approved": tr("已批准", "Approved"),
        "running": tr("运行中", "Running"), "success": tr("成功", "Success"),
        "failed": tr("失败", "Failed"), "rejected": tr("已拒绝", "Rejected"),
        "invalidated": tr("需重新申请", "Resubmit required"), "expired": tr("已过期", "Expired"),
        "interrupted": tr("已中断", "Interrupted"), "stopped": tr("已停止", "Stopped"),
        "unknown": tr("未知", "Unknown"),
    }

    def choice(label, values, width):
        ttk.Label(filters, text=label).pack(side="left", padx=3)
        field = ttk.Combobox(filters, values=[all_label, *(labels.get(v, v) for v in values)], width=width, state="readonly")
        field.keys_for_filter = [None, *values]
        field.current(0)
        field.pack(side="left")
        field.bind("<<ComboboxSelected>>", lambda _: refresh())
        return field

    task = choice(tr("任务", "Task"), [f"{k} · {v}" for k, v in names.items()], 21)
    source = choice(tr("来源", "Source"), sorted({"ai-approval", "schedule", "manual", "chain"} |
                    {r["trigger"] for rows in app._execution_history.values() for r in rows if r.get("trigger")}), 12)
    state = choice(tr("状态", "Status"), ["pending_approval", "approved", "running", "success", "failed",
                   "rejected", "invalidated", "expired", "interrupted", "stopped", "unknown"], 17)
    dates = []
    for text in (tr("从", "From"), tr("至", "To")):
        ttk.Label(filters, text=text).pack(side="left", padx=4)
        entry = ttk.Entry(filters, width=11)
        entry.pack(side="left")
        entry.bind("<Return>", lambda _: refresh())
        dates.append(entry)
    bar = ttk.Frame(dialog, padding=(8, 0))
    bar.pack(fill="x")
    frame = ttk.Frame(dialog, padding=8)
    frame.pack(fill="both", expand=True)
    columns = ("time", "task", "source", "state", "duration", "exit", "files")
    table = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse", height=10)
    for col, label, width in zip(columns, [tr("时间", "Time"), tr("任务", "Task"), tr("来源", "Source"),
            tr("状态", "Status"), tr("耗时", "Duration"), tr("退出码", "Exit"), tr("产物", "Files")],
            [150, 170, 100, 116, 70, 56, 56]):
        table.heading(col, text=label)
        table.column(col, width=width)
    scroll = ttk.Scrollbar(frame, command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    table.pack(fill="both", expand=True)
    tools = ttk.Frame(dialog, padding=8)
    tools.pack(side="bottom", fill="x")
    detail = tk.Text(dialog, height=11, wrap="word", state="disabled")
    detail.pack(fill="both", expand=True, padx=8)
    rows = {}
    page = 0
    generation = 0
    summary = tk.StringVar()

    def refresh(offset=0):
        nonlocal page, generation
        query = {"offset": offset, "limit": 50}
        if task.current() > 0:
            query["task_id"] = int(task.get().split()[0])
        for field, key in ((source, "trigger"), (state, "status")):
            if field.current() > 0:
                query[key] = field.keys_for_filter[field.current()]
        try:
            for field, key in zip(dates, ("since", "until")):
                if field.get():
                    date = datetime.strptime(field.get(), "%Y-%m-%d")
                    query[key] = date.timestamp() if key == "since" else (date + timedelta(days=1)).timestamp() - .000001
        except ValueError:
            messagebox.showerror(dialog.title(), "YYYY-MM-DD", parent=dialog)
            return
        page = offset
        generation += 1
        token = generation
        summary.set(tr("正在读取…", "Loading…"))
        table.delete(*table.get_children())
        rows.clear()
        select()
        answer = queue.Queue()
        history = {k: [r.copy() for r in v] for k, v in app._execution_history.items()}

        def load():
            try:
                core.recover_ai_operations(db)
                answer.put(run_index(db, history, **query))
            except Exception as exc:
                answer.put(exc)

        def display():
            if token != generation:
                return
            try:
                data = answer.get_nowait()
            except queue.Empty:
                dialog.after(100, display)
                return
            if isinstance(data, Exception):
                summary.set(str(data))
                return
            for r in data["items"]:
                name = r["task_name"] or names.get(str(r["task_id"]), "")
                duration = r["duration"]
                when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["start_time"])) if r["start_time"] else "—"
                key = table.insert("", "end", values=(when, f'#{r["task_id"]} {name}', labels.get(r["trigger"], r["trigger"] or "—"),
                    labels.get(r["status"], r["status"]), "—" if duration is None else f"{duration:.1f}s",
                    r["exit_code"] if r["exit_code"] is not None else "—", r["artifact_count"]))
                rows[key] = r
            summary.set(f'{offset + bool(rows)}–{offset + len(rows)} / {data["total"]}    YYYY-MM-DD')
            prev.configure(state="normal" if page else "disabled")
            nxt.configure(state="normal" if page + len(rows) < data["total"] else "disabled")
            if rows:
                table.selection_set(next(iter(rows)))

        threading.Thread(target=load, daemon=True).start()
        dialog.after(60, display)

    def selected():
        return rows.get(next(iter(table.selection()), None), {})

    def select(event=None):
        row = selected()
        content = ""
        for button in (copy, review, retry, files):
            button.configure(state="disabled")
        if row:
            try:
                data = {}
                if row["operation_id"]:
                    data["operation"] = read_operation(db, row["operation_id"])
                    review.configure(state="normal")
                    if data["operation"].get("result"):
                        data["operation"]["result"].pop("snapshot",None)
                    for event in data["operation"]["events"]:
                        if event["actor"].startswith("api:"):
                            event["actor"] = event["actor"][:12]
                    if data["operation"]["actor"].startswith("api:"):
                        data["operation"]["actor"] = data["operation"]["actor"][:12]
                if row["run_id"]:
                    data["receipt"] = core.read_execution_receipt(row["run_id"])
                    data["receipt"].pop("snapshot",None)
                    if row["artifact_count"]:
                        files.configure(state="normal")
                receipt = data.get("receipt", {})
                title = row.get("task_name") or names.get(str(row["task_id"]), "—")
                summary_text = f'#{row["task_id"]} {title} · {labels.get(row["status"], row["status"])}'
                excerpt = receipt.get("log_tail") or receipt.get("log_note", "")
                content = summary_text + "\n" + excerpt + "\n" + json.dumps(data or row, ensure_ascii=False, indent=2)
                copy.configure(state="normal")
                if row["status"] in {"failed", "invalidated"} and str(row["task_id"]) in names:
                    retry.configure(state="normal")
            except Exception as exc:
                content = str(exc)
        detail.configure(state="normal")
        detail.delete("1.0", "end")
        detail.insert("end", content)
        detail.configure(state="disabled")

    def request_again():
        row = selected()
        try:
            item = next((i for i in core.load_cli_task_items() if i["id"] == row["task_id"]), None)
            if item and row.get("task_name") and item.get("name") != row["task_name"]:
                raise ValueError(tr("任务名称已变化，请核对当前任务。", "Task name changed. Review the current task."))
            if not item or item.get("system_api_action") or core.is_system_power_task(item):
                raise ValueError(tr("该任务不支持重试", "Task not eligible"))
            action = row.get("action", "start")
            prompt = tr("按当前配置重新提交审批？", "Submit current configuration for approval?") + f'\n{action} · {item["name"]}'
            if not messagebox.askyesno(dialog.title(), prompt, parent=dialog):
                return
            op, _ = reserve_operation(db, actor="desktop-retry", request_key=uuid4().hex,
                                      action=action, target=str(item["id"]), parameters=item)
            transition_operation(db, op["operationId"], actor="desktop-retry",
                                 event="request_approval", expires_at=time.time()+900)
            refresh()
            app._show_ai_operations(op["operationId"])
        except Exception as exc:
            messagebox.showerror(dialog.title(), str(exc), parent=dialog)

    def open_files():
        path = root / "run-artifacts" / selected()["run_id"]
        if path.is_dir() and path.resolve() == path.absolute():
            os.startfile(path)
        else:
            messagebox.showerror(dialog.title(), tr("产物目录已变更", "Artifact directory changed"), parent=dialog)

    def button(parent, text, cmd):
        widget = ttk.Button(parent, text=text, command=cmd)
        widget.pack(side="left", padx=3)
        return widget

    import ops_ui
    def diagnose():
        row=selected()
        if not row.get("run_id"):
            messagebox.showinfo(dialog.title(),tr("没有运行编号","No run ID"),parent=dialog)
            return
        try:
            result=ops_ui.data.diagnose(core,row["run_id"])
            detail.configure(state="normal")
            detail.delete("1.0","end")
            detail.insert("end",json.dumps(result,ensure_ascii=False,indent=2))
            detail.configure(state="disabled")
        except Exception as exc:
            messagebox.showerror(dialog.title(),str(exc),parent=dialog)

    button(bar, tr("刷新", "Refresh"), refresh)
    prev = button(bar, "‹", lambda: refresh(max(0, page-50)))
    nxt = button(bar, "›", lambda: refresh(page+50))
    ttk.Label(bar, textvariable=summary).pack(side="left", padx=6)
    button(bar, tr("按任务统计与导出", "Task stats and export"), legacy)
    copy = button(tools, tr("复制 AI 排障信息", "Copy AI diagnostics"),
                  lambda: app._copy_to_clipboard(detail.get("1.0", "end-1c")))
    review = button(tools, tr("查看审批", "Review"), lambda: app._show_ai_operations(selected()["operation_id"]))
    files = button(tools, tr("打开产物目录", "Open artifacts"), open_files)
    retry = button(tools, tr("重新申请执行", "Request retry"), request_again)
    button(bar,tr("产物管理","Artifacts"),lambda:ops_ui.artifacts(app,core))
    button(tools,tr("失败诊断","Diagnose"),diagnose)
    button(tools,tr("AI 交接","Hand off"),lambda:ops_ui.handoffs(app,core,selected().get("run_id")))
    table.bind("<<TreeviewSelect>>", select)
    refresh()
    return dialog
