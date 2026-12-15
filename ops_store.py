"""Per-installation state. The standalone API reads the credentials table read-only."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from uuid import uuid4


@contextmanager
def store(root, write=False):
    db = sqlite3.connect(Path(root)/"operations-store.sqlite3", timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS credentials(
            actor TEXT PRIMARY KEY,name TEXT NOT NULL, role TEXT NOT NULL, tasks TEXT NOT NULL,
            expires REAL NOT NULL, revoked REAL, last_used REAL);
        CREATE TABLE IF NOT EXISTS key_events(
            stamp REAL, actor TEXT, action TEXT, outcome TEXT, target TEXT);
        CREATE TABLE IF NOT EXISTS versions(
            id INTEGER PRIMARY KEY, stamp REAL, digest TEXT, body BLOB);
        CREATE TABLE IF NOT EXISTS handoffs(
            id TEXT PRIMARY KEY, created REAL, sender TEXT, recipient TEXT, run TEXT,
            note TEXT, state TEXT, changed REAL);
        CREATE TABLE IF NOT EXISTS nodes(
            name TEXT PRIMARY KEY, endpoint TEXT UNIQUE, credential TEXT, category TEXT, task INTEGER);
        CREATE TABLE IF NOT EXISTS jobs(
            batch TEXT, name TEXT, endpoint TEXT, action TEXT, target TEXT, state TEXT,
            detail TEXT, stamp REAL, PRIMARY KEY(batch,name));
        """)
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


def rows(root, sql, params=()):
    with store(root) as db:
        return [dict(row) for row in db.execute(sql, params)]


def issue(root, name, role, tasks, days):
    if role not in ("read", "request", "upgrade", "disk") or not name.strip() or len(name)>64:
        raise ValueError("Invalid key name or role")
    if not 1 <= days <= 3650 or any(type(i) is not int or i<1 for i in tasks):
        raise ValueError("Check task IDs and validity")
    if role=="disk" and tasks:
        raise ValueError("Disk access is host-wide. Leave task IDs empty.")
    if role=="request" and not tasks:
        raise ValueError("Specify permitted task IDs")
    token = "wbsm_"+secrets.token_urlsafe(32)
    actor = "api:"+hashlib.sha256(token.encode()).hexdigest()
    with store(root,True) as db:
        db.execute("INSERT INTO credentials VALUES(?,?,?,?,?,NULL,NULL)",
                   (actor,name.strip(),role,json.dumps(sorted(set(tasks))),time.time()+86400*days))
        db.execute("INSERT INTO key_events VALUES(?,?,?,?,?)",(time.time(),actor,"issue","ok",role))
    return token


def revoke(root, actor):
    with store(root,True) as db:
        if db.execute("UPDATE credentials SET revoked=? WHERE actor=? AND revoked IS NULL",
                      (time.time(),actor)).rowcount:
            db.execute("INSERT INTO key_events VALUES(?,?,?,?,?)",(time.time(),actor,"revoke","ok",""))


def snapshot(db, filename, items):
    if not filename.is_file():
        return
    body=filename.read_bytes()
    old=json.loads(body.decode("utf-8-sig"))
    if old==items:
        return
    if not isinstance(old,list):
        raise ValueError("Invalid existing configuration")
    db.execute("INSERT INTO versions(stamp,digest,body) VALUES(?,?,?)",
               (time.time(),hashlib.sha256(body).hexdigest(),body))
    db.execute("DELETE FROM versions WHERE id NOT IN (SELECT id FROM versions ORDER BY id DESC LIMIT 100)")


def revision(root, ident):
    row=rows(root,"SELECT digest,body FROM versions WHERE id=?",(ident,))
    if not row or hashlib.sha256(row[0]["body"]).hexdigest()!=row[0]["digest"]:
        raise ValueError("Snapshot missing or damaged")
    return json.loads(row[0]["body"].decode("utf-8-sig"))


def differences(before,after):
    left,right=({str(v.get("id",i)):v for i,v in enumerate(items)} for items in (before,after))
    result=[]
    for key in sorted(left.keys()|right.keys()):
        if key not in left or key not in right:
            result.append(f'#{key} '+("+" if key in right else "-"))
        elif left[key]!=right[key]:
            fields=[k for k in sorted(left[key].keys()|right[key].keys()) if left[key].get(k)!=right[key].get(k)]
            result.append(f'#{key} '+", ".join(fields))
    if list(left)!=list(right):
        result.append("任务顺序 / Task order")
    return result


