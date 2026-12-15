"""Local only. Run from the repo with a packaged wbsm.exe as first argument."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_operations as ops
import main
import runtime_checks as checks


def smoke(root, package):
    exe = root/"wbsm.exe"
    shutil.copy2(package, exe)
    api = root/main.API_SERVER_SCRIPT_NAME
    shutil.copy2(Path(main.__file__).parent/api.name, api)
    key = secrets.token_hex()
    task = root/"task.py"
    task.write_text("import os, pathlib\nprint('local run')\n(pathlib.Path(os.environ['WBSM_ARTIFACT_DIR'])/'ok.txt').write_text('yes')\n")
    config = root/main.SCRIPT_LIST_CONFIG_FILENAME
    config.write_text(json.dumps([{"id":1,"name":"local","path":str(task),"script_type":"python",
                                  "interpreter":sys.executable,"log_output":True,"work_dir":str(root)}]))
    db = root/"ai_operations.sqlite3"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]

    def request(path, data=None, auth=True):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=45)
        try:
            headers = {"Content-Type":"application/json"}
            if auth:
                headers["X-API-Key"] = key
            conn.request("POST" if data is not None else "GET", path, json.dumps(data) if data else None, headers)
            response = conn.getresponse()
            body = response.read()
            if not auth:
                assert response.status in (401,403)
                return
            assert response.status in (200,202), (path,response.status,body[:250])
            return json.loads(body)
        finally:
            conn.close()

    def mcp(name, **args):
        obj = request("/mcp", {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":args}})
        assert not obj["result"].get("isError"), obj
        return json.loads(obj["result"]["content"][0]["text"])

    def launch():
        return subprocess.Popen([sys.executable, str(api), "--host","127.0.0.1","--port",str(port)],
                                cwd=root, env=dict(os.environ, API_KEY=key), stdout=subprocess.DEVNULL,
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))

    source = root/"bundle"/api.name
    source.parent.mkdir()
    source.write_bytes(api.read_bytes())
    original = api.read_bytes() + b"\n# test baseline\n"
    api.write_bytes(original)
    holder = [launch()]

    def stop():
        holder[0].terminate()
        holder[0].wait(timeout=5)

    def restart():
        holder[0] = launch()
        return holder[0]

    try:
        assert checks.check_started(main, holder[0], port)
        with patch.dict(checks.RELEASES, {checks.digest(original):"local"}):
            source.write_bytes(b"raise SystemExit(2)")
            try:
                checks.synchronize(api, source, main.restore_bundled_api_server_script,
                                   running=True, stop=stop, launch=restart,
                                   healthy=lambda p:checks.check_started(main,p,port))
            except RuntimeError as exc:
                assert "health check" in str(exc), exc
            else:
                raise AssertionError("broken server accepted")
            assert api.read_bytes()==original and request("/health")["status"]=="ok"
            source.write_bytes((Path(main.__file__).parent/api.name).read_bytes())
            result = checks.synchronize(api, source, main.restore_bundled_api_server_script,
                                        running=True, stop=stop, launch=restart,
                                        healthy=lambda p:checks.check_started(main,p,port))
            assert result["status"]=="updated"
            print("Live upgrade, failed start and automatic service restoration OK", flush=True)
        server = holder[0]
        assert checks.check_started(main, server, port)
        request("/capabilities",auth=False)
        report = request("/capabilities")
        assert report["executionAccount"] == mcp("get_capabilities")["executionAccount"]
        print("Authenticated HTTP/MCP capabilities OK",flush=True)
        payload = dict(task_id=1,action="start",request_key="unique")
        op = request("/task-operations", payload)["operationId"]
        assert mcp("request_task_operation", **payload)["operationId"] == op
        with patch.object(main,"CONFIG_PATH",config):
            item = main.load_cli_task_items()[0]
            assert ops.transition_operation(db,op,actor="desktop:smoke",event="approve",parameters=item,note="local test") == "approved"
        subprocess.run([str(exe),"--execute-approved-task-operation",op],cwd=root,check=True,timeout=40)
        rows = request("/task-runs?task_id=1&limit=5")["items"]
        assert rows == mcp("list_task_runs", task_id=1,limit=5)["items"], rows
        assert len(rows)==1 and rows[0]["status"]=="success", rows
        run = rows[0]["run_id"]
        receipt = request("/task-runs/"+run)
        assert receipt == mcp("get_task_run",run_id=run)
        assert receipt["artifacts"][0]["sha256"]==hashlib.sha256(b"yes").hexdigest()
        assert receipt["log_tail"] == "local run"
        print("Idempotency, approved EXE worker, indexing, HTTP/MCP log and SHA-256 OK",flush=True)
    finally:
        stop()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as root:
        smoke(Path(root),Path(sys.argv[1]))
