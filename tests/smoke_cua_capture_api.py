"""Packaged Cua diagnostic over HTTP and MCP on a disposable loopback API.

Run on an unlocked enrolled Windows desktop with paths to wbsm.exe and the
pinned Cua ZIP. No change to the actual installation or user applications.
"""
import argparse
import base64
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cua_runtime
import cua_session
import remote_access
from version import __version__


@contextmanager
def concurrent_share(binary, root, runtime):
    """Keep a real share open against the same installation as the API worker."""
    import smoke_cua
    package = CArchiveReader(str(binary))
    helper = package.extract("cua-host\\WBSM.CuaHost.exe")
    digest = hashlib.sha256(helper).hexdigest()
    assert digest in package.open_embedded_archive("PYZ.pyz").extract("_wbsm_cua_host").co_consts
    (root / "cua-host").mkdir()
    (root / "cua-host" / "WBSM.CuaHost.exe").write_bytes(helper)
    account = cua_session.psutil.Process().username().split("\\")[-1]
    assert cua_session.account_sid(account) == cua_session.identity()[0]
    with patch.object(cua_runtime, "home", return_value=runtime), \
            patch.object(sys, "_MEIPASS", str(root), create=True), \
            patch.dict(sys.modules, {"_wbsm_cua_host":SimpleNamespace(SHA256=digest)}):
        share = cua_session.Share(account, lambda a: a == account, apps={}, test_window=True)
        share.start()
        try:
            deadline = time.monotonic() + 155
            while share.state != "waiting":
                assert time.monotonic() < deadline and not share.error, (share.state, share.error)
                time.sleep(.1)
            assert share.capture_verified and share.view_only and share.valid()
            print("Real read-only Cua share active", flush=True)
            original = share.process
            yield
            assert share.state == "waiting" and share.process == original and share.valid()
            smoke_cua.check_sample(share)
        finally:
            share.close()
            deadline = time.monotonic() + 15
            while share.state != "ended" and time.monotonic() < deadline:
                time.sleep(.1)
            assert share.state == "ended"


def check(binary, archive, output=None, *, active_share=False):
    assert cua_session.desktop_open(), "Run on an unlocked desktop."
    assert remote_access._load_connection_info(identity_only=True).get("enabled") is True
    with tempfile.TemporaryDirectory(dir=ROOT / "build", prefix="WBSM API capture ") as work:
        root = Path(work).resolve()
        local = root / "Local"
        local.mkdir()
        archive = archive.resolve(strict=True)
        runtime = local / "WindowsBatchScriptManager" / "Cua"
        cua_runtime.install(runtime, lambda *a: None, offline=archive)
        assert cua_runtime.installed(runtime)
        exe = root / "wbsm.exe"
        shutil.copyfile(binary, exe)
        api = root / "WindowsBatchScriptManager_api_server.py"
        api.write_bytes(CArchiveReader(str(exe)).extract(api.name))
        key = "change-me-in-production"
        (root / "api_config.json").write_text(json.dumps({"auth": {
            "key": key, "enabled": True, "default_key_confirmed": True}}), encoding="utf-8")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        http = build_opener(ProxyHandler({}))
        env = dict(os.environ, API_KEY=key, LOCALAPPDATA=str(local), PYINSTALLER_RESET_ENVIRONMENT="1",
                   PYTHONUTF8="1")
        server = subprocess.Popen([sys.executable, str(api), "--host", "127.0.0.1", "--port", str(port)],
                                  cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  creationflags=subprocess.CREATE_NO_WINDOW)

        def send(path, payload, token=key):
            req = Request(base + path, data=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json", "X-API-Key": token})
            try:
                return http.open(req, timeout=200)
            except HTTPError as exc:
                return exc

        stack = ExitStack()
        try:
            deadline = time.monotonic() + 25
            while True:
                try:
                    with http.open(base + "/health", timeout=1) as reply:
                        assert json.load(reply)["version"] == __version__
                    break
                except OSError:
                    if time.monotonic() > deadline or server.poll() is not None:
                        raise
                    time.sleep(.15)
            if active_share:
                stack.enter_context(concurrent_share(exe, root, runtime))
            path = "/remote-access/desktop/test"
            for key_value, payload, status in (("wrong", {}, 401), (key, {"pid": 1}, 400)):
                with send(path, payload, key_value) as reply:
                    assert reply.status == status, reply.status
            with send(path, {}) as reply:
                assert reply.status == 200, (reply.status, reply.read(550))
                assert reply.headers["X-WBSM-Capture-Target"] == "wbsm-test-window"
                assert reply.headers["Cache-Control"] == "no-store"
                assert reply.headers.get_content_type() == "image/png"
                body = reply.read()
            cua_runtime.check_test_frame({"content":[{"type":"image", "data":base64.b64encode(body).decode()}]})
            if output:
                output.write_bytes(body)
            print("HTTP confirmed default, authenticated fixed test PNG", len(body), flush=True)
            with send("/mcp", {"jsonrpc":"2.0", "id":2, "method":"tools/call",
                               "params":{"name":"test_cua_capture","arguments":{}}}) as reply:
                assert reply.status == 200
                result = json.load(reply)["result"]
            assert result.get("isError") is False, str(result)[:180]
            data = cua_runtime.check_test_frame(result)
            print("MCP verified image", len(base64.b64decode(data)), flush=True)
        finally:
            server.terminate()
            server.wait(8)
            stack.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--active-share", action="store_true")
    args = parser.parse_args()
    check(args.binary, args.archive, args.save, active_share=args.active_share)
