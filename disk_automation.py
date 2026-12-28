"""Local, opt-in cleanup. Only signed editor choices may run unattended."""
from contextlib import closing
import hmac
import json
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import threading
import time
import uuid

import disk_space as ds
from ai_operations import _audit_key

GIB = 1024**3
LABELS = {
    "temp": ("临时文件", "Temp files"),
    "browser": ("浏览器缓存", "Browser caches"),
    "apps": ("软件缓存", "App caches"),
    "graphics": ("显卡缓存", "Graphics caches"),
    "reports": ("过期错误报告", "Old error reports"),
    "runtime": ("WBSM 旧运行文件", "Old WBSM runtime"),
    "dev": ("开发缓存", "Build caches"),
    "logs": ("历史任务日志", "Completed task logs"),
    "dumps": ("崩溃转储", "Crash dumps"),
    "extended": ("扩展缓存", "Additional caches"),
    "wps": ("WPS 旧备份", "Old WPS backups"),
    "hibernate": ("关闭休眠", "Disable hibernation"),
}
SAFE = tuple(LABELS)[:4]
RECOMMENDED = tuple(LABELS)[:6]


def one_click(drive="C:"):
    p = defaults(drive)
    p["days"] = 0
    p["categories"] = [*RECOMMENDED,"extended","dev","wps"]
    if drive == Path(os.environ["SystemRoot"]).drive:
        p["categories"].append("hibernate")
    return p


def category(rule):
    if rule.name == "WPS backups":
        return "wps"
    if rule.group == "extended":
        return "extended"
    if rule.name in ("Edge", "Chrome", "Firefox", "Brave", "Vivaldi", "Edge shaders", "Dawn shaders"):
        return "browser"
    if rule.name in ("DirectX", "NVIDIA", "AMD", "NVIDIA shaders"):
        return "graphics"
    if rule.group == "dev" or rule.name in ("npm logs", "Gradle logs"):
        return "dev"
    if rule.name in ("VS Code", "Cursor", "Teams", "Discord", "Slack", "Obsidian"):
        return "apps"
    return {"Thumbnails":"apps", "Temp":"temp", "WBSM runtime":"runtime", "WBSM logs":"logs",
            "WER":"reports", "WER system":"reports", "Crash dumps":"dumps"}.get(rule.name)


def report_category(rule):
    if rule.report:
        return rule.report
    key = category(rule)
    if key == "extended":
        if rule.name in ("Old prefetch","CBS archives","Delivery cache","Update cache"):
            return "system"
        if rule.name in ("Opera","Opera GX","Internet cache"):
            return "browser"
        if rule.name.startswith(("Intel ","NVIDIA ","DirectX ")):
            return "graphics"
        return "apps"
    return key or "extended"


def defaults(drive="C:"):
    return dict(drive=drive, days=7, categories=list(RECOMMENDED), low=15, alert=5,
                monitor=False, only_low=False, cooldown=24)


def validate(p):
    if not isinstance(p, dict) or set(p) != set(defaults()) or not re.fullmatch("[A-Z]:",str(p["drive"])):
        raise ValueError("Invalid policy")
    for k, limit in (("days",3650), ("low",1000000), ("alert",1000000), ("cooldown",720)):
        if type(p[k]) is not int or not (0 if k=="days" else 1) <= p[k] <= limit:
            raise ValueError(k)
    if p["alert"] > p["low"] or any(type(p[k]) is not bool for k in ("only_low","monitor")):
        raise ValueError("alert")
    if not isinstance(p["categories"],list) or not p["categories"] or any(k not in LABELS for k in p["categories"]):
        raise ValueError("categories")
    return p


def seal(core, item, create=False):
    policy = validate(item["cleanup_policy"])
    fields = {k:v for k,v in core.config_item_to_save(item).items() if k.startswith("schedule_")}
    payload = json.dumps([item["id"], policy, fields], sort_keys=True, allow_nan=False).encode()
    return hmac.digest(_audit_key(ds.database(core),create=create), payload, "sha256").hex()


def approved(core, item):
    try:
        return (item.get("script_type")=="disk_cleanup" and
                hmac.compare_digest(seal(core,item),item["cleanup_seal"]))
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error):
        return False


def status(core):
    rows = []
    drives = {r["drive"]:r["free"] for r in ds.inventory()}
    for item in core.load_cli_task_items():
        if item.get("script_type") != "disk_cleanup":
            continue
        row = dict(taskId=item["id"], approved=approved(core,item))
        if row["approved"]:
            p = item["cleanup_policy"]
            free = drives.get(p["drive"])
            row.update(wpsBackups="wps" in p["categories"],disableHibernation="hibernate" in p["categories"],
                       drive=p["drive"], scheduled=bool(item.get("schedule_enabled")),
                       monitor=p["monitor"], thresholdGiB=p["low"], alertGiB=p["alert"],
                       low=free is not None and free < p["low"]*GIB,
                       critical=free is not None and free < p["alert"]*GIB)
        rows.append(row)
    return rows


