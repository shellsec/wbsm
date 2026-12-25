"""Desktop operations views, sharing selection, validation and asynchronous progress."""
import json
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

import ops_store as data
import ops_fleet as fleet


def stamp(value):
    return time.strftime("%Y-%m-%d %H:%M",time.localtime(value)) if value else "—"


def form(parent,title,fields):
    win=tk.Toplevel(parent)
    win.title(title)
    win.transient(parent)
    values=[]
    result=[]
    for i,(label,value) in enumerate(fields):
        ttk.Label(win,text=label).grid(row=i,column=0,padx=10,pady=6,sticky="w")
        if isinstance(value,list):
            widget=ttk.Combobox(win,values=value,width=42,state="readonly")
            if value:
                widget.current(0)
        else:
            widget=ttk.Entry(win,width=45)
            widget.insert(0,str(value))
        widget.grid(row=i,column=1,padx=8,pady=6)
        values.append(widget)
    def accept():
        result.extend(w.get().strip() for w in values)
        win.destroy()
    ttk.Button(win,text="确定 / OK",command=accept).grid(row=len(fields),column=1,pady=10)
    win.bind("<Escape>",lambda _:win.destroy())
    win.grab_set()
    win.wait_window()
    return result


class Panel:
    def __init__(self,app,title,labels,multi=False):
        self.app=app
        self.t=app._task_text
        self.win=win=tk.Toplevel(app.root)
        win.title(title)
        win.geometry("970x520")
        self.bar=ttk.Frame(win,padding=6)
        self.bar.pack(fill="x")
        self.text=tk.StringVar(win)
        ttk.Label(win,textvariable=self.text,wraplength=890).pack(fill="x",padx=10,pady=5)
        box=ttk.Frame(win)
        box.pack(fill="both",expand=True,padx=8,pady=6)
        self.view=v=ttk.Treeview(box,columns=list(range(len(labels))),show="headings",
                                 selectmode="extended" if multi else "browse")
        for i,(name,width) in enumerate(labels):
            v.heading(i,text=name)
            v.column(i,width=width,minwidth=55)
        scroll=ttk.Scrollbar(box,command=v.yview)
        v.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        v.pack(fill="both",expand=True)
        self.items={}
        self.busy=False

    def render(self, rows, display):
        self.view.delete(*self.view.get_children())
        self.items={self.view.insert("","end",values=display(row)):row for row in rows}

    def selected(self):
        values=[self.items[k] for k in self.view.selection()]
        if not values:
            raise ValueError(self.t("请先选中记录","Select a row first"))
        return values

    def one(self):
        return self.selected()[0]

    def button(self,zh,en,fn):
        def click():
            if self.busy:
                return
            try:
                fn()
            except Exception as exc:
                messagebox.showerror(self.win.title(),str(exc),parent=self.win)
        ttk.Button(self.bar,text=self.t(zh,en),command=click).pack(side="left",padx=2)

    def confirm(self,text):
        return messagebox.askyesno(self.win.title(),text,parent=self.win,default=messagebox.NO)

    def work(self,fn,done):
        if self.busy:
            return
        self.busy=True
        self.win.protocol("WM_DELETE_WINDOW",lambda:messagebox.showinfo(self.win.title(),self.t("正在执行，请等待完成。","Operation in progress."),parent=self.win))
        self.text.set(self.t("处理中…","Working…"))
        q=queue.Queue()
        def run():
            try:
                q.put(fn())
            except Exception as exc:
                q.put(exc)
        def finish():
            if q.empty():
                self.win.after(100,finish)
                return
            self.busy=False
            self.win.protocol("WM_DELETE_WINDOW",self.win.destroy)
            result=q.get()
            if isinstance(result,Exception):
                self.text.set(str(result))
            else:
                self.text.set("")
                done(result)
        threading.Thread(target=run,daemon=True).start()
        self.win.after(100,finish)


