"""Authenticated, instance-bound maintenance RPC for WBSM. Stdlib only.

SSH carries one signed record on stdin. The remote bridge has no credentials,
does not accept commands and can only address the local WBSM management pipe.
The same client is used locally by the bundled API worker.
"""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time


KEY = re.compile(r"wbsm-m1-([a-f0-9]{20})-([A-Za-z0-9_-]{43})")
IDENT = re.compile(r"[a-f0-9]{32}")
ACTION = re.compile(r"[a-z][a-z.]{1,39}")
MAX_REQUEST = 24576
MAX_RESPONSE = 60000
CLOCK_SKEW = 120
PIPE_PREFIX = "wbsm-maintenance-"
WINDOW_CAPTURE = "desktop.wbsm.screenshot"
SSH_WINDOW_CAPTURE = "desktop.wbsm.ssh"
WINDOW_ACTIONS = (WINDOW_CAPTURE, SSH_WINDOW_CAPTURE)
WINDOW_TICKET = re.compile(r"wbsm-w1-([a-f0-9]{20})-([A-Za-z0-9_-]{43})")
OWNER_CONSENT = re.compile(r"wbsm-o1-([a-f0-9]{20})-[A-Za-z0-9_-]{43}")
OWNER_APPLY_PREFIX = b"wbsm-apply-consent-v1:"
OWNER_APPLY = "desktop.apps.approve"
WINDOW_ISSUE = b"wbsm-ssh-window-v1"
WINDOW_CHECK = b"wbsm-ssh-window-check-v1"
WINDOW_SWITCHES = {
    b"wbsm-ssh-window-pause-v1": "desktop.wbsm.pause",
    b"wbsm-ssh-window-resume-v1": "desktop.wbsm.resume",
}
WINDOW_CONTROLS = tuple(WINDOW_SWITCHES.values())
APP_LIST = "desktop.apps.list"
APP_REQUEST = "desktop.apps.request"
APP_CAPTURE = "desktop.apps.screenshot"
APP_CONTROLS = ("desktop.apps.pause", "desktop.apps.resume")
APP_ACTIONS = (APP_LIST, APP_REQUEST, APP_CAPTURE, *APP_CONTROLS)
APP_EXE = re.compile(r"[a-z0-9][a-z0-9_.+-]{0,63}\.exe")
APP_REQUEST_PREFIX = b"wbsm-app-request-v1:"
APP_ID = re.compile("[0-9a-f]{16}")
APP_PROOF = re.compile(rb"wbsm-app-v1:(list|screenshot|pause|resume):([0-9a-f]{16}|-)")


def valid_app_args(action, args):
    if action == APP_LIST:
        return args == {}
    if action == APP_REQUEST:
        return (isinstance(args, dict) and set(args) == {"app"}
                and isinstance(args["app"], str) and ".." not in args["app"]
                and bool(APP_EXE.fullmatch(args["app"])))
    return (action in APP_ACTIONS and isinstance(args, dict) and set(args) == {"grant"}
            and isinstance(args["grant"], str) and bool(APP_ID.fullmatch(args["grant"])))


def app_proof_args(purpose, target):
    if purpose == APP_REQUEST:
        return {"app": target}
    return {"grant": target} if target else {}

# Only these fixed states can cross the SSH readiness channel. No image,
# driver payload, pipe name, application name or credential is returned.
WINDOW_STATES = frozenset({
    "ready", "paused", "busy", "interactive-desktop-required", "wbsm-window-owner-changed",
    "wbsm-window-not-visible", "wbsm-dialog-open", "cua-not-installed", "unavailable",
})
SHARE_STATES = frozenset({"off", "armed", "starting", "waiting", "connected"})
WINDOW_PREFIX = b"wbsm-window:"
WINDOW_PART = "desktop.wbsm.frame"
# Both the frame and the signed envelope use base64. Keep each envelope under
# MAX_RESPONSE and the existing 64 KiB named pipe limit.
WINDOW_PART_SIZE = 40000
MAX_WINDOW_DATA = 5_000_000


def instance_id(root):
    normalized = os.path.normcase(os.path.realpath(root))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:20]


def key_instance(key):
    match = KEY.fullmatch(key) if isinstance(key, str) else None
    if not match:
        raise ValueError("Expected a WBSM management key, not an API key or SSH password.")
    return match[1]


