"""Run PowerShell on an enrolled Windows host using an OpenSSH alias."""

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
import management_client as management


def _tool(name):
    binary = shutil.which(name)
    if not binary:
        raise FileNotFoundError("Install OpenSSH client tooling. Missing " + name)
    return str(Path(binary).resolve())


def _git_keyscan():
    """Look only in Git for Windows' system installation, never the current folder."""
    if os.name == "nt":
        for variable in ("ProgramW6432", "ProgramFiles"):
            base = Path(os.environ.get(variable, ""))
            exe = base / "Git/usr/bin/ssh-keyscan.exe"
            if exe.is_absolute() and exe.is_file():
                return str(exe.resolve())
    return None


def _scan_host_keys(host, port):
    def scan(binary):
        return subprocess.run([binary, "-T", "10", "-t", "ed25519,ecdsa,rsa", "-p", str(port), host],
                              timeout=35, capture_output=True, env=_client_env())

    try:
        primary = _tool("ssh-keyscan")
    except FileNotFoundError:
        fallback = _git_keyscan()
        if not fallback:
            raise
        return scan(fallback).stdout
    result = scan(primary)
    # Some Windows OpenSSH builds fail before obtaining any host keys.
    # Never switch tools on a key mismatch, a partial result or a network error.
    if not result.stdout.strip() and b"unsupported kex method" in result.stderr.lower():
        fallback = _git_keyscan()
        if fallback and os.path.normcase(fallback) != os.path.normcase(primary):
            return scan(fallback).stdout
        raise ConnectionError("SSH key exchange unsupported. Update your OpenSSH client or Git for Windows.")
    return result.stdout


def _profile_path(target):
    return Path.home() / ".wbsm" / "hosts" / (target.lower() + ".json")


def _read_utf8():
    stream = getattr(sys.stdin, "buffer", None)
    return stream.read().decode("utf-8-sig") if stream is not None else sys.stdin.read().lstrip("\ufeff")


def _read_handoff(text):
    # Accept JSON on its own or after the human-readable AI instructions. A
    # prompt may also include single-line JSON examples before the actual data.
    for match in re.finditer(r"(?m)^[ \t]*\{", text):
        try:
            data = json.loads(text[match.start():])
        except json.JSONDecodeError:
            continue
        if (isinstance(data, dict) and data.get("enabled") is True
                and isinstance(data.get("host"), str) and data["host"]
                and isinstance(data.get("hostKeyFingerprints"), list)
                and all(isinstance(item, str) for item in data["hostKeyFingerprints"])
                and isinstance(data.get("remoteManagement", {}), (type(None), dict))):
            return data
    raise ValueError("Expected an active WBSM connection handoff in UTF-8.")


def _save(target, profile):
    path = _profile_path(target)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix("." + secrets.token_hex(8))
    try:
        tmp.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _client_env():
    # SSH children, proxies and local client hooks never need management keys.
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("WBSM_MANAGEMENT_KEY")}


def _endpoint(target, profile, sftp=False):
    if not profile:
        return ["--", target]
    host = str(ipaddress.IPv4Address(profile["host"]))
    port = profile["port"]
    account = profile["account"]
    if (type(port) is not int or not 1 <= port <= 65535
            or not re.fullmatch(r"[A-Za-z0-9_.][A-Za-z0-9_.-]{0,19}", account)
            or not management.IDENT.fullmatch(profile["pin"])):
        raise ValueError("Invalid local connection profile.")
    known = _profile_path(target).parent / (profile["pin"] + ".known_hosts")
    args = ["-F", "none", "-o", "HostKeyAlias=wbsm-" + profile["pin"],
            "-o", 'UserKnownHostsFile="' + known.as_posix().replace("%", "%%") + '"',
            "-o", "GlobalKnownHostsFile=none", "-o", "UpdateHostKeys=no",
            "-P" if sftp else "-p", str(port)]
    if profile.get("identity"):
        args.extend(["-o", "IdentitiesOnly=yes", "-i", str(Path(profile["identity"]).resolve())])
    return args + ["--", account + "@" + host]


def _verify(target, profile):
    options = ["-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    for name, args, payload in (
            ("ssh", ["-T", *options, *_endpoint(target, profile), "hostname"], b""),
            ("sftp", ["-b", "-", *options, *_endpoint(target, profile, True)], b"pwd\n")):
        result = subprocess.run([_tool(name), *args], capture_output=True, input=payload,
                                timeout=25, env=_client_env())
        if result.returncode:
            raise ConnectionError(name + " verification failed. Check SSH keys, account and endpoint.")
        if name == "ssh" and profile:
            if result.stdout.decode(errors="replace").strip().casefold() != profile["machine"].casefold():
                raise ValueError("Windows hostname does not match the approved handoff.")
    return {"alias": target, "ssh": "verified", "sftp": "verified"}