def transfer(root, actor, args):
    """Share explicit text, never grant access to another principal's receipts."""
    action=args.get("action","list")
    with store(root, True) as db:
        if action=="list":
            return [dict(x) for x in db.execute("SELECT * FROM handoffs WHERE sender=? OR recipient=? ORDER BY changed DESC LIMIT 200",(actor,actor))]
        now=time.time()
        if action=="send":
            recipient=args.get("recipient")
            note=args.get("note","")
            run=args.get("run_id","")
            if not isinstance(note,str) or not note.strip() or len(note)>1500 or not isinstance(run,str) or not re.fullmatch("[a-f0-9]{32}",run):
                raise ValueError("Provide run ID and a note (1–1500 characters)")
            if not isinstance(recipient,str) or recipient==actor or not db.execute(
                    "SELECT 1 FROM credentials WHERE actor=? AND revoked IS NULL AND expires>?",(recipient,now)).fetchone():
                raise ValueError("Invalid recipient")
            ident=uuid4().hex
            db.execute("INSERT INTO handoffs VALUES(?,?,?,?,?,?,?,?)",(ident,now,actor,recipient,run,note.strip(),"pending",now))
        elif action in ("claim","done","cancel"):
            ident=args.get("id")
            old,new={"claim":("pending","claimed"),"done":("claimed","done"),"cancel":("pending","cancelled")}[action]
            owner="sender" if action=="cancel" else "recipient"
            if not isinstance(ident,str) or not db.execute(
                    f"UPDATE handoffs SET state=?, changed=? WHERE id=? AND state=? AND {owner}=?",
                    (new,now,ident,old,actor)).rowcount:
                raise ValueError("Handoff unavailable or state changed")
        else:
            raise ValueError("Invalid handoff action")
        return dict(db.execute("SELECT * FROM handoffs WHERE id=?",(ident,)).fetchone())


def execution_snapshot(item, entry):
    """Never store arguments, environment, URLs or log contents in the snapshot."""
    from ai_operations import file_digest
    import platform
    import shutil
    data={"os":platform.version(),"type":item.get("script_type")}
    for key in ("path","interpreter","work_dir","args","env_vars","success_exit_codes"):
        if item.get(key):
            data[key]=hashlib.sha256(str(item[key]).encode()).hexdigest()
    for name, filename in (("entry",entry),("runtime",item.get("interpreter"))):
        if not filename or str(filename).lower().startswith(("http:","https:")):
            continue
        try:
            p=Path(filename)
            stat=p.stat()
            data[name+"_mtime"]=stat.st_mtime_ns
            if name=="entry" and stat.st_size<=4*1024*1024 and p.is_file() and not str(p).startswith("//"):
                with p.open("rb") as stream:
                    data["entry_sha256"]=file_digest(stream)
            data[name+"_size"]=stat.st_size
            if name=="entry":
                data["low_space"]=shutil.disk_usage(p.parent).free<512*1024*1024
        except (OSError,ValueError):
            data[name+"_unknown"]=True
    return data


def diagnose(core, run, actor=None, allowed=None):
    from ai_operations import run_index
    receipt=core.read_execution_receipt(run,actor=actor)
    task=receipt["task"]["id"]
    if allowed and task not in allowed:
        raise PermissionError("Outside key scope")
    current=receipt["run"]
    db=core.CONFIG_PATH.parent/"ai_operations.sqlite3"
    cutoff=current.get("start_time") or 0
    matches=run_index(db,core.load_history(),actor=actor,task_id=task,status="success",until=cutoff,limit=200)
    previous=next((v for v in matches["items"] if v["run_id"] and v["run_id"]!=run and
                   v["stop_time"] and v["stop_time"]<=cutoff),None)
    old=core.read_execution_receipt(previous["run_id"],actor=actor) if previous else {}
    a,b=old.get("snapshot") or {},receipt.get("snapshot") or {}
    changed=sorted(k for k in set(a)|set(b) if a.get(k)!=b.get(k)) if a and b else None
    hints=[]
    for pattern,reason in (
        ("permission denied|access is denied|拒绝访问","权限 / Check execution account and ACL"),
        ("modulenotfounderror|cannot find module|importerror","依赖 / Check interpreter dependencies"),
        ("eaddrinuse|10048|address already in use","端口冲突 / Check listener ownership"),
        ("timeout|timed out|超时","超时 / Check endpoint availability"),
        ("no such file|not found|找不到","路径 / Verify paths and working directory"),
        ("no space|disk full|空间不足","空间 / Check free space")):
        if re.search(pattern,receipt.get("log_tail") or "",re.I):
            hints.append(reason)
    if b.get("low_space"):
        hints.append("启动时磁盘空间低于 512 MiB / Low disk space at launch")
    if changed:
        hints.append("比较脚本与任务版本 / Review changed fields and configuration history")
    if not hints:
        hints.append("证据不足，请查看日志与退出码 / Check log and exit code; cause unconfirmed")
    return {"run":current,"task":receipt["task"],"previousSuccess":old.get("run"),
            "changedFields":changed,"checks":hints,"logTail":receipt.get("log_tail","")}