def keys(app,core):
    t=app._task_text
    root=core.CONFIG_PATH.parent
    p=Panel(app,t("独立 API 密钥","Independent API keys"),[(t("名称","Name"),150),(t("角色","Role"),80),
        (t("任务","Tasks"),110),(t("到期","Expires"),150),(t("最近使用","Last use"),150),(t("状态","State"),100)])
    def refresh():
        p.render(data.rows(root,"SELECT * FROM credentials ORDER BY rowid DESC"),lambda r:(
            r["name"],r["role"],r["tasks"],stamp(r["expires"]),stamp(r["last_used"]),
            t("已撤销","Revoked") if r["revoked"] else t("过期","Expired") if r["expires"]<=time.time() else t("有效","Active")))
        p.text.set(t("需开启鉴权并设置自定义主密钥。read 查询，request 申请执行和交接，upgrade 提交升级，disk 磁盘分析与申请清理（不限定任务）。密钥只显示一次。",
                     "Enable authentication with a custom primary key. read: query, request: approvals and handoffs, upgrade: updates, disk: disk reports and cleanup requests (no task filter). Keys shown once."))
    def create():
        settings=core.read_api_server_launch_settings()
        if not settings.get("auth_enabled") or settings.get("api_key") in (None,"","change-me-in-production"):
            raise ValueError(t("请先在设置 → API / MCP 鉴权设置中启用鉴权并设置自定义主密钥。",
                               "First enable authentication and a custom primary key under Settings → API / MCP Authentication."))
        fields=form(p.win,t("新建密钥","Create key"),[(t("名称","Name"),""),(t("角色","Role"),["read","request","upgrade","disk"]),
            (t("任务 ID（逗号分隔，留空全部）","Task IDs (CSV, empty = all)"),""),(t("有效天数","Days"),30)])
        if not fields:
            return
        name,role,tasks,days=fields
        ids=[int(v) for v in tasks.split(",") if v.strip()]
        if not set(ids).issubset({i["id"] for i in app.items}):
            raise ValueError(t("任务不存在","Unknown task ID"))
        if role=="request" and not ids:
            raise ValueError(t("申请执行必须指定任务 ID","Request keys require task IDs"))
        token=data.issue(root,name,role,ids,int(days))
        refresh()
        win=tk.Toplevel(p.win)
        win.title(t("请立即保存，关闭后无法再次查看","Save now. Not recoverable after closing."))
        field=ttk.Entry(win,width=65)
        field.insert(0,token)
        field.configure(state="readonly")
        field.pack(padx=12,pady=12)
        ttk.Button(win,text=t("复制密钥","Copy key"),command=lambda:app._copy_to_clipboard(token)).pack(pady=8)
    def revoke():
        key=p.one()
        if p.confirm(t("撤销后新请求立即失效。已提交的操作仍需单独审核。","Block future requests? Existing operations still require review.")+"\n"+key["name"]):
            data.revoke(root,key["actor"])
            refresh()
    def audit():
        key=p.one()
        view=Panel(app,key["name"],[(t("时间","Time"),150),(t("动作","Action"),270),(t("目标","Target"),130),(t("结果","Result"),120)])
        view.render(data.rows(root,"SELECT * FROM key_events WHERE actor=? ORDER BY stamp DESC LIMIT 500",(key["actor"],)),
                    lambda r:(stamp(r["stamp"]),r["action"],r["target"],r["outcome"]))
    p.button("新建","Create",create)
    p.button("复制交接 ID","Copy recipient ID",lambda:app._copy_to_clipboard(p.one()["actor"]))
    p.button("使用记录","Audit",audit)
    p.button("撤销","Revoke",revoke)
    p.button("刷新","Refresh",refresh)
    refresh()
    return p


