"""Windows OpenSSH enrollment UI."""

import base64
import ctypes
from ctypes import wintypes
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, simpledialog, ttk
import winreg

import browser_runtime
import desktop_mcp
import cua_session
import cua_ui
from managed_dialog import ManagedDialog
from secret_ui import SecretField, show_secret


def _desktop_mcp_root():
    return _browser_root().parent / "Windows-MCP"


def _browser_root():
    return Path(os.environ["LOCALAPPDATA"]) / "WindowsBatchScriptManager" / "Browser"


def _probe_browser(runtime, executable, account):
    probe = runtime / "browser_probe.cjs"
    if not probe.exists():
        shutil.copyfile(Path(__file__).with_name(probe.name), probe)
    system = Path(os.environ["SystemRoot"]) / "System32"
    grant = subprocess.run(
        [str(system / "icacls.exe"), str(runtime), "/grant",
         f"{os.environ['COMPUTERNAME']}\\{account}:(OI)(CI)(RX)"],
        capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if grant.returncode:
        raise OSError("Could not grant the remote account read access to the browser runtime.")
    try:
        result = _configure({
            "action": "browser-probe",
            "account": account,
            "runtime": str(runtime),
            "node": browser_runtime.NODE.as_posix(),
            "browser": str(executable),
        }, elevate=not ctypes.windll.shell32.IsUserAnAdmin(), timeout=125)
    except subprocess.TimeoutExpired as error:
        raise OSError("浏览器验收超时，请检查 Windows 权限提示和本机 SSH 服务。 / Browser verification timed out.") from error
    if result.get("error"):
        raise OSError(result["error"])
    if result.get("exitCode") == 1:
        detail = result.get("detail", "")[:600]
        raise RuntimeError(f"Playwright could not open a blank page as the remote account. {detail}")
    if result.get("exitCode") != 0:
        raise OSError(f"Browser verification returned an unexpected result: {result.get('exitCode')}.")


def _browser_handoff(account):
    root = _browser_root()
    record = browser_runtime.active_runtime(root)
    if not record or record.get("account") != account:
        return {"status": "not-ready"}
    runtime = root / record["directory"]
    if not isinstance(record.get("browser"), str) or record.get("browserSource") not in ("system", "download"):
        return {"status": "not-ready"}
    executable = runtime / record["browser"]
    probe = runtime / "browser_probe.cjs"
    node = runtime / browser_runtime.NODE
    playwright = runtime / browser_runtime.PLAYWRIGHT
    if not all(path.is_file() for path in (node, probe, executable, playwright / "package.json")):
        return {"status": "not-ready"}
    if (runtime / "stopped").exists():
        return {"status": "stopped", "playwrightVersion": record.get("version", browser_runtime.VERSION)}
    command = f"& {_literal(node)} --preserve-symlinks --preserve-symlinks-main " + " ".join(
        map(_literal, (probe, runtime, executable, "https://example.com")))
    session = {}
    try:
        skill_path = Path(__file__).parent / "skills" / "wbsm-browser" / "SKILL.md"
        if "WBSM_BROWSER_SESSION_V1" in probe.read_text(encoding="utf-8"):
            session = {
                "captureProtocolVersion": 1,
                "powerShellSessionCommand": command.removesuffix(_literal("https://example.com")) + _literal("--session"),
                "skill": skill_path.read_text(encoding="utf-8"),
            }
    except OSError:
        pass
    return {
        "status": "ready", "playwrightVersion": record.get("version", browser_runtime.VERSION),
        "browserSource": record["browserSource"],
        "nodeExecutable": str(node),
        "playwrightModule": str(playwright),
        "browserExecutable": str(executable),
        "launchOptions": {"executablePath": str(executable), "headless": True},
        "powerShellScreenshotExample": command,
        "powerShellNamedProfileExample": command + " 'waf'",
        "profileDirectory": "WBSM-Browser-Profiles",
        "sftpDirectory": "WBSM-Screenshots",
        **session,
    }


def _literal(value):
    return "'" + str(value).replace("'", "''") + "'"

def _powershell_path():
    return Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"


def _service_status():
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.OpenSCManagerW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    api.OpenSCManagerW.restype = wintypes.HANDLE
    api.OpenServiceW.argtypes = (wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD)
    api.OpenServiceW.restype = wintypes.HANDLE
    api.CloseServiceHandle.argtypes = (wintypes.HANDLE,)
    api.CloseServiceHandle.restype = wintypes.BOOL
    api.QueryServiceStatus.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    api.QueryServiceStatus.restype = wintypes.BOOL
    manager = api.OpenSCManagerW(None, None, 0x0001)  # SC_MANAGER_CONNECT
    if not manager:
        return "Unknown"
    try:
        service = api.OpenServiceW(manager, "sshd", 0x0004)  # SERVICE_QUERY_STATUS
        if not service:
            return "Missing" if ctypes.get_last_error() == 1060 else "Unknown"
        try:
            status = (wintypes.DWORD * 7)()  # SERVICE_STATUS
            if not api.QueryServiceStatus(service, status):
                return "Unknown"
            return {
                1: "Stopped", 2: "StartPending", 3: "StopPending", 4: "Running",
                5: "ContinuePending", 6: "PausePending", 7: "Paused",
            }.get(status[1], "Unknown")
        finally:
            api.CloseServiceHandle(service)
    finally:
        api.CloseServiceHandle(manager)


def _bundled_installer():
    installers = list((Path(__file__).resolve().parent / "openssh-installer").glob("*.msi"))
    return installers[0] if len(installers) == 1 else None


def _configure(request, *, elevate=True, timeout=None):
    root = Path(__file__).resolve().parent
    installer = _bundled_installer()
    request["installer"] = str(installer) if installer else ""
    with tempfile.TemporaryDirectory(prefix="wbsm-ssh-") as directory:
        request_file = Path(directory) / "request.json"
        result_file = Path(directory) / "result.json"
        request_file.write_text(json.dumps(request), encoding="utf-8")
        # Keep the response file owned by the unelevated caller.
        result_file.touch(exist_ok=False)
        action = request.get("action", "request")
        if not (root / "remote_access.ps1").is_file():
            return {"error": f"[OpenSSH/{action}] 缺少 remote_access.ps1 / Missing setup script."}
        # Catch errors that occur before the script's own result handler can run.
        command = (
            "$ErrorActionPreference='Stop'; try { "
            f"& {_literal(root / 'remote_access.ps1')} "
            f"-RequestPath {_literal(request_file)} -ResultPath {_literal(result_file)}"
            " } catch { "
            "$detail = 'PowerShell: ' + $_.Exception.GetType().Name + ' (' + $_.CategoryInfo.Category + ') line ' + $_.InvocationInfo.ScriptLineNumber; "
            f"[IO.File]::WriteAllText({_literal(result_file)}, (ConvertTo-Json -InputObject @{{error=$detail}} -Compress)); exit 1 }}"
        )
        encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
        launcher = (
            "$ErrorActionPreference = 'Stop'; "
            "try { $p = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') "
            f"-ArgumentList '-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {encoded}' "
            "-Verb RunAs -Wait -PassThru; exit $p.ExitCode } catch { "
            "$e=$_.Exception; while ($e.InnerException) { $e=$e.InnerException }; "
            "if ($e.NativeErrorCode -eq 1223 -or $e.HResult -eq -2147023673) { exit 1223 }; "
            "if ($e.NativeErrorCode) { [Console]::Error.WriteLine('WBSM_LAUNCH:'+$e.NativeErrorCode) }; exit 125 }"
        )
        needs_uac = elevate and not ctypes.windll.shell32.IsUserAnAdmin()
        invocation = ["-Command", launcher] if needs_uac else ["-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]
        process = subprocess.run(
            [str(_powershell_path()), "-NoProfile", "-NonInteractive", *invocation],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=25 if timeout is None and not elevate else timeout,
        )
        prefix = f"[OpenSSH/{action}] "
        try:
            raw = result_file.read_text(encoding="utf-8-sig").strip()
            if raw:
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ValueError()
                if result.get("error") and not str(result["error"]).startswith("[OpenSSH/"):
                    result["error"] = prefix + str(result["error"])
                return result
        except (ValueError, OSError) as error:
            return {"error": prefix + f"读取结果失败 / Cannot read response ({type(error).__name__})."}
        if needs_uac and process.returncode == 1223:
            return {"error": prefix + "已取消管理员授权，可重试。 / Administrator prompt cancelled. Retry when ready."}
        # Do not copy command lines or raw stderr into the UI.
        code = re.search(rb"WBSM_LAUNCH:(\d+)", process.stderr or b"")
        if needs_uac and process.returncode == 125:
            reason = "无法启动管理员进程 / Elevation failed"
        else:
            reason = "PowerShell 未写回结果，请检查脚本执行策略和临时目录权限 / Missing PowerShell response"
        number = int(code[1]) if code else process.returncode
        return {"error": prefix + f"{reason} ({number})."}


def import_ssh_key(account, public_key, *, expected_sid=None):
    if not isinstance(account, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,19}", account):
        raise ValueError("Provide the current WBSM remote account.")
    if not isinstance(public_key, str) or not 1 <= len(public_key) <= 16384 or not re.fullmatch(
        r"(?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) [A-Za-z0-9+/]+={0,2}(?: [^\x00-\x1f\x7f]+)?",
        public_key,
    ):
        raise ValueError("Provide one OpenSSH public key line.")
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise PermissionError("This WBSM process has no Windows authorization to import SSH keys.")
    request = {"action": "key", "account": account, "publicKey": public_key}
    if expected_sid is not None:
        request["expectedSid"] = expected_sid
    result = _configure(request, elevate=False)
    if error := result.get("error"):
        raise OSError(error)
    return {"account": result["account"], "importedKeyFingerprint": result["importedKeyFingerprint"]}


def starts_with_wbsm():
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\sshd") as key:
            return winreg.QueryValueEx(key, "WbsmStartWithApp")[0] == 1
    except OSError:
        return None


def _load_connection_info(*, identity_only=False):
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WindowsBatchScriptManager\RemoteAccess",
            access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            info = json.loads(winreg.QueryValueEx(key, "ConnectionInfo")[0])
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(info, dict) or info.get("enabled") is not True:
        return info if isinstance(info, dict) else {}
    info.pop("password", None)
    if not info.get("account") or not info.get("host"):
        return {}
    if identity_only:
        return info
    info["addresses"] = _connection_addresses(info)
    try:
        addresses = list(dict.fromkeys(
            item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
            if not item[4][0].startswith(("127.", "169.254."))
        ))
        if addresses:
            # DHCP changes should not leave the original address as the default.
            info["addresses"] = list(dict.fromkeys([*addresses, *info["addresses"]]))
    except OSError:
        pass
    info["forwarding"] = _forward_status(info)
    return info


PRODUCTION_APPROVAL_INSTRUCTIONS = (
    "【WBSM 生产远程操作约定】\n"
    "先确认目标主机、账号和连接入口，并核对 SSH 主机指纹。目标不明确或指纹无法核对时，停止并询问。"
    "只读检查可直接执行。命令串接、管道和重定向按整条命令的实际影响判断。\n"
    "上传文件（含临时文件）、覆盖文件、修改配置、启停或重启业务任务前，先提交操作单。"
    "写明编号、目标主机和入口、绝对路径、逐条命令、影响范围、预计中断、备份位置和回滚步骤。"
    "路径应在已确认的授权范围内。另等一轮明确回复「批准 <操作单编号>」后才执行。"
    "批准仅对该操作单有效。目标、路径、命令或影响范围改变时，重新提交操作单。\n"
    "删除业务数据、修改 ACL 或防火墙、操作系统服务、修改注册表、格式化磁盘等高风险操作，"
    "默认暂停。确有必要时，在操作单中单独说明原因、影响与恢复方法，获批后再就具体高风险动作二次确认。"
    "提权、下载后执行或组合命令按其中影响最大的步骤审批。\n"
    "执行后报告实际命令、退出码和关键结果，遮盖密码、令牌、私钥及私钥口令。"
    "如果结果偏离操作单，停止后续动作并报告。只执行操作单中明确获批的回滚步骤。"
)


def _detect_tailscale():
    roots = dict.fromkeys(filter(None, (os.environ.get("ProgramW6432"),
                                       os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"))))
    client = next((candidate for root in roots
                   if (candidate := Path(root) / "Tailscale" / "tailscale.exe").is_file()), None)
    if client is None:
        return {"status": "missing"}
    try:
        result = subprocess.run(
            [str(client), "status", "--json", "--peers=false"],
            capture_output=True, timeout=4,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        info = json.loads(result.stdout)
        state = info.get("BackendState")
        if state != "Running":
            return {"status": "disconnected"}
        own = info.get("Self") or {}
        addresses = own.get("TailscaleIPs") or info.get("TailscaleIPs") or []
        network = ipaddress.IPv4Network("100.64.0.0/10")
        address = next((value for value in addresses
                        if ipaddress.ip_address(value) in network), None)
        if address is None:
            return {"status": "unavailable"}
        name = (own.get("DNSName") or "").rstrip(".")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,251}[a-zA-Z0-9]", name):
            name = None
        return {"status": "ready", "address": address, "name": name}
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, TypeError):
        return {"status": "unavailable"}


_TAILSCALE_SETUP = (
    "请从实际执行 SSH 的环境检查所选 Tailscale 地址和端口。"
    "名称无法解析时可用所附 Tailscale IP。控制端若尚未加入同一 tailnet，"
    "请告诉操作者在哪台机器安装并登录 Tailscale：https://tailscale.com/docs/install 。"
    "已加入但端口不通时，检查 tailnet 策略、Windows 防火墙和 OpenSSH 监听。"
    "未经操作者确认，不要切换到其他网络入口。"
)


def _forward_target(host, port):
    host = host.strip().lower()
    port = port.strip()
    if not re.fullmatch(r"[0-9]{1,5}",port) or not 1 <= int(port) <= 65535:
        raise ValueError("端口范围 / Port range 1–65535")
    valid = len(host) <= 253 and host not in ("any","none","0.0.0.0")
    if re.fullmatch(r"[0-9.]+",host):
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            valid = False
    elif not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",p) for p in host.split(".")):
        valid = False
    if not valid:
        raise ValueError("请输入具体的 IPv4 地址或主机名 / Enter a specific IPv4 address or hostname")
    return f"{host}:{int(port)}"


def _saved_targets():
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r"SOFTWARE\WindowsBatchScriptManager\RemoteAccess",
                        access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        try:
            policy = json.loads(winreg.QueryValueEx(key,"Forwarding")[0])
        except FileNotFoundError:
            return []
    if policy.get("mode") in ("api","custom"):
        return [f"127.0.0.1:{p}" for p in policy["ports"]]
    return list(policy.get("targets") or [])


def _forward_status(info):
    policy = info.get("forwarding") or {"mode":"disabled","ports":[]}
    try:
        path = Path(os.environ["ProgramData"]) / "ssh" / "sshd_config"
        settings = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError, KeyError):
        return dict(policy, source="saved")
    matches = re.findall(r"(?ms)^# BEGIN WindowsBatchScriptManager remote access\n(.*?)^# END WindowsBatchScriptManager remote access$",settings)
    unknown = {"mode":"unknown","ports":[]}
    if len(matches)!=1 or not re.search(r"(?im)^Match User "+re.escape(info["account"])+r"$",matches[0]):
        return unknown
    lines = [line.strip().lower() for line in matches[0].splitlines() if line.strip()]
    if "disableforwarding yes" in lines:
        return {"mode":"disabled","ports":[],"share":policy.get("share",True)}
    targets = (policy.get("targets") or []) if policy.get("mode")=="approved" else [
        f"127.0.0.1:{p}" for p in policy.get("ports",[])]
    expected = ["disableforwarding no","allowtcpforwarding local","allowagentforwarding no",
                "allowstreamlocalforwarding no","x11forwarding no",
                "permitopen "+" ".join(targets).lower()]
    if policy.get("mode") in ("api","custom","approved") and targets and lines[-6:] == expected:
        return policy
    return unknown


def _forward_handoff(connection):
    policy = connection.get("forwarding") or {}
    mode = policy.get("mode","disabled")
    if mode=="disabled":
        return "disabled", {}, "WBSM 托管 SSH 账号禁止端口转发。"
    if mode=="approved" and policy.get("targets") and policy.get("share"):
        return mode, {"sshForwarding":{"mode":mode,"targets":policy["targets"],
                       "source":policy.get("source","configuration")}}, (
            "SSH 转发仅限管理员已授权的 sshForwarding.targets，按用户明确要求使用，先核对主机身份和目标授权。")
    ports = policy.get("ports")
    if (mode not in ("api","custom") or not ports or not policy.get("share") or
            any(type(p) is not int or not 1 <= p <= 65535 for p in ports)):
        return "unknown", {}, "未提供转发授权，请勿建立隧道。"
    return mode, {"sshForwarding":{"mode":mode,"target":"127.0.0.1","ports":ports,
            "source":policy.get("source","configuration")}}, (
        "仅在用户要求时使用 SSH 本地转发，先核对主机指纹。沿用已验证的 SSH 连接参数，在主机名前加入 "
        "-N -o ExitOnForwardFailure=yes -L 127.0.0.1:<空闲本地端口>:127.0.0.1:<授权端口>。"
        "目标端口只从 sshForwarding.ports 选择，确认目标服务和实例，实际请求验证，结束后关闭隧道。API 仍需按配置鉴权。")


def _entries(value):
    """PowerShell may serialize a single result as a scalar."""
    return value if isinstance(value, (list, tuple)) else [] if value is None else [value]


def _connection_addresses(connection):
    addresses = []
    for value in _entries(connection.get("addresses")):
        if not isinstance(value, str):
            continue
        try:
            address = ipaddress.IPv4Address(value.strip())
        except ValueError:
            continue
        if not address.is_unspecified and not address.is_multicast:
            addresses.append(str(address))
    return list(dict.fromkeys(addresses))


def _connection_ports(connection):
    ports = []
    for value in _entries(connection.get("ports")) or [22]:
        if isinstance(value, str) and re.fullmatch("[0-9]{1,5}", value):
            value = int(value)
        if type(value) is int and 1 <= value <= 65535:
            ports.append(value)
    return list(dict.fromkeys(ports))


def _ssh_endpoints(connection, tailscale=None):
    hosts = _connection_addresses(connection) or [connection["host"]]
    if tailscale:
        hosts = list(dict.fromkeys(filter(None, (tailscale.get("name"), tailscale["address"]))))
    return [(host, port) for host in hosts for port in _connection_ports(connection)]


def _connection_handoff(connection, detected_public_ip=None, *, tailscale=None, service_status="Unknown", task_api=None,
                        app_share=None, desktop_endpoint=None, management=None, health_instance=None):
    addresses = _connection_addresses(connection)
    endpoints = _ssh_endpoints(connection, tailscale)
    # Use the same selection for the SSH copy button, AI handoff and Cua.
    if desktop_endpoint in endpoints:
        endpoints.remove(desktop_endpoint)
        endpoints.insert(0, desktop_endpoint)
    public_addresses = [
        address for address in addresses
        if ipaddress.IPv4Address(address).is_global and not ipaddress.IPv4Address(address).is_multicast
    ]
    ports = _connection_ports(connection)
    account = connection["account"]
    browser = _browser_handoff(account)
    available = service_status == "Running" and connection.get("enabled") and endpoints
    desktop = cua_session.session_inventory(account, app_share if available else None)
    if desktop["remote"] == "waiting":
        try:
            host, port = endpoints[0]
            config = cua_session.ssh_config(account, host, port, app_share.name)
            command = cua_session.codex_command(config, app_share.name)
            if app_share.state == "waiting" and not app_share.stop.is_set():
                desktop.update(endpoint=f"{host}:{port}", mcpConfig=config, codexCommand=command)
            else:
                desktop = cua_session.session_inventory(account, app_share)
        except (OSError, ValueError, TypeError, OverflowError):
            desktop.update(remote="check-account-or-endpoint", controlAllowed=False)
    desktop["windowsMcpInstalled"] = desktop_mcp.is_ready(_desktop_mcp_root())
    try:
        detected_ip = ipaddress.ip_address(detected_public_ip)
    except ValueError:
        detected_ip = None
    outbound = (
        {"outboundPublicIp": str(detected_ip)}
        if detected_ip and detected_ip.is_global and not detected_ip.is_multicast else {}
    )
    mode, forwarding, hint = _forward_handoff(connection)
    health = {}
    if health_instance:
        health = {"instance": health_instance, "command": "python remote_cli.py <alias> --desktop-health"}
    access_help = (
        "\n\n本实例已授权远程管理。使用 wbsm-operations 包的 remote_cli.py 和已验证的 SSH 别名。"
        "首次可从本接入 JSON 登记别名并核对主机指纹，已登记时先 --verify。"
        "管理密钥只从控制端 WBSM_MANAGEMENT_KEY 或该别名专用的环境变量读取，不要在聊天中索取。"
        "仅在需要管理密钥的操作前用 --manage status 核对主机、账号、可用操作和范围。已授权的 SSH 主窗口截图跳过这一步。"
        "API 未运行时可经 SSH 调用 api.start 并用 api.verify 验证。浏览器未就绪时使用 browser.install。"
        "中转仅限 allowedTargets，目录仅限 allowedDirectories。重启或断线后用操作编号查回执，勿重复提交。"
        "已授权桌面断线时可用 desktop.info 查看可重连状态。管理密钥本身不授予桌面权限。"
        if management else ""
    )
    if health:
        access_help += (
            "\n\n桌面诊断不依赖远程管理通道。若管理未开启或无响应，先用本次接入信息登记 SSH 别名，"
            "使用控制端 WBSM_API_KEY 运行 python remote_cli.py <alias> --desktop-health。"
            "仅报告本实例的状态，desktopHealth 不授予管理、截图或输入权限。")
    if management and management.get("sshWindowGranted") is True:
        if management.get("sshWindowState") == "paused":
            access_help += "SSH 主窗口截图当前已暂停。未收到明确恢复指令时请保持暂停，不要改用其他途径截图。"
        access_help += (
            "本实例已授权 SSH 账号截取 WBSM 主窗口。先运行 python remote_cli.py <alias> --cua-status 核对 mainWindow，"
            "仅在用户要求时通过 --pause-wbsm-screenshot 暂停或 --resume-wbsm-screenshot 恢复。暂停后不自动恢复，撤销后不可远程重授。"
            "若管理通道无响应，先检查监听原因，勿重复请求截图。"
            "applicationShare 只代表单独的应用共享。就绪后使用已登记的控制端别名和 WBSM_API_KEY 运行 "
            "python remote_cli.py <alias> --wbsm-screenshot main.png，SSH 方式无需管理密钥。"
            "只返回本实例主窗口，不能改截其他应用或用测试图替代。")
    elif management and management.get("sshWindowState") == "keys-changed":
        access_help += "SSH 公钥已变更或无法核实。需要在本机重新确认主窗口截图授权。"
    if management and management.get("instance"):
        if management.get("computerUseEnabled") is False and management.get("appSnapshots"):
            access_help += "Computer Use 已关闭，应用清单仍保留。请勿发起应用截图或自行重新开启。"
        access_help += (
            "Computer Use 的只读截图和临时键鼠操作分别授权。只需截图时，先用 --app-snapshots 核对已保存权限，无需开启临时控制。"
            "未授权的普通应用，仅在用户明确要求时才用 python remote_cli.py <alias> --request-app-snapshot <app.exe> 提交只读截图申请。"
            "pending 只表示待审批。请将申请编号和实例号交给独立的 Windows 桌面所有者。所有者可在控制端运行 python approve_app.py <owner> <申请编号> --instance <实例号> --via-api 核对窗口并确认。不要代批或索取凭据。"
            "管理员窗口仅使用桌面所有者在「远程运维 → Computer Use → 权限设置」经 Windows 系统选窗确认的当前授权，不能通过远程申请代选。"
            "默认仅在 WBSM 自行重启或升级时限 120 秒重连。若首次选窗已勾选「WBSM 退出后保留此窗口共享」，重开后可继续使用同一共享。关闭原窗口或提示窗、停止共享、锁屏、断开或注销后须重新选窗。"
            "审批后或重连后，等图形界面和本机 API 恢复，用 --app-snapshots 核对原授权。遇到 picker-ended 应停止，提示桌面所有者在本机重新选窗并保存。")
    if management and management.get("appSnapshots") and management.get("computerUseEnabled", True) is True:
        access_help += (
            "已授权应用截图请用已登记的 SSH 别名和本机 API 主密钥 WBSM_API_KEY。用户明确指定已授权的应用时，运行 python remote_cli.py <alias> --app-screenshot <app.exe> app.png，使用新文件名。"
            "控制端自动核对唯一的 ready 授权，无需逐次审批。系统选窗需要自定义主密钥。同名多条时用 --app-snapshots 核对，明确目标后再用 --app-screenshot <grant> app.png。"
            "本机有取消提示。不要截取登录、验证码或敏感内容。暂停或撤销后停止，不自行恢复或改截其他窗口。")
    if management and management.get("wbsmWindowGranted") is True:
        access_help += (
            "管理密钥另有独立的主窗口授权，仅在用户指定该方式时使用。先核对 status 的 desktop.wbsm.screenshot，"
            "再用控制端别名和双密钥，向本机 API 提交不带参数的 POST /remote-access/desktop/wbsm/screenshot。"
            "只接受 wbsm-main-window PNG。此授权不包含其他应用、整个桌面或输入。")
    return {
        **forwarding,
        **({"remoteManagement": management} if management else {}),
        **({"desktopHealth": health} if health else {}),
        "accessStatus": {
            "route": "tailscale" if tailscale else "configured-addresses",
            "openSshService": service_status,
            "clientVerification": "pending",
            "sshForwarding": mode,
        },
        "taskApi": task_api if task_api is not None else {"status": "unknown"},
        "host": connection["host"],
        "addresses": addresses,
        "publicAddresses": public_addresses,
        **({"connectionType": "tailscale", "tailscale": {
            "address": tailscale["address"], "magicDns": tailscale.get("name"),
        }} if tailscale else {}),
        **outbound,
        "account": account,
        "enabled": connection.get("enabled", False),
        "ports": ports,
        "hostKeyFingerprints": _entries(connection.get("hostKeyFingerprints")),
        "directories": connection.get("directories") or [],
        "services": connection.get("services") or [],
        "browserEnvironment": browser,
        "desktopEnvironment": desktop,
        "verification": connection.get("verification") or "Check SSH login and SFTP from the development machine.",
        "sshCommands": [f"ssh -p {port} -l {account} {host}" for host, port in endpoints],
        "sftpCommands": [f"sftp -P {port} {account}@{host}" for host, port in endpoints],
        "aiInstructions": (
            f"请连接 Windows 主机 {connection['host']}，使用账号 {account}。"
            + (_TAILSCALE_SETUP if tailscale else
            "先测试 sshCommands 中开发机可达的入口。如果 TCP 超时，请报告试过的地址和端口，"
            "并提示检查公网入口、端口映射、云安全组和 Windows 防火墙是否允许开发机的来源 IP。"
            "outboundPublicIp 是公网出口；使用前请确认对外的 SSH 地址和端口。")
            +
            "\n\nTCP 连通后核对 hostKeyFingerprints。指纹不匹配或无法核对时，停止并报告。"
            "如有 authorizedKeys，用其中的公钥指纹匹配开发机本地或 ssh-agent 中的密钥，再指定匹配的密钥连接。若日志出现 Server accepts key，但客户端未完成签名，"
            "请先检查开发机能否读取并解锁对应私钥，或当前 SSH 客户端能否使用已加载该密钥的 ssh-agent。"
            "若需私钥口令，请操作者在开发机本地输入，再用同一把密钥复测 SSH 和 SFTP。"
            "若密钥尚未授权，或原私钥无法找回或解锁，请回传实际要使用的一行 .pub 公钥，"
            "请操作者在「远程运维 → 管理公钥 → 导入公钥」中粘贴。"
            "如需 Windows 账号密码，使用随附密码，或请操作者在本地 SSH 提示中输入。"
            "报告中省略私钥、私钥口令和密码。"
            "\n\n登录后用 SSH 执行 hostname，用 SFTP 执行 pwd。两项通过后继续我交代的任务。"
            "失败时报告试过的入口、失败阶段和操作者下一步要做什么。区分 TCP 连通、主机指纹、SSH 登录、SFTP 和文件权限。"
            "文件操作权限不足时，报告具体路径和所需权限，请操作者在 WBSM 授权。"
            "\n\naccessStatus 中的 OpenSSH 是目标机服务状态，SSH 登录和 SFTP 仍需从控制端验证。"
            + hint + access_help +
            "\n\n仅在用户明确要求登记、启动或查询 WBSM 任务时使用 taskApi。若已启用且有权限，先用 get_capabilities 核对环境，SSH 账号权限需另验。用 list_task_runs 查找历史，再按编号查询，避免重复启动。"
            "如果状态是 process-running，请通过 SSH 在目标机请求 targetLocalBaseUrl 的 /health 验证服务，"
            "再根据 API 文档操作。目标机的 127.0.0.1 不能在开发机直接访问。"
            "启用鉴权时使用操作者提供的 API Key，报告中省略密钥。"
            "请求 WBSM 官方升级时，若使用已确认的默认密钥，请走已验证的 SSH，在目标机回环地址提交一次 POST /program/update，按 status_url 查回执并复核主程序版本。"
            "如果 API 停止、状态未知或健康检查失败，可以先在授权目录保存并试跑脚本。"
            + ("如有管理权限，优先远程恢复 API。未恢复前请说明任务仍未登记。" if management else
               "请说明任务仍未登记，并提示操作者在主界面点「启动 API / MCP」或手工「添加」。") +
            "登记后核对任务 ID 和执行状态。只有明确要求定时时才配置调度。"
            + "\n\n桌面应用使用 WBSM 内置 Cua。网页巡检优先用 Playwright。"
            "仅测试截图时，可经 SSH 在目标机调用已鉴权的 POST /remote-access/desktop/test 或 MCP test_cua_capture。"
            "该 PNG 只来自 WBSM 的测试窗口，不能作为业务应用截图。要求真实应用时不要调用自检，"
            "用 find_app 查找指定应用，确认后 request_app 申请 view，再用 computer({}) 取图。"
            "若会话已绑定，先核对目标。找不到目标时报告原因，不得换截其他窗口。"
            + cua_session.instructions(desktop)
            + (
                "\n\n需要网页截图时，在远程 PowerShell 使用 browserEnvironment 的命令示例，"
                "将示例网址替换为已获授权的目标。命令会返回 PNG 路径，再通过 SFTP 取回。"
                "若 browserEnvironment 包含 skill 和 powerShellSessionCommand，按内置指南操作同一浏览器会话。"
                "旧版需要识别元素、点击或输入时，可上传 Node.js 脚本，通过 nodeExecutable 启动，"
                "使用 require(playwrightModule) 加载 Playwright，并把 launchOptions 传给 chromium.launch。"
                "需要保留登录会话时使用命名 Profile 示例，同一个 Profile 一次只运行一个任务。"
                "SSH 非交互会话使用无头模式，需要可见窗口时须在交互式 Windows 桌面会话内运行。"
                "需要登录的网站应使用站点授权的账号或会话，交互认证交给操作者完成。"
                if browser["status"] == "ready" else ""
            )
        ),
    }


def _pick_grant_directories(parent):
    picker = tk.Toplevel(parent)
    picker.title("选择多个文件夹或磁盘 / Select Folders or Drives")
    picker.transient(parent)
    picker.grab_set()
    picker.columnconfigure(0, weight=1)
    picker.rowconfigure(2, weight=1)
    current = None
    entries = []
    selected = []
    path_label = ttk.Label(picker)
    path_label.grid(row=0, column=0, sticky="w", padx=8, pady=6)
    ttk.Label(
        picker, text="Ctrl 逐项选，Shift 或鼠标拖选范围。 / Ctrl to select items, Shift or drag for a range.",
    ).grid(row=1, column=0, sticky="w", padx=8)
    folders = tk.Listbox(picker, width=72, height=15, selectmode=tk.EXTENDED, exportselection=False)
    folders.grid(row=2, column=0, sticky="nsew", padx=(8, 0), pady=6)
    scrollbar = ttk.Scrollbar(picker, orient="vertical", command=folders.yview)
    scrollbar.grid(row=2, column=1, sticky="ns", padx=(0, 8), pady=6)
    folders.configure(yscrollcommand=scrollbar.set)

    def show(path):
        nonlocal current, entries
        try:
            if path is None:
                drives = ctypes.windll.kernel32.GetLogicalDrives()
                items = [Path(f"{chr(65 + index)}:/") for index in range(26) if drives & (1 << index)]
            else:
                with os.scandir(path) as children:
                    items = sorted(
                        (Path(entry.path) for entry in children if entry.is_dir(follow_symlinks=False)),
                        key=lambda item: item.name.casefold(),
                    )
        except OSError as exc:
            messagebox.showerror(picker.title(), str(exc), parent=picker)
            return
        current, entries = path, items
        path_label.configure(text=str(path) if path else "此电脑 / This PC")
        folders.delete(0, "end")
        for item in entries:
            folders.insert("end", item.name if current else str(item))
        update_buttons()

    def update_buttons(event=None):
        count = len(folders.curselection())
        enter_button.state(["!disabled"] if count == 1 else ["disabled"])
        add_button.state(["!disabled"] if count or current is not None else ["disabled"])

    def enter_folder(event=None):
        rows = folders.curselection()
        if len(rows) == 1:
            show(entries[rows[0]])

    def accept():
        selected.extend(str(entries[row]) for row in folders.curselection())
        if not selected and current is not None:
            selected.append(str(current))
        picker.destroy()

    actions = ttk.Frame(picker)
    actions.grid(row=3, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 8))
    ttk.Button(actions, text="上一级 / Up", command=lambda: show(
        current.parent if current is not None and current.parent != current else None,
    )).pack(side="left")
    enter_button = ttk.Button(actions, text="打开文件夹 / Open Folder", command=enter_folder)
    enter_button.pack(side="left", padx=6)
    add_button = ttk.Button(actions, text="加入所选 / Add Selection", command=accept)
    add_button.pack(side="left")
    ttk.Button(actions, text="取消 / Cancel", command=picker.destroy).pack(side="left", padx=6)
    folders.bind("<<ListboxSelect>>", update_buttons)
    folders.bind("<Double-Button-1>", enter_folder)
    picker.bind("<Escape>", lambda event: picker.destroy())
    show(None)
    parent.wait_window(picker)
    if parent.winfo_exists():
        parent.grab_set()
    return selected


def show_remote_access(parent, get_public_ip=lambda: None, *, get_task_api=None, tr=lambda zh, en: zh):
    existing = getattr(parent, "_wbsm_remote_window", None)
    if existing is not None and existing.winfo_exists():
        existing.deiconify()
        existing.lift()
        return
    dialog = ManagedDialog(parent)
    parent._wbsm_remote_window = dialog
    manager = getattr(parent, "wbsm_management", None)
    dialog.title(tr("远程运维", "Remote Access"))
    dialog.transient(parent)
    dialog.columnconfigure(0, weight=1)
    notice = dialog.variable()
    notice_label = ttk.Label(dialog, textvariable=notice, wraplength=570, justify="left")
    notice_label.grid(row=4, column=0, sticky="w", padx=12, pady=(4, 6))
    output = tk.Text(dialog, height=5, width=63, wrap="word", state="disabled")
    output.grid(row=5, column=0, sticky="nsew", padx=12, pady=4)
    output.grid_remove()
    dialog.rowconfigure(9, weight=1)
    results = queue.Queue()
    connection = {}
    directory_drafts = {}
    current_password = None
    start_with_app = dialog.variable(tk.BooleanVar, bool(starts_with_wbsm()))
    saved_startup = start_with_app.get()
    current_service_status = "Unknown"
    service_status = dialog.variable(value=tr("正在检查 SSH…", "Checking SSH…"))
    browser_status = dialog.variable()
    browser_busy = False
    browser_results = queue.Queue()

    def refresh_browser():
        account = connection.get("account")
        browser = _browser_handoff(account) if account else {"status": "not-ready"}
        ready = browser["status"] == "ready"
        stopped = browser["status"] == "stopped"
        if not browser_busy:
            if ready:
                source = tr("系统浏览器", "System browser") if browser["browserSource"] == "system" else tr("内置浏览器", "Managed browser")
                browser_status.set(tr("已就绪", "Ready") + f" · Playwright {browser['playwrightVersion']} · {source}")
            else:
                browser_status.set(tr("已停止", "Stopped") if stopped else "")
        if ready or stopped:
            browser_button.pack_forget()
            repair_browser.pack(side="left", before=browser_zip_button, padx=(0, 6))
            if ready:
                browser_toggle_button.pack(in_=browser_options, side="left", before=browser_remove_button, padx=(0, 6))
            else:
                browser_toggle_button.pack(in_=browser_bar, side="left", before=browser_label, padx=(0, 8))
        else:
            repair_browser.pack_forget()
            browser_toggle_button.pack_forget()
            browser_button.pack(side="left", before=browser_label, padx=(0, 8))
        for button in (browser_button, repair_browser, browser_zip_button):
            button.state(["!disabled"] if account and current_service_status == "Running" and not browser_busy else ["disabled"])
        browser_toggle_button.configure(text=tr("继续接入", "Resume") if stopped else tr("停止新截图", "Stop new captures"))
        browser_toggle_button.state(["!disabled"] if (ready or stopped) and not browser_busy else ["disabled"])
        browser_remove_button.state(["!disabled"] if not browser_busy and
                                    any(_browser_root().glob("runtime-*")) else ["disabled"])

    def poll_browser():
        nonlocal browser_busy
        while not browser_results.empty():
            finished, result = browser_results.get_nowait()
            if finished:
                browser_busy = False
                refresh_browser()
                if result:
                    show_result(result)
                    messagebox.showerror(dialog.title(), result, parent=dialog)
                else:
                    output.grid_remove()
                    refresh_preview()
                return
            browser_status.set(result)
        dialog.after(150, poll_browser)

    def install_browser(*, offline=None):
        nonlocal browser_busy
        account = connection.get("account")
        if browser_busy or not account:
            return
        try:
            platform = browser_runtime.browser_platform()
        except RuntimeError as error:
            show_result(str(error))
            messagebox.showerror(dialog.title(), str(error), parent=dialog)
            return
        preview = browser_runtime.installation_preview(_browser_root())
        detection = [
            f"系统 / System · {platform}",
            "",
            "检测到的浏览器 / Detected browsers",
            *(f"• {row['path']} ({row['version'] or '版本未知 / version unknown'})"
              for row in preview["browsers"]),
            "",
            "运行组件候选 / Runtime candidates",
            *(f"• {row['name']} · {', '.join(row['candidates']) or '未找到 / not found'}"
              for row in preview["components"]),
            "",
            "候选组件须通过校验和启动验收才会复用。"
        ]
        if not preview["browsers"]:
            detection.insert(1, "• 未找到 / None")
        if offline:
            detection.append("离线 ZIP 安装无需下载组件。")
        else:
            detection.append(
                f"下载量上限：仅运行组件约 {preview['libraryBytes'] / 1048576:.0f} MiB，"
                f"含备用浏览器约 {preview['fullBytes'] / 1048576:.0f} MiB。"
                "\nEstimated payload: libraries only or full bundle, respectively."
            )
        show_result("\n".join(detection))
        browser_busy = True
        refresh_browser()
        browser_status.set(tr("正在准备…", "Preparing…"))

        def run():
            try:
                def verify(runtime, browser):
                    _probe_browser(runtime, browser, account)

                def report(phase, detail):
                    if phase == "verify":
                        detail = "正在按远程账号验收，若有系统权限提示请确认 / Verifying as the remote account · " + detail
                    browser_results.put((False, f"{phase}: {detail}"))

                if offline:
                    browser_runtime.install(_browser_root(), browser_runtime.WINDOWS_X64, verify, report,
                                            account=account, offline=offline)
                else:
                    browser_runtime.install_online(_browser_root(), verify, report, account=account)
                browser_results.put((True, None))
            except Exception as error:
                browser_results.put((True, str(error)))

        threading.Thread(target=run, daemon=True).start()
        dialog.after(150, poll_browser)

    def install_browser_zip():
        filename = filedialog.askopenfilename(
            parent=dialog, title="选择浏览器运行环境 ZIP / Select Browser Runtime ZIP",
            filetypes=[("Browser Runtime ZIP", "*.zip")],
        )
        if filename:
            install_browser(offline=filename)

    def uninstall_browser():
        nonlocal browser_busy
        if browser_busy or not messagebox.askokcancel(
            dialog.title(),
            "卸载浏览器运行环境？WBSM 会保留 Profile 和已保存的截图。\n"
            "Uninstall the browser runtime? WBSM keeps browser profiles and saved screenshots.",
            parent=dialog,
        ):
            return
        browser_busy = True
        refresh_browser()
        browser_status.set("正在卸载 / Uninstalling…")

        def run():
            try:
                browser_runtime.uninstall(_browser_root())
                browser_results.put((True, None))
            except OSError as error:
                browser_results.put((True, str(error)))

        threading.Thread(target=run, daemon=True).start()
        dialog.after(150, poll_browser)

    def toggle_browser():
        account = connection.get("account")
        if not account or browser_busy:
            return
        try:
            browser_runtime.toggle_captures(_browser_root(), account)
        except OSError as error:
            messagebox.showerror(dialog.title(), str(error), parent=dialog)
        refresh_browser()
        refresh_preview()

    def uninstall_legacy_mcp():
        if not messagebox.askyesno(
            dialog.title(),
            "卸载旧版 WBSM 托管的 Windows-MCP？请先关闭使用它的会话。Cua 和客户端配置不受影响。\n"
            "Close sessions using Windows-MCP first. Remove the legacy runtime? Cua and client settings are kept.",
            parent=dialog, default="no",
        ):
            return
        root = _desktop_mcp_root()
        reports = queue.Queue()
        uninstall_mcp_button.state(["disabled"])
        mcp_status.configure(text="正在卸载 / Removing…")

        def run():
            try:
                desktop_mcp.uninstall(root)
                reports.put(None)
            except Exception as error:
                reports.put(str(error))

        def poll_remove():
            try:
                error = reports.get_nowait()
            except queue.Empty:
                dialog.after(150, poll_remove)
                return
            if error:
                uninstall_mcp_button.state(["!disabled"])
                mcp_status.configure(text="卸载失败 / Failed")
                messagebox.showerror(dialog.title(), error, parent=dialog)
                return
            mcp_bar.destroy()
            if connection:
                refresh_preview()

        threading.Thread(target=run, daemon=True).start()
        dialog.after(150, poll_remove)

    account_label = dialog.variable()

    def display_service_status(status):
        nonlocal current_service_status
        current_service_status = status
        labels = {
            "Running": tr("运行中", "Running"),
            "Stopped": tr("已停止", "Stopped"),
            "Paused": tr("已暂停", "Paused"),
            "Missing": tr("未安装", "Not installed"),
        }
        service_status.set("SSH/SFTP · " + labels.get(status, tr("检查中", "Checking")))
        for button, allowed in (
            (start_service, status == "Stopped"),
            (stop_service, status in ("Running", "Paused")),
            (restart_service, status in ("Running", "Paused")),
        ):
            button.state(["!disabled"] if allowed else ["disabled"])

    def access_overview():
        configured = bool(connection.get("enabled"))
        if manager:
            refresh_management()
        state = current_service_status
        if not configured:
            enable.pack(side="left", padx=(0, 8))
            access_bar.grid_remove()
            browser_bar.grid_remove()
            notice.set(tr("点击「启用 SSH」，自动准备 SSH/SFTP 和运维账号。",
                          "Enable SSH to set up SSH/SFTP and an access account."))
        else:
            enable.pack_forget()
            access_bar.grid()
            if state == "Running":
                browser_bar.grid()
            else:
                browser_bar.grid_remove()
            if state == "Stopped":
                notice.set(tr("点击「启动服务」恢复 SSH/SFTP，账号和授权保持不变。",
                              "Select Start to resume SSH/SFTP with your existing account and permissions."))
            elif state == "Missing":
                enable.pack(side="left", padx=(0, 8))
                notice.set(tr("未检测到 OpenSSH，请重新启用 SSH。", "OpenSSH is missing. Enable SSH again."))
            elif (state == "Running" and manager and not get_share()
                  and manager.ssh_window_state(connection.get("account")) == "saved"):
                notice.set(tr("要截取 WBSM 主窗口，请点右上角 × 关闭「远程运维」。已保存的授权仍有效，SSH/SFTP 继续运行。",
                              "To capture the WBSM main window, close Remote Access with ×. Saved permissions and SSH/SFTP stay active."))
            elif state == "Running":
                notice.set(tr("复制接入信息给 AI，即可通过 SSH/SFTP 运行命令、传文件。",
                              "Copy the connection details for your AI to run commands and transfer files."))
            else:
                notice.set(tr("请刷新服务状态，或在「更多设置」中检查 SSH。",
                              "Refresh the status or check SSH in More settings."))
        if state == "Stopped":
            start_service.pack(in_=buttons if configured else service_bar, side="left", padx=(0, 8))
        else:
            start_service.pack_forget()
        account_label.set(connection.get("account", ""))
        refresh_preview()

    def copy_text(value):
        if value:
            dialog.clipboard_clear()
            dialog.clipboard_append(value)

    def copy_current_password():
        if current_password:
            copy_text(current_password)
            notice.set(tr("密码已复制，请妥善保管。", "Password copied. Keep it private."))
            return
        messagebox.showinfo(
            dialog.title(),
            "当前窗口没有可复制的密码，请点击「修改密码」设置或随机生成。\n"
            "No password is available in this window. Choose Password to set or generate one.",
            parent=dialog,
        )

    def view_current_password():
        if current_password:
            show_secret(dialog, tr, tr("当前 SSH 密码", "Current SSH password"), current_password,
                        copy_current_password, password=True, revealed=True)

    def current_handoff(info):
        selected_route = tailscale if use_tailscale.get() else None
        if selected_route and selected_route.get("status") != "ready":
            return None
        return _connection_handoff(
            info, get_public_ip(), tailscale=selected_route,
            service_status=current_service_status,
            task_api=get_task_api() if get_task_api is not None else None,
            app_share=get_share(),
            desktop_endpoint=get_desktop_endpoint(),
            management=manager.handoff(info["account"]) if manager else None,
            health_instance=manager.store.instance if manager else None,
        )

    def copy_connection():
        if use_tailscale.get() and tailscale.get("status") != "ready":
            messagebox.showwarning(dialog.title(), "请先刷新 Tailscale，或明确选择原有地址。", parent=dialog)
            return
        start("key-list-for-copy", account=connection["account"])

    def copy_connection_result(keys):
        handoff = current_handoff(connection)
        if handoff is None:
            messagebox.showwarning(dialog.title(), "Tailscale 地址不可用，请刷新后重试。", parent=dialog)
            return
        if keys is not None:
            handoff["authorizedKeys"] = [
                {"fingerprint": key["fingerprint"], "comment": key.get("comment") or ""}
                for key in keys
            ]
        if current_password:
            handoff["password"] = current_password
        try:
            copy_text(json.dumps(handoff, ensure_ascii=False, indent=2))
        except tk.TclError:
            notice.set(tr("剪贴板正忙，请重新复制。", "Clipboard busy. Copy again."))
            return
        notice.set(tr("已复制（含密码），请只粘贴到可信会话。", "Copied with password. Paste only into a trusted session.")
                   if current_password else tr("已复制，粘贴给 Codex 或 Claude Code 即可。",
                                              "Copied. Paste into Codex or Claude Code."))

    def copy_ssh_command():
        handoff = current_handoff(connection)
        if handoff is None:
            messagebox.showwarning(dialog.title(), "请先刷新 Tailscale，或明确选择原有地址。", parent=dialog)
            return
        if not handoff["sshCommands"]:
            messagebox.showwarning(dialog.title(), "SSH 端口无效，请刷新。/ Invalid SSH port. Refresh.", parent=dialog)
            return
        copy_text(handoff["sshCommands"][0])

    def show_result(message):
        output.grid()
        output.configure(state="normal")
        output.delete("1.0", "end")
        output.insert("1.0", message)
        output.configure(state="disabled")

    def refresh_preview():
        # Build the full AI handoff only for explicit copying or an open preview.
        if not details.grid_info() or not connection:
            preview_box.pack_forget()
            return
        handoff = current_handoff(connection)
        text = (json.dumps(handoff, ensure_ascii=False, indent=2) if handoff else
                tr("所选 Tailscale 地址暂不可用，请刷新。", "Refresh the Tailscale connection."))
        preview_box.pack(fill="both", expand=True, pady=(6, 0))
        preview.configure(state="normal")
        preview.delete("1.0", "end")
        preview.insert("1.0", text)
        preview.configure(state="disabled")

    pending_public_key = None

    def poll():
        nonlocal current_password, saved_startup, pending_public_key
        if results.empty():
            dialog.after(150, poll)
            return
        action, result, status, latest = results.get_nowait()
        if manager and not result.get("error") and action in ("disable", "uninstall-ssh", "rename"):
            try:
                manager.disable()
            except OSError as exc:
                messagebox.showerror(dialog.title(), str(exc), parent=dialog)
        display_service_status(status)
        if not browser_busy:
            output.grid_remove()
        if action == "status":
            if not result.get("enabled") or connection.get("account") != result.get("account"):
                current_password = None
            connection.clear()
            if result.get("enabled") is True:
                connection.update(result)
            if result.get("error"):
                show_result(result["error"])
        elif action in ("ssh-audit", "sftp-audit"):
            if result.get("error"):
                messagebox.showerror(dialog.title(), result["error"], parent=dialog)
            else:
                dialog.after_idle(lambda: show_ssh_audit(result))
        elif action == "key-list-for-copy":
            access_overview()
            if latest is None:
                notice.set(tr("读取接入信息失败，请刷新后重试。", "Could not read the connection. Refresh and try again."))
            elif not latest.get("enabled") or latest.get("account") != connection.get("account"):
                current_password = None
                connection.clear()
                if latest.get("enabled") is True:
                    connection.update(latest)
                access_overview()
                notice.set(tr("账号已变化，已刷新。请核对后重新复制。", "Account changed. Check the refreshed account before copying again."))
            else:
                connection.clear()
                connection.update(latest)
                refresh_cua()
                if not result.get("error"):
                    copy_connection_result(result.get("keys") or [])
                elif messagebox.askyesno(
                    dialog.title(),
                    "无法读取授权公钥。是否继续复制基础接入信息？\n"
                    "Could not read authorized keys. Copy the connection details anyway?\n\n"
                    + result["error"],
                    parent=dialog,
                ):
                    copy_connection_result(None)
        elif action in ("key-list", "key-revoke", "key-revoke-all"):
            if result.get("error"):
                dialog.after_idle(lambda: manage_public_keys(error=result["error"]))
            else:
                dialog.after_idle(lambda: manage_public_keys(result.get("keys") or []))
        elif action in ("list-directories", "remove-external-drive-rule"):
            if result.get("error"):
                messagebox.showerror(dialog.title(), result["error"], parent=dialog)
            else:
                dialog.after_idle(lambda: manage_directory_grants(result))
        elif action == "grant-directory" and result.get("directoryGrantConflict"):
            conflict = result["directoryGrantConflict"]
            target = f"{conflict['account']} → {conflict['path']}"
            if conflict["covered"]:
                messagebox.showinfo(
                    dialog.title(), target + "\n\n"
                    "已有外部授权规则包含所选权限。WBSM 保留这条规则，请用远程账号验证实际访问。\n"
                    "An existing rule grants the requested rights. Verify actual access with the remote account.",
                    parent=dialog,
                )
            else:
                messagebox.showwarning(
                    dialog.title(), target + "\n\n"
                    "已有外部授权规则，且未涵盖所选权限。请在 Windows 文件夹安全属性中调整，"
                    "或在 WBSM 选择具体子目录。\n"
                    "The existing rule lacks the requested rights. Adjust it in Windows Security properties "
                    "or choose a specific subfolder in WBSM.",
                    parent=dialog,
                )
        elif action.startswith("service-"):
            if action == "service-startup":
                if "startWithApp" in result:
                    saved_startup = result["startWithApp"]
                start_with_app.set(saved_startup)
            if result.get("error"):
                messagebox.showerror(dialog.title(), result["error"], parent=dialog)
        elif action == "key" and result.get("error"):
            draft, pending_public_key = pending_public_key, None
            dialog.after_idle(lambda: select_public_key(draft, result["error"]))
        elif action != "status":
            if action=="key":
                pending_public_key = None
            password = result.pop("password", None)
            grant_results = result.pop("grantResults", [])
            if result.get("enabled") is True:
                connection.clear()
                connection.update(result)
                if action == "enable":
                    saved_startup = start_with_app.get()
                if password:
                    current_password = password
            elif result.get("enabled") is False:
                connection.clear()
                current_password = None
            elif action == "password":
                current_password = None
            if action == "uninstall-ssh" and result.get("enabled") is False:
                details = (
                    "重启 Windows 后完成移除 / Restart Windows to complete removal."
                    if result.get("restartRequired") else "已移除完成 / Removal complete."
                )
            else:
                details = result.get("error", "")
            if grant_results:
                labels = {
                    "granted": "已授权 / Granted",
                    "existing_rule": "已有规则 / Existing rule",
                    "failed": "失败 / Failed",
                }
                details += "\n\n批量授权结果 / Directory grant results"
                for entry in grant_results:
                    details += f"\n{entry['path']} · {labels[entry['status']]}"
                    if entry.get("error"):
                        details += f" · {entry['error']}"
            if action == "key" and result.get("importedKeyFingerprint"):
                details += f"\n\n已导入公钥 / Imported key: {result['importedKeyFingerprint']}"
            if details:
                show_result(details.strip())
        ports = _connection_ports(connection) if connection else []
        change_port.state(["!disabled"] if status == "Running" and len(ports) == 1 else ["disabled"])
        policy = connection.get("forwarding") or {}
        active = policy.get("mode") in ("approved","api","custom")
        forward_enabled.set(active)
        label = tr("待核对", "Unverified") if policy.get("mode")=="unknown" else ""
        if policy.get("source")=="saved":
            label += "*"
        forward_button.configure(text=(tr("启用 SSH 转发", "Enable SSH forwarding") + " " + label).rstrip())
        forward_button.state(["!disabled"] if status=="Running" and connection else ["disabled"])
        target_button.state(["!disabled"] if status=="Running" and connection else ["disabled"])
        if action=="forwarding" and "Target denied by global" in result.get("error",""):
            result["error"]="目标超出系统 PermitOpen 限制，请核对管理员策略。\n"+result["error"]
        if action in ("forwarding", "port", "grant-directory", "grant-directories", "revoke-directory", "revoke-all-directories") and result.get("error"):
            messagebox.showerror(dialog.title(), result["error"], parent=dialog)
        copy_button.state(["!disabled"] if connection else ["disabled"])
        copy_ssh.state(["!disabled"] if ports else ["disabled"])
        copy_account.state(["!disabled"] if connection.get("account") else ["disabled"])
        enable.state(["!disabled"])
        for control in (disable, change_account, change_password, copy_password):
            control.state(["!disabled"] if connection else ["disabled"])
        if connection and current_password:
            view_password.pack(side="left", before=copy_password, padx=4)
            view_password.state(["!disabled"])
        else:
            view_password.pack_forget()
        import_key.state(["!disabled"] if connection else ["disabled"])
        grant_directory.state(["!disabled"] if connection else ["disabled"])
        refresh_service.state(["!disabled"])
        ssh_audit_button.state(["!disabled"] if status != "Missing" else ["disabled"])
        uninstall_ssh.state(["!disabled"])
        startup.state(["!disabled"])
        refresh_browser()
        refresh_cua()
        if action != "key-list-for-copy":
            access_overview()
        else:
            refresh_preview()
        if action == "status" and result.get("enabled") is False:
            notice.set(tr("远程账号已禁用。点击「启用 SSH」恢复接入。", "Account disabled. Select Enable SSH to reconnect."))
        if action in ("enable", "password") and current_password and not result.get("error"):
            notice.set(tr("已设置密码。「复制 AI 接入信息」包含密码，请仅发给可信 AI。单独复制请打开「更多设置」。",
                          "Password set. Copy AI Connection includes it. Share only with trusted clients. Copy Password is under More."))
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)

    def start(action, **options):
        if action not in ("status","key-list-for-copy","key-list","list-directories","ssh-audit","sftp-audit"):
            stop_cua()
        request = {"action": action, **options}
        if action == "enable":
            request["startWithApp"] = start_with_app.get()
        for control in (
            enable, disable, change_account, change_password, import_key,
            copy_button, copy_account, view_password, copy_password, copy_ssh, startup,
            start_service, stop_service, restart_service, refresh_service, ssh_audit_button,
            uninstall_ssh, change_port, forward_button, target_button, grant_directory, browser_button, repair_browser, browser_zip_button, browser_remove_button,
            browser_toggle_button,
        ):
            control.state(["disabled"])
        dialog.protocol("WM_DELETE_WINDOW", lambda: None)
        if action == "status" or action.startswith("service-"):
            service_status.set(tr("正在检查 SSH…", "Checking SSH…"))
        elif action == "key-list-for-copy":
            notice.set(tr("正在读取公钥并复制接入信息…", "Reading public keys and copying…"))
        elif action not in ("key-list", "key-list-for-copy", "key-revoke", "key-revoke-all", "list-directories", "remove-external-drive-rule"):
            notice.set(tr("正在处理，如有权限提示请确认。", "Working. Confirm the Windows prompt if shown."))

        def run():
            latest = None
            try:
                result = _load_connection_info() if action == "status" else _configure(request)
                if action == "key-list-for-copy":
                    # Updating the endpoint can involve DNS and reading sshd_config.
                    latest = _load_connection_info()
                status = result.get("serviceStatus") or _service_status()
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                result = {"error": str(exc)}
                status = "Unknown"
            except Exception as exc:
                # A failed worker must still release the disabled controls and the window.
                result = {"error": f"[OpenSSH/{action}] {type(exc).__name__}"}
                status = "Unknown"
            results.put((action, result, status, latest))

        threading.Thread(target=run, daemon=True).start()
        dialog.after(150, poll)

    def control_service(action):
        if action in ("service-stop", "service-restart") and not messagebox.askokcancel(
            dialog.title(),
            "此操作可能中断 SSH/SFTP 连接。继续？\n"
            "This may interrupt SSH/SFTP connections. Continue?",
            parent=dialog,
        ):
            return
        start(action)

    def show_ssh_audit(result):
        viewer = tk.Toplevel(dialog)
        viewer.title("SSH/SFTP 日志 / SSH/SFTP Logs")
        viewer.transient(dialog)
        viewer.grab_set()
        enabled = result["sftpAudit"]
        bar = ttk.Frame(viewer)
        bar.pack(fill="x", padx=8, pady=8)

        def change_audit():
            if messagebox.askokcancel(
                viewer.title(),
                "应用设置会重启正在运行的 OpenSSH，可能断开连接。继续？\n"
                "Applying this setting restarts a running OpenSSH service and may disconnect sessions.",
                parent=viewer,
            ):
                viewer.destroy()
                start("sftp-audit", enabled=not enabled)

        label = "关闭文件明细 / Disable File Logging" if enabled else "开启文件明细 / Enable File Logging"
        ttk.Button(bar, text=label, command=change_audit).pack(side="left")
        ttk.Button(bar, text="刷新 / Refresh",
                   command=lambda: (viewer.destroy(), start("ssh-audit"))).pack(side="left", padx=6)
        body = tk.Text(viewer, width=90, height=26, wrap="word")
        scrollbar = ttk.Scrollbar(viewer, command=body.yview)
        body.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        body.pack(side="left", fill="both", expand=True, padx=8, pady=(0, 8))
        entries = ["OpenSSH/Operational", *(result.get("events") or [
            result.get("eventError") or "暂无事件 / No events."
        ]), "", result["logDirectory"]]
        for entry in result.get("files", []):
            entries.extend(("", entry["name"], *entry["lines"]))
        body.insert("1.0", "\n".join(entries))
        body.configure(state="disabled")

    def manage_directory_grants(result):
        entries = result.get("directories") or []
        editor = tk.Toplevel(dialog)
        editor.title(f"授权目录 / Directory Access — {connection['account']}")
        editor.transient(dialog)
        editor.grab_set()
        editor.columnconfigure(0, weight=1)
        editor.rowconfigure(0, weight=1)
        table = ttk.Treeview(editor, columns=("path", "permission", "source"), show="headings", selectmode="browse")
        table.heading("path", text="路径 / Path")
        table.heading("permission", text="权限 / Permission")
        table.heading("source", text="来源 / Source")
        table.column("source", width=125, stretch=False)
        table.column("path", width=320)
        table.column("permission", width=150, stretch=False)
        table.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        scrollbar = ttk.Scrollbar(editor, orient="vertical", command=table.yview)
        scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 8), pady=8)
        table.configure(yscrollcommand=scrollbar.set)
        grants = {}
        external_rules = {}
        labels = {"read": "只读 / Read only", "modify": "可修改 / Modify", "custom": "自定义 / Custom"}
        for entry in entries:
            managed = entry["source"] == "wbsm"
            label = "WBSM" if managed else "外部 / External"
            row = table.insert("", "end", values=(entry["path"], labels.get(entry["permission"], "—"), label))
            if managed:
                grants[row] = entry["path"]
            elif entry.get("removable"):
                external_rules[row] = entry
        if not entries:
            ttk.Label(editor, text="未找到已记录的授权或盘根目录规则 / No recorded grants or drive root rules").grid(
                row=2, column=0, sticky="w", padx=8, pady=(0, 8),
            )

        warnings = []
        if result.get("historyError"):
            warnings.append("WBSM 历史授权暂不可用 / Saved grants unavailable: " + result["historyError"])
        if result.get("unreadableDrives"):
            warnings.append("无法读取盘根权限 / Drive ACL unavailable: " + ", ".join(result["unreadableDrives"]))
        if warnings:
            ttk.Label(editor, text="\n".join(warnings), wraplength=560).grid(
                row=3, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 8),
            )

        def revoke_selected():
            selected = table.selection()
            path = grants.get(selected[0]) if selected else None
            if path and messagebox.askokcancel(
                editor.title(), f"撤销 WBSM 对此路径的授权？\nRevoke WBSM access for this path?\n\n{path}",
                parent=editor, default=messagebox.CANCEL,
            ):
                editor.destroy()
                start("revoke-directory", path=path, account=connection["account"])

        def remove_external():
            selected = table.selection()
            rule = external_rules.get(selected[0]) if selected else None
            if not rule:
                return
            account = connection["account"]
            permission = labels.get(rule["permission"], rule["permission"])
            if messagebox.askokcancel(
                editor.title(),
                f"移除此 Windows 权限规则？ / Remove this Windows permission rule?\n\n"
                f"{account} → {rule['path']}\n{permission}\n\n"
                "继承该规则的子项也会失去这项授权。\nChild items will lose access inherited from this rule.",
                parent=editor, default=messagebox.CANCEL,
            ):
                editor.destroy()
                start("remove-external-drive-rule", account=account, path=rule["path"],
                      sid=rule["sid"], rights=rule["rights"])

        def revoke_all():
            if messagebox.askokcancel(
                editor.title(),
                "撤销全部 WBSM 目录授权？外部规则保留。\nRevoke all WBSM directory grants? External rules are kept.",
                parent=editor, default=messagebox.CANCEL,
            ):
                editor.destroy()
                start("revoke-all-directories", account=connection["account"])

        def add_grant():
            editor.destroy()
            choose_directory_grant(lambda: manage_directory_grants(result))

        actions = ttk.Frame(editor)
        actions.grid(row=1, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 8))
        ttk.Button(actions, text="新增授权 / Add Grant", command=add_grant).pack(side="left")
        revoke_button = ttk.Button(actions, text="撤销选中 / Revoke Selected", command=revoke_selected)
        revoke_button.pack(side="left", padx=6)
        revoke_all_button = ttk.Button(actions, text="撤销全部 WBSM 授权 / Revoke All WBSM Grants", command=revoke_all)
        revoke_all_button.pack(side="left")
        if not grants:
            revoke_all_button.state(["disabled"])
        revoke_button.state(["disabled"])
        external_button = ttk.Button(editor, text="移除外部规则 / Remove External Rule", command=remove_external)
        external_button.grid(row=4, column=0, sticky="w", padx=8, pady=(0, 8))
        external_button.state(["disabled"])

        def update_directory_actions(event=None):
            selected = table.selection()
            row = selected[0] if selected else None
            revoke_button.state(["!disabled"] if row in grants else ["disabled"])
            external_button.state(["!disabled"] if row in external_rules else ["disabled"])

        table.bind("<<TreeviewSelect>>", update_directory_actions)

    def choose_directory_grant(return_to_list):
        editor = ManagedDialog(dialog)
        editor.title("新增授权 / Add Directory Grants")
        editor.transient(dialog)
        editor.grab_set()
        account = connection["account"]
        ttk.Label(editor, text=f"账号 / Account: {account}").pack(anchor="w", padx=8, pady=6)
        paths = tk.Listbox(editor, width=75, height=8, selectmode=tk.EXTENDED)
        paths.pack(fill="both", expand=True, padx=8)
        draft_paths, draft_mode = directory_drafts.get(account, ([], "read"))
        for path in draft_paths:
            paths.insert("end", path)
        permission = editor.variable(value=draft_mode)

        def cancel_edit():
            directory_drafts[account] = (list(paths.get(0, "end")), permission.get())
            editor.destroy()
            return_to_list()

        editor.protocol("WM_DELETE_WINDOW", cancel_edit)
        editor.bind("<Escape>", lambda event: cancel_edit())
        choices = ttk.Frame(editor)
        choices.pack(fill="x", padx=8, pady=6)
        ttk.Radiobutton(choices, text="只读 / Read only", value="read", variable=permission).pack(side="left")
        ttk.Radiobutton(choices, text="可修改（含删除） / Modify", value="modify", variable=permission).pack(side="left", padx=6)

        def add_path():
            existing = {os.path.normcase(value) for value in paths.get(0, "end")}
            for path in _pick_grant_directories(editor):
                path = os.path.normpath(path)
                normalized = os.path.normcase(path)
                if normalized not in existing:
                    paths.insert("end", path)
                    existing.add(normalized)
            if paths.size():
                apply_button.state(["!disabled"])

        def remove_paths():
            for index in reversed(paths.curselection()):
                paths.delete(index)
            if not paths.size():
                apply_button.state(["disabled"])

        def apply_grants():
            selected = list(paths.get(0, "end"))
            if not selected:
                return
            if len(selected) > 100:
                messagebox.showerror(editor.title(), "每批最多 100 项 / Up to 100 paths per batch", parent=editor)
                return
            mode = permission.get()
            permission_text = "可修改（含删除） / Modify (including delete)" if mode == "modify" else "只读 / Read only"
            if not messagebox.askokcancel(
                editor.title(),
                f"{account} · {len(selected)} · {permission_text}\n\n"
                "权限可由子项继承，盘根授权影响整个盘。\n"
                "Child items can inherit permissions. A drive root affects the entire drive.",
                parent=editor, default=messagebox.CANCEL,
            ):
                return
            directory_drafts.pop(account, None)
            editor.destroy()
            start("grant-directories", paths=selected, account=account, permission=mode)

        actions = ttk.Frame(editor)
        actions.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(actions, text="添加目录 / Add Folder", command=add_path).pack(side="left")
        ttk.Button(actions, text="移出选中 / Remove Selected", command=remove_paths).pack(side="left", padx=6)
        apply_button = ttk.Button(actions, text="应用授权 / Apply Grants", command=apply_grants)
        apply_button.pack(side="left")
        apply_button.state(["!disabled"] if paths.size() else ["disabled"])
        ttk.Button(actions, text="返回 / Back", command=cancel_edit).pack(side="left", padx=6)

    def manage_targets():
        try:
            original = _saved_targets()
        except (OSError, ValueError) as exc:
            messagebox.showerror(dialog.title(),str(exc),parent=dialog)
            return
        targets = list(original)
        window = ManagedDialog(dialog)
        window.title("SSH 转发授权 / Forwarding targets")
        window.transient(dialog)
        window.grab_set()
        box = ttk.Frame(window,padding=12)
        box.pack(fill="both",expand=True)
        ttk.Label(box,text=f"{connection['account']} · 最多 32 个目标 / Up to 32 destinations").pack(anchor="w")
        table = ttk.Frame(box)
        table.pack(fill="both",expand=True,pady=6)
        view = ttk.Treeview(table,columns=("host","port"),show="headings",height=7,selectmode="browse")
        view.heading("host",text="目标 IP 或主机名 / Host")
        view.heading("port",text="端口 / Port")
        view.column("host",width=332)
        view.column("port",width=90)
        scrollbar = ttk.Scrollbar(table,command=view.yview)
        view.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right",fill="y")
        view.pack(fill="both",expand=True)
        form = ttk.Frame(box)
        form.pack(fill="x")
        host = window.variable()
        port = window.variable(value="22")
        ttk.Label(form,text="主机 / Host").pack(side="left",padx=(0,4))
        field = ttk.Entry(form,textvariable=host,width=31)
        field.pack(side="left",fill="x",expand=True)
        ttk.Label(form,text="端口 / Port").pack(side="left",padx=(5,0))
        ttk.Entry(form,textvariable=port,width=9).pack(side="left",padx=4)
        status = window.variable()
        ttk.Label(box,textvariable=status,wraplength=480).pack(anchor="w",pady=5)
        actions = ttk.Frame(box)
        actions.pack(fill="x")
        def render():
            view.delete(*view.get_children())
            for i,target in enumerate(targets):
                view.insert("","end",iid=str(i),values=target.rsplit(":",1))
            host.set("")
            port.set("22")
            status.set("保存后启用，清空后保存将关闭转发 / Saving an empty list disables forwarding")
            field.focus_set()
        def select(_):
            if view.selection():
                h,p=targets[int(view.selection()[0])].rsplit(":",1)
                host.set(h)
                port.set(p)
        def change(action):
            idx = int(view.selection()[0]) if view.selection() else None
            if action!="add" and idx is None:
                status.set("请先选择目标 / Select a destination")
                return False
            if action=="remove":
                targets.pop(idx)
            else:
                try:
                    value = _forward_target(host.get(),port.get())
                except ValueError as exc:
                    status.set(str(exc))
                    return False
                if value in targets and (action=="add" or targets[idx]!=value):
                    status.set("目标已存在 / Already listed")
                    return False
                if action=="add":
                    if len(targets)>=32:
                        status.set("最多 32 个目标 / Limit 32")
                        return False
                    targets.append(value)
                else:
                    targets[idx]=value
            render()
            return True
        def save():
            if host.get().strip() and not change("edit" if view.selection() else "add"):
                return
            if not targets and not original:
                status.set("请输入授权目标 / Enter a destination")
                return
            summary = (f"保存并启用 {len(targets)} 个授权目标 / Enable {len(targets)} destinations"
                       if targets else "移除全部目标并关闭转发 / Remove all and disable")
            if targets:
                summary += "\n" + "\n".join(targets[:8]) + ("\n…" if len(targets)>8 else "")
            if not messagebox.askyesno(window.title(),summary+
                    "\n此账号所有公钥共用，将重启 SSH，已有会话请重新连接。\nAll keys share this policy. Restart SSH and reconnect?",
                    parent=window,default="no"):
                return
            window.destroy()
            start("forwarding",account=connection["account"],enabled=bool(targets),targets=targets,previous=original)
        view.bind("<<TreeviewSelect>>",select)
        for text,action in [("添加 / Add","add"),("修改 / Edit","edit"),("删除 / Remove","remove")]:
            ttk.Button(actions,text=text,command=lambda a=action:change(a)).pack(side="left",padx=2)
        ttk.Button(actions,text="保存并生效 / Apply",command=save).pack(side="right")
        ttk.Button(actions,text="取消 / Cancel",command=window.destroy).pack(side="right",padx=3)
        render()

    def edit_forwarding():
        enabled = forward_enabled.get()
        forward_enabled.set(not enabled)
        if enabled:
            try:
                if not _saved_targets():
                    manage_targets()
                    return
            except (ValueError,OSError) as exc:
                messagebox.showerror(dialog.title(),str(exc),parent=dialog)
                return
        action = "启用 / Enable" if enabled else "关闭 / Disable"
        if messagebox.askyesno(dialog.title(),
                f"{action} SSH · {connection['account']}\n仅使用管理员已授权范围，同一账号的所有公钥共用。"
                "\n将重启 SSH 服务，可能中断连接。已有会话请重新连接。"
                "\nUse the approved scope for all keys on this account. Restart SSH and reconnect?",
                parent=dialog,default="no"):
            start("forwarding",account=connection["account"],enabled=enabled)

    def edit_port():
        ports = _connection_ports(connection) if connection else []
        if len(ports) != 1:
            return
        port = simpledialog.askinteger(
            "SSH/SFTP", "输入共用端口 / Enter the shared port (1–65535)",
            parent=dialog, initialvalue=ports[0], minvalue=1, maxvalue=65535,
        )
        if port is None or port == ports[0]:
            return
        if messagebox.askokcancel(
            "SSH/SFTP", "修改端口会重启整台机器的 OpenSSH 服务并可能断开现有连接。\n"
            "Changing the port restarts OpenSSH for this machine and may disconnect existing sessions.",
            parent=dialog, default=messagebox.CANCEL,
        ):
            start("port", port=port, previousPort=ports[0])

    def change_startup():
        if current_service_status == "Missing":
            return
        start("service-startup", startWithApp=start_with_app.get())

    def confirm_removal():
        if messagebox.askyesno(
            "确认移除 / Confirm removal",
            "一键移除远程运维？将移除接入并卸载 OpenSSH，SSH/SFTP 会断开。业务文件保留。\n"
            "Remove remote access and uninstall OpenSSH? SSH/SFTP will disconnect. Your files are kept.",
            default="no", parent=dialog,
        ):
            start("uninstall-ssh")

    def manage_public_keys(keys=None, error=None):
        editor = tk.Toplevel(dialog)
        editor.title("管理公钥 / Manage Public Keys")
        editor.transient(dialog)
        editor.grab_set()
        if keys is None or not keys:
            notice = (error or ("尚未读取已有公钥，可直接导入。读取和修改需要管理员授权。\n"
                                "Import directly or load existing keys with administrator approval."
                                if keys is None else "暂无授权公钥 / No authorized keys."))
            ttk.Label(editor,text=notice,wraplength=640).pack(anchor="w",padx=8,pady=6)
        table = ttk.Treeview(editor, columns=("comment", "fingerprint"), show="headings", selectmode="browse")
        table.heading("comment", text="备注 / Comment")
        table.heading("fingerprint", text="指纹 / Fingerprint")
        table.column("comment", width=190)
        table.column("fingerprint", width=405)
        table.pack(fill="both", expand=True, padx=8, pady=8)
        keys_by_row = {}
        for key in keys or []:
            row = table.insert("", "end", values=(key.get("comment") or "—", key["fingerprint"]))
            keys_by_row[row] = key

        def copy_selected_key():
            selected = table.selection()
            if selected:
                copy_text(keys_by_row[selected[0]].get("publicKey"))

        def copy_key_for_ai():
            selected = table.selection()
            key = keys_by_row[selected[0]] if selected else {}
            public_key = key.get("publicKey")
            if not public_key:
                return
            copy_text(
                f"这是 Windows 主机 {connection['host']} 为账号 {connection['account']} 授权的一把 SSH 公钥。\n"
                f"公钥指纹：{key['fingerprint']}\n"
                "请核对开发机上哪把 SSH 密钥与此公钥匹配。若有对应的私钥，"
                "请在本机为 SSH 和 SFTP 指定这把密钥，并在连接前核对服务器主机指纹。"
                "如果日志显示 Server accepts key 但客户端未完成签名，请检查本机私钥是否已解锁，"
                "以及当前 SSH 客户端能否使用已加载密钥的 ssh-agent。需要私钥口令时，请我在开发机本地输入。"
                "若没有可用的对应私钥，请回传你实际要使用的一行 .pub 公钥，供我在 WBSM 导入。"
                "不要输出私钥、私钥口令或登录密码。主机地址和端口以我提供的 AI 接入信息为准。\n\n"
                f"{public_key}"
            )

        def import_key():
            editor.destroy()
            select_public_key()

        def revoke_selected():
            selected = table.selection()
            if not selected:
                return
            fingerprint = table.item(selected[0], "values")[1]
            if messagebox.askokcancel(
                editor.title(),
                f"撤销此公钥的新登录权限？\nRevoke this public key for new logins?\n\n{fingerprint}",
                parent=editor, default=messagebox.CANCEL,
            ):
                editor.destroy()
                start("key-revoke", account=connection["account"], fingerprint=fingerprint)

        def revoke_all():
            if messagebox.askokcancel(
                editor.title(),
                "撤销全部公钥的新登录权限？已有会话可继续使用。\n"
                "Revoke all listed public keys for new logins? Existing sessions continue.",
                parent=editor, default=messagebox.CANCEL,
            ):
                editor.destroy()
                start("key-revoke-all", account=connection["account"])

        preview = tk.Text(editor, width=70, height=4, wrap="char", state="disabled")
        actions = ttk.Frame(editor)
        actions.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(actions, text="导入公钥 / Import Key", command=import_key).pack(side="left")

        def load_keys():
            editor.destroy()
            start("key-list", account=connection["account"])

        ttk.Button(actions,text="读取公钥 / Load Keys" if keys is None else "刷新 / Refresh",
                   command=load_keys).pack(side="left",padx=4)
        revoke = ttk.Button(actions, text="撤销选中 / Revoke Selected", command=revoke_selected)
        revoke.pack(side="left", padx=6)
        revoke_all_button = ttk.Button(actions, text="撤销全部公钥 / Revoke All Keys", command=revoke_all)
        revoke_all_button.pack(side="left", padx=(0, 6))
        if not keys:
            revoke_all_button.state(["disabled"])
        def toggle_public_key(event=None):
            if event and not table.identify_row(event.y):
                return
            selected = table.selection()
            public_key = keys_by_row[selected[0]].get("publicKey") if selected else None
            if preview.winfo_manager() or not public_key:
                preview.pack_forget()
                view_key.configure(text=tr("查看公钥", "View public key"))
                return
            preview.configure(state="normal")
            preview.delete("1.0", "end")
            preview.insert("1.0", public_key)
            preview.configure(state="disabled")
            preview.pack(fill="x", before=actions, padx=8, pady=(0, 8))
            view_key.configure(text=tr("隐藏公钥", "Hide public key"))

        view_key = ttk.Button(actions, text=tr("查看公钥", "View public key"), command=toggle_public_key)
        view_key.pack(side="left", padx=(0, 6))
        copy_key = ttk.Button(actions, text="复制公钥 / Copy Public Key", command=copy_selected_key)
        copy_key.pack(side="left")
        copy_key_ai = ttk.Button(actions, text="复制公钥给 AI / Copy Key for AI", command=copy_key_for_ai)
        copy_key_ai.pack(side="left", padx=6)

        def update_key_actions(event=None):
            if preview.winfo_manager():
                toggle_public_key()
            selected = table.selection()
            revoke.state(["!disabled"] if selected else ["disabled"])
            can_copy = selected and keys_by_row[selected[0]].get("publicKey")
            for button in (view_key, copy_key, copy_key_ai):
                button.state(["!disabled"] if can_copy else ["disabled"])

        update_key_actions()
        table.bind("<<TreeviewSelect>>", update_key_actions)
        table.bind("<Double-Button-1>", toggle_public_key)

    def select_public_key(draft=None, error=None):
        editor = tk.Toplevel(dialog)
        editor.title("导入公钥 / Import Public Key")
        editor.transient(dialog)
        editor.grab_set()
        ttk.Label(editor, text="粘贴开发机 SSH 公钥，或选择 .pub 文件 / Paste a public key or select a .pub file").pack(
            anchor="w", padx=10, pady=(10, 4),
        )
        if error:
            ttk.Label(editor, text=error, wraplength=520).pack(anchor="w",padx=10,pady=6)
        entry = tk.Text(editor, width=68, height=4, wrap="char")
        if draft:
            entry.insert("1.0", draft)
        entry.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        actions = ttk.Frame(editor)
        actions.pack(fill="x", padx=10, pady=(0, 10))

        def submit(value):
            nonlocal pending_public_key
            key = value.strip().replace("\t", " ")
            if (not key or len(key) > 8192 or len(key.splitlines()) != 1 or
                    not re.match(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521))[ \t]+[A-Za-z0-9+/]+={0,2}(?:[ \t]|$)",key)):
                messagebox.showerror(
                    editor.title(), "请输入一行 OpenSSH 公钥 / Enter a single OpenSSH public key.", parent=editor,
                )
                return
            pending_public_key = key
            editor.destroy()
            start("key", account=connection["account"], publicKey=key)

        def browse():
            filename = filedialog.askopenfilename(
                parent=editor, title=editor.title(), filetypes=(("OpenSSH public key", "*.pub"),),
            )
            if filename:
                try:
                    with open(filename, encoding="utf-8-sig") as source:
                        value = source.read(8193)
                except (OSError, ValueError) as exc:
                    messagebox.showerror(editor.title(), str(exc), parent=editor)
                    return
                submit(value)

        ttk.Button(actions, text="导入 / Import", command=lambda: submit(entry.get("1.0", "end-1c"))).pack(side="left")
        ttk.Button(actions, text="选择 .pub 文件 / Select .pub File", command=browse).pack(side="left", padx=6)
        editor.bind("<Escape>", lambda event: editor.destroy())
        entry.focus_set()

    def edit_credential(action, title, field):
        editor = tk.Toplevel(dialog)
        editor.title(title)
        editor.transient(dialog)
        editor.grab_set()
        ttk.Label(editor, text=title).pack(anchor="w", padx=10, pady=(10, 2))
        if action == "password":
            field_widget = SecretField(editor, tr, password=True, width=34)
            entry = field_widget.entry
        else:
            entry = field_widget = ttk.Entry(editor, width=34)
        field_widget.pack(fill="x", padx=10, pady=(0, 8))
        actions = ttk.Frame(editor)
        actions.pack(fill="x", padx=10, pady=(0, 10))

        def submit(random):
            value = entry.get()
            if not random and not value:
                entry.focus_set()
                return
            editor.destroy()
            start(action, **({} if random else {field: value}))

        ttk.Button(actions, text="保存 / Save", command=lambda: submit(False)).pack(side="left")
        ttk.Button(actions, text="随机生成 / Generate", command=lambda: submit(True)).pack(side="left", padx=6)
        entry.bind("<Return>", lambda event: submit(False))
        editor.bind("<Escape>", lambda event: editor.destroy())
        entry.focus_set()

    buttons = ttk.Frame(dialog)
    buttons.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 4))
    ttk.Label(buttons, textvariable=service_status).pack(side="left", padx=(0, 10))
    ttk.Label(buttons, textvariable=account_label).pack(side="left")
    endpoint_row = ttk.Frame(buttons)
    endpoint_row.pack(side="left", padx=(6, 8))
    details = ttk.LabelFrame(dialog, text=tr("更多设置", "More settings"), padding=6)
    service_bar = ttk.Frame(details)
    service_bar.pack(anchor="w", pady=(0, 3))
    credentials = ttk.Frame(details)
    credentials.pack(anchor="w")
    ssh_options = ttk.Frame(details)
    ssh_options.pack(anchor="w", pady=3)
    def toggle_details():
        if details.grid_info():
            details.grid_remove()
            more.configure(text=tr("更多设置 ▾", "More ▾"))
        else:
            details.grid(row=9, column=0, sticky="nsew", padx=10, pady=(4, 10))
            more.configure(text=tr("收起设置 ▴", "Less ▴"))
            if not tailscale:
                refresh_tailscale()
        refresh_preview()
    more = ttk.Button(buttons, text=tr("更多设置 ▾", "More ▾"), command=toggle_details)
    more.pack(side="right")
    enable = ttk.Button(buttons, text=tr("启用 SSH", "Enable SSH"), command=lambda: start("enable"))
    disable = ttk.Button(credentials, text=tr("禁用账号", "Disable Account"), command=lambda: start("disable"))
    change_account = ttk.Button(
        credentials, text=tr("修改账号", "Account"),
        command=lambda: edit_credential("rename", "修改账号 / Change account", "name"),
    )
    change_account.pack(side="left", padx=4)
    change_password = ttk.Button(
        credentials, text=tr("修改密码", "Password"),
        command=lambda: edit_credential("password", "修改密码 / Change password", "password"),
    )
    change_password.pack(side="left", padx=4)
    disable.pack(side="left", padx=4)
    access_bar = ttk.Frame(dialog)
    access_bar.grid(row=3, column=0, sticky="ew", padx=8, pady=(6, 0))
    access_bar.grid_remove()
    tailscale_bar = ttk.Frame(details)
    tailscale_bar.pack(anchor="w")
    tailscale = {}
    tailscale_results = queue.Queue()
    use_tailscale = dialog.variable(tk.BooleanVar, False)
    tailscale_status = dialog.variable()

    def refresh_selected_address():
        refresh_cua()
        refresh_preview()

    def refresh_tailscale():
        tailscale["status"] = "checking"
        tailscale_status.set(tr("正在检测…", "Checking…"))
        refresh_tail_button.state(["disabled"])
        refresh_selected_address()

        def finish():
            if tailscale_results.empty():
                dialog.after(120, finish)
                return
            tailscale.update(tailscale_results.get_nowait())
            state = tailscale["status"]
            if state == "ready":
                endpoint = tailscale.get("name") or tailscale["address"]
                label = endpoint + tr(" · 已加入，请在控制端验证连接", " · Joined. Verify on controller.")
            else:
                label = {
                    "missing": tr("未安装", "Not installed"),
                    "disconnected": tr("请登录或检查设备审批", "Sign in or check device approval"),
                    "unavailable": tr("无法检测地址", "Address unavailable"),
                }[state]
            tailscale_status.set(label)
            refresh_tail_button.state(["!disabled"])
            refresh_selected_address()

        threading.Thread(target=lambda: tailscale_results.put(_detect_tailscale()), daemon=True).start()
        dialog.after(120, finish)

    ttk.Checkbutton(tailscale_bar, text=tr("使用 Tailscale", "Use Tailscale"),
                    variable=use_tailscale, command=refresh_selected_address).pack(side="left", padx=4)
    refresh_tail_button = ttk.Button(tailscale_bar, text=tr("刷新", "Refresh"), command=refresh_tailscale)
    refresh_tail_button.pack(side="left", padx=4)
    ttk.Button(tailscale_bar, text=tr("安装与登录", "Setup"),
               command=lambda: webbrowser.open("https://tailscale.com/docs/install/windows")).pack(side="left")
    ttk.Label(tailscale_bar, textvariable=tailscale_status, wraplength=265).pack(side="left", padx=6)
    copy_bar = ttk.Frame(access_bar)
    copy_bar.pack(anchor="w")
    copy_account = ttk.Button(
        credentials, text=tr("复制账号", "Copy Account"), command=lambda: copy_text(connection.get("account")),
    )
    copy_password = ttk.Button(
        credentials, text=tr("复制密码", "Copy Password"), command=copy_current_password,
    )
    view_password = ttk.Button(credentials, text=tr("查看密码", "Show password"), command=view_current_password)
    copy_ssh = ttk.Button(credentials, text=tr("复制 SSH 命令", "Copy SSH"), command=copy_ssh_command)
    copy_button = ttk.Button(copy_bar, text=tr("复制 AI 接入信息", "Copy AI Connection"), command=copy_connection)
    for button in (copy_account, copy_password, copy_ssh, copy_button):
        button.state(["disabled"])
        button.pack(side="left", padx=4)
    import_key = ttk.Button(
        copy_bar, text=tr("管理公钥", "Manage Keys"),
        command=manage_public_keys,
    )
    import_key.state(["disabled"])
    import_key.pack(side="left", padx=4)
    startup = ttk.Checkbutton(
        service_bar, text=tr("随 WBSM 启动", "Start with WBSM"),
        variable=start_with_app, command=change_startup,
    )
    startup.pack(side="left", padx=6)

    package_bar = ttk.Frame(details)
    package_bar.pack(anchor="w", pady=3)
    bundled = _bundled_installer()
    installer = bundled.name if bundled else ""
    match = re.search(r"-v([\d.]+)\.msi$", installer, re.IGNORECASE)
    package_version = match[1] if match else installer or tr("未内置", "Not bundled")
    ttk.Label(package_bar, text=tr("OpenSSH 离线包", "Bundled OpenSSH") + f" · {package_version}").pack(side="left")
    ttk.Button(
        package_bar, text=tr("加速下载", "Faster Download"),
        command=lambda: webbrowser.open("https://github.com/shellsec/gh-release-fetch"),
    ).pack(side="left", padx=6)

    ttk.Button(
        package_bar, text=tr("官方下载", "Official Downloads"),
        command=lambda: webbrowser.open("https://github.com/PowerShell/Win32-OpenSSH/releases"),
    ).pack(side="left")

    start_service = ttk.Button(dialog, text=tr("启动服务", "Start SSH"), command=lambda: control_service("service-start"))
    stop_service = ttk.Button(service_bar, text=tr("停止服务", "Stop SSH"), command=lambda: control_service("service-stop"))
    restart_service = ttk.Button(service_bar, text=tr("重启服务", "Restart SSH"), command=lambda: control_service("service-restart"))
    refresh_service = ttk.Button(buttons, text=tr("刷新", "Refresh"), width=8, command=lambda: start("status"))
    refresh_service.pack(side="right", padx=5)
    ssh_audit_button = ttk.Button(service_bar, text=tr("SSH/SFTP 日志", "SSH/SFTP logs"), command=lambda: start("ssh-audit"))
    change_port = ttk.Button(ssh_options, text=tr("修改端口", "Change Port"), command=edit_port)
    change_port.state(["disabled"])
    change_port.pack(side="left", padx=(0, 4))
    forward_enabled = dialog.variable(tk.BooleanVar, False)
    forward_button = ttk.Checkbutton(ssh_options, text=tr("启用 SSH 转发", "Enable forwarding"),
                                     variable=forward_enabled,command=edit_forwarding)
    forward_button.pack(side="left", padx=(0,4))
    forward_button.state(["disabled"])
    target_button = ttk.Button(ssh_options, text=tr("管理授权目标", "Forwarding targets"), command=manage_targets)
    target_button.pack(side="left",padx=(0,4))
    target_button.state(["disabled"])
    for button in (stop_service, restart_service, ssh_audit_button):
        button.pack(side="left", padx=4)
    cleanup_bar = ttk.Frame(details)
    cleanup_bar.pack(anchor="w", pady=3)
    grant_directory = ttk.Button(
        copy_bar, text=tr("授权目录", "Directory Access"),
        command=lambda: start("list-directories", account=connection["account"]),
    )
    grant_directory.state(["disabled"])
    grant_directory.pack(side="left", padx=4)
    def refresh_management():
        label = tr("远程管理", "Management")
        if manager.active():
            label += {"saved": tr(" · 开 · 主窗口截图已授权", " · On · Main window granted"),
                      "paused": tr(" · 开 · 主窗口截图已暂停", " · On · Main window paused"),
                      "keys-changed": tr(" · 开 · 公钥需复核", " · On · Recheck SSH keys")
                      }.get(manager.ssh_window_state(connection.get("account")),
                            tr(" · 开 · 主窗口截图未授权", " · On · Main window not shared"))
        elif manager.settings or manager.fault:
            label += tr(" · 待检查", " · Check")
        else:
            label += tr(" · 关", " · Off")
        management_button.configure(text=label)

    def open_management(*, snapshots=False, enable=False):
        from management_ui import show
        if manager and connection:
            def saved():
                access_overview()
                refresh_cua()
                refresh_preview()
            show(manager, dialog, connection["account"], tr, saved, snapshots=snapshots, enable_snapshots=enable)

    if manager:
        management_button = ttk.Button(copy_bar, command=open_management)
        management_button.pack(side="left", padx=4)
    uninstall_ssh = ttk.Button(
        cleanup_bar, text=tr("一键移除远程运维", "Remove Remote Access"), command=confirm_removal,
    )
    uninstall_ssh.pack(side="left", padx=4)
    ttk.Button(
        cleanup_bar, text=tr("复制生产审批约定", "Copy Production Approval"),
        command=lambda: copy_text(PRODUCTION_APPROVAL_INSTRUCTIONS),
    ).pack(side="left", padx=4)
    browser_bar = ttk.Frame(dialog)
    browser_bar.grid(row=7, column=0, sticky="ew", padx=12, pady=(3, 5))
    browser_bar.grid_remove()
    ttk.Label(browser_bar, text=tr("浏览器", "Browser"),width=12).pack(side="left")
    browser_options = ttk.Frame(details)
    browser_options.pack(anchor="w")
    browser_button = ttk.Button(
        browser_bar, text=tr("启用浏览器自动化", "Enable browser automation"), command=install_browser,
    )
    browser_button.pack(side="left", padx=(0, 8))
    repair_browser = ttk.Button(browser_options, text=tr("修复或更新浏览器", "Repair or update browser"), command=install_browser)
    browser_zip_button = ttk.Button(
        browser_options, text=tr("浏览器离线安装", "Browser ZIP"), command=install_browser_zip,
    )
    browser_zip_button.pack(side="left", padx=(0, 8))
    browser_toggle_button = ttk.Button(dialog, command=toggle_browser)
    browser_remove_button = ttk.Button(
        browser_options, text=tr("卸载浏览器环境", "Uninstall Browser"), command=uninstall_browser,
    )
    browser_remove_button.pack(side="left", padx=(0, 8))
    if desktop_mcp.has_installation(_desktop_mcp_root()):
        mcp_bar = ttk.Frame(details)
        mcp_bar.pack(anchor="w", pady=3)
        uninstall_mcp_button = ttk.Button(
            mcp_bar, text=tr("卸载 Windows-MCP", "Uninstall Windows-MCP"), command=uninstall_legacy_mcp,
        )
        uninstall_mcp_button.pack(side="left", padx=(0, 8))
        mcp_status = ttk.Label(mcp_bar, text=tr("旧版组件", "Legacy component"))
        mcp_status.pack(side="left")
    browser_label = ttk.Label(browser_bar, textvariable=browser_status, wraplength=380)
    browser_label.pack(side="left")
    preview_box = ttk.LabelFrame(details, text=tr("接入信息预览（不含密码）", "Connection preview (no password)"))
    preview = tk.Text(preview_box, height=7, width=65, wrap="word", state="disabled")
    scroll = ttk.Scrollbar(preview_box, command=preview.yview)
    preview.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right",fill="y")
    preview.pack(side="left",fill="both",expand=True)
    def can_share(account):
        saved = _load_connection_info(identity_only=True)
        return (bool(account) and saved.get("enabled") is True and saved.get("account")==account
                and _service_status()=="Running")

    def desktop_endpoints():
        route = tailscale if use_tailscale.get() else None
        if not connection or (route and route.get("status") != "ready"):
            return []
        return _ssh_endpoints(connection, route)

    refresh_cua, stop_cua, get_share, get_desktop_endpoint = cua_ui.attach(
        dialog, connection, lambda:current_service_status, can_share, copy_text,
        lambda:current_handoff(connection) if connection else None,
        refresh_preview, desktop_endpoints, extras=details, endpoint_row=endpoint_row, tr=tr, manager=manager,
        open_snapshots=(lambda enable=False: open_management(snapshots=True, enable=enable)) if manager else None)
    if manager:
        manager.share = get_share
        last_management = None

        def observe_management():
            nonlocal last_management
            service = manager.service
            event = (service, service.last_event, service.active) if service else None
            if event != last_management and refresh_service.instate(["!disabled"]) and not browser_busy:
                last_management = event
                refresh_cua()
                if service and not service.active and service.last_event:
                    start("status")
            refresh_management()
            dialog.after(1200, observe_management)

        def detach_management(event):
            if event.widget is dialog and manager.share is get_share:
                manager.share = lambda: None

        dialog.bind("<Destroy>", detach_management, add="+")
        observe_management()
    start("status")