def sign(key, purpose, data):
    payload = base64.b64encode(json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                                           allow_nan=False).encode())
    tag = hmac.digest(key.encode("ascii"), purpose + payload, "sha256").hex().encode()
    return tag + b"." + payload


def verify(key, purpose, record):
    tag, separator, payload = record.partition(b".")
    expected = hmac.digest(key.encode("ascii"), purpose + payload, "sha256").hex().encode()
    if not separator or not hmac.compare_digest(expected, tag):
        raise PermissionError("Management key rejected or the response could not be verified.")
    value = json.loads(base64.b64decode(payload, validate=True))
    if not isinstance(value, dict):
        raise ValueError("Invalid management message.")
    return value


# No script, path, credentials or user input is interpolated into the bridge.
BRIDGE = r"""
$line=[Console]::ReadLine()
if ($line -cnotmatch '^([a-f0-9]{20}) ([a-f0-9]{64}\.[A-Za-z0-9+/=]+)$') { exit 32 }
$name='wbsm-maintenance-'+$Matches[1]
$body=$Matches[2]
$pipe=New-Object IO.Pipes.NamedPipeClientStream -ArgumentList '.', $name, ([IO.Pipes.PipeDirection]::InOut), ([IO.Pipes.PipeOptions]::None), ([Security.Principal.TokenImpersonationLevel]::Anonymous)
try {
    $pipe.Connect(3000)
    $bytes=[Text.Encoding]::ASCII.GetBytes($body+[char]10)
    $pipe.Write($bytes,0,$bytes.Length)
    $line=New-Object Text.StringBuilder
    while ($line.Length -le 60000) {
        $n=$pipe.ReadByte()
        if ($n -lt 0) { exit 34 }
        if ($n -eq 10) { [Console]::WriteLine($line.ToString()); exit 0 }
        [void]$line.Append([char]$n)
    }
    exit 35
} catch { exit 33 } finally { $pipe.Dispose() }
"""


DESKTOP_BRIDGE = "notifications/wbsm/desktop-bridge-v2"
# The OpenSSH banner can be slow on a busy Windows desktop. This applies only
# to the desktop handoff and lookup, never to task or approval lifetimes.
DESKTOP_SSH_TIMEOUT = 30
LIST_CHANGED = '{"jsonrpc":"2.0","method":"notifications/tools/list_changed"}'


def desktop_args(name):
    if not re.fullmatch("wbsm-cua-[0-9a-f]{32}", name):
        raise ValueError("Invalid pipe")
    script = """
$ErrorActionPreference='Stop'
$p=[IO.Pipes.NamedPipeClientStream]::new('.', 'PIPE_NAME', [IO.Pipes.PipeDirection]::InOut,
    [IO.Pipes.PipeOptions]::None,[Security.Principal.TokenImpersonationLevel]::Anonymous)
try {
    $p.Connect(4500)
    $utf=[Text.UTF8Encoding]::new($false)
    [Console]::InputEncoding=$utf
    $dst=[IO.StreamWriter]::new([Console]::OpenStandardOutput(),$utf)
    $read=[IO.StreamReader]::new($p,$utf)
    $write=[IO.StreamWriter]::new($p,$utf)
    $write.WriteLine('{"jsonrpc":"2.0","method":"BRIDGE_METHOD"}')
    $write.Flush()
    if ($read.ReadLine() -ne '') { exit 1 }
    $input | ForEach-Object {
        $write.WriteLine([string]$_)
        $write.Flush()
        $reply=$read.ReadLine()
        if ($reply -ceq 'TOOLS_CHANGED') {
            $dst.WriteLine($reply)
            $dst.Flush()
            $reply=$read.ReadLine()
        }
        if ($null -eq $reply) { exit 1 }
        if ($reply) { $dst.WriteLine($reply); $dst.Flush() }
    }
} finally { $p.Dispose() }
""".replace("PIPE_NAME", name).replace("BRIDGE_METHOD", DESKTOP_BRIDGE).replace("TOOLS_CHANGED", LIST_CHANGED)
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-InputFormat", "Text", "-EncodedCommand",
            base64.b64encode(script.encode("utf-16le")).decode("ascii")]


def local_command():
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand",
            base64.b64encode(BRIDGE.encode("utf-16-le")).decode("ascii")]


