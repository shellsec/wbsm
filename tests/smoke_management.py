"""Real, ephemeral loopback SSH/SFTP + signed WBSM management. No system service changes."""
import argparse
from contextlib import ExitStack, contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cua_session
from management_service import Enrollment, Service
from management_actions import Operations
from management_client import call
import remote_access as ra
import remote_cli
import browser_runtime


@contextmanager
def loopback(path, ssh, *, controller=None):
    account = psutil.Process().username().split("\\")[-1].lower()
    for name in ("host", "client"):
        sp.run([ssh / "ssh-keygen.exe", "-q", "-t", "ed25519", "-N", "", "-f", path / name], check=True)
    key = sp.check_output([ssh / "ssh-keygen.exe", "-lf", path / "host.pub"]).decode().strip()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (path / "sshd_config").write_text(f"""ListenAddress 127.0.0.1
Port {port}
HostKey "{path.as_posix()}/host"
AuthorizedKeysFile "{path.as_posix()}/client.pub"
PidFile "{path.as_posix()}/pid"
AllowUsers {account}
PasswordAuthentication no
AuthenticationMethods publickey
DisableForwarding yes
PermitTTY no
Subsystem sftp "{ssh.as_posix()}/sftp-server.exe"
""", encoding="utf-8")
    def start():
        return sp.Popen([ssh / "sshd.exe", "-D", "-e", "-f", path / "sshd_config"],
                        stderr=sp.PIPE, creationflags=sp.CREATE_NO_WINDOW)

    def stop():
        if host.poll() is None:
            host.terminate()
        host.wait(timeout=5)
        host.stderr.close()

    def restart(action):
        nonlocal host
        assert action == "service-restart"
        stop()
        host = start()
        return {"serviceStatus":"Running"}

    host = start()
    if controller is not None:
        controller.pid = lambda:host.pid
        controller.status = lambda:"running" if host.poll() is None else "stopped"
        controller.restart = restart
    try:
        time.sleep(.7)
        assert host.poll() is None, host.stderr.read()[-400:]
        yield dict(account=account, enabled=True, host=os.environ["COMPUTERNAME"], ports=[port],
                   hostKeyFingerprints=[key], sshCommands=[f"ssh -p {port} -l {account} 127.0.0.1"])
    finally:
        stop()


def test_browser(ssh, path, home, env, package, run):
    """Use the test SSH account for verification without editing real authorized_keys."""
    profile = json.loads((home / ".wbsm/hosts/test.json").read_text())
    folder = path / "runtime-sources/npm/node_modules/playwright-core"
    shutil.copytree(package, folder)
    assert browser_runtime._package_digest(folder).hex() == browser_runtime.WINDOWS_X64["artifacts"][1]["componentDigest"]
    picture = path / "result.png"

    def node(runtime, executable, script, *extra):
        invocation = "& " + " ".join(ra._literal(p) for p in
            (runtime / browser_runtime.NODE, script, runtime, executable, *extra))
        command = remote_cli.command_arguments("test", invocation, profile=profile)
        result = sp.run(command, capture_output=True, timeout=50, env=remote_cli._client_env())
        assert result.returncode == 0, (result.returncode, result.stderr[-400:])

    def verify(runtime, executable, account):
        assert account == profile["account"]
        probe = runtime / "browser_probe.cjs"
        shutil.copyfile(ROOT / probe.name, probe)
        node(runtime, executable, probe)

    with patch.dict(os.environ, dict(env, APPDATA=str(path / "runtime-sources"))), \
            patch.object(ra, "_probe_browser", side_effect=verify), \
            patch.object(ctypes.windll.shell32, "IsUserAnAdmin", return_value=True):
        reply = run("--manage", "browser.install")
        assert reply["result"]["status"] == "ready"
        assert run("--manage", "browser.verify")["result"]["status"] == "ready"
        browser = reply["result"]
        node(Path(browser["playwrightModule"]).parent.parent, Path(browser["browserExecutable"]),
             ROOT / "tests/browser_automation_smoke.cjs", picture)
        sftp = [ssh / "sftp.exe", "-b", "-", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                *remote_cli._endpoint("test", profile, True)]
        result = sp.run(sftp, cwd=home, timeout=20, capture_output=True, env=remote_cli._client_env(),
                        input=f'get "{picture.as_posix()}" received.png\n'.encode())
        assert result.returncode == 0, result.stderr[-300:]
        image = (home / "received.png").read_bytes()
        assert image[:8] == b"\x89PNG\r\n\x1a\n" and hashlib.sha256(image).digest() == hashlib.sha256(picture.read_bytes()).digest()
        assert run("--manage", "browser.stop")["result"]["status"] == "stopped"
        assert run("--manage", "browser.stop")["result"]["status"] == "stopped"
        assert run("--manage", "browser.start")["result"]["status"] == "ready"
        print("Reused verified components, actual SSH headless navigation, input, click, SFTP PNG and pause/continue passed.", len(image))