def versions(app,core):
    t=app._task_text
    root=core.CONFIG_PATH.parent
    p=Panel(app,t("任务配置版本","Task configuration versions"),[("ID",60),(t("时间","Time"),150),("SHA-256",540)])
    def refresh():
        p.render(data.rows(root,"SELECT id,stamp,digest FROM versions ORDER BY id DESC"),
                 lambda r:(r["id"],stamp(r["stamp"]),r["digest"]))
        p.text.set(t("显示最近 100 次保存前的配置。恢复不会恢复脚本文件。","Last 100 previous configurations. Script files are not restored."))
    def compare(restore=False):
        ident=p.one()["id"]
        raw=core.CONFIG_PATH.read_bytes()
        items=data.revision(root,ident)
        changes=data.differences(json.loads(raw.decode("utf-8-sig")),items)
        detail="\n".join(changes) or t("没有差异","No changes")
        if not restore or not changes:
            win=tk.Toplevel(p.win)
            win.title(t("差异（仅字段名）","Changed fields"))
            body=tk.Text(win,width=82,height=18)
            body.pack(fill="both",expand=True)
            body.insert("end",detail)
            body.configure(state="disabled")
            return
        if app._task_active or app._task_queue.pending or any(i.get("pid") for i in app.items):
            raise ValueError(t("有任务运行或排队，请先处理。","Resolve active and queued tasks before restore."))
        if p.confirm(t("恢复全部任务配置？当前配置将备份。","Restore all tasks? Current configuration will be backed up.")+f"\n#{ident}\n"+detail[:600]):
            if not core.save_config(items,expected=raw):
                raise ValueError(t("保存失败或配置已变化，请重新对比。","Save failed or configuration changed. Compare again."))
            app._load_config()
            app._next_id=core.next_item_id(app.items)
            app._sync_tree()
            refresh()
    p.button("查看差异","Compare",compare)
    p.button("恢复此版本","Restore",lambda:compare(True))
    p.button("刷新","Refresh",refresh)
    refresh()
    return p


def artifacts(app,core):
    t=app._task_text
    p=Panel(app,t("产物与日志","Artifacts and logs"),[(t("任务","Task"),70),(t("时间","Time"),140),
            (t("文件","File"),230),("KiB",80),(t("运行编号","Run ID"),260)],True)
    def render(items):
        p.render(items,lambda r:(r["task"],stamp(r["stamp"]/1e9),r["name"],round(r["size"]/1024,1),r["run"]))
        p.text.set(t("已完成运行的文件，Ctrl / Shift 多选。","Completed runs. Ctrl/Shift to multi-select.")+
                   f'   {len(items)} · {sum(i["size"] for i in items)/2**20:.2f} MiB')
    def refresh():
        p.work(lambda:data.file_inventory(core),render)
    def plan():
        fields=form(p.win,t("预览清理（0 表示不限）","Preview (0 = no limit)"),[(t("保留天数","Days"),30),(t("容量 MiB","Size MiB"),0)])
        if fields:
            items=data.cleanup_plan(list(p.items.values()),*map(int,fields))
            p.view.selection_set([k for k,v in p.items.items() if v in items])
            p.text.set(t("仅选中候选文件，尚未删除。","Selected candidates only. Nothing deleted.")+f'  {len(items)} · {sum(i["size"] for i in items)/2**20:.2f} MiB')
    def archive(clean=False):
        selected=p.selected()
        if clean and not p.confirm(t("归档校验后删除选中的原件？","Remove selected originals after archive verification?")+f"\n{len(selected)}"):
            return
        path=filedialog.asksaveasfilename(parent=p.win,defaultextension=".zip",initialfile=time.strftime("wbsm-%Y%m%d-%H%M%S.zip"))
        if path:
            def done(result):
                messagebox.showinfo(p.win.title(),f"{len(result)} · {path}",parent=p.win)
                refresh()
            p.work(lambda:data.archive(core,selected,path,clean),done)
    p.button("刷新","Refresh",refresh)
    p.button("归档选中","Archive selected",archive)
    p.button("清理预览","Preview cleanup",plan)
    p.button("归档后清理选中","Archive and remove",lambda:archive(True))
    refresh()
    return p


