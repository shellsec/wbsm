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


def fixture_app(work, stack):
    """An ordinary Windows GUI with only non-sensitive, synthetic content."""
    import app_snapshots
    program = work / "InventoryDemo.exe"
    source = work / "InventoryDemo.cs"
    source.write_text("""
using System;
using System.Drawing;
using System.Windows.Forms;
class InventoryDemo {
    [System.Runtime.InteropServices.DllImport("user32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
    static extern IntPtr CreateWindowEx(int ex, string cls, string title, uint style, int x, int y,
        int w, int h, IntPtr owner, IntPtr menu, IntPtr instance, IntPtr data);
    static readonly Color[] Markers = { Color.Red, Color.Lime, Color.Blue, Color.Yellow };
    static bool Near(Color a, Color b) {
        return a.A >= 240 && Math.Abs(a.R-b.R) <= 12 && Math.Abs(a.G-b.G) <= 12 && Math.Abs(a.B-b.B) <= 12;
    }
    // Decode the actual delivered PNG with Windows GDI+, independently of the driver.
    static int Verify(string file) {
        using (Bitmap image = new Bitmap(file)) {
            int[] hits = new int[4];
            int other = 0;
            for (int y=0; y<image.Height; y+=2)
                for (int x=0; x<image.Width; x+=2) {
                    Color pixel = image.GetPixel(x,y);
                    int corner = (y < image.Height/2 ? 0 : 2) + (x < image.Width/2 ? 0 : 1);
                    if (Near(pixel, Markers[corner])) hits[corner]++;
                    if (Near(pixel, Color.Magenta)) other++;
                }
            Console.WriteLine("Frame {0}x{1}, TL/TR/BL/BR samples [{2}], occluder samples {3}",
                              image.Width, image.Height, String.Join(",", hits), other);
            return Array.TrueForAll(hits, n => n >= 40) && other == 0 ? 0 : 1;
        }
    }
    [STAThread] static int Main(string[] args) {
        if (args.Length == 2 && args[0] == "verify") return Verify(args[1]);
        bool other = args.Length != 0 && args[0] == "other";
        Form form = new Form { Text=other ? "Other Sample" : "Inventory Demo",
            StartPosition=FormStartPosition.CenterScreen, ClientSize=new Size(640,410) };
        if (args.Length != 0 && args[0] == "helper") {
            // WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE. This helper has no pixels or title.
            var helper = CreateWindowEx(0x08000080, "STATIC", "", 0x90000000, 0, 0, 0, 0,
                IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero);
            if (helper == IntPtr.Zero) throw new Exception("No helper");
        }
        form.BackColor = other ? Color.Magenta : Color.AliceBlue;
        form.Paint += (s,e) => {
            if (other) return;
            for (int i=0; i<4; i++)
                using (SolidBrush marker = new SolidBrush(Markers[i]))
                    e.Graphics.FillRectangle(marker, i%2 == 0 ? 6 : form.ClientSize.Width-34,
                                             i<2 ? 6 : form.ClientSize.Height-34, 28, 28);
            e.Graphics.DrawString("Sample inventory", new Font("Arial",20), Brushes.Navy,32,32);
            for(int i=0;i<6;i++) e.Graphics.FillRectangle(Brushes.Teal, 38+i*92, 135+20*i,70,180-20*i);
        };
        Application.Run(form);
        return 0;
    }
}
""",encoding="utf8")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler),"/nologo","/target:winexe","/out:"+str(program),str(source)],check=True)
    def launch(*, duplicate=False, helper=False, other=False):
        process = subprocess.Popen([str(program)] + (["helper"] if helper else ["other"] if other else []))
        stack.callback(stop,process)
        for _ in range(45):
            time.sleep(.2)
            if duplicate:
                if process.pid in cs.session_apps():
                    assert all(Path(e[2]) != program for e in app_snapshots.candidates())
                    return process,None
                continue
            if helper and process.pid in cs.session_apps():
                frames = app_snapshots._windows().get(process.pid, [])
                assert len(frames) == 2, len(frames)
                rows = [e for e in app_snapshots.candidates() if e[0].pid == process.pid]
                assert len(rows) == 1, f"One ordinary app plus empty helper: {len(rows)} candidates"
                return process, rows[0]
            for candidate in app_snapshots.candidates():
                if candidate[0].pid == process.pid and Path(candidate[2]) == program:
                    return process,candidate
        raise AssertionError("No eligible test window on current desktop")
    return launch