def note(core, item, trigger, state, free=None, reason=None, scan=None):
    stamp = time.time()
    r = dict(id=uuid.uuid4().hex, stamp=stamp, finished=stamp, actor="automatic", taskId=item["id"],
             drive=item["cleanup_policy"]["drive"], trigger=trigger, state=state,
             count=0, size=0, deleted=0, logical=0, skipped=0, net=0, rows=[],
             freeBefore=free, freeAfter=free, reasons={reason:1} if reason else {})
    if scan:
        r["scanSkipped"] = scan["skipped"]
        r["busyCategories"] = sum(1 for row in scan["rows"] if row["busy"])
        r["protectedCategories"] = sum(1 for row in scan["rows"] if row.get("protected"))
    with closing(ds.connect(core)) as db, db:
        db.execute("INSERT INTO plans VALUES(?,?,?,?,?,?,?)",
                   (r["id"],r["actor"],stamp,state,json.dumps(r),"",""))
    return r


def shared_clock():
    root = Path(os.environ["LOCALAPPDATA"])/"WBSM"
    root.mkdir(exist_ok=True)
    if not ds.cache.plain_path(root):
        raise ValueError("Unsafe cooldown directory")
    path = root/"cleanup-times.sqlite3"
    if path.exists() and not ds.fingerprint(path.lstat()):
        raise ValueError("Unsafe cooldown file")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS last(drive TEXT PRIMARY KEY, stamp REAL)")
    return db


def due(drive, hours, *, mark=False):
    with closing(shared_clock()) as db, db:
        row = db.execute("SELECT stamp FROM last WHERE drive=?", (drive,)).fetchone()
        now = time.time()
        if row and 0 <= now-row[0] < hours*3600:
            return False
        if mark:
            db.execute("INSERT OR REPLACE INTO last VALUES(?,?)", (drive,now))
        return True


def run(core, item, trigger, cancel):
    if not approved(core,item):
        raise ValueError("请在本机编辑并确认清理设置 / Confirm in local editor")
    policy = item["cleanup_policy"]
    drive = policy["drive"]
    # Upgrade standard presets, keep explicit custom allowlists scoped until edited.
    if policy["categories"] in (list(RECOMMENDED), list(SAFE)):
        policy = dict(policy, categories=[*RECOMMENDED,"extended","dev"])
    try:
        with ds.drive_guard(drive):
            return _run_exclusive(core, item, trigger, cancel, policy, drive)
    except ds.DriveBusy:
        return note(core, item, trigger, "skipped", reason="drive_busy")


def _run_exclusive(core, item, trigger, cancel, policy, drive):
    def valid():
        return not cancel.is_set() and any(
            t["id"]==item["id"] and t.get("cleanup_seal")==item["cleanup_seal"] and approved(core,t)
            for t in core.load_cli_task_items())
    if drive not in [d["drive"] for d in ds.inventory()] or not valid():
        raise ValueError("磁盘或任务已变更 / Drive or task changed")
    free = shutil.disk_usage(drive+"\\").free
    low = trigger=="low_space"
    if (low or policy["only_low"] and trigger=="schedule") and free >= policy["low"]*GIB:
        return note(core,item,trigger,"skipped",free,"threshold")
    if low and not due(drive,policy["cooldown"],mark=True):
        return note(core,item,trigger,"skipped",free,"cooldown")
    return clean_files(core,item,trigger,policy,cancel,valid)


def clean_files(core,item,trigger,policy,cancel,valid):
    drive = policy["drive"]
    free = shutil.disk_usage(drive+"\\").free
    data,files = ds.scan(core,drive,ds.Walk(cancel,budget=300),policy=policy)
    if data["partial"] or not valid():
        return note(core,item,trigger,"cancelled",free,"incomplete_or_changed",data)
    power = "hibernate" in policy["categories"] and Path(os.environ["SystemRoot"]).drive==drive
    if not files and not power:
        return note(core,item,trigger,"empty",free,"no_eligible_files",data)
    plan = ds.preview(core,"automatic",drive,files,[r for r in data["rows"] if r["count"]],
                      automation=dict(taskId=item["id"], trigger=trigger, powerCleanup=power))
    return ds._execute(core,plan,ds.Walk(cancel,budget=600),policy,valid)