def _enroll(target, source, endpoint, identity):
    """Pin only keys matching the SSH host fingerprints in a trusted WBSM handoff."""
    text = _read_utf8() if str(source) == "-" else source.read_text(encoding="utf-8-sig")
    info = _read_handoff(text)
    if endpoint is None:
        if len(info["sshCommands"]) != 1:
            raise ValueError("Multiple routes. Specify the verified --endpoint IP:port.")
        match = re.fullmatch(r"ssh -p (\d+) -l (\S+) ([0-9.]+)", info["sshCommands"][0])
        if not match or match[2] != info["account"]:
            raise ValueError("Specify --endpoint IP:port.")
        endpoint = match[3] + ":" + match[1]
    host, port = endpoint.split(":")
    host = str(ipaddress.IPv4Address(host))
    pin = secrets.token_hex(16)
    profile = dict(machine=info["host"], host=host, port=int(port), account=info["account"], pin=pin,
                   instance=(info.get("remoteManagement") or {}).get("instance"))
    if identity:
        profile["identity"] = str(identity.resolve(strict=True))
    _endpoint(target, profile)
    fingerprints = {part for row in info["hostKeyFingerprints"] for part in row.split()
                    if re.fullmatch(r"SHA256:[a-zA-Z0-9+/]{43}", part)}
    if not fingerprints:
        raise ValueError("Missing trusted SSH host fingerprints.")
    keys = _scan_host_keys(host, profile["port"])
    lines = []
    for raw in keys.decode("ascii").splitlines():
        if raw.startswith("#") or len(raw.split()) != 3:
            continue
        _, kind, material = raw.split()
        digest = hashlib.sha256(base64.b64decode(material, validate=True)).digest()
        if "SHA256:" + base64.b64encode(digest).decode().rstrip("=") in fingerprints:
            lines.append("wbsm-" + pin + " " + kind + " " + material)
    if not lines:
        raise ValueError("No verified server key. Check address, port and host fingerprints. Alias unchanged.")
    folder = _profile_path(target).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    known = folder / (pin + ".known_hosts")
    known.write_text("\n".join(lines) + "\n", encoding="ascii")
    try:
        result = _verify(target, profile)
        _save(target, profile)
    except Exception:
        known.unlink(missing_ok=True)
        raise
    return dict(result, host=host, port=int(port), matchedKeys=len(lines))


PROBE = r"""
$tools = [ordered]@{}
foreach ($name in 'python.exe', 'pwsh.exe', 'winget.exe', 'docker.exe') {
    $tool = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue
    $tools[$name] = if ($tool) { @($tool)[0].Path } else { $null }
}
$docker = $null
if ($tools['docker.exe']) {
    $ErrorActionPreference = 'Continue'
    $details = & $tools['docker.exe'] info --format '{{.ServerVersion}}' 2>&1
    $engineCode = $LASTEXITCODE
    $compose = & $tools['docker.exe'] compose version 2>&1
    $composeCode = $LASTEXITCODE
    $docker = @{
        engineExitCode = $engineCode; engine = ($details | Out-String).Trim()
        composeExitCode = $composeCode; compose = ($compose | Out-String).Trim()
    }
}
[ordered]@{
    host = $env:COMPUTERNAME; user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    powershell = $PSVersionTable.PSVersion.ToString(); directory = (Get-Location).Path
    tools = $tools; docker = $docker
} | ConvertTo-Json -Depth 4
exit 0
"""


def command_arguments(target, script, directory=None, allow_password=False, profile=None, *, connect_timeout=10):
    script = script.lstrip("\ufeff")
    script = "$ErrorActionPreference = 'Stop'\n& {\n" + script + "\n}\n"
    if directory:
        literal = directory.replace("'", "''")
        script = f"Set-Location -LiteralPath '{literal}' -ErrorAction Stop\n" + script
    script = "[Console]::OutputEncoding = New-Object Text.UTF8Encoding\n" + script
    script += "\nif ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }; exit 0"
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return [
        _tool("ssh"), "-T", "-o", "BatchMode=no" if allow_password else "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"ConnectTimeout={connect_timeout}", "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3", *_endpoint(target, profile),
        "powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded,
    ]


