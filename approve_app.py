"""Review a WBSM snapshot request as the Windows desktop owner on a trusted controller."""
import argparse
import json
import os
import re
import subprocess
import sys
import time

import remote_cli as cli


# The server checks the pipe writer's Windows SID. This bridge has no general
# management operation, key enrollment, shell input, image or screenshot API.
_OWNER_PIPE = r"""
$item=[Console]::ReadLine() | ConvertFrom-Json
if ($env:COMPUTERNAME -ne $item.machine) { exit 44 }
if ($item.instance -cnotmatch '\A[0-9a-f]{20}\z' -or
    $item.record -cnotmatch '\Awbsm-owner-@record@\z') { exit 45 }
$pipe=[IO.Pipes.NamedPipeClientStream]::new('.',('wbsm-maintenance-'+$item.instance),3,0,[Security.Principal.TokenImpersonationLevel]::Identification)
try {
    $pipe.Connect(4000)
    $data=[Text.Encoding]::ASCII.GetBytes($item.record+[char]10)
    $pipe.Write($data,0,$data.Length)
    $pipe.Flush()
    $line=New-Object Text.StringBuilder
    while ($line.Length -lt 8192) {
        $ch=$pipe.ReadByte()
        if ($ch -eq 10) { break }
        if ($ch -lt 32 -or $ch -gt 126) { exit 46 }
        [void]$line.Append([char]$ch)
    }
    if ($ch -ne 10) { exit 46 }
} catch { exit 47 } finally { $pipe.Dispose() }
"""

_BRIDGE = _OWNER_PIPE.replace(
    "@record@", r"(?:(?:review|deny)-v1:[0-9a-f]{32}|approve-v1:[0-9a-f]{32}:[0-9a-f]{32}|revoke-v1:[0-9a-f]{16})"
) + "[Console]::WriteLine($line.ToString())"

# The proof stays in this SSH process. Only a validated receipt goes back to
# the controller, even if the local API returns a diagnostic or a redirect.
_CONSENT_BRIDGE = _OWNER_PIPE.replace("@record@", r"consent-v1:[0-9a-f]{32}:[0-9a-f]{32}") + r"""
if ($line.ToString() -cmatch '\A\{\s*"error"\s*:\s*"app-elevated"\s*\}\z') { exit 50 }
if ($line.ToString() -cnotmatch ('\A\{\s*"proof"\s*:\s*"(wbsm-o1-'+$item.instance+'-[A-Za-z0-9_-]{43})"\s*\}\z')) { exit 48 }
$proof=$Matches[1]
$id=$item.record.Split(':')[1]
try {
    $req=[Net.HttpWebRequest]::Create('http://127.0.0.1:'+[int]$item.port+'/remote-access/desktop/apps/requests/'+$id+'/approve')
    $req.Method='POST'
    $req.ContentLength=0
    $req.AllowAutoRedirect=$false
    $req.Proxy=$null
    $req.Timeout=45000
    $req.ReadWriteTimeout=45000
    $req.Headers['X-WBSM-Owner-Consent']=$proof
    $req.Headers['X-API-Key']=$item.primary
    $res=$req.GetResponse()
    if ([int]$res.StatusCode -ne 200 -or $res.ContentType -notlike 'application/json*' -or
        $res.ContentLength -lt 1 -or $res.ContentLength -gt 512) { exit 46 }
    $body=([IO.StreamReader]::new($res.GetResponseStream())).ReadToEnd()
    $field='(?:"requestId"\s*:\s*"'+$id+'"|"state"\s*:\s*"approved"|"grant"\s*:\s*"[a-f0-9]{16}")'
    if ($body -cnotmatch ('\A\{\s*'+$field+'(\s*,\s*'+$field+'){2}\s*\}\z')) { exit 46 }
    [Console]::WriteLine($body)
} catch { exit 49 } finally { if ($res) { $res.Close() } }
"""

_ERRORS = {
    "denied": "Use a separate, enrolled SSH login for the Windows desktop owner.",
    "busy": "WBSM is busy. Check the request status before trying again.",
    "request-unavailable": "The request is missing, expired or already handled.",
    "window-unavailable": "No unique, eligible application window is available.",
    "app-elevated": "Remote approval requires the target app to run as a standard Windows user. "
                    "Running WBSM as administrator will not help. On supported systems the desktop owner can "
                    "use Add apps > Windows picker locally, select the same window and save for this session only.",
    "authorization-changed": "The application or authorization changed. Review a fresh request.",
    "owner-unavailable": "The desktop owner could not be verified.",
    "approval-failed": "WBSM could not commit this change. Check the saved grants.",
    "grant-unavailable": "This grant is unavailable for remote revocation.",
}


