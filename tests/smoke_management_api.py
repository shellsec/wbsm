"""Exercise a disposable packaged instance, including actual SSH-independent API recovery."""
from contextlib import ExitStack
import ctypes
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
from types import SimpleNamespace
import urllib.request
from urllib.error import HTTPError
from unittest.mock import Mock, patch

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import main as core
import cua_session
import remote_access as ra
import runtime_checks
from management_ui import Management
from management_client import call


def live_desktop(folder, archive, mgr, info, http, submit):
    import cua_runtime as runtime
    import smoke_cua
    root = folder / "cua"
    root.mkdir()
    window = subprocess.Popen([sys.executable, str(Path(smoke_cua.__file__).resolve()),
                               "--target", str(root), "0", "0"], creationflags=subprocess.CREATE_NO_WINDOW)
    session = None
    try:
        deadline = time.monotonic()+15
        while not (root/"ready").exists():
            assert window.poll() is None and time.monotonic() < deadline
            time.sleep(.1)
        target = core.psutil.Process(int((root/"window.pid").read_text()))
        with patch.object(runtime,"home",return_value=root), patch.object(
                runtime, "_download", side_effect=lambda spec,dest,report: shutil.copyfile(archive,dest)) as download:
            session = cua_session.Share(info["account"], lambda name:name==info["account"],
                                        apps={target.pid:target},view_only=True)
            mgr.share = lambda:session
            session.arm(mgr.active)
            status = http("/remote-access/status")
            assert status["desktop"]["state"]=="armed" and not status["desktop"]["installed"]
            started = submit("desktop/start")
            assert started["remote"]=="waiting" and started["pipe"]==session.name
            assert not started["controlAllowed"]
            download.assert_called_once()
            smoke_cua.check_share(root, info["account"], target, False, direct=True, existing=session,
                                  stop=lambda: submit("desktop/stop"))
            assert session.stop.is_set() and session.state=="ended"
            assert "desktop.start" not in http("/remote-access/status")["actions"]
            print("HTTP -> pinned Cua install -> authorized read-only application -> screenshot -> reconnect -> HTTP stop OK",flush=True)
            session = cua_session.Share(info["account"], lambda name:name==info["account"], apps={},test_window=True)
            session.arm(mgr.active)
            assert http("/remote-access/status")["desktop"]["testWindow"]
            started = submit("desktop/start")
            assert started["testWindow"] and started["captureVerified"] and started["permission"] == "view"
            assert not started["controlAllowed"] and http("/remote-access/status")["desktop"]["captureVerified"]
            smoke_cua.check_sample(session, stop=lambda:submit("desktop/stop"))
            assert "desktop.start" not in http("/remote-access/status")["actions"]
            download.assert_called_once()
    finally:
        if session:
            session.close()
        mgr.share = lambda:None
        (root/"stop").touch()
        try:
            window.wait(4)
        except subprocess.TimeoutExpired:
            window.terminate()
            window.wait(5)


def restart_loopback(folder, ssh, mgr, info, submit):
    from smoke_management import loopback
    path = folder / "loopback"
    path.mkdir()
    service = SimpleNamespace()
    with loopback(path, ssh, controller=service) as target, patch.dict(info,ports=target["ports"]), \
            patch.object(ctypes.windll.shell32,"IsUserAnAdmin",return_value=True), \
            patch.object(mgr.service.ops,"_configure",side_effect=service.restart) as apply, \
            patch.object(core.psutil,"win_service_get",return_value=service):
        before = service.pid()
        result = submit("ssh/restart")
        assert result["verified"] and result["reconnect"] and result["pid"] == service.pid() != before
        apply.assert_called_once_with("service-restart")
        port = str(target["ports"][0])
        (path/"known").write_text("[127.0.0.1]:"+port+" "+(path/"host.pub").read_text())
        options = ["-F","none","-o","BatchMode=yes","-o","IdentitiesOnly=yes","-i",str(path/"client"),
                   "-o",'UserKnownHostsFile="' + (path/"known").as_posix() + '"',
                   "-o","GlobalKnownHostsFile=none","-o","StrictHostKeyChecking=yes"]
        address = target["account"]+"@127.0.0.1"
        host = subprocess.check_output([ssh/"ssh.exe",*options,"-p",port,"--",address,"hostname"],timeout=30)
        assert host.strip().decode().casefold() == os.environ["COMPUTERNAME"].casefold()
        pwd = subprocess.check_output([ssh/"sftp.exe",*options,"-P",port,"-b","-","--",address],
                                      timeout=30,input=b"pwd\n")
        assert b"Remote working directory:" in pwd
        print("HTTP restart -> fresh real sshd PID on enrolled loopback port -> pinned SSH hostname and SFTP pwd OK",flush=True)


