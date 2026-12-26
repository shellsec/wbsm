"""Loopback SSH account → local API → disposable WBSM GUI. No production registry writes."""
import argparse
import base64
from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler

from smoke_wbsm_window import ROOT, cs, rt, remote_cli, wire, Enrollment, PUBLIC_DEFAULT_KEY
from desktop_health import read as read_heartbeat
import smoke_management


def stop(process):
    if process.poll() is None:
        process.terminate()
    process.wait(timeout=10)


def check(ssh, archive=None, native=False, no_listener=False):
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp, ExitStack() as stack:
        work = Path(tmp).resolve()
        local = work / "profile"
        app = work / "WBSM GUI"
        app.mkdir()
        local.mkdir()
        for src in ROOT.glob("*.py"):
            shutil.copyfile(src, app / src.name)
        if not no_listener:
            rt.install(local / "WindowsBatchScriptManager" / "Cua", lambda *_: None, offline=archive.resolve())
        # A separate sshd runs as the test user on 127.0.0.1. Only the disposable
        # GUI receives its fixture account instead of the machine's registry identity.
        info = stack.enter_context(smoke_management.loopback(work, ssh))
        store = Enrollment(app, local)
        if not no_listener:
            policy = dict(account=info["account"], sid=cs.identity()[0], sshWindowRevision=cs.grant_revision(),
                          forwarding=[], ports=[], directories=[], wbsmWindow=False)
            store.save(policy)
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            port = s.getsockname()[1]
        (app / "api_config.json").write_text(json.dumps(dict(
            auth=dict(enabled=True,key=PUBLIC_DEFAULT_KEY,default_key_confirmed=True),
            access_scope="local",launch_on_app_start=False,port=port)))
        (app / "app_config.json").write_text('{"start_minimized":false}')
        env = dict(wire.client_env(),LOCALAPPDATA=str(local),PYTHONUTF8="1",API_KEY=PUBLIC_DEFAULT_KEY)
        setup = ("import remote_access, main\nfrom unittest.mock import patch\n"
                 "with patch.object(remote_access,'_load_connection_info',return_value="+repr(info)+"):\n"
                 "    main.BatchManagerApp().run()\n")
        if native:
            # Simulate just the driver failure in this disposable GUI, never in product code.
            setup = ("from wbsm_window_worker import WindowWorker, WorkerUnavailable\n"
                     "from unittest.mock import patch\n"
                     "patch.object(WindowWorker, 'capture', side_effect=WorkerUnavailable('eof')).start()\n" + setup)
        options = dict(cwd=app,env=env,stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        gui = subprocess.Popen([sys.executable, "-c", setup], **options)
        stack.callback(stop, gui)
        api = subprocess.Popen([sys.executable,"WindowsBatchScriptManager_api_server.py",
                                "--port",str(port),"--host","127.0.0.1"], **options)
        stack.callback(stop, api)
        http = build_opener(ProxyHandler({}))
        deadline = time.monotonic()+30
        while time.monotonic()<deadline and api.poll() is None and gui.poll() is None:
            if read_heartbeat(app).get("gui") == "reporting" and (no_listener or store.database.exists()):
                try:
                    with http.open(f"http://127.0.0.1:{port}/health",timeout=1) as response:
                        assert response.status==200
                    break
                except OSError:
                    pass
            time.sleep(.2)
        else:
            raise AssertionError(("No GUI/API",gui.poll(),api.poll()))
        time.sleep(1)
        pin = secrets.token_hex(16)
        (work/(pin+".known_hosts")).write_text("wbsm-"+pin+" "+(work/"host.pub").read_text())
        profile = dict(host="127.0.0.1",machine=info["host"],port=info["ports"][0],pin=pin,
                       account=info["account"],identity=str(work/"client"),instance=store.instance)
        args = SimpleNamespace(target="qa",wbsm_screenshot=work/"main.png",api_port=port,timeout=135)
        with patch.object(remote_cli,"_profile_path",return_value=work/"qa.json"), \
                patch.object(remote_cli,"_tool",return_value=str(ssh/"ssh.exe")), \
                patch.dict(os.environ,dict(wire.client_env(),WBSM_API_KEY_QA=PUBLIC_DEFAULT_KEY),clear=True):
            health = remote_cli._desktop_health(args,profile)
            if no_listener:
                assert health["gui"] == "reporting" and health["listenerState"] == "off", health
                assert health["windowGrant"] == "not-configured", health
                assert health["lastCapture"] == "none" and health["worker"] == "idle", health
                try:
                    remote_cli._window_api(args,profile,"resume")
                except ConnectionError as exc:
                    assert "No response" in str(exc), str(exc)
                else:
                    raise AssertionError("Resume must not create an enrollment")
                assert not store.file.exists() and not store.database.exists()
                assert not args.wbsm_screenshot.exists()
                print("SSH + local API reported listener off and grant not configured. No enrollment or capture.")
                return
            assert health["listenerState"] == "ready" and health["windowGrant"] == "saved", health
            readiness = remote_cli._cua_status(args,profile)
            assert readiness == dict(mainWindow="ready", applicationShare="off",
                                     captureReady=True, apiVerified=False), readiness
            print("SSH window ready, no application share. Preflight issued no capture.")
            pause = remote_cli._window_api(args,profile,"pause")
            assert pause["state"] == "paused" and pause["changed"], pause
            assert remote_cli._cua_status(args,profile)["mainWindow"] == "paused"
            try:
                remote_cli._wbsm_screenshot(args,profile)
            except ConnectionError as exc:
                assert "paused" in str(exc),str(exc)
                assert not args.wbsm_screenshot.exists()
            else:
                raise AssertionError("Paused scope was accepted")
            assert remote_cli._desktop_health(args,profile)["windowGrant"] == "paused"
            resume = remote_cli._window_api(args,profile,"resume")
            assert resume["state"] == "enabled" and resume["changed"],resume
            assert remote_cli._cua_status(args,profile)["captureReady"]
            print("Paused over SSH + API, verified denial, resumed original grant.")
            receipt = remote_cli._wbsm_screenshot(args,profile)
            png = args.wbsm_screenshot.read_bytes()
            rt._check_png_frame({"content":[{"type":"image","data":base64.b64encode(png).decode()}]},2560,4096)
            with closing(sqlite3.connect(store.database)) as db:
                row=db.execute("SELECT action,state FROM receipts WHERE id=?",(receipt["operationId"],)).fetchone()
                assert row == (wire.SSH_WINDOW_CAPTURE,"succeeded"),row
            print("SSH + default API key, no management key, main window PNG",len(png),"bytes, receipt verified.")
            time.sleep(1.8)
            outcome = remote_cli._desktop_health(args,profile)
            assert outcome["lastCapture"] == ("native" if native else "cua"), outcome
            print("Live GUI heartbeat confirmed backend:", outcome["lastCapture"])
            store.save(dict(policy,sshWindowRevision=None))
            try:
                remote_cli._window_api(args,profile,"resume")
            except ConnectionError as exc:
                assert "not authorized SSH snapshots" in str(exc),str(exc)
            else:
                raise AssertionError("Revoked SSH grant was remotely re-enabled")
            args.wbsm_screenshot=work/"after-revocation.png"
            try:
                remote_cli._wbsm_screenshot(args,profile)
            except ConnectionError as exc:
                assert "not authorized SSH snapshots" in str(exc),str(exc)
                assert not args.wbsm_screenshot.exists()
            else:
                raise AssertionError("Revoked scope was accepted")
            print("Revoked grant denied.")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssh",type=Path)
    parser.add_argument("archive",type=Path,nargs="?")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--native", action="store_true")
    mode.add_argument("--no-listener", action="store_true",
                      help="Only test API diagnostics, without installing a driver or granting window access")
    args=parser.parse_args()
    if not args.no_listener and not args.archive:
        parser.error("archive is required for capture tests")
    check(args.ssh.resolve(),args.archive,args.native,args.no_listener)