def nodes(app,core):
    t=app._task_text
    root=core.CONFIG_PATH.parent
    p=Panel(app,t("多机管理","Fleet"),[(t("节点","Node"),125),(t("分组","Group"),95),
            (t("地址","Endpoint"),215),(t("部署任务","Deploy ID"),80),(t("状态","Status"),120),(t("结果","Result"),265)],True)
    filters=ttk.Frame(p.win)
    filters.pack(before=p.bar,fill="x",padx=8,pady=5)
    group=ttk.Combobox(filters,state="readonly",width=18)
    batches=ttk.Combobox(filters,state="readonly",width=46)
    ttk.Label(filters,text=t("分组","Group")).pack(side="left")
    group.pack(side="left",padx=6)
    ttk.Label(filters,text=t("批次","Batch")).pack(side="left")
    batches.pack(side="left",padx=6)
    current={}
    def refresh(batch=None):
        if p.busy:
            return
        all_nodes=data.rows(root,"SELECT * FROM nodes ORDER BY category,name")
        categories=sorted({r["category"] for r in all_nodes})
        selected=group.get()
        group["values"]=[t("全部","All"),*categories]
        if selected not in categories:
            group.current(0)
        history=data.rows(root,"SELECT batch,action,max(stamp) AS date FROM jobs GROUP BY batch ORDER BY date DESC LIMIT 100")
        choice=batch or current.get("batch")
        index=next((i for i,v in enumerate(history) if v["batch"]==choice),0)
        batches["values"]=[stamp(r["date"])+" · "+r["action"]+" · "+r["batch"][:8] for r in history]
        if history:
            batches.current(index)
            current.update(history[index])
        current["history"]=history
        results={r["name"]:r for r in data.rows(root,"SELECT * FROM jobs WHERE batch=?",(current.get("batch"),))}
        current["results"]=results
        def display(r):
            old=results.get(r["name"],{})
            return (r["name"],r["category"],r["endpoint"],r["task"] or "—",old.get("state","—"),old.get("detail",""))
        p.render([n for n in all_nodes if not group.current() or group.get()==n["category"]],display)
        p.text.set(t("Ctrl / Shift 多选。部署将向目标机申请启动预设任务。queued 表示仅已排队。","Multi-select with Ctrl/Shift. Deployment requests approval on each target. Queued is not completion."))
    def edit(existing=None):
        r=existing or {}
        fields=form(p.win,t("节点设置","Node settings"),[(t("唯一名称","Unique name"),r.get("name","")),
            (t("分组","Group"),r.get("category","default")),("HTTPS / SSH tunnel",r.get("endpoint","http://127.0.0.1:8765")),
            (t("密钥环境变量名（不填密钥）","Key environment variable name"),r.get("credential","WBSM_API_KEY")),
            (t("部署任务 ID（0 为禁用）","Deploy task ID (0 off)"),r.get("task",0))])
        if fields:
            name,cat,url,env,task=fields
            if existing and existing["name"]!=name:
                raise ValueError(t("请新建不同名称的节点","Use Add for a different node name"))
            if not existing and data.rows(root,"SELECT name FROM nodes WHERE name=?",(name,)):
                raise ValueError(t("节点已存在","Node already exists"))
            fleet.save_node(root,name,url,env,cat,int(task))
            refresh()
    def remove():
        names=[(n["name"],) for n in p.selected()]
        if p.confirm(t("仅移除本机节点登记？","Remove local registrations only?")+f" ({len(names)})"):
            with data.store(root,True) as db:
                db.executemany("DELETE FROM nodes WHERE name=?",names)
            refresh()
    def start(action,mode="new"):
        batch=None
        if mode=="new":
            selection=p.selected()
        else:
            if "batch" not in current:
                return
            batch=current["batch"]
            action=current["action"]
            selection=[n for n in p.items.values() if n["name"] in current["results"] and
                current["results"][n["name"]]["state"] in ({"error","pending"} if mode=="retry" else
                fleet.UPDATE_IN_PROGRESS | {"unconfirmed","pending_approval","approved","executing","reserved"})]
        if not selection:
            p.text.set(t("本组没有匹配节点。","No matching nodes in group."))
            return
        if action in ("deploy","upgrade","disk-request") and mode!="poll":
            details="\n".join(f'{r["name"]} · {r["endpoint"]} '+(f'#{r["task"]}' if action=="deploy" else "") for r in selection)
            for start in range(0,len(selection),12):
                shown="\n".join(details.splitlines()[start:start+12])
                if not p.confirm(t("确认目标（全部确认后才提交）","Review targets (submit after all pages)")+
                                 f"\n{action} · {start+1}–{min(start+12,len(selection))}/{len(selection)}\n"+shown):
                    return
        def done(ident):
            refresh(ident)
            counts={}
            for r in current["results"].values():
                counts[r["state"]]=counts.get(r["state"],0)+1
            p.text.set("  ·  ".join(f"{k} {v}" for k,v in counts.items()))
        progress=queue.Queue()
        count=0
        def poll():
            nonlocal count
            while not progress.empty():
                _,name,state,detail=progress.get_nowait()
                count+=1
                for key,node in p.items.items():
                    if node["name"]==name:
                        p.view.item(key,values=(name,node["category"],node["endpoint"],node["task"] or "—",state,
                                                json.dumps(detail,ensure_ascii=False)))
                if p.busy:
                    p.text.set(f"{count}/{len(selection)}  {name} · {state}")
            if p.busy:
                p.win.after(200,poll)
        p.work(lambda:fleet.dispatch(root,selection,action,batch,lambda *msg:progress.put(msg)),done)
        poll()
    def detail():
        job=current["results"].get(p.one()["name"])
        if job:
            messagebox.showinfo(p.win.title(),job["endpoint"]+"\n"+job["state"]+"\n"+job["detail"],parent=p.win)
    for label,action in [(t("磁盘巡检","Disks"),"disk"),(t("申请清理 C 盘","Request C: cleanup"),"disk-request")]:
        ttk.Button(filters,text=label,command=lambda a=action:start(a)).pack(side="left",padx=2)
    group.bind("<<ComboboxSelected>>",lambda _:refresh())
    batches.bind("<<ComboboxSelected>>",lambda _:refresh(current["history"][batches.current()]["batch"]))
    p.view.bind("<Double-1>",lambda _:detail() if p.view.selection() else None)
    p.button("添加","Add",edit)
    p.button("编辑","Edit",lambda:edit(p.one()))
    p.button("移除","Remove",remove)
    p.button("全选","All",lambda:p.view.selection_set(p.view.get_children()))
    p.button("巡检","Inspect",lambda:start("inspect"))
    p.button("部署","Deploy",lambda:start("deploy"))
    p.button("查版本","Check",lambda:start("check"))
    p.button("升级","Update",lambda:start("upgrade"))
    p.button("跟踪批次","Track",lambda:start(None,"poll"))
    p.button("重试错误","Retry errors",lambda:start(None,"retry"))
    refresh()
    return p


