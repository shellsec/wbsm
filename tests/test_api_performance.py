"""In-process HTTP/MCP tests. No live ports or user task mutations."""
import asyncio
import base64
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
WINDOW_PROOF = (b"x-wbsm-ssh-window", b"wbsm-w1-" + b"e"*20 + b"-" + b"f"*43)
WINDOW_SWITCHES = (("pause", "paused"), ("resume", "enabled"))


def rpc(tool, args):
    return dict(jsonrpc="2.0", id=7, method="tools/call", params=dict(name=tool, arguments=args))


async def request(app, path, body=None, key=KEY, client="127.0.0.1", headers=(), *, method=None, scheme="http"):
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
    await app(dict(type="http",asgi={"version":"3.0"},http_version="1.1",scheme=scheme,
                   method=method or ("POST" if body is not None else "GET"),path=route,query_string=query.encode(),
                   headers=[(b"host",b"127.0.0.1:8765"),(b"x-api-key",key.encode()),
                            (b"content-type",b"application/json"), *headers],
                   server=("127.0.0.1",8765), client=(client,1000)),receive,send)
    raw = b"".join(m.get("body",b"") for m in messages)
    result_headers = dict(messages[0]["headers"])
    content = raw if result_headers.get(b"content-type") == b"image/png" else json.loads(raw) if raw else None
    return messages[0]["status"], content, result_headers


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

    def call(self,*args,**kwargs):
        return asyncio.run(request(self.app,*args,**kwargs))

    def test_desktop_health_requires_primary_loopback_and_never_reaches_management(self):
        health = {"gui":"reporting", "instance":"a"*20, "listenerState":"off",
                  "listenerReason":"none", "windowGrant":"not-configured",
                  "worker":"idle", "lastCapture":"none"}
        with patch.object(api,"run_cli",return_value=(json.dumps(health),"",0)) as cli, \
                patch.object(api,"management_request") as pipe:
            path = api._DESKTOP_HEALTH
            self.assertIn(self.call(path,key="wrong")[0], (401,403))
            self.assertEqual(self.call(path,client="192.0.2.1")[0],403)
            self.assertEqual(self.call(path,headers=[(b"x-forwarded-for",b"127.0.0.1")])[0],403)
            self.assertEqual(self.call(path+"?window=1")[0],400)
            with patch.object(api,"DISABLE_AUTH",True):
                self.assertEqual(self.call(path)[0],403)
            cli.assert_not_called()
            status, response, headers = self.call(path)
            self.assertEqual((status,response,headers[b"cache-control"]), (200,health,b"no-store"))
            cli.assert_called_once_with("--internal-desktop-health",json_out=False,timeout=25)
            cli.return_value=(json.dumps(dict(health, title="private")),"",0)
            self.assertEqual(self.call(path)[0],503)
            pipe.assert_not_called()

    def test_wbsm_window_is_dedicated_to_opted_in_owner_and_never_selectable(self):
        path = "/remote-access/desktop/wbsm/screenshot"
        second = b"wbsm-m1-" + b"a"*20 + b"-" + b"x"*43
        headers = [(b"x-wbsm-management-key", second)]
        key = api.PUBLIC_DEFAULT_KEY
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfixtureIEND\xaeB\x60\x82"

        def worker(argv, **kw):
            self.assertNotIn(second.decode(), " ".join(argv))
            body = json.loads(kw["input"])
            self.assertEqual(body["action"], "desktop.wbsm.screenshot")
            self.assertEqual(set(body), {"action","id","key"})
            self.assertEqual(body["key"], second.decode())
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(
                operationId=body["id"], target="wbsm-main-window", data=base64.b64encode(png).decode())).encode())

        with patch.object(api,"API_KEY",key), patch.object(api.subprocess,"run",side_effect=worker) as run:
            self.app = api.create_app()
            self.assertEqual(self.call(path,{},key,headers=headers)[0],403)
            self.app = api.create_app(allow_default_key=True)
            self.assertEqual(self.call(path,None,key,headers=headers)[0],405)
            self.assertEqual(self.call(path,{},key)[0],403)
            self.assertEqual(self.call(path,{},"bad",headers=headers)[0],401)
            self.assertEqual(self.call(path,{},key,client="192.0.2.8",headers=headers)[0],403)
            self.assertEqual(self.call(path,{},key,headers=headers+[(b"forwarded",b"for=127.0.0.1")])[0],403)
            self.assertEqual(self.call(path,{},ops_store.issue(self.root,"other","read",[],5),headers=headers)[0],403)
            for args in ([], {"window":2}, {"app":"other"}, {"id":"a"*32}, {"pid":1}, {"actions":[]}):
                self.assertEqual(self.call(path,args,key,headers=headers)[0],400)
            self.assertEqual(self.call(path+"?target=other",{},key,headers=headers)[0],400)
            for action in ("desktop.wbsm.screenshot", "desktop.wbsm.frame"):
                args = {"action":action}
                self.assertEqual(self.call("/remote-access/operations",args,key,headers=headers)[0],400)
                rpc_response = self.call("/mcp",rpc("manage_remote_access",args),key,headers=headers)[1]
                self.assertTrue("error" in rpc_response or rpc_response["result"]["isError"])
            with patch.object(api,"task_approval_required",return_value=True):
                self.assertEqual(self.call(path,{},key,headers=headers)[0],403)
            with patch.object(api,"DISABLE_AUTH",True):
                self.assertEqual(self.call(path,{},key,headers=headers)[0],403)
            with api._window_slot:
                self.assertEqual(self.call(path,{},key,headers=headers)[0],409)
            run.assert_not_called()
            code, image, reply = self.call(path,{},key,headers=headers)
            self.assertEqual((code, image), (200, png))
            self.assertEqual(reply[b"x-wbsm-capture-target"], b"wbsm-main-window")
            self.assertEqual(reply[b"cache-control"],b"no-store")
            self.assertEqual(reply[b"x-wbsm-operation-id"].decode(), json.loads(run.call_args.kwargs["input"])["id"])
            run.side_effect = None
            for result, expected in (({},503), (dict(status=403,error="denied"),403),
                                     (dict(status=409,error="wbsm-dialog-open"),409),
                                     (dict(operationId="wrong",target="wbsm-main-window",data="bad"),503)):
                run.return_value = subprocess.CompletedProcess([], 0, json.dumps(result).encode())
                self.assertEqual(self.call(path,{},key,headers=headers)[0],expected)

    def test_app_api_requires_proof_and_refuses_arbitrary_window_parameters(self):
        path = "/remote-access/desktop/apps"
        key = api.PUBLIC_DEFAULT_KEY
        grant = "a"*16
        proof = [WINDOW_PROOF]
        with patch.object(api,"API_KEY",key), patch.object(api.subprocess,"run") as run:
            self.app = api.create_app(allow_default_key=True)
            for tail in ("", "/screenshot", "/pause", "/resume"):
                route = path + ("/" + grant + tail if tail else "")
                self.assertEqual(self.call(route,{},key)[0],403)
                self.assertEqual(self.call(route,{},"wrong",headers=proof)[0],401)
                self.assertEqual(self.call(route,{},key,client="192.0.2.1",headers=proof)[0],403)
                self.assertEqual(self.call(route,{},key,headers=proof*2)[0],403)
                self.assertEqual(self.call(route,{"pid":1},key,headers=proof)[0],400)
                self.assertEqual(self.call(route+"?hwnd=7",{},key,headers=proof)[0],400)
                with patch.object(api,"task_approval_required",return_value=True):
                    self.assertEqual(self.call(route,{},key,headers=proof)[0],403)
            self.assertEqual(self.call(path+"/1/screenshot",{},key,headers=proof)[0],400)
            self.assertEqual(self.call(path+"/"+grant+"/enable",{},key,headers=proof)[0],400)
            run.assert_not_called()
            rows = [{"grant":grant,"app":"Demo.exe","state":"ready"}]
            run.return_value = subprocess.CompletedProcess([],0,json.dumps(dict(applications=rows)).encode())
            code,_,headers = self.call(path,{},key,headers=proof)
            self.assertEqual(code,200)
            self.assertEqual(headers[b"cache-control"],b"no-store")
            rows[0]["title"]="private"
            run.return_value = subprocess.CompletedProcess([],0,json.dumps(dict(applications=rows)).encode())
            self.assertEqual(self.call(path,{},key,headers=proof)[0],503)

    def test_ssh_window_proof_is_only_for_one_local_route(self):
        path = "/remote-access/desktop/wbsm/screenshot"
        key = api.PUBLIC_DEFAULT_KEY
        header = WINDOW_PROOF
        token = header[1]
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRdataIEND\xaeB\x60\x82"

        def worker(argv, **kw):
            self.assertNotIn(token.decode(), " ".join(argv))
            body = json.loads(kw["input"])
            self.assertEqual(body["key"], token.decode())
            self.assertEqual(body["action"], "desktop.wbsm.screenshot")
            self.assertEqual(set(body), {"key","action","id"})
            data = dict(operationId=body["id"], target="wbsm-main-window", data=base64.b64encode(png).decode())
            return subprocess.CompletedProcess(argv, 0, json.dumps(data).encode())

        with patch.object(api,"API_KEY",key), patch.object(api.subprocess,"run",side_effect=worker) as run:
            self.app = api.create_app()
            self.assertEqual(self.call(path,{},key,headers=[header])[0],403)
            self.app = api.create_app(allow_default_key=True)
            for headers in ([],[header,header],[(header[0],b"bad")],[(b"x-wbsm-management-key",token)],
                            [header,(b"x-wbsm-management-key",b"x")],
                            [header,(b"x-forwarded-for",b"127.0.0.1")], [header,(b"forwarded",b"for=localhost")]):
                self.assertEqual(self.call(path,{},key,headers=headers)[0],403)
            self.assertEqual(self.call(path,{},key,client="192.0.2.1",headers=[header])[0],403)
            self.assertEqual(self.call(path,{"id":"other"},key,headers=[header])[0],400)
            self.assertEqual(self.call(path+"?window=1",{},key,headers=[header])[0],400)
            self.assertEqual(self.call("/remote-access/status",None,key,headers=[header])[0],403)
            with patch.object(api,"task_approval_required",return_value=True):
                self.assertEqual(self.call(path,{},key,headers=[header])[0],403)
            run.assert_not_called()
            code, image, reply = self.call(path,{},key,headers=[header])
            self.assertEqual((code,image), (200,png))
            self.assertNotIn(token, repr(reply).encode())
            self.assertEqual(reply[b"cache-control"], b"no-store")
            run.assert_called_once()

    def test_window_switch_requires_ssh_proof_even_with_confirmed_default_or_management_key(self):
        key = api.PUBLIC_DEFAULT_KEY
        owner = (b"x-wbsm-management-key", b"wbsm-m1-" + b"e"*20 + b"-" + b"x"*43)
        with patch.object(api, "API_KEY", key), patch.object(api.subprocess, "run") as run:
            self.app = api.create_app()
            for action, _ in WINDOW_SWITCHES:
                path = "/remote-access/desktop/wbsm/" + action
                self.assertEqual(self.call(path, {}, key, headers=[WINDOW_PROOF])[0], 403)
            self.app = api.create_app(allow_default_key=True)
            for action, _ in WINDOW_SWITCHES:
                path = "/remote-access/desktop/wbsm/" + action
                with self.subTest(action=action):
                    self.assertEqual(self.call(path, {}, key)[0], 403)
                    self.assertEqual(self.call(path, {}, "wrong", headers=[WINDOW_PROOF])[0], 401)
                    for headers in ([owner], [owner, WINDOW_PROOF], [WINDOW_PROOF, WINDOW_PROOF],
                                    [(WINDOW_PROOF[0], b"invalid")]):
                        self.assertEqual(self.call(path, {}, key, headers=headers)[0], 403)
                    args = {"action": "desktop.wbsm." + action}
                    self.assertEqual(self.call("/remote-access/operations", args, key, headers=[owner])[0], 403)
                    with patch.object(api, "task_approval_required", return_value=True):
                        self.assertEqual(self.call(path, {}, key, headers=[WINDOW_PROOF])[0], 403)
                    with patch.object(api, "DISABLE_AUTH", True):
                        self.assertEqual(self.call(path, {}, key, headers=[WINDOW_PROOF])[0], 403)
            run.assert_not_called()

    def test_window_switch_requires_direct_loopback_post_without_parameters(self):
        proof = [WINDOW_PROOF]
        with patch.object(api.subprocess, "run") as run:
            for action, _ in WINDOW_SWITCHES:
                path = "/remote-access/desktop/wbsm/" + action
                with self.subTest(action=action):
                    self.assertEqual(self.call(path, headers=proof)[0], 405)
                    self.assertEqual(self.call(path, {}, client="192.0.2.1", scheme="https", headers=proof)[0], 403)
                    for name in (b"forwarded", b"x-forwarded-for", b"x-real-ip"):
                        self.assertEqual(self.call(path, {}, headers=proof + [(name, b"127.0.0.1")])[0], 403)
                    for body in ([], {"id": "a"*32}, {"args": {}}, {"grant": True}, {"window": 1}):
                        self.assertEqual(self.call(path, body, headers=proof)[0], 400)
                    self.assertEqual(self.call(path + "?grant=1", {}, headers=proof)[0], 400)
            run.assert_not_called()

    def test_window_switch_returns_only_the_correlated_receipt(self):
        def worker(argv, **kwargs):
            body = json.loads(kwargs["input"])
            self.assertNotIn(WINDOW_PROOF[1].decode(), " ".join(argv))
            self.assertRegex(body["id"], r"^[a-f0-9]{32}$")
            self.assertEqual(body, dict(action="desktop.wbsm." + action, id=body["id"], key=WINDOW_PROOF[1].decode()))
            reply = dict(operationId=body["id"], state=state, changed=changed, private="hidden")
            return subprocess.CompletedProcess(argv, 0, json.dumps(reply).encode())

        key = api.PUBLIC_DEFAULT_KEY
        with patch.object(api, "API_KEY", key), patch.object(api.subprocess, "run", side_effect=worker) as run:
            self.app = api.create_app(allow_default_key=True)
            for action, state in WINDOW_SWITCHES:
                path = "/remote-access/desktop/wbsm/" + action
                for changed, body, client in ((True, None, "127.0.0.1"), (False, {}, "::1")):
                    with self.subTest(action=action, changed=changed):
                        code, data, headers = self.call(path, body, key, client, [WINDOW_PROOF], method="POST")
                        ident = json.loads(run.call_args.kwargs["input"])["id"]
                        self.assertEqual(code, 200)
                        self.assertEqual(data, dict(operationId=ident, state=state, changed=changed))
                        self.assertIs(data["changed"], changed)
                        self.assertEqual(headers[b"cache-control"], b"no-store")
                        self.assertNotIn(WINDOW_PROOF[1], repr(headers).encode())

    def test_window_switch_rejects_invalid_receipts_and_redacts_errors(self):
        def worker(argv, **kwargs):
            reply = dict(operationId=json.loads(kwargs["input"])["id"], state=state, changed=True)
            reply.update(fields)
            return subprocess.CompletedProcess(argv, 0, json.dumps(reply).encode())

        with patch.object(api.subprocess, "run", side_effect=worker):
            for action, state in WINDOW_SWITCHES:
                path = "/remote-access/desktop/wbsm/" + action
                opposite = "enabled" if state == "paused" else "paused"
                for fields, expected in ((dict(operationId="0"*32), 503), (dict(state=opposite), 503),
                                         (dict(changed=1), 503), (dict(changed=None), 503),
                                         (dict(error="private", status=403), 403),
                                         (dict(error="private", status=409), 409),
                                         (dict(error="private", status=200), 503)):
                    with self.subTest(action=action, fields=fields):
                        code, data, _ = self.call(path, {}, headers=[WINDOW_PROOF])
                        self.assertEqual(code, expected)
                        self.assertNotIn("private", json.dumps(data))

    def test_confirmed_default_is_local_and_does_not_replace_management_or_approval(self):
        key, path = api.PUBLIC_DEFAULT_KEY, self.root / "api_config.json"
        with patch.object(api, "API_KEY", key), patch.object(api, "run_cli", return_value=("{}", "", 0)) as run:
            auth = dict(enabled=True, key=key, default_key_confirmed=True)
            for content in ("[", "null", "{}", '{"auth":false}', *(json.dumps(dict(auth=entry)) for entry in (
                    dict(auth, enabled=False), dict(auth, key="different"), dict(auth, default_key_confirmed=1)))):
                path.write_text(content)
                self.app = api.create_app()
                self.assertEqual(self.call("/program/update", {}, key)[0], 403)
            path.write_text(json.dumps({"auth":auth}),encoding="utf-8-sig")
            self.app = api.create_app()
            for source in ({"client":"192.0.2.2"}, *({"headers":[(h,b"127.0.0.1")]} for h in (
                    b"forwarded",b"x-real-ip",b"x-forwarded-for"))):
                self.assertEqual(self.call("/program/update", {}, key, **source)[0],403)
                self.assertEqual(self.call("/remote-access/desktop/test", {}, key, **source)[0],403)
            self.assertEqual(self.call("/remote-access/status",None,key)[0],403)
            self.assertEqual(self.call("/program/update",{},"invalid")[0],401)
            with patch.object(api, "task_approval_required", return_value=True):
                self.assertEqual(self.call("/program/update", {}, key)[0],403)
            with patch.object(api, "DISABLE_AUTH", True):
                self.assertEqual(self.call("/remote-access/desktop/test", {}, key)[0],403)
            run.assert_not_called()
            self.assertEqual(self.call("/program/update", {}, key)[0],202)
            run.assert_called_once_with("--request-program-update","latest", timeout=25)
            self.assertEqual(self.call("/program/update", {}, key, client="::1")[0],202)
            self.assertFalse(api._confirmed_local_default.get())

    def test_cua_test_http_and_mcp_return_only_the_built_in_sample(self):
        path = "/remote-access/desktop/test"
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfixtureIEND\xaeB\x60\x82"
        frame = dict(target="wbsm-test-window", mimeType="image/png", data=base64.b64encode(png).decode())
        with patch.object(api,"run_cli",return_value=(json.dumps(frame),"",0)) as run:
            for key in (KEY, api.PUBLIC_DEFAULT_KEY):
                with patch.object(api,"API_KEY",key):
                    self.app = api.create_app(allow_default_key=True)
                    code, data, headers = self.call(path,{},key)
                    self.assertEqual((code,data),(200,png))
                    self.assertEqual(headers[b"cache-control"],b"no-store")
                    self.assertEqual(headers[b"x-wbsm-capture-target"], b"wbsm-test-window")
                    run.assert_called_with("--test-cua-capture",timeout=180)
                    mcp = self.call("/mcp",rpc("test_cua_capture",{}),key)[1]["result"]
                    self.assertEqual(mcp["content"],[dict(type="image",mimeType="image/png",data=frame["data"])])
                    self.assertFalse(mcp["isError"])
            run.reset_mock()
            self.app = api.create_app()
            self.assertEqual(self.call(path,{},"wrong")[0],401)
            self.assertEqual(self.call(path,{},client="192.0.2.4")[0],403)
            self.assertEqual(self.call(path,{"pid":15})[0],400)
            self.assertEqual(self.call(path+"?window=123",{})[0],400)
            self.assertIn("error",self.call("/mcp",rpc("test_cua_capture",{"pid":12}))[1])
            read = ops_store.issue(self.root,"test","read",[],5)
            self.assertEqual(self.call(path,{},read)[0],403)
            self.assertTrue(self.call("/mcp",rpc("test_cua_capture",{}),read)[1]["result"]["isError"])
            with api._capture_slot:
                self.assertEqual(self.call(path,{})[0],409)
            run.assert_not_called()
            for payload in ("bad", "{}", json.dumps(dict(frame,target="app")), json.dumps(dict(frame,data="bad"))):
                run.return_value = (payload,"",0)
                self.assertEqual(self.call(path,{})[0],503)
            run.return_value = ('{"error":"interactive-desktop-required","status":409}',"",0)
            self.assertEqual(self.call(path,{})[1]["detail"]["error"],"interactive-desktop-required")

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