class ApprovalError(Exception):
    """Only fixed messages from this client are safe to display."""


def _unique_fields(fields):
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ApprovalError("Repeated fields in the approval data.")
    return obj


def _matches(pattern, value):
    return isinstance(value, str) and bool(re.fullmatch(pattern, value))


def _profile(alias, instance):
    if (not _matches(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", alias)
            or re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", alias.split(".")[0], re.I)):
        raise ApprovalError("Use a registered WBSM owner alias.")
    path = cli._profile_path(alias)
    if not path.is_file():
        raise ApprovalError("Register the desktop owner's SSH alias first.")
    profile = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_fields)
    if not isinstance(profile, dict) or not _matches(r"[\w.-]{1,63}", profile.get("machine")):
        raise ApprovalError("Invalid owner host profile.")
    pin = profile.get("instance") if instance is None else instance
    if (not _matches(r"[a-f0-9]{20}", pin)
            or any(profile.get(k) not in (None, pin) for k in ("instance", "desktopHealthInstance"))):
        raise ApprovalError("Check the management instance pin or specify the verified --instance.")
    profile["instance"] = pin
    cli._endpoint(alias, profile)  # Check account, IPv4, port and per-host key pin.
    return profile


def _exchange(alias, profile, record, *, api_port=None, primary=None):
    script = _BRIDGE if api_port is None else _CONSENT_BRIDGE
    cmd = cli.command_arguments(alias, script, profile=profile, connect_timeout=30)
    cmd[2:2] = ["-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no"]
    data = dict(machine=profile["machine"], instance=profile["instance"], record=record)
    if api_port is not None:
        data.update(port=api_port, primary=primary)
    proc = subprocess.run(cmd, input=json.dumps(data).encode("ascii") + b"\n", shell=False,
                          env=cli._client_env(), capture_output=True, timeout=90,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ApprovalError({
            44: "Windows host name mismatch. Check the pinned alias.",
            47: "Check the desktop owner account, WBSM instance and management listener.",
            48: "Owner consent was declined or unavailable. No API approval sent.",
            49: "No verified API receipt. Check the current grants before retrying.",
            50: _ERRORS["app-elevated"],
            255: "SSH failed. Verify the owner's SSH key and host pin.",
        }.get(proc.returncode, "No valid WBSM receipt. Check the grant before retrying."))
    line = proc.stdout.removesuffix(b"\n").removesuffix(b"\r")
    if line == b"denied":
        raise ApprovalError(_ERRORS["denied"])
    if not re.fullmatch(rb"[ -~]{1,8192}", line):
        raise ApprovalError("Invalid owner response.")
    reply = json.loads(line, object_pairs_hook=_unique_fields)
    if not isinstance(reply, dict):
        raise ApprovalError("Invalid owner response.")
    if "error" in reply:
        raise ApprovalError(_ERRORS.get(reply["error"], "WBSM declined this operation."))
    return reply


def _review(alias, profile, ident, *, api_port=None):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ApprovalError("Open a local interactive terminal to review and confirm this request.")
    if api_port is not None:
        suffix = re.sub("[^A-Z0-9]", "_", alias.upper())
        primary = os.environ.get("WBSM_API_KEY_" + suffix) or os.environ.get("WBSM_API_KEY", "")
        if primary == "change-me-in-production" or not _matches(r"[!-~]{16,}", primary):
            raise ApprovalError("Set a custom WBSM_API_KEY or alias-specific primary API key for --via-api.")
    row = _exchange(alias, profile, "wbsm-owner-review-v1:" + ident)
    if (set(row) != {"requestId", "app", "state", "expiresAt", "account", "windowTitle", "sha256", "challenge"}
            or row["requestId"] != ident or row["state"] != "review"
            or type(row["expiresAt"]) is not int or row["expiresAt"] <= time.time()
            or not _matches("[0-9a-f]{32}", row["challenge"])
            or not _matches("[0-9a-f]{64}", row["sha256"])
            or not _matches(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,63}\.[eE][xX][eE]", row["app"])
            or ".." in row["app"]
            or not _matches(r"[A-Za-z0-9_.][A-Za-z0-9_.-]{0,19}", row["account"])
            or row["account"].casefold() == profile["account"].casefold()
            or not isinstance(row["windowTitle"], str) or not row["windowTitle"].isprintable()
            or not row["windowTitle"].strip() or len(row["windowTitle"]) > 510):
        raise ApprovalError("Invalid, expired or self-issued request. No approval sent.")
    phrase = "APPROVE " + ident[-8:]
    print(f"主机 / Host  {profile['machine']} ({profile['host']}:{profile['port']})\n"
          f"实例 / Instance  {profile['instance']}\n"
          f"申请 / Request  {ident}\n"
          f"审批人 / Owner  {profile['account']}\n"
          f"申请账号 / Grantee  {row['account']}\n"
          f"应用 / App  {row['app']}\n"
          f"窗口 / Window  {json.dumps(row['windowTitle'], ensure_ascii=False)}\n"
          f"SHA-256  {row['sha256']}\n"
          "批准后，该申请账号的所有 SSH 登录均可多次只读截图。窗口内容可能变化，请勿批准敏感窗口。\n"
          "All SSH logins to this account can repeatedly capture this window. Contents may change.\n"
          f"输入以下内容批准，直接回车取消 / Type to approve or press Enter to cancel  {phrase}",
          file=sys.stderr, flush=True)
    if sys.stdin.readline(64).rstrip("\r\n") != phrase or row["expiresAt"] <= time.time():
        raise ApprovalError("Cancelled or expired. No approval sent.")
    if api_port is not None:
        return _exchange(alias, profile, "wbsm-owner-consent-v1:" + ident + ":" + row["challenge"],
                         api_port=api_port, primary=primary)
    return _exchange(alias, profile, "wbsm-owner-approve-v1:" + ident + ":" + row["challenge"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("owner", help="Enrolled SSH alias for the independent Windows desktop owner")
    parser.add_argument("request", nargs="?", help="32-digit hexadecimal application request ID")
    parser.add_argument("--instance", help="Verified WBSM instance ID if the alias has no management pin")
    parser.add_argument("--via-api", action="store_true",
                        help="After owner confirmation, approve through the target's loopback API using WBSM_API_KEY")
    parser.add_argument("--api-port", help="Target loopback API port for --via-api (default 8765)")
    parser.add_argument("--deny", action="store_true", help="Deny this request without showing window details")
    parser.add_argument("--revoke", metavar="GRANT", help="Revoke an existing controller-approved grant")
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        parser.error("Unexpected arguments. See --help for supported options.")
    if args.via_api and (args.deny or args.revoke is not None):
        parser.error("--via-api is only available for approval")
    if args.api_port is not None and (not args.via_api or not _matches("[0-9]{1,5}", args.api_port)
                                      or not 1 <= int(args.api_port) <= 65535):
        parser.error("--api-port requires --via-api and a port from 1 to 65535")
    if args.revoke is not None:
        if args.deny or args.request is not None or not _matches("[a-f0-9]{16}", args.revoke):
            parser.error("--revoke accepts a single grant ID and no request ID")
    elif not _matches("[a-f0-9]{32}", args.request):
        parser.error("Provide one application request ID")
    try:
        profile = _profile(args.owner, args.instance)
        if args.revoke:
            result = _exchange(args.owner, profile, "wbsm-owner-revoke-v1:" + args.revoke)
            expected = dict(state="revoked", grant=args.revoke)
        elif args.deny:
            result = _exchange(args.owner, profile, "wbsm-owner-deny-v1:" + args.request)
            expected = dict(state="denied", requestId=args.request)
        else:
            port = int(args.api_port or 8765) if args.via_api else None
            result = _review(args.owner, profile, args.request, api_port=port)
            if not _matches("[a-f0-9]{16}", result.get("grant")):
                raise ApprovalError("Invalid grant receipt. Check the saved grants.")
            expected = dict(state="approved", requestId=args.request, grant=result["grant"])
        if result != expected:
            raise ApprovalError("Receipt mismatch. Check the saved grants before retrying.")
        print(json.dumps(expected))
        return 0
    except ApprovalError as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, KeyError, TypeError, ValueError, RecursionError, subprocess.SubprocessError, KeyboardInterrupt):
        print("Owner review interrupted or unavailable. Verify the profile and current grants.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
