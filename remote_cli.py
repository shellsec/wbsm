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
    # MSYS tools can rewrite quoted Windows known_hosts paths. Prefer the
    # native client and keep PATH as fallback on Windows without OpenSSH.
    if os.name == "nt" and name in {"ssh", "sftp", "ssh-keyscan"}:
        exe = Path(os.environ.get("SystemRoot", "")) / "System32" / "OpenSSH" / (name + ".exe")
        if exe.is_absolute() and exe.is_file():
            return str(exe)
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
    return management.client_env()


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


def _health_instance(profile):
    """A diagnostic pin can never substitute for a management enrollment."""
    active = profile.get("instance")
    pin = profile.get("desktopHealthInstance", active)
    if not isinstance(pin, str) or not re.fullmatch("[a-f0-9]{20}", pin):
        raise PermissionError("Enroll the current WBSM instance before checking its GUI.")
    if active is not None and active != pin:
        raise PermissionError("Desktop diagnostics and management refer to different WBSM instances.")
    return pin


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
    if "desktopHealth" in info:
        if not isinstance(info["desktopHealth"], dict):
            raise ValueError("Invalid desktop health handoff.")
        profile["desktopHealthInstance"] = info["desktopHealth"].get("instance")
        _health_instance(profile)
    if profile["instance"] and (info.get("remoteManagement") or {}).get("sshWindowGranted") is True:
        profile["sshWindowGranted"] = True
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


def _management_key(args, profile):
    if profile and "desktopHealthInstance" in profile and not profile.get("instance"):
        raise PermissionError("Desktop diagnostics do not grant management access. Enroll the management handoff.")
    variable = "WBSM_MANAGEMENT_KEY_" + re.sub("[^A-Z0-9]", "_", args.target.upper())
    key = os.environ.get(variable) or os.environ.get("WBSM_MANAGEMENT_KEY", "")
    if not key:
        raise ValueError("Set " + variable + " or WBSM_MANAGEMENT_KEY in the controller's secret environment.")
    if profile and profile.get("instance") and management.key_instance(key) != profile["instance"]:
        raise PermissionError("The management key does not match the enrolled WBSM instance.")
    return key


_HEALTH_HTTP = r"""
$info=[Console]::ReadLine() | ConvertFrom-Json
if ($env:COMPUTERNAME -ne $info.machine) { exit 44 }
$req=[Net.HttpWebRequest]::Create('http://127.0.0.1:'+[int]$info.port+'/remote-access/desktop/readiness')
$req.AllowAutoRedirect=$false
$req.Proxy=$null
$req.Timeout=35000
$req.Headers['X-API-Key']=$info.primary
try { $res=$req.GetResponse() }
catch [Net.WebException] {
    if ($_.Exception.Response) {
        [Console]::WriteLine('http '+[int]$_.Exception.Response.StatusCode)
        $_.Exception.Response.Close()
    }
    exit 45
}
try {
    if ([int]$res.StatusCode -ne 200 -or $res.ContentLength -lt 2 -or $res.ContentLength -gt 1024) {exit 46}
    [Console]::WriteLine(([IO.StreamReader]::new($res.GetResponseStream())).ReadToEnd())
} finally { $res.Close() }
"""