def handoffs(app,core,run=None):
    t=app._task_text
    root=core.CONFIG_PATH.parent
    p=Panel(app,t("AI 交接","AI handoffs"),[(t("时间","Time"),140),(t("发起","From"),110),
        (t("接收","To"),110),(t("状态","Status"),85),(t("摘要","Summary"),330)])
    def refresh():
        names={r["actor"]:r["name"] for r in data.rows(root,"SELECT actor,name FROM credentials")}
        p.render(data.rows(root,"SELECT * FROM handoffs ORDER BY changed DESC LIMIT 300"),
                 lambda r:(stamp(r["changed"]),names.get(r["sender"],r["sender"][:12]),names.get(r["recipient"],"—"),r["state"],r["note"]))
        p.text.set(t("交接只传摘要和编号，不共享日志、密钥或文件权限。","Handoffs share notes and IDs only, never credentials, logs or permissions."))
    def send():
        rows=data.rows(root,"SELECT actor,name FROM credentials WHERE revoked IS NULL AND expires>?",(time.time(),))
        names={r["name"]+" · "+r["actor"][4:12]:r["actor"] for r in rows}
        if not names:
            raise ValueError(t("请先创建独立密钥","Create a recipient key first"))
        result=form(p.win,t("发起交接","Send handoff"),[(t("接收人","To"),list(names)),(t("摘要和下一步（勿含密码）","Summary and next step, no secrets"),"")])
        if result:
            core.read_execution_receipt(run)
            data.transfer(root,"desktop",dict(action="send",recipient=names[result[0]],note=result[1],run_id=run))
            refresh()
    if run:
        p.button("交接当前运行","Send this run",send)
    p.button("复制交接信息","Copy summary",lambda:app._copy_to_clipboard(p.one()["run"]+"\n"+p.one()["note"]))
    def cancel():
        data.transfer(root,"desktop",{"id":p.one()["id"],"action":"cancel"})
        refresh()
    p.button("撤销桌面交接","Cancel desktop handoff",cancel)
    p.button("刷新","Refresh",refresh)
    refresh()
    return p