def _window_exchange(instance, record, timeout):
    """The GUI verifies this worker's process. No SSH or PowerShell frame relay."""
    import _winapi as win
    name = "\\\\.\\pipe\\" + PIPE_PREFIX + instance
    deadline = time.monotonic() + timeout

    def wait(event):
        remaining = max(0, int((deadline - time.monotonic()) * 1000))
        if win.WaitForSingleObject(event.event, remaining) != win.WAIT_OBJECT_0:
            event.cancel()
            event.GetOverlappedResult(True)
            raise TimeoutError("Window pipe timeout.")
        count, error = event.GetOverlappedResult(True)
        if error or not count:
            raise ConnectionError("Window pipe disconnected.")
        return count

    while True:
        try:
            # GENERIC_READ|WRITE, OPEN_EXISTING, OVERLAPPED, anonymous SQOS
            handle = win.CreateFile(name, 0xc0000000, 0, 0, 3, 0x40100000, 0)
            break
        except OSError as exc:
            if exc.winerror != 231 or time.monotonic() >= deadline:
                raise
            time.sleep(.02)
    try:
        pending, _ = win.WriteFile(handle, record + b"\n", overlapped=True)
        if wait(pending) != len(record) + 1:
            raise ConnectionError("Incomplete window request.")
        reply = bytearray()
        while not reply.endswith(b"\n") and len(reply) <= MAX_RESPONSE:
            pending, _ = win.ReadFile(handle, MAX_RESPONSE + 1, overlapped=True)
            wait(pending)
            reply.extend(pending.getbuffer())
        return bytes(reply).strip()
    finally:
        win.CloseHandle(handle)


def call(key, action, args=None, *, operation_id=None, command=None, timeout=18):
    ticket = WINDOW_TICKET.fullmatch(key) if isinstance(key, str) else None
    if ticket and action not in (WINDOW_CAPTURE, WINDOW_PART, *WINDOW_CONTROLS, *APP_ACTIONS):
        raise PermissionError("A window ticket cannot manage WBSM.")
    if action in (*WINDOW_CONTROLS, *APP_ACTIONS) and not ticket:
        raise PermissionError("SSH window controls require an account proof.")
    instance = ticket[1] if ticket else key_instance(key)
    if not isinstance(action, str) or not ACTION.fullmatch(action):
        raise ValueError("Invalid management action.")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("Management arguments must be a JSON object.")
    request = secrets.token_hex(16) if operation_id is None else operation_id
    if not isinstance(request, str) or not IDENT.fullmatch(request):
        raise ValueError("Expected a 32-character lowercase hexadecimal operation ID.")
    nonce = secrets.token_hex(16)
    record = sign(key, b"request:", {"id": request, "nonce": nonce, "time": int(time.time()),
                                      "action": action, "args": args})
    if len(record) > MAX_REQUEST:
        raise ValueError("Request too large. Send a smaller batch.")
    if action in (WINDOW_CAPTURE, WINDOW_PART, *WINDOW_CONTROLS, *APP_ACTIONS):
        if command is not None:
            raise PermissionError("Use the authenticated WBSM window API.")
        reply = _window_exchange(instance, (WINDOW_PREFIX if ticket else b"") + record, timeout)
    else:
        reply = _bridge_exchange(command, instance, record, timeout, request)
    if reply == b"denied":
        if ticket:
            raise PermissionError("SSH window authorization denied or expired.")
        raise PermissionError("Management key rejected. Check the saved key for this instance.")
    if len(reply) > MAX_RESPONSE:
        raise ValueError("Management response too large.")
    data = verify(key, b"response:", reply)
    if data.pop("nonce", None) != nonce:
        raise PermissionError("The management response belongs to another request.")
    return data


def client_env():
    """Keep API and management credentials out of SSH child processes and hooks."""
    return {k: v for k, v in os.environ.items()
            if not k.upper().startswith(("WBSM_MANAGEMENT_KEY", "WBSM_API_KEY")) and k.upper() != "API_KEY"}


