"""In-process HTTP/MCP tests. No live ports or user task mutations."""
import asyncio
import json
import subprocess
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import ops_store
import update_receipts
import WindowsBatchScriptManager_api_server as api

KEY = "local-test-credentials-only"
ROWS = [dict(id=i, name=f"Demo{i}", path=f"{i}.py", pid=None, running=False, group="extra") for i in (1,2)]
OK = (json.dumps(ROWS), "", 0)


def rpc(tool, args):
    return dict(jsonrpc="2.0", id=7, method="tools/call", params=dict(name=tool, arguments=args))


async def request(app, path, body=None, key=KEY):
    messages = []
    done = asyncio.Event()
    sent = False
    async def receive():
        nonlocal sent
        if sent:
            await done.wait()
            return {"type":"http.disconnect"}
        sent = True
        return {"type":"http.request","body":json.dumps(body).encode() if body is not None else b""}
    async def send(event):
        messages.append(event)
        if event["type"]=="http.response.body" and not event.get("more_body"):
            done.set()
    route,_,query = path.partition("?")
    await app(dict(type="http",asgi={"version":"3.0"},http_version="1.1",scheme="http",
                   method="POST" if body is not None else "GET",path=route,query_string=query.encode(),
                   headers=[(b"host",b"127.0.0.1:8765"),(b"x-api-key",key.encode()),
                            (b"content-type",b"application/json")],
                   server=("127.0.0.1",8765), client=("127.0.0.1",1000)),receive,send)
    raw = b"".join(m.get("body",b"") for m in messages)
    return messages[0]["status"], json.loads(raw) if raw else None,dict(messages[0]["headers"])


