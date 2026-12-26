"""Real GUI+HTTP+Cua on isolated unattended WBSM instances. No user tasks or grants changed."""
import argparse
import base64
from contextlib import closing, ExitStack
import ctypes as c
from ctypes import wintypes as w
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
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

import psutil
from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cua_runtime as rt
import cua_session as cs
import management_client as wire
from management_service import Enrollment
import remote_access as ra
import remote_cli
from version import __version__
from WindowsBatchScriptManager_api_server import PUBLIC_DEFAULT_KEY, _WINDOW_ROUTE


def _stop(gui, server, exe):
    if server is not None and server.poll() is None:
        server.terminate()
        server.wait(10)
    # Only our copy inside TemporaryDirectory, including its one-file child.
    victims = []
    for process in psutil.process_iter(["exe"]):
        try:
            if process.info["exe"] and Path(process.exe()) == exe:
                victims.append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    for process in reversed(victims):
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(victims, timeout=8)
    gui.wait(10)


def _window(exe):
    user = cs.user
    pids = {p.pid for p in psutil.process_iter(["exe"]) if p.info["exe"] and Path(p.info["exe"]) == exe}
    matches = []

    @c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(hwnd, _):
        pid = w.DWORD()
        user.GetWindowThreadProcessId(w.HWND(hwnd), c.byref(pid))
        if pid.value in pids and user.IsWindowVisible(w.HWND(hwnd)):
            title = c.create_unicode_buffer(1024)
            user.GetWindowTextW(w.HWND(hwnd), title, len(title))
            if "WBSM" in title.value and __version__ in title.value:
                matches.append(hwnd)
        return True
    cs.checked(user.EnumWindows(visit, 0))
    return matches[0] if len(matches) == 1 else None


