"""Review a WBSM snapshot request as the Windows desktop owner on a trusted controller."""
import argparse
import json
import re
import subprocess
import sys
import time

import remote_cli as cli


# The server checks the pipe writer's Windows SID. This bridge has no general
# management operation, key enrollment, shell input, image or screenshot API.
_BRIDGE = r"""
$item=[Console]::ReadLine() | ConvertFrom-Json
if ($env:COMPUTERNAME -ne $item.machine) { exit 44 }
if ($item.instance -cnotmatch '^[0-9a-f]{20}$' -or
    $item.record -cnotmatch '^wbsm-owner-(?:(?:review|deny)-v1:[0-9a-f]{32}|approve-v1:[0-9a-f]{32}:[0-9a-f]{32}|revoke-v1:[0-9a-f]{16})$') { exit 45 }
$pipe=[IO.Pipes.NamedPipeClientStream]::new('.',('wbsm-maintenance-'+$item.instance),3,0,[Security.Principal.TokenImpersonationLevel]::Identification)
try {
    $pipe.Connect(4000)
    $data=[Text.Encoding]::ASCII.GetBytes($item.record+[char]10)
    $pipe.Write($data,0,$data.Length)
    $pipe.Flush()
    $line=New-Object Text.StringBuilder
    while ($line.Length -lt 8192) {
        $ch=$pipe.ReadByte()
        if ($ch -eq 10) { [Console]::WriteLine($line.ToString()); exit 0 }
        if ($ch -lt 32 -or $ch -gt 126) { exit 46 }
        [void]$line.Append([char]$ch)
    }
    exit 46
} catch { exit 47 } finally { $pipe.Dispose() }
"""

_ERRORS = {
    "denied": "Use a separate, enrolled SSH login for the Windows desktop owner.",
    "busy": "WBSM is busy. Check the request status before trying again.",
    "request-unavailable": "The request is missing, expired or already handled.",
    "window-unavailable": "No unique, eligible application window is available.",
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


def _exchange(alias, profile, record):
    cmd = cli.command_arguments(alias, _BRIDGE, profile=profile, connect_timeout=30)
    cmd[2:2] = ["-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no"]
    data = dict(machine=profile["machine"], instance=profile["instance"], record=record)
    proc = subprocess.run(cmd, input=json.dumps(data).encode("ascii") + b"\n", shell=False,
                          env=cli._client_env(), capture_output=True, timeout=90,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ApprovalError({
            44: "Windows host name mismatch. Check the pinned alias.",
            47: "Check the desktop owner account, WBSM instance and management listener.",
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


def _review(alias, profile, ident):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ApprovalError("Open a local interactive terminal to review and confirm this request.")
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
    return _exchange(alias, profile, "wbsm-owner-approve-v1:" + ident + ":" + row["challenge"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("owner", help="Enrolled SSH alias for the independent Windows desktop owner")
    parser.add_argument("request", nargs="?", help="32-digit hexadecimal application request ID")
    parser.add_argument("--instance", help="Verified WBSM instance ID if the alias has no management pin")
    parser.add_argument("--deny", action="store_true", help="Deny this request without showing window details")
    parser.add_argument("--revoke", metavar="GRANT", help="Revoke an existing controller-approved grant")
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        parser.error("Unexpected arguments. See --help for supported options.")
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
            result = _review(args.owner, profile, args.request)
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
