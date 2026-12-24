"""Test remote forwarding and port recovery with disposable, loopback-only OpenSSH.

The existing PowerShell policy editor and sshd parser are real. A local stub replaces
the registry, Windows service controller and firewall. No host SSH settings change.
"""
import ctypes
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess as sp
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from smoke_management import (ROOT, Operations, Enrollment, Service, cua_session, ra,
                              remote_cli, loopback)


class Fixture(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(b"loopback WBSM fixture\n")


def test_network(ssh):
    with ExitStack() as stack:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "build"))).resolve()
        info = stack.enter_context(loopback(folder, ssh))
        api = stack.enter_context(socketserver.TCPServer(("127.0.0.1", 0), Fixture))
        threading.Thread(target=api.serve_forever, daemon=True).start()
        stack.callback(api.shutdown)
        destination = "127.0.0.1:" + str(api.server_address[1])
        account = info["account"]
        original = info["ports"][0]
        config = folder / "sshd_config"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        store = Enrollment(folder, folder)
        policy = store.save(dict(account=account, sid=cua_session.identity()[0],
                                 forwarding=[destination], ports=[port]))
        stack.enter_context(patch.object(ra, "_load_connection_info", return_value=info))
        stack.enter_context(patch.object(ra, "_browser_root", return_value=folder / "browser"))
        stack.enter_context(patch.object(ra, "_service_status", return_value="Running"))
        stack.enter_context(patch.object(ra, "_forward_status",
                                          side_effect=lambda data: data.get("forwarding", {"mode": "disabled"})))
        targets = []
        stack.enter_context(patch.object(ra, "_saved_targets", side_effect=lambda: list(targets)))
        stack.enter_context(patch.object(ctypes.windll.shell32, "IsUserAnAdmin", return_value=True))
        core = SimpleNamespace(CONFIG_PATH=folder / "tasks.json",
                               read_api_server_launch_settings=lambda: {"port": 8765, "auth_enabled": False})
        operations = Operations(core, policy)
        manager = Service(policy, store.database, operations)
        stack.callback(manager.close)
        manager.start()
        assert manager.ready.wait(3) and not manager.fault, manager.fault
        env = dict(os.environ, HOME=str(folder), USERPROFILE=str(folder),
                   WBSM_MANAGEMENT_KEY_TEST=policy["key"], PATH=str(ssh) + os.pathsep + os.environ["PATH"])

        def cli(*args, payload=None, fails=False):
            proc = sp.run([sys.executable, ROOT / "remote_cli.py", "test", *args], env=env, capture_output=True,
                          input=json.dumps(payload).encode(), timeout=75)
            assert bool(proc.returncode) == fails, (args, proc.stdout[:380], proc.stderr[:300])
            return json.loads(proc.stdout)

        cli("--enroll", "-", "--identity", str(folder / "client"), payload=info)
        # Switch to a second test listener. The original is isolated and kept available
        # only until our temporary managed configuration has been started.
        text = config.read_text().replace("DisableForwarding yes\n", "")
        text += ("# BEGIN WindowsBatchScriptManager remote access\nMatch User " + account +
                 "\n    DisableForwarding yes\n# END WindowsBatchScriptManager remote access\n")
        config.write_text(text)
        source = (ROOT / "remote_access.ps1").read_text("utf-8-sig")
        helpers = source[:source.index("\ntry {\n    $request = Read-WbsmJson")]
        script = folder / "policy.ps1"
        script.write_text(helpers + r"""
$sshData = $PSScriptRoot
$request = Read-WbsmJson ([IO.File]::ReadAllText($RequestPath)) 'test'
$bin = $request.bin
$script:saved = [pscustomobject]@{ConnectionInfo=$request.info;Forwarding=$request.saved}
$registry = 'fixture'
function Get-CimInstance { return [pscustomobject]@{State='Running';PathName=$bin} }
function Get-ItemProperty { return $script:saved }
function Set-ItemProperty($LiteralPath,$Name,$Value) { $script:saved.$Name=$Value }
function New-ItemProperty($LiteralPath,$Name,$PropertyType,[switch]$Force,$Value) { $script:saved.$Name=$Value }
function Save-ConnectionInfo($Info) { $script:saved.ConnectionInfo=($Info | ConvertTo-Json -Depth 5) }
function Get-Service { return @{Status='Running'} }
function Restart-Service { }
function Remove-ItemProperty { }
try { Write-Result (Set-WbsmForwarding $request $request.account) }
catch { Write-Result @{error=$_.Exception.Message} }
""", encoding="utf-8-sig")
        host = None

        def stop():
            if host:
                if host.poll() is None:
                    host.terminate()
                host.wait(timeout=5)

        stack.callback(stop)

        def restart():
            nonlocal host
            stop()
            assert "ListenAddress 127.0.0.1" in config.read_text()
            host = sp.Popen([ssh / "sshd.exe", "-D", "-e", "-f", config], stderr=sp.DEVNULL,
                            creationflags=sp.CREATE_NO_WINDOW)
            time.sleep(.5)
            assert host.poll() is None

        def apply(action, **args):
            if action == "port":
                assert args["port"] == port and args["previousPort"] == original
                config.write_text(config.read_text().replace(f"Port {original}\n", f"Port {port}\n"))
                restart()
                info["ports"] = [port]
                return dict(ports=[port])
            assert action == "forwarding"
            body = dict(args, action=action, bin=str(ssh / "sshd.exe"), account=account,
                        info=json.dumps(info), saved=json.dumps(dict(mode="approved", targets=targets, managed=True)))
            req, res = folder / "request.json", folder / "response.json"
            req.write_text(json.dumps(body))
            res.unlink(missing_ok=True)
            sp.run([ra._powershell_path(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-File", script, "-RequestPath", req, "-ResultPath", res], capture_output=True,
                   creationflags=sp.CREATE_NO_WINDOW, timeout=20, check=True)
            result = json.loads(res.read_text("utf-8-sig"))
            if result.get("error"):
                raise RuntimeError(result["error"])
            if args["enabled"]:
                targets[:] = args["targets"]
            info["forwarding"] = result["forwarding"]
            restart()
            return result

        stack.enter_context(patch.object(operations, "_configure", side_effect=apply))
        result = cli("--manage", "ssh.port", "--data", json.dumps({"previousPort": original, "port": port}))
        assert result["state"] == "succeeded" and result["aliasPortUpdated"], result
        profile = json.loads((folder / ".wbsm/hosts/test.json").read_text())
        assert profile["port"] == port
        print("SSH port changed in test instance. The pinned alias verified SSH and SFTP on its new port.", flush=True)

        def allowed():
            with patch.dict(os.environ, USERPROFILE=str(folder), HOME=str(folder)):
                command = [ssh / "ssh.exe", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                           "-W", destination, *remote_cli._endpoint("test", profile)]
                result = sp.run(command, input=b"", capture_output=True, timeout=15)
                return b"loopback WBSM fixture" in result.stdout

        assert not allowed()
        denied = cli("--manage", "ssh.forwarding", "--data",
                     '{"enabled":true,"targets":["localhost:1"]}', fails=True)
        assert denied["status"] == 403
        on = cli("--manage", "ssh.forwarding", "--data", '{"enabled":true}')
        assert on["state"] == "succeeded" and on["result"]["changed"] and allowed(), on
        again = cli("--manage", "ssh.forwarding", "--data", '{"enabled":true}')
        assert not again["result"]["changed"], again
        off = cli("--manage", "ssh.forwarding", "--data", '{"enabled":false}')
        assert off["state"] == "succeeded" and not allowed(), off
        assert cli("--verify")["sftp"] == "verified"
        print("Real loopback SSH forwarding denied -> enabled -> idempotent -> disabled. SFTP unaffected.")


if __name__ == "__main__":
    test_network(Path(sys.argv[1]).resolve(strict=True))