def _desktop_health(args, profile):
    """The API worker can check the live GUI even when its management pipe is down."""
    instance = _health_instance(profile or {})
    suffix = re.sub("[^A-Z0-9]", "_", args.target.upper())
    primary = os.environ.get("WBSM_API_KEY_"+suffix) or os.environ.get("WBSM_API_KEY", "")
    if len(primary) < 16 or any(ch.isspace() for ch in primary):
        raise ValueError("Set the primary API key in the controller's secret environment.")
    cmd = command_arguments(args.target, _HEALTH_HTTP, profile=profile,
                            connect_timeout=management.DESKTOP_SSH_TIMEOUT)
    cmd[2:2] = ["-o","ClearAllForwardings=yes","-o","ForwardAgent=no","-o","ForwardX11=no"]
    payload = json.dumps(dict(machine=profile["machine"], primary=primary, port=args.api_port or 8765)).encode("ascii")
    proc = subprocess.run(cmd, input=payload+b"\n", capture_output=True, env=_client_env(),
                          timeout=args.timeout or 75, shell=False,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ConnectionError({b"http 401": "Primary API key rejected.",
                               b"http 403": "Primary authentication and direct loopback required.",
                               b"http 404": "Upgrade WBSM and the bundled API to v1.3.96 or later."
                               }.get(proc.stdout.strip(), "GUI diagnostics unavailable. Check SSH, host and local API."))
    data = json.loads(proc.stdout)
    if not isinstance(data, dict) or data.pop("instance", None) != instance:
        raise PermissionError("The API belongs to a different WBSM instance.")
    if data.get("gui") not in ("reporting", "stale", "not-reporting", "unavailable"):
        raise ValueError("Invalid GUI health reply.")
    fields = {"gui", "listenerState", "listenerReason", "windowGrant", "worker", "lastCapture"}
    if (set(data) != (fields if data["gui"] == "reporting" else {"gui"})
            or not all(isinstance(v,str) and re.fullmatch("[a-z-]{2,32}",v) for v in data.values())):
        raise ValueError("Invalid GUI health reply.")
    return data


_CUA_CHECK = r"""
$info = [Console]::ReadLine() | ConvertFrom-Json
if ($env:COMPUTERNAME -ne $info.machine) { exit 44 }
if ($info.instance -cnotmatch '^[0-9a-f]{20}$') { exit 47 }
$p=[IO.Pipes.NamedPipeClientStream]::new('.',('wbsm-maintenance-'+$info.instance),3,0,[Security.Principal.TokenImpersonationLevel]::Identification)
try {
    $p.Connect(4000)
    $msg=[Text.Encoding]::ASCII.GetBytes('wbsm-ssh-window-check-v1'+[char]10)
    $p.Write($msg,0,$msg.Length)
    $response=([IO.StreamReader]::new($p)).ReadLine()
} catch [TimeoutException] { exit 47 }
catch [UnauthorizedAccessException] { exit 50 }
catch { exit 51 } finally { $p.Dispose() }
if ($response -ceq 'denied') { exit 50 }
if ($response -ceq 'scope-denied') { exit 48 }
[Console]::WriteLine($response)
"""

_WINDOW_ERRORS = {
    44: "SSH hostname does not match the enrolled machine.",
    47: "No response from this WBSM instance. Run --desktop-health first. Check the listener and instance before changing any grant.",
    48: "This instance has not authorized SSH snapshots or policy now blocks them. Check --desktop-health, maintenance and approval settings.",
    49: "A snapshot or another operation is still in progress.",
    50: "Unable to verify the authorized SSH account on this instance.",
    51: "WBSM management disconnected. Check the running GUI and its enrollment.",
    52: "SSH main-window snapshots paused. Use --resume-wbsm-screenshot only when requested.",
}


def _cua_status(args, profile):
    """Read live GUI prerequisites over pinned SSH. This does not request a ticket."""
    if not profile or not re.fullmatch(r"[a-f0-9]{20}", profile.get("instance") or ""):
        raise PermissionError("Enroll the remote management handoff with a pinned WBSM instance.")
    cmd = command_arguments(args.target, _CUA_CHECK, profile=profile,
                            connect_timeout=management.DESKTOP_SSH_TIMEOUT)
    cmd[2:2] = ["-o","ClearAllForwardings=yes","-o","ForwardAgent=no","-o","ForwardX11=no"]
    payload = json.dumps(dict(machine=profile["machine"], instance=profile["instance"])).encode("ascii")
    proc = subprocess.run(cmd, input=payload+b"\n", capture_output=True, env=_client_env(),
                          timeout=args.timeout or 45, shell=False,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ConnectionError(_WINDOW_ERRORS.get(proc.returncode, "SSH readiness check failed. Verify the enrolled endpoint."))
    state, _, shared = proc.stdout.strip().decode("ascii", "replace").partition(" ")
    if state not in management.WINDOW_STATES or shared not in management.SHARE_STATES:
        raise ConnectionError("Unexpected readiness reply. Check the target WBSM version.")
    return dict(mainWindow=state, applicationShare=shared, captureReady=state == "ready",
                apiVerified=False)


_WINDOW_TEMPLATE = r"""
$inputInfo = [Console]::ReadLine() | ConvertFrom-Json
if ($env:COMPUTERNAME -ne $inputInfo.machine) { exit 44 }
$req = [Net.HttpWebRequest]::Create('http://127.0.0.1:'+[int]$inputInfo.port+'/remote-access/desktop/wbsm/@operation@')
$req.Method='POST'
@body@
$req.AllowAutoRedirect=$false
$req.Proxy=$null
$req.Timeout=120000
$req.Headers['X-API-Key']=$inputInfo.primary
@authorization@
    $id=$inputInfo.instance
    if ($id -cnotmatch '^[0-9a-f]{20}$') { exit 47 }
    $p=[IO.Pipes.NamedPipeClientStream]::new('.',('wbsm-maintenance-'+$id),3,0,[Security.Principal.TokenImpersonationLevel]::Identification)
    try {
        $p.Connect(4000)
        $msg=[Text.Encoding]::ASCII.GetBytes(@proofExpression@+[char]10)
        $p.Write($msg,0,$msg.Length)
        $proof=([IO.StreamReader]::new($p)).ReadLine()
    } catch [TimeoutException] { exit 47 }
    catch [UnauthorizedAccessException] { exit 50 }
    catch { exit 51 } finally { $p.Dispose() }
    if ($proof -ceq 'scope-denied') {exit 48}
    if ($proof -ceq 'busy') {exit 49}
    if ($proof -ceq 'paused') {exit 52}
    if ($proof -cnotmatch ('^wbsm-w1-'+$id+'-[A-Za-z0-9_-]{43}$')) {exit 50}
    $req.Headers['X-WBSM-SSH-Window']=$proof
}
try {
    @writeBody@
    $res=$req.GetResponse()
}
catch [Net.WebException] {
    if ($_.Exception.Response) {
        $errRes=$_.Exception.Response
        $msg='http '+[int]$errRes.StatusCode
        try {
            if ($errRes.ContentLength -gt 0 -and $errRes.ContentLength -le 512) {
                $d=([IO.StreamReader]::new($errRes.GetResponseStream())).ReadToEnd() | ConvertFrom-Json
                if ($d.detail -cmatch '^[a-z-]{2,40}$') { $msg+=' '+$d.detail }
            }
        } catch {} finally { $errRes.Close() }
        [Console]::WriteLine($msg)
    }
    exit 45
}
"""
_WINDOW_REQUEST = (_WINDOW_TEMPLATE.replace("@authorization@", """if ($inputInfo.management) {
    $req.Headers['X-WBSM-Management-Key']=$inputInfo.management
} else {""").replace("@body@", "$req.ContentLength=0")
                   .replace("@proofExpression@", "'@proof@'").replace("@writeBody@", ""))
_WINDOW_JSON = r"""
try {
    if ([int]$res.StatusCode -ne @status@ -or $res.ContentType -notlike 'application/json*' -or
        $res.ContentLength -lt 1 -or $res.ContentLength -gt @limit@) { exit 46 }
    [Console]::WriteLine(([IO.StreamReader]::new($res.GetResponseStream())).ReadToEnd())
} finally { $res.Close() }
"""
# The filename is data on stdin, never part of the script or a URI.
_APP_REQUEST_HTTP = (_WINDOW_TEMPLATE.replace("/wbsm/@operation@", "/apps/requests")
                     .replace("@authorization@", "if ($inputInfo.management) {exit 46} else {")
                     .replace("@proofExpression@", "'" + management.APP_REQUEST_PREFIX.decode("ascii") + "'+$app")
                     .replace("@body@", r"""
$app=$inputInfo.app
if ($app -cnotmatch '\A[a-z0-9][a-z0-9_.+-]{0,63}\.exe\z' -or $app.Contains('..')) {exit 46}
$body=[Text.Encoding]::ASCII.GetBytes('{"app":"'+$app+'"}')
$req.ContentType='application/json'
$req.ContentLength=$body.Length""")
                     .replace("@writeBody@", """$s=$req.GetRequestStream()
    try { $s.Write($body,0,$body.Length) } finally { $s.Close() }""")
                     + _WINDOW_JSON.replace("@status@", "202").replace("@limit@", "512"))
_WINDOW_HTTP = _WINDOW_REQUEST.replace("@operation@", "screenshot").replace(
    "@proof@", management.WINDOW_ISSUE.decode("ascii")) + r"""
try {
    if ([int]$res.StatusCode -ne 200 -or $res.ContentType -ne 'image/png' -or
        $res.Headers['X-WBSM-Capture-Target'] -cne 'wbsm-main-window' -or
        $res.ContentLength -lt 32 -or $res.ContentLength -gt 3750000) { exit 46 }
    $buf=New-Object byte[] ([int]$res.ContentLength)
    $stream=$res.GetResponseStream()
    $off=0
    while ($off -lt $buf.Length) {
        $n=$stream.Read($buf,$off,$buf.Length-$off)
        if (!$n) { exit 46 }
        $off+=$n
    }
    [Console]::WriteLine($res.Headers['X-WBSM-Operation-Id']+' '+[Convert]::ToBase64String($buf))
} finally { $res.Close() }
"""


_APP_FILENAME = re.compile(r"[\w .()+-]{1,72}\.exe", re.I)

_CAPTURE_ERRORS = {
    "cua-runtime-busy": "Cua is busy with another capture or maintenance. Wait for it to finish.",
    "cua-not-installed": "Verify the installed Cua driver in the Windows desktop session.",
    "driver-start-failed": "Cua could not start in the current Windows session.",
    "driver-eof": "Cua disconnected before returning an image.",
    "capture-timeout": "The capture timed out. Check the interactive display and GUI responsiveness.",
    "blank-image": "The window returned a blank frame. No screenshot was saved.",
    "invalid-image": "The driver returned an invalid or oversized image.",
    "wrong-window": "The driver did not verify the exact requested window. Frame discarded.",
    "wbsm-render-failed": "WBSM could not render its own window.",
    "wbsm-wgc-failed": "Windows Graphics Capture could not obtain a WBSM frame.",
    "wbsm-dialog-open": "Close the WBSM dialog before capturing its main window.",
    "wbsm-window-not-visible": "Restore the WBSM main window.",
    "interactive-desktop-required": "An unlocked, active Windows desktop is required.",
    "window-changed": "The approved window changed. Check its original title and grant.",
    "local-cancelled": "The local user cancelled capture. Do not retry.",
    "notice-unavailable": "The local cancellation prompt was unavailable.",
    "minimized": "Restore the approved application window first.",
    "app-changed": "Application binary changed. Review the saved grant before renewing.",
    "elevated": "The app is running as administrator. For a persistent grant, save work and reopen it as a standard user. "
                "On supported systems the desktop owner can use Add apps > Windows picker locally for this window only.",
    "picker-ended": "The window grant ended. Ask the desktop owner to use Add apps > Windows picker locally "
                    "to select the same window again and save.",
    "picker-unavailable": "The Windows picker cannot verify the exact window on this system. For a persistent grant, "
                          "save work and reopen the app as a standard user.",
    "picker-no-frame": "Windows returned no usable image for the selected window. Check --app-snapshots. Do not retry automatically.",
}


def _check_screenshot_path(out):
    if out.suffix.casefold() != ".png" or out.exists() or not out.parent.is_dir():
        raise ValueError("Choose a new local .png file in an existing folder.")


def _window_api(args, profile, switch=None, app=None):
    """One fixed local API request through a fingerprint-pinned SSH profile."""
    if not profile or not re.fullmatch(r"[a-f0-9]{20}", profile.get("instance") or ""):
        raise PermissionError("Enroll the current remote management handoff so the instance and host are pinned.")
    suffix = re.sub("[^A-Z0-9]", "_", args.target.upper())
    # Use the account proof by default. Never retry with a more privileged
    # credential after denial. Retain the management-key route for older grants.
    owner = None
    if switch == "request":
        if not management.valid_app_args(management.APP_REQUEST, {"app": app}):
            raise ValueError("Use a lowercase application filename only, e.g. sublime_text.exe.")
    elif app is not None and not (app == "-" if switch == "list" else management.APP_ID.fullmatch(app)):
        raise ValueError("Use a saved application grant ID from --app-snapshots.")
    if not app and not switch and not profile.get("sshWindowGranted") and (os.environ.get("WBSM_MANAGEMENT_KEY_"+suffix)
                                                or os.environ.get("WBSM_MANAGEMENT_KEY")):
        owner = _management_key(args, profile)
    primary = os.environ.get("WBSM_API_KEY_"+suffix) or os.environ.get("WBSM_API_KEY", "")
    if len(primary) < 16 or any(ch.isspace() for ch in primary):
        raise ValueError("Set WBSM_API_KEY or the alias-specific API key in the controller's secret environment.")
    if owner and secrets.compare_digest(primary.encode(), owner.encode()):
        raise PermissionError("The management and primary API keys must be different.")
    if switch is None:
        _check_screenshot_path(args.wbsm_screenshot)
        script = _WINDOW_HTTP
    elif switch == "request":
        script = _APP_REQUEST_HTTP
    else:
        if switch not in ("pause", "resume") and not (app and switch == "list"):
            raise ValueError("Unsupported window operation.")
        proof = ("wbsm-app-v1:" + switch + ":" + app if app else
                 next(k.decode("ascii") for k,v in management.WINDOW_SWITCHES.items() if v == "desktop.wbsm." + switch))
        script = (_WINDOW_REQUEST.replace("@operation@", switch).replace("@proof@", proof)
                  + _WINDOW_JSON.replace("@status@", "200").replace("@limit@", "16384" if switch == "list" else "512"))
    if app and switch != "request":
        if switch == "list":
            script = script.replace("/wbsm/list", "/apps")
        else:
            script = script.replace("/wbsm/", "/apps/" + app + "/")
            if not switch:
                script = script.replace("wbsm-main-window", "app-" + app).replace(
                    management.WINDOW_ISSUE.decode("ascii"), "wbsm-app-v1:screenshot:" + app)
    cmd = command_arguments(args.target, script, profile=profile,
                            connect_timeout=management.DESKTOP_SSH_TIMEOUT)
    cmd[2:2] = ["-o","ClearAllForwardings=yes","-o","ForwardAgent=no","-o","ForwardX11=no"]
    request = dict(primary=primary, machine=profile["machine"], instance=profile["instance"], port=args.api_port or 8765)
    if switch == "request":
        request["app"] = app
    if owner:
        request["management"] = owner
    payload = json.dumps(request, ensure_ascii=True).encode("ascii")
    proc = subprocess.run(cmd, input=payload+b"\n", capture_output=True, env=_client_env(),
                          timeout=args.timeout or 160, shell=False,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    raw = proc.stdout.strip()
    if proc.returncode:
        if switch == "request":
            if proc.returncode == 48 or raw == b"http 403":
                raise ConnectionError("Snapshot request denied. Check approval policy, SSH enrollment and API authentication.")
            if raw == b"http 400":
                raise ConnectionError("This application filename is not eligible for snapshot requests.")
            if raw == b"http 409":
                raise ConnectionError("Check existing grants or pending requests. The request queue may be busy.")
            if raw == b"http 503":
                raise ConnectionError("Snapshot request unavailable. Check --desktop-health and pending requests.")
        if proc.returncode == 45:
            # Never print server-supplied details, paths, titles or driver output.
            match = re.fullmatch(rb"(http (?:403|409|503)) ([a-z-]{2,40})", raw)
            if match:
                raw = match[1]
                reason = match[2].decode("ascii")
                if reason in _CAPTURE_ERRORS:
                    raise ConnectionError(f"{reason}: {_CAPTURE_ERRORS[reason]}")
        if app and proc.returncode in (48,52):
            raise ConnectionError("Application snapshots paused." if proc.returncode == 52 else
                                  "Application not granted or locally paused. Check --app-snapshots.")
        if app and raw == b"http 409":
            raise ConnectionError("Application capture cancelled or unavailable. Check --app-snapshots and Cua. Do not retry automatically.")
        if proc.returncode == 44 or (not owner and proc.returncode in _WINDOW_ERRORS):
            raise ConnectionError(_WINDOW_ERRORS[proc.returncode])
        raise ConnectionError({
            b"http 401":"Primary API key rejected.",
            b"http 403":"Check window permission, approval policy, instance and API authentication.",
            b"http 404":"Upgrade the WBSM API script to a version supporting this snapshot operation.",
            b"http 409":"Check for pending operations." if switch else "Unlock and restore WBSM, close its dialogs, and check Cua availability.",
            b"http 503":"HTTP 503: the window or capture driver did not return an image. Check --desktop-health.",
        }.get(raw, "WBSM window request failed. Check --desktop-health before retrying."))
    if switch:
        reply = json.loads(raw)
        if switch == "request":
            if (not isinstance(reply, dict) or set(reply) != {"requestId", "app", "state", "expiresAt"}
                    or not isinstance(reply["requestId"], str) or not management.IDENT.fullmatch(reply["requestId"])
                    or reply["app"] != app or reply["state"] != "pending"
                    or type(reply["expiresAt"]) is not int or reply["expiresAt"] <= 0):
                raise ValueError("Invalid application snapshot request receipt.")
            return reply
        if switch == "list":
            rows = reply.get("applications") if isinstance(reply,dict) and set(reply)=={"applications"} else None
            if (not isinstance(rows,list) or len(rows)>32 or any(
                    not isinstance(row,dict) or set(row)!={"grant","app","state"}
                    or not all(isinstance(value,str) for value in row.values())
                    or not management.APP_ID.fullmatch(row["grant"]) or not re.fullmatch("[a-z-]{1,40}",row["state"])
                    or not _APP_FILENAME.fullmatch(row["app"]) for row in rows)):
                raise ValueError("Invalid application list.")
            return reply
        if (not isinstance(reply, dict) or set(reply) != {"operationId", "state", "changed"}
                or reply["state"] != ("paused" if switch == "pause" else "enabled")
                or type(reply["changed"]) is not bool or not isinstance(reply["operationId"], str)
                or not management.IDENT.fullmatch(reply["operationId"])):
            raise ValueError("Invalid SSH snapshot control reply.")
        return reply
    return raw


def _app_screenshot_grant(args, profile, selector):
    if management.APP_ID.fullmatch(selector):
        return selector
    if not _APP_FILENAME.fullmatch(selector):
        raise ValueError("Use a grant ID or an exact application filename such as sublime_text.exe.")
    _check_screenshot_path(args.wbsm_screenshot)
    rows = _window_api(args, profile, "list", "-")["applications"]
    # Check uniqueness before readiness. A paused grant can refer to a different window.
    filename = selector.lower()
    matches = [row for row in rows if row["app"].lower() == filename]
    if not matches:
        raise PermissionError("No approved grant for this filename. Check the filename and local approval in WBSM.")
    if len(matches) != 1:
        raise ValueError("Multiple grants match this filename. Check --app-snapshots and specify the intended grant ID.")
    row = matches[0]
    if sum(item["grant"] == row["grant"] for item in rows) != 1:
        raise ValueError("Invalid application list. A grant ID is ambiguous.")
    state = row["state"]
    if state == "local-pause":
        raise PermissionError("Application snapshots are paused locally. Ask the desktop owner to review the grant.")
    if state == "paused":
        raise PermissionError("Application snapshots are paused. Check the grant with --app-snapshots before resuming.")
    if state != "ready":
        hint = {
            "not-open": "The approved window is not open. Ask the desktop owner to open it.",
            "multiple-windows": "Multiple application windows match. Ask the desktop owner to check the approved window.",
            "desktop-locked": "Ask the desktop owner to unlock the desktop.",
            "hidden": "Ask the desktop owner to show the approved window.",
            "keys-changed": "Ask the desktop owner to review the grant after the key change.",
        }.get(state) or _CAPTURE_ERRORS.get(state, "Check --app-snapshots and the local grant in WBSM.")
        raise ConnectionError("Application snapshot is not ready. " + hint)
    return row["grant"]


def _wbsm_screenshot(args, profile, app=None):
    raw = _window_api(args, profile, app=app) if app is not None else _window_api(args, profile)
    out = args.wbsm_screenshot
    ident, _, encoded = raw.partition(b" ")
    if not re.fullmatch(b"[a-f0-9]{32}",ident) or not 0 < len(encoded) <= management.MAX_WINDOW_DATA:
        raise ValueError("Invalid screenshot response.")
    data = base64.b64decode(encoded,validate=True)
    if not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") or not data.endswith(b"IEND\xaeB\x60\x82"):
        raise ValueError("Invalid screenshot data.")
    with open(out, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        stream.write(data)
    return dict(operationId=ident.decode("ascii"),target="app-"+app if app else "wbsm-main-window",path=str(out.resolve()))


def _manage(args, profile):
    key = _management_key(args, profile)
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
    parser.add_argument("--api-port", type=int, help="Local API port for desktop health or WBSM snapshot operations (default 8765)")
    parser.add_argument("--instance", help="Trusted WBSM instance ID for a snapshot request only. Does not modify the alias.")
    parser.add_argument("--password-prompt", action="store_true", help="Allow OpenSSH to ask for a password in the local terminal")
    parser.add_argument("--endpoint", help="Verified IPv4:port for enrollment. Never guesses a public address.")
    parser.add_argument("--identity", type=Path, help="Existing private key path on the controller for this alias")
    parser.add_argument("--data", help="JSON arguments, or - to read JSON from stdin")
    parser.add_argument("--request-id", help="Operation ID, for lookup or safe retry")
    parser.add_argument("--no-wait", action="store_true", help="Return the operation ID immediately")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--enroll", type=Path, help="Save a verified alias from a trusted handoff file or - for stdin")
    mode.add_argument("--verify", action="store_true", help="Verify SSH hostname and SFTP pwd")
    mode.add_argument("--desktop", action="store_true", help="Connect stdio MCP to the existing authorized Cua session")
    mode.add_argument("--cua-status", action="store_true", help="Check SSH-authorized WBSM window readiness and independent app sharing, without a capture")
    mode.add_argument("--desktop-health", action="store_true", help="Diagnose the GUI listener over SSH and local API, without connecting to that listener")
    mode.add_argument("--pause-wbsm-screenshot", dest="window_switch", action="store_const", const="pause",
                      help="Pause the existing SSH main-window grant across restarts")
    mode.add_argument("--resume-wbsm-screenshot", dest="window_switch", action="store_const", const="resume",
                      help="Resume a paused SSH main-window grant without granting new access")
    mode.add_argument("--app-snapshots", action="store_true", help="List approved app windows and their current states")
    mode.add_argument("--request-app-snapshot", metavar="EXE",
                      help="Request snapshots of a standard-user app by lowercase filename. Requires separate owner approval.")
    mode.add_argument("--app-screenshot", nargs=2, metavar=("GRANT_OR_EXE", "FILE.png"),
                      help="Take one visible read-only snapshot by grant ID or exact EXE filename. "
                           "A filename must match exactly one grant and it must be ready. "
                           "Windows picker grants require a custom primary API key.")
    mode.add_argument("--pause-app-screenshot", metavar="GRANT", help="Pause an existing application grant")
    mode.add_argument("--resume-app-screenshot", metavar="GRANT", help="Undo an API pause; cannot override a local pause")
    mode.add_argument("--wbsm-screenshot", type=Path, metavar="FILE.png", help="Read the opted-in WBSM main window via SSH and its local API")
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
    if args.instance is not None and (args.request_app_snapshot is None or not re.fullmatch("[a-f0-9]{20}", args.instance)):
        parser.error("--instance requires --request-app-snapshot and 20 lowercase hexadecimal characters.")
    app_mode = (args.request_app_snapshot is not None or args.app_snapshots or args.app_screenshot
                or args.pause_app_screenshot is not None or args.resume_app_screenshot is not None)
    if args.api_port is not None and (not (app_mode or args.wbsm_screenshot or args.desktop_health or args.window_switch) or not 1 <= args.api_port <= 65535):
        parser.error("--api-port requires a WBSM snapshot or GUI health operation and a valid port")
    if ((app_mode or args.cua_status or args.desktop_health or args.window_switch or args.wbsm_screenshot)
            and (args.directory is not None or args.password_prompt or args.request_id is not None
                 or args.no_wait or args.data is not None)):
        parser.error("Desktop checks and snapshots do not accept command or management arguments.")
    if args.data is None:
        args.data = "{}"
    if not args.enroll and (args.endpoint is not None or args.identity):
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
        elif args.cua_status:
            result = _cua_status(args, profile)
        elif args.desktop_health:
            result = _desktop_health(args, profile)
        elif args.app_snapshots:
            result = _window_api(args,profile,"list","-")
        elif args.request_app_snapshot is not None:
            if args.instance is not None:
                if not profile or (profile.get("instance") is not None and profile["instance"] != args.instance):
                    raise PermissionError("The supplied instance must match the enrolled SSH alias.")
                profile = dict(profile, instance=args.instance)
            # A diagnostic-only alias cannot silently supply a management instance.
            if profile and profile.get("instance"):
                _health_instance(profile)
            result = _window_api(args, profile, "request", args.request_app_snapshot)
            result["instance"] = profile["instance"]
            result["next"] = ("Pending independent owner approval. On the owner's controller, run "
                              f"python approve_app.py OWNER_ALIAS {result['requestId']} --instance {profile['instance']}")
        elif args.app_screenshot:
            selector, output = args.app_screenshot
            args.wbsm_screenshot = Path(output)
            grant = _app_screenshot_grant(args, profile, selector)
            result = _wbsm_screenshot(args, profile, grant)
        elif args.pause_app_screenshot is not None or args.resume_app_screenshot is not None:
            pause = args.pause_app_screenshot is not None
            result = _window_api(args,profile,"pause" if pause else "resume",
                                 args.pause_app_screenshot if pause else args.resume_app_screenshot)
        elif args.window_switch:
            result = _window_api(args, profile, args.window_switch)
        elif args.wbsm_screenshot:
            result = _wbsm_screenshot(args, profile)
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