def power_text(t,info):
    labels = {
        "absent":t("无休眠文件","No hibernation file"),
        "present":t("将关闭休眠和快速启动","Will disable hibernation and Fast Startup"),
        "disabled":t("已关闭休眠和快速启动","Hibernation and Fast Startup disabled"),
        "admin_required":t("休眠未处理，需要管理员权限","Hibernation skipped, admin required"),
        "failed":t("休眠处理失败","Hibernation cleanup failed"),
    }
    from disk_ui import size
    return labels.get(info["state"],"—")+(" · "+size(info["bytes"]) if info["bytes"] else "")


def summary(app,r):
    from disk_ui import size
    t = app._task_text
    net = r.get("net")
    label = t("已释放 ","Freed ") if net is not None and net>=0 else t("可用空间净变化 ","Free space delta ")
    msg = label + size(net)
    if r.get("freeAfter") is not None:
        msg += " · "+r["drive"]+t(" 剩余 "," free ")+size(r["freeAfter"])
    msg += "\n"+t("已删除 ","Deleted ")+str(r["deleted"])+t(" 个文件"," files")+" ("+size(r["logical"])+")"
    labels = dict(LABELS,system=("系统缓存","System caches"),
                  updateBackups=("WBSM 旧升级备份","Old WBSM update backups"))
    for key,total in sorted(r.get("byCategory",{}).items(),key=lambda pair:-pair[1]["bytes"]):
        msg += "\n"+t(*labels[key])+f' ×{total["files"]} · '+size(total["bytes"])
    if "WPS backups" not in r.get("breakdown",{}) and any(row["name"]=="WPS backups" for row in r["rows"]):
        msg += t("\nWPS 备份未删除","\nWPS backups untouched")
    if r.get("hibernation"):
        msg += "\n"+power_text(t,r["hibernation"])
    if r["skipped"]:
        msg += t(" · 跳过 "," · Skipped ")+str(r["skipped"])
    if r.get("busyCategories") or r.get("protectedCategories"):
        msg += t(" · 占用或保护目录 "," · Busy/protected folders ")+str(r.get("busyCategories",0)+r.get("protectedCategories",0))
    if r["state"]=="partial":
        msg = t("部分完成 · ","Partial · ")+msg
    if r["state"]=="cancelled":
        msg = t("扫描不完整或已取消 · ","Incomplete or cancelled · ")+msg
    if r["state"]=="empty":
        msg += t("\n暂无符合条件的过期缓存","\nNo eligible old caches")
    return msg


def quick(app,core):
    # Local desktop toolbar only. Never manufacture an approved scheduled task.
    if app._maintenance_active or getattr(app,"_task_closing",False) or getattr(app,"_update_busy",False):
        app._set_execution_status(app._task_text("维护或更新中","Maintenance or update in progress"))
        return
    jobs = app._disk_jobs = getattr(app,"_disk_jobs",{})
    if "quick" in jobs:
        jobs["quick"].set()
        app._set_execution_status(app._task_text("正在取消清理…","Cancelling cleanup…"))
        return
    stop = jobs["quick"] = threading.Event()
    result = queue.SimpleQueue()
    app.btn_disk_cleanup.configure(text=app._task_text("取消清理","Cancel cleanup"))
    app._set_execution_status(app._task_text("正在清理 C 盘…","Cleaning C:…"))
    item = dict(id=None,cleanup_policy=one_click("C:"))

    def work():
        try:
            with ds.drive_guard("C:"):
                result.put(clean_files(core,item,"manual",item["cleanup_policy"],stop,
                                       lambda:not stop.is_set()))
        except Exception as exc:
            try:
                note(core,item,"manual","skipped" if isinstance(exc,ds.DriveBusy) else "failed",
                     reason="drive_busy" if isinstance(exc,ds.DriveBusy) else type(exc).__name__)
            except (sqlite3.Error,OSError):
                pass
            result.put(exc)

    def finish():
        try:
            r = result.get_nowait()
        except queue.Empty:
            app.root.after(200,finish)
            return
        jobs.pop("quick",None)
        app.btn_disk_cleanup.configure(text=app._cleanup_button_text())
        if isinstance(r,ds.DriveBusy):
            message = app._task_text("C 盘正在清理，已跳过","C: cleanup already running, skipped")
        elif isinstance(r,Exception):
            message = app._task_text("垃圾清理失败 · ","Cleanup failed · ")+str(r)
        else:
            message = summary(app,r)
        app._set_execution_status(message.replace("\n"," · "))
        app._append_disk_cleanup_log(message.replace("\n"," · "))

    threading.Thread(target=work,daemon=False).start()
    app.root.after(200,finish)