class Performance(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        scope=patch.multiple(api,ROOT=self.root,API_KEY=KEY,DISABLE_AUTH=False,
                             MAIN_SCRIPT=self.root/"main.py",MAIN_EXE=self.root/"wbsm.exe",
                             _jobs={})
        scope.start()
        self.addCleanup(scope.stop)
        self.addCleanup(api._timing_queue.join)
        self.addCleanup(api._invalidate_tasks)
        self.app=api.create_app()

    def call(self,*args):
        return asyncio.run(request(self.app,*args))

    def test_update_status_is_authenticated_read_only_and_correlated(self):
        path = "/program/update/status"
        self.assertEqual(self.call(path, None, "wrong")[0], 401)
        with patch.object(api, "DISABLE_AUTH", True):
            self.assertEqual(self.call(path)[0], 403)
        self.assertEqual(self.call(path)[1]["state"], "unavailable")
        self.assertFalse(update_receipts.database(api.MAIN_EXE).exists())
        self.assertEqual(self.call(path+"?id=bogus")[0], 400)
        self.assertEqual(self.call(path+"?id="+"a"*32)[0], 404)
        update_receipts.register(api.MAIN_EXE, "1.0.0")
        self.assertEqual(self.call(path)[1]["state"], "idle")
        ident = update_receipts.enqueue(api.MAIN_EXE, "1.0.0", "latest", require_manager=False)
        update_receipts.claim(api.MAIN_EXE, "1.0.0")
        update_receipts.record(api.MAIN_EXE, ident, "installing", target="1.0.1")
        read = ops_store.issue(self.root, "read", "read", [], 5)
        upgrade = ops_store.issue(self.root, "update", "upgrade", [], 5)
        with patch.object(api, "run_cli") as run:
            self.assertEqual(self.call(path, None, read)[1]["state"], "installing")
            self.assertEqual(self.call("/program/update", {}, read)[0], 403)
            update_receipts.register(api.MAIN_EXE, "1.0.1", ident)
            code, data, _ = self.call(path+"?id="+ident, None, upgrade)
            self.assertEqual(code, 200)
            self.assertEqual((data["operation_id"], data["state"], data["current_version"]),
                             (ident, "succeeded", "1.0.1"))
            self.assertNotIn("pid",data)
            run.assert_not_called()

    def test_update_remains_protected_and_offline_desktop_returns_conflict(self):
        with patch.object(api, "run_cli", return_value=(
                '{"error":"No running WBSM desktop","status":409}', "", 0)) as run:
            with patch.object(api, "API_KEY", "change-me-in-production"):
                self.assertEqual(self.call("/program/update", {}, "change-me-in-production")[0], 403)
            with patch.object(api, "task_approval_required", return_value=True):
                self.assertEqual(self.call("/program/update", {})[0], 403)
            run.assert_not_called()
            self.assertEqual(self.call("/program/update", {})[0], 409)
            ident = "e" * 32
            run.return_value = (json.dumps(dict(error="Already queued", status=409, operation_id=ident)), "", 0)
            code, data, _ = self.call("/program/update", {})
            self.assertEqual((code, data["operation_id"], data["status_url"]),
                             (409, ident, "/program/update/status?id=" + ident))

    def test_update_check_allows_official_page_fallback_without_relaxing_post(self):
        with patch.object(api, "run_cli", return_value=("{}", "", 0)) as run:
            self.assertEqual(self.call("/program/update", None, "wrong")[0], 401)
            run.assert_not_called()
            self.assertEqual(self.call("/program/update")[0], 200)
            run.assert_called_once_with("--check-program-update", timeout=36)
            self.assertEqual(self.call("/program/update", {})[0], 202)
            run.assert_called_with("--request-program-update", "latest", timeout=25)

    def test_alias_and_batch(self):
        with patch.object(api,"_invoke_cli",return_value=OK) as invoke,patch.object(api,"_SNAPSHOT_TTL",5):
            for url in ("/status?id=2","/status?id_or_name=Demo2","/status?id=DEMO2"):
                status,data,headers=self.call(url)
                self.assertEqual((status,data["id"]),(200,2))
                self.assertNotIn("group",data)
                self.assertIn(b"x-wbsm-duration-ms",headers)
            self.assertEqual(self.call("/status?id=1&id_or_name=2")[0],400)
            self.assertEqual(self.call("/status?id=42")[0],404)
            self.assertEqual(self.call("/status?id=")[0],400)
            self.assertEqual(len(self.call("/status")[1]),2)
            self.assertEqual(self.call("/list")[2][b"x-wbsm-read"],b"hit")
            args={"ids":[2,1,2,30]}
            code,batch,_=self.call("/status/batch",args)
            self.assertEqual(code,200)
            self.assertEqual([r["id"] for r in batch["items"]],[2,1])
            self.assertEqual(batch["missing"],[30])
            reply=self.call("/mcp",rpc("batch_status",args))[1]["result"]
            self.assertEqual(json.loads(reply["content"][0]["text"]),batch)
            invoke.assert_called_once()
            for ids in ([],[False],[1]*101,[0],["1"]):
                self.assertEqual(self.call("/status/batch",{"ids":ids})[0],400)
            self.assertEqual(self.call("/status/batch",args,"bad-key")[0],401)

    def test_coalescing_and_stale_inflight_after_write(self):
        started=threading.Event()
        release=threading.Event()
        calls=[]
        def invoke(args,*a,**kw):
            calls.append(args)
            if len(calls)==1:
                started.set()
                release.wait(3)
                return OK
            return '[]','',0
        ready=threading.Barrier(5,timeout=2)
        def mark(mode):
            if mode=="joined":
                ready.wait()
        with patch.object(api,"_mark_read",side_effect=mark), \
                patch.object(api,"_invoke_cli",side_effect=invoke),ThreadPoolExecutor(6) as pool:
            first=pool.submit(api.run_cli,"--list")
            self.assertTrue(started.wait(2))
            readers=[pool.submit(api.run_cli,"--status","1") for i in range(4)]
            ready.wait()
            api.run_cli("--restart","1")
            self.assertEqual(api.run_cli("--list")[0],"[]")
            release.set()
            self.assertEqual(first.result(),OK)
            for r in readers:
                self.assertEqual(json.loads(r.result()[0])["id"],1)
            self.assertEqual(api.run_cli("--list")[0],"[]")
            self.assertEqual(calls,[("--list",),("--restart","1"),("--list",)])

    def test_cache_expiry_config_and_user_boundary(self):
        with patch.object(api,"_invoke_cli",return_value=OK) as invoke:
            api.run_cli("--list")
            api.run_cli("--list")
            self.assertEqual(invoke.call_count,1)
            (self.root/"WindowsBatchScriptManager_scripts.json").write_text("[]")
            api.run_cli("--list")
            with patch.object(api,"API_KEY","other"):
                api.run_cli("--list")
            with patch.object(api,"ROOT",self.root/"other"):
                api.run_cli("--list")
            with patch.object(api,"ROOT",self.root/"other"),patch.object(api.time,"monotonic",return_value=time.monotonic()+1):
                api.run_cli("--list")
            self.assertEqual(invoke.call_count,5)

    def test_timeout_or_failure_never_replays_write(self):
        api.MAIN_EXE.touch()
        with patch.object(api.subprocess,"run",side_effect=subprocess.TimeoutExpired(["fake"],1)) as run, \
                patch.object(api,"_read_cli") as read:
            self.assertEqual(api.run_cli("--start","1")[2],-1)
            run.assert_called_once()
            read.assert_not_called()
            read.return_value=("", "CLI timeout", -1)
            self.assertEqual(api.run_cli("--list")[2],-1)
            run.assert_called_once()
            read.return_value=None  # broken pipe, one read fallback
            run.side_effect=None
            run.return_value=subprocess.CompletedProcess([],0,OK[0],"")
            self.assertEqual(api.run_cli("--list"),OK)
            self.assertEqual(run.call_count,2)

    def test_busy_queue_and_malformed_results(self):
        with patch.object(api,"_read_slots",threading.BoundedSemaphore(0)):
            self.assertEqual(self.call("/list")[0],503)
            self.assertTrue(self.call("/mcp",rpc("list_scripts",{}))[1]["result"]["isError"])
            self.assertEqual(self.call("/health")[0],200)
        with patch.object(api,"_invoke_cli",side_effect=[("oops","",0),OK]):
            self.assertEqual(self.call("/status?id=2")[0],500)
            self.assertEqual(self.call("/status?id=2")[0],200)

    def test_nonblocking_mcp_and_ordered_batch(self):
        release=threading.Event()
        started=threading.Event()
        def wait(*a,**k):
            started.set()
            if not release.wait(3):
                raise AssertionError("event loop blocked")
            return OK
        async def check():
            body=[rpc("list_scripts",{}),rpc("script_status",{"id":"2"})]
            body[1]["id"]=9
            req=asyncio.create_task(request(self.app,"/mcp",body))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait,2))
                self.assertEqual((await request(self.app,"/health"))[0],200)
                self.assertFalse(req.done())
            finally:
                release.set()
            self.assertEqual([x["id"] for x in (await req)[1]],[7,9])
        with patch.object(api,"_invoke_cli",side_effect=wait):
            asyncio.run(check())

    def test_log_excludes_url_and_credentials(self):
        self.call("/status?id=private-name",None,"wrong-secret")
        self.call("/mcp",rpc("invalid-secret",{"password":"sensitive"}))
        self.call("/health")
        api._timing_queue.join()
        data=(self.root/"logs/api-performance.log").read_text()
        for forbidden in (KEY,"wrong-secret","private-name","invalid-secret","sensitive"):
            self.assertNotIn(forbidden,data)
        self.assertTrue(any(r["route"]=="/health" and "ms" in r for r in map(json.loads,data.splitlines())))

    def test_jobs_http_to_mcp_ownership_and_expiry(self):
        body={"tool":"get_host_diagnostics"}
        with patch.object(api,"run_cli",return_value=('{"ready":true}',"",0)):
            status,data,_=self.call("/jobs",body)
            self.assertEqual((status,data["state"]),(202,"queued"))
            ident=data["job_id"]
            for _ in range(100):
                r=self.call("/mcp",rpc("get_job",{"job_id":ident}))[1]["result"]
                info=json.loads(r["content"][0]["text"])
                if info["state"]=="completed":
                    break
                time.sleep(.01)
            self.assertTrue(info["result"]["ready"])
            self.assertNotIn("owner",info)
            other=ops_store.issue(self.root,"other","read",[],1)
            self.assertEqual(self.call("/jobs/"+ident,None,other)[0],404)
            self.assertEqual(self.call("/jobs",body,other)[0],403)
            self.assertEqual(self.call("/status/batch",{"ids":[1]},other)[0],403)
            self.assertTrue(self.call("/mcp",rpc("batch_status",{"ids":[1]}),other)[1]["result"]["isError"])
            api._jobs[ident]["expiry"]=0
            self.assertEqual(self.call("/jobs/"+ident)[0],404)
        for tool in ("restart_script","submit_job","get_job","request_disk_cleanup","bad"):
            self.assertEqual(self.call("/jobs",{"tool":tool})[0],400)
        self.assertEqual(self.call("/jobs",body,"")[0],401)
        with patch.object(api,"DISABLE_AUTH",True):
            self.assertEqual(self.call("/jobs",body)[0],403)

    def test_revoke_while_queued_and_capacity(self):
        token=ops_store.issue(self.root,"probe","read",[1],1)
        body={"tool":"list_task_runs","arguments":{"task_id":1}}
        with patch.object(api._job_pool,"submit") as submit, patch.object(api,"run_cli") as cli:
            self.assertEqual(self.call("/jobs",dict(body,arguments={"task_id":2}),token)[0],403)
            for _ in range(4):
                self.assertEqual(self.call("/jobs",body,token)[0],202)
            self.assertEqual(self.call("/jobs",body,token)[0],429)
            ops_store.revoke(self.root,api._independent_key(token)["actor"])
            fn,*args=submit.call_args.args
            fn(*args)
            self.assertEqual(args[1]["state"],"failed")
            self.assertEqual(self.call("/jobs/"+args[1]["job_id"],None,token)[0],401)
            cli.assert_not_called()

    def test_tools_are_scoped_and_no_scope_leaks(self):
        token=ops_store.issue(self.root,"disk","disk",[],1)
        def tools(key):
            payload={"jsonrpc":"2.0","id":1,"method":"tools/list"}
            response=self.call("/mcp",payload,key)[1]["result"]["tools"]
            return {t["name"]:t["inputSchema"] for t in response}
        disk=tools(token)
        allowed=set(disk["submit_job"]["properties"]["tool"]["enum"])
        self.assertEqual(allowed, set(api._JOB_TOOLS).intersection(disk))
        self.assertIn("get_disk_usage",allowed)
        self.assertNotIn("get_host_diagnostics",allowed)
        reader=tools(ops_store.issue(self.root,"read","read",[],1))
        self.assertNotIn("get_disk_usage",reader["submit_job"]["properties"]["tool"]["enum"])
        self.assertIn("get_host_diagnostics",tools(KEY)["submit_job"]["properties"]["tool"]["enum"])
        self.assertNotIn("batch_status",disk)
        self.assertIn("batch_status",tools(KEY))
        with patch.object(api,"DISABLE_AUTH",True):
            self.assertNotIn("submit_job",tools(KEY))

    def test_job_restrictions_and_failure(self):
        for args in ({"drive":12},{"drive":"C:","bogus":1},{"days":True}):
            self.assertEqual(self.call("/jobs",{"tool":"get_disk_usage","arguments":args})[0],400)
        with patch.object(api,"_invoke_cli",return_value=("","private-error",1)):
            job=self.call("/mcp",rpc("submit_job",{"tool":"get_capabilities"}))[1]["result"]
            ident=json.loads(job["content"][0]["text"])["job_id"]
            for _ in range(50):
                data=self.call("/jobs/"+ident)[1]
                if data["state"]=="failed":
                    break
                time.sleep(.01)
            self.assertEqual(data["state"],"failed")
            self.assertNotIn("private-error",json.dumps(data))