def _manage(args, profile):
    variable = "WBSM_MANAGEMENT_KEY_" + re.sub("[^A-Z0-9]", "_", args.target.upper())
    key = os.environ.get(variable) or os.environ.get("WBSM_MANAGEMENT_KEY", "")
    if not key:
        raise ValueError("Set " + variable + " or WBSM_MANAGEMENT_KEY in the controller's secret environment.")
    if profile and profile.get("instance") and management.key_instance(key) != profile["instance"]:
        raise PermissionError("The management key does not match the enrolled WBSM instance.")
    params = json.loads(_read_utf8() if args.data == "-" else args.data)
    action = args.manage
    if not isinstance(params, dict):
        raise ValueError("Use a JSON object for --data.")
    ident = args.request_id or secrets.token_hex(16)
    desktop_info = action in ("desktop.info", "desktop.start")
    command = command_arguments(args.target, management.BRIDGE, profile=profile,
                                connect_timeout=management.DESKTOP_SSH_TIMEOUT if desktop_info else 10)
    if action == "operation" and args.request_id:
        params = {"id": ident}
    if action not in ("operation", "status", "history"):
        print("operationId=" + ident, file=sys.stderr, flush=True)
    try:
        lookup = {"timeout": management.DESKTOP_SSH_TIMEOUT + 15} if desktop_info else {}
        result = management.call(key, action, params, command=command, operation_id=ident, **lookup)
    except (ConnectionError, subprocess.TimeoutExpired):
        if action not in {"ssh.restart", "ssh.forwarding", "ssh.port", "ssh.audit"}:
            raise
        # Never replay a change after a broken connection. Query its original receipt.
        result = {"operationId": ident, "state": "unknown"}
    deadline = time.monotonic() + (args.timeout or 300)
    changed_port = profile and action == "ssh.port" and type(params.get("port")) is int
    while not args.no_wait and result.get("state") in ("running", "unknown") and action != "operation":
        if time.monotonic() >= deadline:
            raise TimeoutError("Operation still pending. Check --manage operation --request-id " + ident)
        time.sleep(.5)
        for updated in ([True, False] if changed_port else [False]):
            route = dict(profile, port=params["port"]) if updated else profile
            try:
                result = management.call(key, "operation", {"id": ident},
                                         command=command_arguments(args.target, management.BRIDGE, profile=route))
                break
            except (ConnectionError, subprocess.TimeoutExpired):
                if not action.startswith("ssh."):
                    raise
    if changed_port and result.get("state") == "succeeded":
        route = dict(profile, port=params["port"])
        try:
            _verify(args.target, route)
            _save(args.target, route)
            result["aliasPortUpdated"] = True
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            result.update(aliasPortUpdated=False, error=(
                "Server reported success but the new SSH/SFTP route could not be verified and saved. "
                "Alias unchanged. Confirm the endpoint and re-enroll. " + str(exc)))
    return result