def check(ssh, cua_zip=None, playwright=None):
    with ExitStack() as stack:
        tmp = stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "build"))
        path = Path(tmp).resolve()
        info = stack.enter_context(loopback(path, ssh))
        enrollment = Enrollment(path, path)
        settings = enrollment.save({"account": info["account"], "sid": cua_session.identity()[0]})
        assert settings == enrollment.read() and settings["key"].encode() not in enrollment.file.read_bytes()
        info["remoteManagement"] = {"instance": enrollment.instance}
        stack.enter_context(patch.object(ra, "_load_connection_info", return_value=info))
        stack.enter_context(patch.object(ra, "_browser_root", return_value=path / "browser"))
        stack.enter_context(patch.object(ra, "_service_status", return_value="Running"))
        core = SimpleNamespace(CONFIG_PATH=path / "tasks.json",
                               read_api_server_launch_settings=lambda: {"port": 8765, "auth_enabled": False})
        operations = Operations(core, settings)
        server = Service(settings, enrollment.database, operations)
        stack.callback(server.close)
        server.start()
        assert server.ready.wait(4) and not server.fault, server.fault
        home = path / "profile with space"
        home.mkdir()
        env = dict(os.environ, USERPROFILE=str(home), HOME=str(home), WBSM_MANAGEMENT_KEY_TEST=settings["key"],
                   PATH=str(ssh) + os.pathsep + os.environ["PATH"])

        def run(*args, body=None, fails=False):
            result = sp.run([sys.executable, ROOT / "remote_cli.py", "test", *args], env=env, timeout=105,
                            capture_output=True, input=json.dumps(body).encode() if body else b"")
            assert settings["key"].encode() not in result.stdout + result.stderr
            assert (result.returncode != 0) == fails, (args, result.stderr[-500:], result.stdout[:300])
            return json.loads(result.stdout) if result.stdout else {}

        enroll = ("--enroll", "-", "--identity", str(path / "client"))
        result = run(*enroll, body=info)
        assert result["ssh"] == result["sftp"] == "verified"
        run(*enroll, body=dict(info, hostKeyFingerprints=["SHA256:" + "A" * 43]), fails=True)
        assert run("--verify")["ssh"] == "verified"
        print("Host pin, SSH hostname, SFTP pwd, wrong fingerprint rejection and alias preservation passed.")
        assert run("--manage", "status")["account"] == info["account"]
        request = secrets.token_hex(16)
        result = run("--manage", "browser.info", "--request-id", request)
        assert result["state"] == "succeeded" and result["result"]["status"] == "not-ready", result
        assert run("--manage", "browser.info", "--request-id", request) == result
        assert run("--manage", "ssh.forwarding", "--data", '{"enabled":true}', fails=True)["status"] == 403
        assert len(run("--manage", "history")["operations"]) == 2
        print("Signed management over SSH with forwarding and API off, deduplication, scope checks and audit passed.")
        if playwright:
            test_browser(ssh, path, home, env, playwright, run)
        if cua_zip:
            import smoke_cua
            original = cua_session.Share

            def remember(account, authorized, **options):
                session = original(account, authorized, **options)
                operations.share = lambda: session
                return session

            command = [sys.executable, str(ROOT / "remote_cli.py"), "test", "--desktop"]
            with patch.dict(os.environ, env), patch.object(cua_session, "Share", side_effect=remember), \
                    patch.object(cua_session, "client_args", return_value=command):
                smoke_cua.run(path / "desktop", cua_zip, control=True, direct=True)
            assert run("--desktop", fails=True) == {}
            print("Enrolled alias -> authorized Cua desktop -> reconnect -> stop passed.")
        server.close()
        restored = enrollment.read()
        server = Service(restored, enrollment.database, operations)
        stack.callback(server.close)
        server.start()
        assert server.ready.wait(4) and not server.fault, server.fault
        previous = run("--manage", "operation", "--request-id", request)
        assert previous["resultExpired"] and previous["state"] == "succeeded"
        assert call(settings["key"], "status")["account"] == info["account"]
        server.close()
        enrollment.clear()
        run("--manage", "status", fails=True)
        print("Restart retained authorization and receipts, disabling access rejected the old client.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("openssh", type=Path, help="Unpacked Microsoft OpenSSH directory")
    parser.add_argument("--cua-zip", type=Path)
    parser.add_argument("--playwright", type=Path, help="Local copy of the pinned playwright-core package")
    options = parser.parse_args()
    check(options.openssh.resolve(), options.cua_zip, options.playwright)