def check(binary, archive=None, ssh=None, *, confirmed_default=False):
    with ExitStack() as stack:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "build"))).resolve()
        exe = folder / "wbsm.exe"
        shutil.copyfile(binary, exe)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        script = core.API_SERVER_SCRIPT_NAME
        package = CArchiveReader(str(binary))
        data = package.extract(script)
        assert data == (ROOT / script).read_bytes()
        # The fixture changes only the default port to avoid a live WBSM instance.
        text = data.replace(b'default=8765, help="Port"', f'default={port}, help="Port"'.encode())
        assert data != text
        (folder / script).write_bytes(text)
        bundle = folder / "bundled"
        bundle.mkdir()
        (bundle / script).write_bytes(text)
        # Recreate the packaged companion and verify its independently embedded pin.
        # The test process emulates the GUI's _MEIPASS while running the real API.
        if archive:
            helper = package.extract("cua-host\\WBSM.CuaHost.exe")
            pin = hashlib.sha256(helper).hexdigest()
            assert pin in package.open_embedded_archive("PYZ.pyz").extract("_wbsm_cua_host").co_consts
            (bundle / "cua-host").mkdir()
            (bundle / "cua-host" / "WBSM.CuaHost.exe").write_bytes(helper)
            stack.enter_context(patch.dict(sys.modules, {"_wbsm_cua_host": SimpleNamespace(SHA256=pin)}))
        api = "change-me-in-production" if confirmed_default else secrets.token_urlsafe(32)
        config = folder / "api_config.json"
        config.write_text(json.dumps(dict(auth=dict(key=api, enabled=True, default_key_confirmed=confirmed_default))))
        stack.enter_context(patch.object(core, "CONFIG_PATH", folder / "tasks.json"))
        stack.enter_context(patch.object(core, "API_CONFIG_PATH", config))
        stack.enter_context(patch.object(core, "get_app_path", return_value=str(exe)))
        stack.enter_context(patch.object(core.sys, "_MEIPASS", str(bundle), create=True))
        stack.enter_context(patch.dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]))
        info = dict(account="wbsm-test", enabled=True, host="fixture", ports=[22])
        sid = cua_session.identity()[0]
        stack.enter_context(patch.object(ra, "_load_connection_info", return_value=info))
        stack.enter_context(patch.object(ra, "_browser_root", return_value=folder / "browser"))
        stack.enter_context(patch.object(cua_session, "account_sid", return_value=sid))
        mgr = Management(core, lambda: False, data=folder)
        stack.callback(mgr.close)
        mgr.configure({"account": info["account"], "sid": sid})
        assert mgr.service.ready.wait(3) and mgr.active(), mgr.service.fault
        key = mgr.settings["key"]
        children = []
        start = core.start_api_server

        def start_fixture(scope):
            assert Path(core.get_api_server_script_path()).parent == folder and scope == "local"
            proc = start(scope)
            if proc:
                children.append(proc)
            return proc

        def finish():
            for child in children:
                if child.poll() is None:
                    child.terminate()
                child.wait(timeout=5)

        stack.callback(finish)
        stack.enter_context(patch.object(core, "start_api_server", side_effect=start_fixture))
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def http(path, body=None, expected=200, owner=api, grant=key):
            req = urllib.request.Request(f"http://127.0.0.1:{port}" + path, json.dumps(body).encode() if body is not None else None,
                headers={"X-API-Key": owner, "X-WBSM-Management-Key": grant, "Content-Type": "application/json"})
            try:
                response = client.open(req, timeout=25)
            except HTTPError as exc:
                response = exc
            with response:
                raw = response.read()
                assert key.encode() not in raw and api.encode() not in raw
                assert response.status in (expected if isinstance(expected,tuple) else (expected,)), (response.status, raw[:250])
                if response.status == 202:
                    assert response.headers["Location"].endswith(json.loads(raw)["operationId"])
                return json.loads(raw)

        def submit(path):
            ident = secrets.token_hex(16)
            result = http("/remote-access/"+path, {"id":ident}, expected=202)
            assert result["operationId"] == ident
            deadline = time.monotonic() + 70
            while result["state"] == "running" and time.monotonic() < deadline:
                time.sleep(.2)
                result = http("/remote-access/operations/"+ident,expected=(200,202))
            assert result["state"] == "succeeded", result
            return result["result"]

        def manage(action):
            reply = call(key, action)
            deadline = time.monotonic() + 25
            while reply.get("state") == "running" and time.monotonic() < deadline:
                reply = call(key, "operation", {"id": reply["operationId"]})
            assert reply.get("state") == "succeeded", reply
            return reply["result"]

        assert not core.find_api_server_pids()
        assert not manage("api.verify")["running"]
        first = manage("api.start")
        print("Local-only API recovery and process ownership", first, flush=True)
        assert first["healthy"] and first["pid"] in core.find_api_server_pids()
        assert manage("api.verify")["healthy"]
        assert manage("api.start")["healthy"] and len(children) == 1
        assert manage("api.sync")["status"] == "current"
        # Simulate a known previous stock script on our isolated ephemeral port.
        # Exercise the actual backup, restart, health checks and JSON receipt.
        old = text + b"\n# older local test build\n"
        (folder / script).write_bytes(old)
        with patch.dict(runtime_checks.RELEASES, {runtime_checks.digest(old): "test"}):
            synced = manage("api.sync")
        assert synced["status"] == "updated" and synced["pid"] != first["pid"]
        assert (folder / synced["backup"]).read_bytes() == old and (folder / script).read_bytes() == text
        assert manage("api.verify")["healthy"]
        print("API sync backed up the old fixture, returned the new PID and verified health", flush=True)
        http("/remote-access/status", expected=401, owner="invalid")
        http("/remote-access/status", expected=403, grant="")
        status = http("/remote-access/status")
        assert status["host"] == "fixture"
        assert status["api"]["defaultKeyConfirmed"] is confirmed_default
        assert status["postPaths"]["desktop.install"] == "/remote-access/desktop/install"
        assert "desktop.start" not in status["postPaths"]
        http("/remote-access/desktop/start", {}, expected=403)
        http("/remote-access/desktop/install", {"action":"desktop.start"},expected=400)
        http("/remote-access/ssh/restart", {}, expected=403, grant="")
        http("/remote-access/ssh/restart", {"id":"invalid"},expected=400)
        http("/remote-access/operations", {"action":"api.stop"}, expected=409)
        result = http("/remote-access/operations", dict(action="browser.info"), expected=202)
        receipt = http("/remote-access/operations/" + result["operationId"])
        assert receipt["state"] == "succeeded", receipt
        print("Packaged worker, HTTP primary key + management key, accepted operation and receipt OK", flush=True)
        msg = dict(jsonrpc="2.0", id=1, method="tools/list")
        for auth in ("", key):
            tools = http("/mcp", msg, grant=auth)["result"]["tools"]
            assert any(t["name"] == "manage_remote_access" for t in tools) == bool(auth)
        msg.update(method="tools/call", params=dict(name="manage_remote_access", arguments=dict(action="history")))
        result = http("/mcp", msg)["result"]
        assert not result["isError"] and json.loads(result["content"][0]["text"])["operations"]
        assert http("/mcp", msg, grant="")["result"]["isError"]
        print("MCP discovery, management history and scope isolation OK", flush=True)
        # Use a private listener and fake only SCM. Never change the host's SSH service.
        with socket.socket() as listener, patch.object(ctypes.windll.shell32,"IsUserAnAdmin",return_value=True), \
                patch.object(mgr.service.ops,"_configure",return_value={"serviceStatus":"Running"}) as apply, \
                patch.object(core.psutil,"win_service_get",return_value=Mock()) as service:
            listener.bind(("127.0.0.1",0))
            listener.listen()
            service.return_value.pid.return_value = os.getpid()
            service.return_value.status.return_value = "running"
            with patch.dict(info,ports=[listener.getsockname()[1]]):
                ssh_result = submit("ssh/restart")
                assert ssh_result["verified"] and ssh_result["reconnect"]
                assert info["ports"][0] in ssh_result["listeningPorts"]
                apply.assert_called_once_with("service-restart")
            print("HTTP ssh.restart and real loopback listener ownership OK (isolated SCM substitute)",flush=True)
        if archive is not None:
            live_desktop(folder, archive, mgr, info, http, submit)
        if ssh:
            restart_loopback(folder, ssh, mgr, info, submit)
        restarted = manage("api.restart")
        assert synced["pid"] != restarted["pid"] and restarted["healthy"]
        assert http("/health")["status"] == "ok"
        assert not manage("api.stop")["running"]
        assert not core.find_api_server_pids()
        assert call(key, "status")["account"] == info["account"]
        print("Restart, healthy new PID, stop and management with API off OK")


if __name__ == "__main__":
    check(*(Path(value).resolve(strict=True) for value in sys.argv[1:]))