def _desktop(args, profile):
    """Use the enrolled profile for stdio MCP. Never request new desktop authority."""
    args.manage = "desktop.info"
    args.request_id, args.data, args.no_wait = None, "{}", False
    info = _manage(args, profile)
    result = info.get("result", {})
    if not info.get("error") and result.get("remote") == "armed":
        # Only activate the existing application snapshot. The target validates
        # the live grant, including its account, key revision and view-only flag.
        args.manage = "desktop.start"
        info = _manage(args, profile)
        result = info.get("result", {})
    if result.get("remote") != "waiting" or not result.get("pipe"):
        if info.get("error"):
            raise PermissionError(info["error"])
        if result.get("remote") == "connected":
            raise PermissionError("Desktop already in use. Reuse the connected client.")
        if result.get("remote") == "starting":
            raise PermissionError("Cua is starting. Check status before reconnecting. Do not request another grant.")
        if result.get("remote") == "keys-changed":
            raise PermissionError("SSH keys changed. Review the authorized keys and start a new share.")
        if result.get("remote") == "permission-denied":
            raise PermissionError("Desktop access denied. Run WBSM and the target app as the same standard user on the unlocked desktop.")
        if result.get("remote") == "startup-failed":
            if "desktop" in (result.get("startupDiagnostics") or {}).get("results", {}):
                raise PermissionError("Standard desktop worker failed. Check Explorer and desktop.info. Do not replay input.")
            raise PermissionError("Cua DLL initialization failed (0xC0000142). Check startupDiagnostics in desktop.info. Do not replay input.")
        if result.get("status") == "unsupported":
            raise PermissionError("This Windows version or architecture does not support Cua.")
        if result.get("interactiveDesktop") is False:
            raise PermissionError("No unlocked interactive desktop. SSH/SFTP remain independent.")
        if result.get("installed") is False:
            raise PermissionError("Cua not installed. Use desktop.install, then authorize a desktop share in WBSM.")
        raise PermissionError("No waiting desktop share. Enable a desktop share in WBSM. A management key alone does not grant control.")
    client = [_tool("ssh"), "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
              "-o", f"ConnectTimeout={management.DESKTOP_SSH_TIMEOUT}", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
              "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
              *_endpoint(args.target, profile), *management.desktop_args(result["pipe"])]
    return subprocess.call(client, env=_client_env())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="WBSM connection alias or OpenSSH host alias")
    parser.add_argument("--directory", help="Absolute Windows working directory")
    parser.add_argument("--timeout", type=int, help="Stop waiting after this many seconds")
    parser.add_argument("--password-prompt", action="store_true", help="Allow OpenSSH to ask for a password in the local terminal")
    parser.add_argument("--endpoint", help="Verified IPv4:port for enrollment. Never guesses a public address.")
    parser.add_argument("--identity", type=Path, help="Existing private key path on the controller for this alias")
    parser.add_argument("--data", default="{}", help="JSON arguments, or - to read JSON from stdin")
    parser.add_argument("--request-id", help="Operation ID, for lookup or safe retry")
    parser.add_argument("--no-wait", action="store_true", help="Return the operation ID immediately")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--enroll", type=Path, help="Save a verified alias from a trusted handoff file or - for stdin")
    mode.add_argument("--verify", action="store_true", help="Verify SSH hostname and SFTP pwd")
    mode.add_argument("--desktop", action="store_true", help="Connect stdio MCP to the existing authorized Cua session")
    mode.add_argument("--manage", metavar="ACTION", help="Use the WBSM management channel over SSH. Begin with status.")
    mode.add_argument("--probe", action="store_true", help="Inspect runtimes and Docker connectivity")
    mode.add_argument("--script", type=Path, help="UTF-8 PowerShell file on the local machine; use - for stdin")
    mode.add_argument("--interactive", action="store_true", help="Open a PowerShell terminal")
    args = parser.parse_args()
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", args.target)
            or re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])", args.target.split(".")[0], re.I)):
        parser.error("target must be an OpenSSH host alias")
    if args.timeout is not None and args.timeout < 1:
        parser.error("timeout must be a positive number of seconds")
    if not args.enroll and (args.endpoint or args.identity):
        parser.error("--endpoint and --identity are only for --enroll")
    try:
        path = _profile_path(args.target)
        profile = json.loads(path.read_text("utf-8")) if not args.enroll and path.is_file() else None
        if profile is not None and (not isinstance(profile, dict) or not isinstance(profile.get("machine"), str)):
            raise ValueError("Damaged alias. Re-enroll it using the trusted WBSM handoff.")
        if args.desktop:
            return _desktop(args, profile)
        if args.enroll:
            result = _enroll(args.target, args.enroll, args.endpoint, args.identity)
        elif args.verify:
            result = _verify(args.target, profile)
        elif args.manage:
            result = _manage(args, profile)
        else:
            result = None
        if result is not None:
            print(json.dumps(result, ensure_ascii=True, indent=2))
            return int(bool(result.get("error")) or result.get("state") in {"failed", "interrupted", "unknown"})
        if args.interactive:
            if args.directory or args.timeout:
                parser.error("interactive mode does not accept --directory or --timeout")
            return subprocess.call([
                _tool("ssh"), "-t", "-o", "StrictHostKeyChecking=yes", *_endpoint(args.target, profile),
                "powershell.exe", "-NoProfile",
            ], env=_client_env())
        script = PROBE
        if args.script:
            script = (sys.stdin.buffer.read().decode("utf-8-sig") if str(args.script) == "-"
                      else args.script.read_text(encoding="utf-8-sig"))
        command = command_arguments(args.target, script, args.directory, args.password_prompt, profile)
        if len(command[-1]) > 6500:
            parser.error("script is too large for Windows SSH command-line limits; upload it over SFTP and invoke it with a short script")
        timeout = args.timeout if args.timeout is not None else (60 if args.probe else None)
        stdin = None if args.password_prompt else subprocess.DEVNULL
        return subprocess.run(command, stdin=stdin, timeout=timeout, env=_client_env()).returncode
    except subprocess.TimeoutExpired:
        print("SSH timed out. Check remote state before retrying.", file=sys.stderr)
        return 124
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