def check(ssh, archive=None, native=False, no_listener=False, apps=False, paint=False):
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp, ExitStack() as stack:
        work = Path(tmp).resolve()
        local = work / "profile"
        app = work / "WBSM GUI"
        app.mkdir()
        local.mkdir()
        for src in ROOT.glob("*.py"):
            shutil.copyfile(src, app / src.name)
        runtime = local / "WindowsBatchScriptManager" / "Cua"
        if not no_listener:
            rt.install(runtime, lambda *_: None, offline=archive.resolve())
        # A separate sshd runs as the test user on 127.0.0.1. Only the disposable
        # GUI receives its fixture account instead of the machine's registry identity.
        info = stack.enter_context(smoke_management.loopback(work, ssh))
        store = Enrollment(app, local)
        if not no_listener:
            policy = dict(account=info["account"], sid=cs.identity()[0], sshWindowRevision=cs.grant_revision(),
                          forwarding=[], ports=[], directories=[], wbsmWindow=False)
            if apps:
                import app_snapshots
                launch = fixture_app(work,stack)
                target, candidate = launch(helper=True)
                handle = cs.w.HWND(candidate[1])
                cs.user.ShowWindow(handle, 6)  # SW_MINIMIZE our own disposable fixture
                assert cs.user.IsIconic(handle)
                assert target.pid not in cs.session_apps()
                rows = [e for e in app_snapshots.candidates() if e[0].pid == target.pid]
                assert len(rows) == 1, "Minimized ordinary window missing from picker"
                entry = app_snapshots.enroll(rows[0],cs.grant_revision())
                try:
                    app_snapshots.resolve(entry)
                except RuntimeError as exc:
                    assert str(exc) == "minimized", exc
                else:
                    raise AssertionError("Minimized window should not be capturable")
                print("Approved minimized test app locally. Capture remains unavailable until restored.")
                policy["appSnapshots"] = [entry]
                grant = entry["id"]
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
        if paint:
            setup = ("import management_actions\n"
                     "management_actions._legacy_window_renderer = lambda: True\n" + setup)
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
            # The Tk heartbeat is asynchronous. Wait for the published backend
            # rather than sampling one refresh interval after the receipt.
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if read_heartbeat(app).get("lastCapture") in ("native", "cua", "self-render"):
                    break
                time.sleep(.2)
            outcome = remote_cli._desktop_health(args,profile)
            assert outcome["lastCapture"] == ("self-render" if paint else "native" if native else "cua"), outcome
            print("Live GUI heartbeat confirmed backend:", outcome["lastCapture"])
            if apps:
                # The temporary SSH server and GUI deliberately run as the
                # same Windows user here. Even the desktop owner cannot approve
                # their own deployment account in this arrangement.
                import approve_app
                pending = remote_cli._window_api(args, profile, "request", "sample.exe")
                assert pending["state"] == "pending", pending
                try:
                    approve_app._exchange("qa", profile, "wbsm-owner-review-v1:" + pending["requestId"])
                except approve_app.ApprovalError as exc:
                    assert str(exc) == approve_app._ERRORS["denied"], exc
                else:
                    raise AssertionError("Deployment login could review its own application request")
                print("HTTP request queued via SSH, same-SID self-approval denied.")
                def status():
                    reply = remote_cli._window_api(args,profile,"list","-")
                    assert len(reply["applications"]) == 1,reply
                    row = reply["applications"][0]
                    assert row["app"] == "InventoryDemo.exe" and row["grant"] == grant
                    return row["state"]
                assert status()=="minimized"
                cs.user.ShowWindow(handle, 9)  # SW_RESTORE
                assert status()=="ready"
                args.wbsm_screenshot=work/"approved.png"
                assert remote_cli._window_api(args,profile,"pause",grant)["changed"]
                stop(gui)
                gui = subprocess.Popen([sys.executable, "-c", setup], **options)
                stack.callback(stop, gui)
                deadline = time.monotonic() + 30
                while True:
                    health = read_heartbeat(app)
                    if health.get("listenerState") == "ready" and health.get("gui") == "reporting":
                        break
                    assert gui.poll() is None and time.monotonic() < deadline, ("GUI restart", gui.poll(), health)
                    time.sleep(.2)
                assert status()=="paused"
                try:
                    remote_cli._wbsm_screenshot(args,profile,grant)
                except ConnectionError as exc:
                    assert "paused" in str(exc)
                else:
                    raise AssertionError("Paused app accepted")
                assert remote_cli._window_api(args,profile,"resume",grant)["changed"]
                stop(target)
                assert status()=="not-open"
                target,_ = launch(helper=True)
                duplicate,_ = launch(duplicate=True)
                assert status()=="multiple-windows"
                stop(duplicate)
                assert status()=="ready"
                second, other = launch(other=True)
                assert other[4] == "Other Sample"
                assert not app_snapshots.matches_entry(entry, other)
                assert app_snapshots.resolve(entry)[0].pid == target.pid
                try:
                    app_snapshots.resolve(dict(entry, exactWindow=False))
                except RuntimeError as exc:
                    assert str(exc) == "multiple-windows"
                else:
                    raise AssertionError("Legacy single-window grant was expanded")
                assert status()=="ready"
                print("App list, pause, resume, restart, missing and duplicate windows OK")
                # The GUI and controller are distinct processes. Hold the same reader
                # slot as an active share without granting any extra window or input.
                with rt._runtime_lock(runtime, usage="share"):
                    try:
                        shot = remote_cli._wbsm_screenshot(args,profile,grant)
                    except Exception:
                        print("Application capture failed under share lock. GUI/target/other exit codes:",
                              gui.poll(), target.poll(), second.poll(), "heartbeat:", read_heartbeat(app), flush=True)
                        raise
                data = args.wbsm_screenshot.read_bytes()
                assert shot["target"] == "app-"+grant and data != png
                rt._check_png_frame({"content":[{"type":"image","data":base64.b64encode(data).decode()}]},2560,4096)
                assert target.poll() is None and second.poll() is None
                verify = subprocess.run([str(work/"InventoryDemo.exe"), "verify", str(args.wbsm_screenshot)],
                                        capture_output=True, timeout=15, text=True)
                print(verify.stdout.strip(), flush=True)
                assert verify.returncode == 0, ("Wrong app or incomplete window", verify.returncode, verify.stderr[:300])
                with closing(sqlite3.connect(store.database)) as db:
                    row=db.execute("SELECT action,state FROM receipts WHERE id=?",(shot["operationId"],)).fetchone()
                    assert row == (wire.APP_CAPTURE,"succeeded"),row
                print("Application PNG over SSH + API during share lock:",len(data),
                      "bytes, four corners verified, no overlay pixels, receipt verified.")
                store.save(dict(policy,appSnapshots=[]))
                args.wbsm_screenshot=work/"revoked.png"
                try:
                    remote_cli._wbsm_screenshot(args,profile,grant)
                except ConnectionError:
                    assert not args.wbsm_screenshot.exists()
                else:
                    raise AssertionError("Removed grant accepted")
                print("Local app revocation enforced.")
            store.save(dict(policy,sshWindowRevision=None,appSnapshots=[]))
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
    mode.add_argument("--apps",action="store_true")
    mode.add_argument("--native", action="store_true")
    mode.add_argument("--paint", action="store_true")
    mode.add_argument("--no-listener", action="store_true",
                      help="Only test API diagnostics, without installing a driver or granting window access")
    args=parser.parse_args()
    if not args.no_listener and not args.archive:
        parser.error("archive is required for capture tests")
    check(args.ssh.resolve(),args.archive,args.native,args.no_listener,args.apps,args.paint)