def watch(app,core):
    """One low-space monitor per GUI. Never run a scan on the Tk thread."""
    app.root.after(60000, lambda: watch(app,core))
    if app._maintenance_active or app._schedule_paused or getattr(app,"_task_closing",False):
        return
    alerts = getattr(app,"_disk_alerts",{})
    app._disk_alerts = alerts
    for it in app.items:
        if not approved(core,it):
            continue
        p = it["cleanup_policy"]
        if not p["monitor"]:
            continue
        drive = p["drive"]
        try:
            if drive not in [d["drive"] for d in ds.inventory()]:
                continue
            free = shutil.disk_usage(drive+"\\").free
            if free < p["alert"]*GIB:
                if time.time()-alerts.get(it["id"],0) >= 3600:
                    msg = app._task_text("磁盘空间告警", "Low disk space")+f" · {drive} {free/GIB:.2f} GiB"
                    app._set_execution_status(msg)
                    app._append_disk_cleanup_log(msg)
                    alerts[it["id"]] = time.time()
                    note(core,it,"low_space","alert",free,"critical")
                    cfg = app._notification_config
                    if cfg.get("enabled") and cfg.get("webhook_enabled") and cfg.get("webhook_url"):
                        app._send_webhook_notification("WBSM",msg,None,0,cfg["webhook_url"])
            else:
                alerts.pop(it["id"],None)
            if free < p["low"]*GIB and due(drive,p["cooldown"]):
                start(app,core,it,"low_space")
        except (OSError,sqlite3.Error,ValueError) as e:
            app._set_execution_status(str(e))


def start(app,core,item,trigger):
    if not approved(core,item):
        app._set_execution_status(app._task_text("请在本机重新编辑并确认清理设置", "Confirm cleanup settings locally"))
        return
    if app._maintenance_active or getattr(app,"_task_closing",False) or getattr(app,"_restart_pending",False) or getattr(app,"_update_busy",False):
        return
    jobs = getattr(app,"_disk_jobs",{})
    app._disk_jobs = jobs
    task_id = item["id"]
    if task_id in jobs:
        return
    task = core.config_item_to_save(item)
    cancel = jobs[task_id] = threading.Event()
    result = queue.SimpleQueue()
    app._record_execution_start(task_id,trigger)
    app._sync_tree()
    app._set_execution_status(app._task_text("正在扫描可清理项目…","Scanning eligible caches…"))
    def work():
        try:
            result.put(run(core,task,trigger,cancel))
        except Exception as exc:
            result.put(exc)
    def finish():
        if (app._maintenance_active or (trigger!="manual" and app._schedule_paused) or
                not any(t["id"]==task_id and t.get("cleanup_seal")==task["cleanup_seal"] for t in app.items)):
            cancel.set()
        try:
            r = result.get_nowait()
        except queue.Empty:
            app.root.after(200,finish)
            return
        jobs.pop(task_id,None)
        error = isinstance(r,Exception)
        if error:
            message = str(r)
            try:
                r = note(core,task,trigger,"failed",reason=type(r).__name__)
            except (OSError,sqlite3.Error):
                r = dict(state="failed")
        else:
            message = summary(app,r).replace("\n"," · ")
            if r["state"]=="skipped":
                message = r["drive"]+" · "+app._task_text("已跳过","Skipped")+" · "+",".join(r["reasons"])
        if r.get("reasons",{}).get("drive_busy"):
            message = task["cleanup_policy"]["drive"]+" · "+app._task_text("同盘正在清理，已跳过","Drive cleanup already running, skipped")
        success = r["state"] in ("completed","empty","skipped")
        for rec in reversed(app._execution_history.get(task_id,[])):
            if rec.get("status")=="running" and rec.get("task_type")=="disk_cleanup":
                now = time.time()
                rec.update(status="success" if success else "failed",exit_code=0 if success else 1,
                           stop_time=now,duration=now-rec["start_time"],cleanup_id=r.get("id"),summary=message)
                app._save_history()
                break
        retrying = False
        if trigger == "schedule":
            import schedule_runtime
            retrying = schedule_runtime.finish(app, item, success or cancel.is_set())
        if not retrying and trigger=="schedule" and task.get("schedule_type") in ("once","单次执行"):
            for current in app.items:
                if current["id"]==task_id and current.get("cleanup_seal")==task["cleanup_seal"]:
                    current["schedule_enabled"] = False
                    current["cleanup_seal"] = seal(core,current)
                    app._save_config()
        item["_last_result"] = message
        app._set_execution_status(message)
        app._append_disk_cleanup_log(message)
        app._sync_tree()
    threading.Thread(target=work,daemon=False).start()
    app.root.after(200,finish)


def manual(app,core,item):
    start(app,core,item,"manual")