def file_inventory(core):
    """Only list completed runs and the exact ordinary files associated with each."""
    from ai_operations import run_index,read_operation
    root=core.CONFIG_PATH.parent
    db=root/"ai_operations.sqlite3"
    history=core.load_history()
    desktop={v.get("run_id"):v for records in history.values() for v in records if isinstance(v,dict)}
    entries=[]
    page=run_index(db,history,_all=True)
    for row in page["items"]:
        ident=row.get("run_id")
        if not ident or not re.fullmatch("[a-f0-9]{32}",ident) or not row.get("stop_time"):
            continue
        if row.get("operation_id"):
            result=read_operation(db,row["operation_id"])["result"]
            files=[(root/"run-artifacts"/ident/f["name"], f.get("sha256")) for f in result.get("artifacts",[])]
            log=result.get("logFile")
        else:
            files=[]
            log=desktop.get(ident,{}).get("log_file")
        if log and re.fullmatch(r"[^\\/:]+_[0-9]+\.log",log):
            files.append((root/"logs"/log,None))
        for path,digest in files:
            try:
                if path.parent not in (root/"run-artifacts"/ident,root/"logs") or not regular(root,path):
                    continue
                st=path.stat()
                entries.append(dict(run=ident,name=path.name,path=str(path),size=st.st_size,
                                    stamp=st.st_mtime_ns,expected=digest,task=row["task_id"]))
            except OSError:
                continue
    from collections import Counter
    counts=Counter(os.path.normcase(e["path"]) for e in entries)
    return [e for e in entries if counts[os.path.normcase(e["path"])]==1]


def regular(root,path):
    import stat
    try:
        rel=path.relative_to(root)
        if ".." in rel.parts or path.resolve()!=path.absolute():
            return False
        for part in rel.parts:
            root=root/part
            info=root.lstat()
            if getattr(info,"st_file_attributes",0)&0x400 or stat.S_ISLNK(info.st_mode):
                return False
        return stat.S_ISREG(info.st_mode) and info.st_nlink==1
    except (OSError,ValueError,RuntimeError):
        return False


def cleanup_plan(entries,days,mb):
    if days<0 or mb<0 or not (days or mb):
        raise ValueError("Set days or storage limit")
    remaining=sum(e["size"] for e in entries)
    selected=[]
    for e in sorted(entries,key=lambda v:v["stamp"]):
        if (days and e["stamp"]/1e9<time.time()-days*86400) or (mb and remaining>mb*1024**2):
            selected.append(e)
            remaining-=e["size"]
    return selected


def archive(core, selected, destination, cleanup=False):
    import zipfile
    from ai_operations import file_digest
    root=core.CONFIG_PATH.parent
    current={f["path"]:f for f in file_inventory(core)}
    if not selected or any(e!=current.get(e["path"]) for e in selected):
        raise ValueError("Selection changed, refresh first")
    manifest=[]
    with zipfile.ZipFile(destination,"x",zipfile.ZIP_DEFLATED,allowZip64=True) as z:
        for entry in selected:
            path=Path(entry["path"])
            if not regular(root,path):
                raise ValueError("Unsafe path")
            name=path.relative_to(root).as_posix()
            digest=hashlib.sha256()
            with path.open("rb") as src, z.open(name,"w",force_zip64=True) as out:
                for block in iter(lambda:src.read(1024*1024),b""):
                    digest.update(block)
                    out.write(block)
            if entry["expected"] and entry["expected"]!=digest.hexdigest():
                raise ValueError("Changed artifact: "+name)
            manifest.append({"file":name,"run":entry["run"],"sha256":digest.hexdigest()})
        z.writestr("manifest.json",json.dumps(manifest,indent=2))
    with zipfile.ZipFile(destination) as z:
        if z.testzip():
            raise ValueError("Archive verification failed")
        for row in manifest:
            with z.open(row["file"]) as src:
                if file_digest(src)!=row["sha256"]:
                    raise ValueError("Archive digest mismatch")
    if cleanup:
        for row in manifest:
            p=root/row["file"]
            if not regular(root,p):
                raise ValueError("Path changed")
            with p.open("rb") as f:
                if file_digest(f)!=row["sha256"]:
                    raise ValueError("Content changed")
            p.unlink()
    return manifest
