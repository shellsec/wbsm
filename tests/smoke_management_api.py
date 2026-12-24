"""Exercise a disposable packaged instance, including actual SSH-independent API recovery."""
from contextlib import ExitStack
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
import urllib.request
from urllib.error import HTTPError
from unittest.mock import patch

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import main as core
import cua_session
import remote_access as ra
import runtime_checks
from management_ui import Management
from management_client import call


def check(binary):
    with ExitStack() as stack:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "build"))).resolve()
        exe = folder / "wbsm.exe"
        shutil.copyfile(binary, exe)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        script = core.API_SERVER_SCRIPT_NAME
        data = CArchiveReader(str(binary)).extract(script)
        assert data == (ROOT / script).read_bytes()
        # The fixture changes only the default port to avoid a live WBSM instance.
        text = data.replace(b'default=8765, help="Port"', f'default={port}, help="Port"'.encode())
        assert data != text
        (folder / script).write_bytes(text)
        bundle = folder / "bundled"
        bundle.mkdir()
        (bundle / script).write_bytes(text)
        api = secrets.token_urlsafe(32)
        config = folder / "api_config.json"
        config.write_text(json.dumps(dict(auth=dict(key=api, enabled=True))))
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
            req = urllib.request.Request(f"http://127.0.0.1:{port}" + path, json.dumps(body).encode() if body else None,
                headers={"X-API-Key": owner, "X-WBSM-Management-Key": grant, "Content-Type": "application/json"})
            try:
                response = client.open(req, timeout=25)
            except HTTPError as exc:
                response = exc
            with response:
                raw = response.read()
                assert key.encode() not in raw and api.encode() not in raw
                assert response.status == expected, (response.status, raw[:250])
                return json.loads(raw)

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
        restarted = manage("api.restart")
        assert synced["pid"] != restarted["pid"] and restarted["healthy"]
        assert http("/health")["status"] == "ok"
        assert not manage("api.stop")["running"]
        assert not core.find_api_server_pids()
        assert call(key, "status")["account"] == info["account"]
        print("Restart, healthy new PID, stop and management with API off OK")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve(strict=True))
