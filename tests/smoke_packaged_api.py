"""Exercise the actual embedded API script on loopback with a disposable instance."""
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
import urllib.parse
import urllib.request
from urllib.error import HTTPError, URLError

from PyInstaller.archive.readers import CArchiveReader


def run(binary, root):
    token = secrets.token_urlsafe(32)
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        port=s.getsockname()[1]
    api_file="WindowsBatchScriptManager_api_server.py"
    shutil.copyfile(binary,root/"wbsm.exe")
    embedded=CArchiveReader(str(binary)).extract(api_file)
    assert embedded==(Path(__file__).resolve().parents[1]/api_file).read_bytes()
    (root/api_file).write_bytes(embedded)
    (root/"test.py").write_text("# inert sample")
    (root/"WindowsBatchScriptManager_scripts.json").write_text(json.dumps([
        dict(id=i,name="example"+str(i),path=str(root/f"task{i}.py"),script_type="python")
        for i in (1,2,3)]))
    env=dict(os.environ,API_KEY=token,PYTHONIOENCODING="utf-8",PYTHONUNBUFFERED="1")
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(path,body=None,expected=200,key=token):
        req=urllib.request.Request(f"http://127.0.0.1:{port}"+path,
             json.dumps(body).encode() if body is not None else None,
             headers={"Content-Type":"application/json","X-API-Key":key})
        try:
            response=client.open(req,timeout=45)
        except HTTPError as e:
            response=e
        with response:
            data=json.load(response)
            assert response.status==expected,(path,response.status,str(data)[:180])
            assert "X-WBSM-Duration-Ms" in response.headers
            return data

    def mcp(name,args):
        msg=call("/mcp",dict(jsonrpc="2.0",id=1,method="tools/call",params=dict(name=name,arguments=args)))
        assert not msg["result"]["isError"],str(msg)[:120]
        return json.loads(msg["result"]["content"][0]["text"])

    with (root/"server.log").open("w") as out:
        proc=subprocess.Popen([sys.executable,api_file,"--host","127.0.0.1","--port",str(port)],
                              cwd=root,env=env,stdout=out,stderr=out,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline=time.monotonic()+12
            while True:
                try:
                    version=call("/health")["version"]
                    break
                except URLError:
                    if proc.poll() is not None or time.monotonic()>deadline:
                        raise RuntimeError((root/"server.log").read_text("utf8")[-600:])
                    time.sleep(.1)
            print("server",version,flush=True)
            call("/list",expected=401,key="invalid")
            approve="/remote-access/desktop/apps/requests/"+("a"*32)+"/approve"
            call(approve, {}, expected=401, key="invalid")
            call(approve, {}, expected=403)
            print("packaged owner approval requires independent consent",flush=True)
            probe = call("/remote-access/desktop/picker/readiness")
            assert probe["picker"] in ("available", "graphics-unavailable"), probe
            assert probe["windowVerification"] == "requires-selection"
            print("Windows picker platform check", probe, flush=True)
            assert len(call("/list"))==3
            assert call("/status?id=2")==call("/status?id_or_name=example2")
            args={"ids":[3,1,99]}
            assert call("/status/batch",args)==mcp("batch_status",args)
            assert mcp("script_status",{"id":"2"})["id"]==2
            print("HTTP/MCP batch, old/new status parameters, auth OK",flush=True)
            call("/add?"+urllib.parse.urlencode({"name":"inactive","path":str(root/"test.py")}),{})
            assert len(call("/list"))==4
            print("isolated task add + list OK",flush=True)
            job=call("/jobs",{"tool":"get_capabilities"},202)
            end=time.monotonic()+40
            while job["state"] in ("queued","running"):
                assert time.monotonic()<end
                time.sleep(.15)
                job=mcp("get_job",{"job_id":job["job_id"]})
            assert job["state"]=="completed" and job["result"].get("executionAccount"),job["state"]
            desktop = job["result"]["desktop"]
            assert desktop["remote"] == "requires-local-share" and "mcpConfig" not in desktop
            print("desktop diagnostics only:", desktop["status"], flush=True)
            assert call("/jobs/"+job["job_id"])["state"]=="completed"
            print("async HTTP -> MCP -> HTTP OK",flush=True)
            time.sleep(.15)
            logs=(root/"logs/api-performance.log").read_text()
            assert token not in logs and "inactive" not in logs
            assert all(json.loads(line)["ms"]>=0 for line in logs.splitlines())
            print("timing and redaction OK",flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=8)
            # The reader exits on pipe EOF. Let the Windows loader release the EXE.
            time.sleep(1)


if __name__=="__main__":
    with tempfile.TemporaryDirectory(dir="build") as tmp:
        run(Path(sys.argv[1]).resolve(strict=True),Path(tmp).resolve())