def launch(stack, folder, data, binary, account, enabled):
    folder.mkdir()
    exe = folder / "wbsm.exe"
    shutil.copyfile(binary, exe)
    api = folder / "WindowsBatchScriptManager_api_server.py"
    api.write_bytes(CArchiveReader(str(exe)).extract(api.name))
    tasks = []
    for i, name in enumerate(("Check reports", "Archive", "Dashboard"), 1):
        dummy = folder / ("job-%d.py" % i)
        dummy.write_text('raise RuntimeError("These are display-only tasks.")\n')
        tasks.append(dict(id=i, name=f"{folder.name} - {name}", path=str(dummy),
                          script_type="python", work_dir=str(folder), interpreter=sys.executable))
    (folder / "WindowsBatchScriptManager_scripts.json").write_text(json.dumps(tasks))
    (folder / "app_config.json").write_text('{"start_minimized":false}')
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (folder / "api_config.json").write_text(json.dumps(dict(
        auth=dict(enabled=True, key=PUBLIC_DEFAULT_KEY, default_key_confirmed=True),
        access_scope="local", launch_on_app_start=False, port=port)))
    store = Enrollment(folder, data)
    policy = dict(account=account, sid=cs.account_sid(account), forwarding=[], ports=[], directories=[])
    if enabled:
        policy["wbsmWindow"] = True
    key = store.save(policy)["key"]
    env = dict(os.environ, LOCALAPPDATA=str(data), PYINSTALLER_RESET_ENVIRONMENT="1",
               PYTHONUTF8="1", API_KEY=PUBLIC_DEFAULT_KEY)
    options = dict(cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    gui = subprocess.Popen([str(exe)], **options)
    server = None
    stack.callback(lambda: _stop(gui, server, exe))
    server = subprocess.Popen([sys.executable, str(api), "--port", str(port), "--host", "127.0.0.1"], **options)
    http = build_opener(ProxyHandler({}))
    base = "http://127.0.0.1:%d" % port

    def call(expected, secret=key, *, route=_WINDOW_ROUTE, method="POST", body=None):
        headers = {"X-API-Key": PUBLIC_DEFAULT_KEY, "Content-Type": "application/json"}
        if secret:
            headers["X-WBSM-Management-Key"] = secret
        request = Request(base + route, headers=headers, method=method,
                          data=None if body is None else json.dumps(body).encode())
        start = time.monotonic()
        try:
            response = http.open(request, timeout=125)
        except HTTPError as err:
            response = err
        with response:
            raw = response.read()
            print(folder.name, route, response.status, len(raw), "bytes", round(time.monotonic()-start, 2),
                  "s", flush=True)
            assert response.status == expected, (response.status, raw[:220] if raw.startswith(b"{") else "image")
            if response.headers.get_content_type() == "image/png":
                assert response.headers["Cache-Control"] == "no-store"
                assert response.headers["X-WBSM-Capture-Target"] == "wbsm-main-window"
                ident = response.headers["X-WBSM-Operation-Id"]
                assert wire.IDENT.fullmatch(ident)
                rt._check_png_frame({"content": [{"type":"image", "data":base64.b64encode(raw).decode()}]},
                                    2560, 4096)
                return ident, raw
            return json.loads(raw)

    deadline = time.monotonic() + 34
    while time.monotonic() < deadline and gui.poll() is None and server.poll() is None:
        if store.database.exists() and _window(exe):
            try:
                with http.open(base + "/health", timeout=2) as reply:
                    assert json.load(reply)["version"] == __version__
                break
            except OSError:
                pass
        time.sleep(.2)
    else:
        raise AssertionError(("API or GUI unavailable", gui.poll(), server.poll(), store.database.exists(), _window(exe)))
    time.sleep(.8)
    heartbeat = call(200, secret=None, route="/remote-access/desktop/readiness", method="GET")
    assert heartbeat["instance"] == store.instance and heartbeat["listenerState"] == "ready", heartbeat
    assert heartbeat["windowGrant"] == "not-granted", heartbeat
    status = call(200, route="/remote-access/status", method="GET")
    assert status["instance"] == store.instance
    assert status["desktop"]["wbsmWindowGranted"] is enabled
    assert (status["postPaths"].get(wire.WINDOW_CAPTURE) == _WINDOW_ROUTE) is enabled
    return call, key, store, exe, port


def _through_ssh(work, ssh, key, store, port):
    from types import SimpleNamespace
    import smoke_management
    folder = work / "transport"
    folder.mkdir()
    with smoke_management.loopback(folder, ssh.resolve()) as info:
        pin = secrets.token_hex(16)
        (folder / (pin+".known_hosts")).write_text(
            "wbsm-" + pin + " " + (folder / "host.pub").read_text())
        profile = dict(machine=info["host"], host="127.0.0.1", port=info["ports"][0],
                       account=info["account"], identity=str(folder/"client"), pin=pin, instance=store.instance)
        dest = work / "ssh-result.png"
        args = SimpleNamespace(target="qa",wbsm_screenshot=dest,api_port=port, timeout=135)
        with patch.object(remote_cli, "_profile_path",return_value=folder/"qa.json"), \
                patch.object(remote_cli, "_tool",return_value=str(ssh.resolve()/"ssh.exe")), \
                patch.dict(os.environ, WBSM_MANAGEMENT_KEY_QA=key, WBSM_API_KEY_QA=PUBLIC_DEFAULT_KEY):
            result = remote_cli._wbsm_screenshot(args, profile)
        assert result["target"] == "wbsm-main-window"
        rt._check_png_frame({"content":[{"type":"image","data":base64.b64encode(dest.read_bytes()).decode()}]},
                            2560,4096)
        print("Pinned loopback OpenSSH → API → real GUI window → controller PNG",dest.stat().st_size,flush=True)


def check(binary, archive, save=None, ssh=None):
    assert cs.desktop_open()
    info = ra._load_connection_info(identity_only=True)
    assert info.get("enabled") is True
    with tempfile.TemporaryDirectory(dir=ROOT / "build", prefix="Window QA ") as tmp, ExitStack() as stack:
        work = Path(tmp).resolve()
        local = work / "profile"
        local.mkdir()
        rt.install(local / "WindowsBatchScriptManager" / "Cua", lambda *_: None, offline=archive.resolve())
        start = lambda label, allow: launch(stack, work / label, local, binary.resolve(), info["account"], allow)
        take, key, store, exe, port = start("Instance-A", True)
        other, key_b, store_b, _, _ = start("Instance-B", False)
        take(403, None)
        take(403, key_b)
        take(403, key[:-1] + ("x" if key[-1] != "x" else "y"))
        take(400, body={"pid": os.getpid()})
        take(400, route=_WINDOW_ROUTE + "?window=1")
        take(400, route="/remote-access/operations", body={"action":wire.WINDOW_CAPTURE})
        other(403)
        ident, frame = take(200)
        if save:
            save.write_bytes(frame)
        assert len(frame) > wire.WINDOW_PART_SIZE
        info = take(200, route="/remote-access/operations/" + ident, method="GET")
        assert info["state"] == "succeeded" and info["result"] == {"target":"wbsm-main-window", "mimeType":"image/png"}
        with closing(sqlite3.connect(store.database)) as db:
            row = db.execute("SELECT action,state FROM receipts WHERE id=?", (ident,)).fetchone()
            assert row == (wire.WINDOW_CAPTURE, "succeeded")
        assert b"iVBORw0K" not in store.database.read_bytes()
        hwnd = w.HWND(_window(exe))
        assert hwnd.value
        cs.user.ShowWindowAsync(hwnd, 6)
        time.sleep(.5)
        try:
            assert take(409)["detail"] == "wbsm-window-not-visible"
        finally:
            cs.user.ShowWindowAsync(hwnd, 9)
        time.sleep(.6)
        assert take(200, body={})[0] != ident
        if ssh:
            _through_ssh(work, ssh, key, store, port)
        # The same key cannot capture after an explicit scope change in another instance.
        assert store.save(dict(store.read(), wbsmWindow=False))["key"] == key
        take(403)
        store_b.clear()
        other(403)
        print("OK: real PNG, isolated instances, no consent, wrong credentials, no overrides, audit, minimized, repeat, revoke")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--ssh", type=Path, help="Isolated loopback OpenSSH binary folder")
    options = parser.parse_args()
    check(options.binary, options.archive, options.save,options.ssh)