def _bridge_exchange(command, instance, record, timeout, request):
    env = client_env()
    result = subprocess.run(command or local_command(), input=instance.encode() + b" " + record + b"\n", env=env,
                            capture_output=True, timeout=timeout, shell=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or not result.stdout:
        detail = {
            33: "WBSM management is offline or this account is not enrolled. Check the instance, SSH account and WBSM status.",
            34: "Management channel closed. Check the management key, instance or running WBSM.",
            255: "SSH failed. Check the alias, host fingerprint, port and authorized SSH key.",
        }.get(result.returncode, "No management response. Check SSH and the WBSM session.")
        raise ConnectionError(detail + " Check operation " + request + " before retrying a change.")
    return result.stdout.strip()


def _window_image(key, ident, app=None):
    """Collect a single signed response in memory. Never repeat the capture."""
    ident = ident or secrets.token_hex(16)
    reply = (call(key, APP_CAPTURE, {"grant":app}, operation_id=ident, timeout=10) if app else
             call(key, WINDOW_CAPTURE, operation_id=ident, timeout=10))
    if reply.get("operationId") != ident or reply.get("state") not in ("running", "succeeded"):
        return reply
    parts = []
    offset = 0
    deadline = time.monotonic() + 80
    while time.monotonic() < deadline:
        part = call(key, WINDOW_PART, {"id": ident, "offset": offset}, timeout=10)
        if part.get("status") == 202:
            time.sleep(.25)
            continue
        if part.get("error"):
            return part
        data = part.get("data")
        if (part.get("operationId") != ident or part.get("offset") != offset or not isinstance(data, str)
                or not 0 < len(data) <= WINDOW_PART_SIZE or offset + len(data) > MAX_WINDOW_DATA):
            raise ValueError("Invalid window response.")
        parts.append(data)
        offset += len(data)
        if part.get("last") is True:
            return {"operationId": ident, "target": "app-"+app if app else "wbsm-main-window", "data": "".join(parts)}
    raise TimeoutError("Window response timed out.")


def _apply_owner_consent(root, payload):
    # Dedicated local EXE bridge. No generic management commands, grants,
    # window handles or application names are accepted here.
    key, ident = payload["key"], payload["id"]
    consent = OWNER_CONSENT.fullmatch(key) if isinstance(key, str) else None
    if (not consent or consent[1] != instance_id(root)
            or set(payload) != {"key", "id", "action"} or payload["action"] != OWNER_APPLY
            or not isinstance(ident, str) or not IDENT.fullmatch(ident)):
        raise PermissionError("Invalid owner consent.")
    record = OWNER_APPLY_PREFIX + ident.encode("ascii") + b":" + sign(key, b"consent:", {"id": ident})
    reply = _window_exchange(consent[1], record, 15)
    if reply == b"denied":
        raise PermissionError("Invalid or expired owner consent.")
    return verify(key, b"consent-result:", reply)


def local_worker(root, stdin, stdout):
    """Consume credentials only through a private child stdin, never argv."""
    try:
        payload = json.loads(stdin.readline(32769))
        key = payload["key"]
        ticket = WINDOW_TICKET.fullmatch(key) if isinstance(key, str) else None
        if ticket and payload.get("action") not in (WINDOW_CAPTURE, *WINDOW_CONTROLS, *APP_ACTIONS):
            raise PermissionError("Invalid window ticket scope.")
        if payload.get("action") == OWNER_APPLY:
            data = _apply_owner_consent(root, payload)
            print(json.dumps(data, ensure_ascii=True), file=stdout, flush=True)
            return 0
        if (ticket[1] if ticket else key_instance(key)) != instance_id(root):
            raise PermissionError("The management key belongs to another instance.")
        if payload["action"] in (WINDOW_CAPTURE, *WINDOW_CONTROLS):
            if set(payload) - {"key", "id", "action", "args"} or payload.get("args", {}) != {}:
                raise ValueError("The main window cannot be selected by the caller.")
        if payload["action"] in APP_ACTIONS:
            if not ticket:
                raise PermissionError("Use an SSH application proof.")
            if (set(payload) - {"key", "id", "action", "args"}
                    or not valid_app_args(payload["action"], payload.get("args", {}))):
                raise ValueError("Invalid application grant.")
        if payload["action"] == APP_CAPTURE:
            data = _window_image(key, payload.get("id"), payload["args"]["grant"])
        elif payload["action"] == WINDOW_CAPTURE:
            data = _window_image(key, payload.get("id"))
        else:
            data = call(key, payload["action"], payload.get("args"), operation_id=payload.get("id"),
                        timeout=9)
    except PermissionError as exc:
        data = {"error": str(exc), "status": 403}
    except (KeyError, TypeError, ValueError, RecursionError):
        data = {"error": "Invalid management request or key.", "status": 400}
    except (OSError, subprocess.SubprocessError):
        data = {"error": "Management unavailable. Check the running instance and its authorization.", "status": 503}
    print(json.dumps(data, ensure_ascii=True), file=stdout, flush=True)
    return 0
