"""Run against real Windows EXEs using a loopback API and a private, disposable task.

Pass a previous EXE and the expected latest official EXE from dist/release-X.Y.Z.
Pass the same candidate twice to test current-version and offline-GUI behavior.
Requires the project build environment and access to the official release.
Add --confirmed-default to exercise the candidate's API on loopback with saved confirmation.
"""
import hashlib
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
from urllib.request import build_opener,ProxyHandler,Request
from urllib.error import HTTPError
import psutil
from PyInstaller.archive.readers import CArchiveReader

def wait(condition, limit=25, label="ready"):
    until=time.monotonic()+limit
    while time.monotonic()<until:
        if condition(): return
        time.sleep(.4)
    raise TimeoutError(label)

def digest(p):
    try:return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:return None

def run(old,expected,root, *, confirmed_default=False):
    exe=root/"wbsm.exe"
    initial=digest(old)
    final=digest(expected)
    assert initial and final
    same = initial == final
    shutil.copyfile(old,exe)
    profile=root/"api_config.json"
    key="change-me-in-production" if confirmed_default else secrets.token_urlsafe(32)
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        port=s.getsockname()[1]
    api=root/"WindowsBatchScriptManager_api_server.py"
    # The public-key test deliberately pairs the new API with the prior EXE.
    # Old stock APIs reject this key before calling the EXE.
    api.write_bytes(CArchiveReader(str(expected if confirmed_default else old)).extract(api.name))
    profile.write_text(json.dumps(dict(auth=dict(enabled=True,key=key,default_key_confirmed=confirmed_default),access_scope="local",
                                      launch_on_app_start=False)),encoding="utf-8")
    (root/"app_config.json").write_text('{"start_minimized":true}',encoding='utf-8')
    worker=root/"update_fixture.py"
    worker.write_text("""import os,time
from pathlib import Path
with Path(__file__).with_suffix(".pids").open("a") as f: print(os.getpid(),file=f,flush=True)
end=time.monotonic()+360
while time.monotonic()<end and not Path(__file__).with_suffix(".done").exists(): time.sleep(.2)
""",encoding='utf8')
    tasks=[dict(id=1,name="Isolated update test worker",path=str(worker),script_type="python",
                work_dir=str(root),interpreter=sys.executable,hide_console=True,restart_on_app_start=True),
           dict(id=2,name="Must stay stopped",path=str(root/"idle.py"),script_type="python",
                work_dir=str(root),interpreter=sys.executable,hide_console=True)]
    (root/"idle.py").write_text('from pathlib import Path\nPath("UNEXPECTED").touch()\n',encoding="utf8")
    (root/"WindowsBatchScriptManager_scripts.json").write_text(json.dumps(tasks),encoding="utf8")
    pids=worker.with_suffix(".pids")
    def managers():
        return [p for p in psutil.process_iter(["exe"]) if p.info["exe"] and Path(p.info["exe"])==exe]
    http=build_opener(ProxyHandler({}))
    def call(route,method="GET",auth=True):
        req=Request("http://127.0.0.1:"+str(port)+route,method=method,headers={"X-API-Key":key} if auth else {})
        try: res=http.open(req,timeout=65)
        except HTTPError as exc: res=exc
        with res:
            return res.status,json.load(res)
    def ready():
        try:
            return call("/health",auth=False)[0]==200
        except OSError:return False
    gui=server=None
    try:
        env=dict(os.environ,PYINSTALLER_RESET_ENVIRONMENT="1",PYTHONUTF8="1")
        gui=subprocess.Popen([str(exe)],env=env,cwd=root,creationflags=subprocess.CREATE_NO_WINDOW)
        wait(pids.exists,45,"startup worker")
        pid=int(pids.read_text().strip())
        task=psutil.Process(pid)
        print("Isolated original task",pid,flush=True)
        server=subprocess.Popen([sys.executable,str(api),"--docs","--host","127.0.0.1","--port",str(port)],
            env=dict(env,API_KEY=key),cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        wait(ready,15,"API ready")
        print("Health",call("/health",auth=False),flush=True)
        assert call("/program/update",auth=False)[0]==401
        assert call("/program/update","POST",False)[0]==401
        code,info=call("/program/update")
        print("Authorized GET",code,info,flush=True)
        assert code==200 and info["can_request_install"]
        if same:
            assert not info["available_version"], "Expected a current candidate for this check"
        else:
            assert info["available_version"]==expected.parent.name.split("-")[-1]
        code,queued=call("/program/update","POST")
        print("Authorized POST",code,queued,flush=True)
        assert code==202 and queued.get("status")=="queued"
        if "operation_id" in queued:
            route = "/program/update/status?id=" + queued["operation_id"]
            assert queued["status_url"] == route
            assert call(route,auth=False)[0]==401
            last=[]
            def received():
                code,status=call(route)
                assert code==200 and status["operation_id"]==queued["operation_id"]
                if not last or last[-1]!=status["state"]:
                    last.append(status["state"])
                    print("Update state",status,flush=True)
                assert status["state"] not in ("failed","unconfirmed")
                assert task.is_running() and pids.read_text().splitlines()==[str(pid)]
                return status["state"]==("current" if same else "succeeded")
            wait(received,190,"confirmed update receipt")
            if same:
                assert not (root/"UNEXPECTED").exists()
                assert not list(root.glob(".wbsm-update-*.exe.bak"))
                assert gui.poll() is None
                print("Current version, no replacement and no task change",flush=True)
                for p in managers():
                    try:
                        if Path(p.exe())==exe: p.terminate()
                    except psutil.NoSuchProcess:pass
                wait(lambda: not managers(),15,"isolated GUI stopped")
                status,data=call("/program/update","POST")
                print("No GUI",status,data,flush=True)
                assert status==409
                assert call(route)[1]["state"]=="current"
                print("PASS",flush=True)
                return
        elif same:
            raise AssertionError("Current EXE must return an operation_id")
        def updated():
            assert task.is_running() and pids.read_text().splitlines()==[str(pid)]
            return gui.poll() is not None and digest(exe)==final and len(managers())>=2
        wait(updated,185,"atomic replacement and launch")
        print("New EXE confirmed",final,flush=True)
        time.sleep(13)
        assert len(managers())>=2
        assert task.is_running() and pids.read_text().splitlines()==[str(pid)]
        assert not (root/"UNEXPECTED").exists()
        assert not (root/"wbsm.update-request.json").exists() and not list(root.glob(".wbsm-update-*.tasks.json"))
        assert any(digest(p)==initial for p in root.glob(".wbsm-update-*.exe.bak"))
        print("Preserved PID, idle task, single start and previous EXE backup confirmed",flush=True)
        print("After health",call("/health",auth=False),flush=True)
        status,caps=call("/capabilities")
        print("After API access",status,"executing",caps.get('wbsmVersion'),flush=True)
        assert status==200 and caps["wbsmVersion"]==info["available_version"]
        code,after=call("/program/update")
        print("After check",code,after,flush=True)
        assert code==200 and after["current_version"]==info["available_version"] and not after['available_version']
        assert after["can_request_install"]
        assert call("/program/update",auth=False)[0]==401
        print("PASS",flush=True)
    finally:
        worker.with_suffix(".done").touch()
        if server is not None and server.poll() is None:
            server.terminate()
            server.wait(10)
        time.sleep(1)
        for p in managers():
            try:
                if Path(p.exe())==exe:p.terminate()
            except psutil.NoSuchProcess:pass
        if gui is not None:
            try:gui.wait(10)
            except subprocess.TimeoutExpired:pass
        time.sleep(2)
        print("Remaining test processes",len(managers()),flush=True)

if __name__=="__main__":
    confirmed = sys.argv[-1:] == ["--confirmed-default"]
    old,expected=(Path(x).resolve(strict=True) for x in (sys.argv[1:-1] if confirmed else sys.argv[1:]))
    with tempfile.TemporaryDirectory(dir=Path.cwd()/"build",prefix="WBSM API update ") as temp:
        run(old,expected,Path(temp).resolve(),confirmed_default=confirmed)
