"""Packaged Cua diagnostic over HTTP and MCP on a disposable loopback API.

Run on an unlocked enrolled Windows desktop with paths to wbsm.exe and the
pinned Cua ZIP. No change to the actual installation or user applications.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cua_runtime
import cua_session
import remote_access
from version import __version__


def check(binary, archive, output=None):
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    check(args.binary, args.archive, args.save)
