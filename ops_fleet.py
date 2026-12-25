"""Controller-side fleet operations. No listener, credential forwarding or redirect following."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import http.client
import json
import os
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4

from ops_store import rows, store


UPDATE_IN_PROGRESS = frozenset({"queued","checking","downloading","verifying","extracting","waiting","installing"})


def endpoint(url):
    url=url.strip().rstrip("/")
    parts=urlsplit(url)
    if (not parts.hostname or parts.username is not None or parts.path or parts.query or parts.fragment
            or parts.scheme not in ("http","https") or parts.port==0 or "\\" in url):
        raise ValueError("Expected an HTTPS origin or local SSH tunnel")
    if parts.scheme=="http" and parts.hostname not in ("127.0.0.1","::1","localhost"):
        raise ValueError("Use HTTPS or a local SSH tunnel for remote nodes")
    return url


def save_node(root, name, url, credential, category, task):
    if not name.strip() or len(name)>80 or any(ord(c)<32 for c in name+url+category) or not re.fullmatch("[A-Za-z_][A-Za-z0-9_]{0,127}",credential) or task<0:
        raise ValueError("Check node name, key environment variable and deployment task ID")
    with store(root,True) as db:
        db.execute("""INSERT INTO nodes VALUES(?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET
            endpoint=excluded.endpoint,credential=excluded.credential,category=excluded.category,task=excluded.task""",
                   (name.strip(),endpoint(url),credential,category,task))


def request(node, route, body=None):
    variable=node["credential"]
    if route.startswith("/disk/") and os.environ.get(variable+"_DISK"):
        variable+="_DISK"
    if (route=="/program/update" or route.startswith("/program/update/status?")) and (
            body is not None or not os.environ.get(variable)) and os.environ.get(variable+"_UPGRADE"):
        variable+="_UPGRADE"
    key=os.environ.get(variable)
    if not key:
        raise ValueError("Missing environment variable: "+node["credential"])
    url=urlsplit(endpoint(node["endpoint"]))
    conn_type=http.client.HTTPSConnection if url.scheme=="https" else http.client.HTTPConnection
    conn=conn_type(url.hostname,url.port,timeout=40)
    try:
        conn.request("POST" if body is not None else "GET",route,
                     None if body is None else json.dumps(body),
                     {"Content-Type":"application/json","X-API-Key":key})
        response=conn.getresponse()
        if response.status not in (200,202):
            raise ValueError("HTTP "+str(response.status))
        obj=json.loads(response.read(512*1024))
        if route=="/handoffs" and isinstance(obj,list):
            return obj
        if not isinstance(obj,dict):
            raise ValueError("Invalid response")
        return obj
    finally:
        conn.close()


def _verify_update(node, previous):
    result = {k:v for k,v in previous.items() if k != "error"}
    ident = previous.get("operation_id")
    if ident:
        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{32}", ident):
            raise ValueError("Invalid update operation ID")
        try:
            receipt = request(node, "/program/update/status?id=" + ident)
        except ValueError as exc:
            # A custom API script can predate the desktop that returned this id.
            if str(exc) != "HTTP 404":
                raise
        else:
            if receipt.get("operation_id") != ident:
                raise ValueError("Update receipt does not match this request")
            state = receipt.get("state")
            if state in UPDATE_IN_PROGRESS:
                return state, result
            if state in ("failed", "unconfirmed"):
                return state, dict(result, error=receipt.get("error"))
            if (state != "succeeded" or receipt.get("current_version") != result["requested"]
                    or receipt.get("target_version") != result["requested"]):
                return "unconfirmed", result
    # Older nodes return only 202. Always verify the EXE, never the API script version.
    if node and not os.environ.get(node["credential"]) and os.environ.get(node["credential"]+"_UPGRADE"):
        node = dict(node, credential=node["credential"]+"_UPGRADE")
    data = request(node, "/capabilities")
    return ("verified" if data["wbsmVersion"] == result["requested"] else "unconfirmed"), dict(
        result, current=data["wbsmVersion"])


def operate(node, action, batch, previous=None):
    if action=="disk":
        drives=request(node,"/disk/status")["drives"]
        return ("low" if any(d["low"] for d in drives) else "verified"),{
            d["drive"]:dict(freeGiB=round(d["free"]/2**30,2),low=d["low"]) for d in drives}
    if action=="disk-request":
        if previous and previous.get("id"):
            ident=previous["id"]
            if not re.fullmatch("[a-f0-9]{32}",ident):
                raise ValueError("Invalid plan ID")
            plans=request(node,"/disk/history?id="+ident)["plans"]
            if not plans:
                return "unavailable",previous
            data=plans[0]
        else:
            plan=request(node,"/disk/preview",{"drive":"C:"})
            if not plan.get("id"):
                return ("partial" if plan.get("partial") else "empty"),{}
            data=request(node,"/disk/cleanup",{"id":plan["id"]})
        return data["state"],{k:data.get(k) for k in ("id","size","deleted","net","skipped")}
    if action=="inspect":
        data=request(node,"/capabilities")
        return "verified", {"host":data["host"],"instance":data["instance"],"version":data["wbsmVersion"],
                            "freeGiB":round(data["freeBytes"]/2**30,2),"ssh":data["ssh"].get("service"),
                            "browser":data["browser"].get("status"),
                            "desktop":data.get("desktop",{}).get("status","unknown")}
    if action=="deploy":
        if not node["task"]:
            raise ValueError("Configure a deployment task first")
        if previous and previous.get("operationId"):
            ident=previous["operationId"]
            if not re.fullmatch("[a-f0-9]{32}",ident):
                raise ValueError("Invalid operation ID")
            data=request(node,"/task-operations/"+ident)
        else:
            data=request(node,"/task-operations",{"task_id":node["task"],"action":"start","request_key":"fleet-"+batch})
        result=data.get("result") or {}
        state="already_running" if result.get("outcome")=="already_running" else data["status"]
        return state,{"operationId":data["operationId"],"runId":result.get("runId"),
                      "outcome":result.get("outcome"),"exitCode":result.get("exitCode"),"error":result.get("error")}
    if action in ("check","upgrade"):
        if previous and previous.get("requested"):
            try:
                return _verify_update(node, previous)
            except (OSError,http.client.HTTPException):
                # API restart can close the current connection. Keep the original ID for the next poll.
                return "unconfirmed",dict(previous,error="connection_interrupted")
        data=request(node,"/program/update")
        version=data.get("available_version")
        result={"current":data["current_version"],"available":version}
        if action=="check" or not version:
            return "checked" if version else "current",result
        if not data["can_request_install"]:
            raise ValueError("No running WBSM desktop for this installation")
        result["requested"]=version
        try:
            reply=request(node,"/program/update",{"version":version,"confirm":True})
        except (OSError,http.client.HTTPException):
            return "unconfirmed",result
        if reply.get("status")!="queued":
            raise ValueError("Update not queued")
        if reply.get("operation_id"):
            result["operation_id"]=reply["operation_id"]
        return "queued",result
    raise ValueError("Unknown fleet action")


def dispatch(root, nodes, action, batch=None, notify=None):
    """Same batch resumes the original request. New writes require a fresh batch."""
    batch=batch or uuid4().hex
    prior={r["name"]:r for r in rows(root,"SELECT * FROM jobs WHERE batch=?",(batch,))}
    with store(root,True) as db:
        for node in nodes:
            old=prior.get(node["name"])
            if prior and (not old or old["action"]!=action or old["endpoint"]!=node["endpoint"]
                          or old["target"]!=str(node["task"])):
                raise ValueError("Node or task changed. Review a new batch.")
            db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,?,?,?,?)",
                       (batch,node["name"],node["endpoint"],action,str(node["task"]),"pending","{}",time.time()))

    def run(node):
        old=prior.get(node["name"])
        previous=json.loads(old["detail"]) if old else {}
        try:
            return operate(node,action,batch,previous)
        except (OSError,http.client.HTTPException,ValueError,KeyError,TypeError,AttributeError) as exc:
            return "error",dict(previous,error=str(exc)[:180] if type(exc) is ValueError else type(exc).__name__)

    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs={pool.submit(run,node):node for node in nodes}
        for job in as_completed(jobs):
            node=jobs[job]
            state,detail=job.result()
            with store(root,True) as db:
                db.execute("UPDATE jobs SET state=?,detail=?,stamp=? WHERE batch=? AND name=?",
                           (state,json.dumps(detail,ensure_ascii=False),time.time(),batch,node["name"]))
            if notify:
                notify(batch,node["name"],state,detail)
    return batch
