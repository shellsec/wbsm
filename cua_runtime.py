"""Private, opt-in Cua Driver. No system installer, service, or global MCP edits."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

from browser_runtime import _download, _regular, _runtime_lock
from program_update import UPDATE_MIRRORS

VERSION = "0.85.0"
BUILDS = {
    "x86_64": (33117139, "1e351a02c6166c6199ecbf11faf32b44e99482b0cd6d9c1e9f76d5edd39a13bc",
               "e84fedbda19b9a1db4fbbecf1efcefe5196d60ead2578bfcdd9bdb78881fcade",
               "a5bc9f1dc98afa53209e98fcd2f84ad2b866ff1905c4b902e0df41bda71410e5"),
    "arm64": (30900918, "a8d874d09995f4d12ad3dc3dac460925e009ee046bca3b552b604e8c0b404a4a",
              "a909817f92b06984d6f77d42f53a88f42857d528b02f9862732af390e39563f8",
              "817468c90558715366ce1bee9fa43670a855458e3e0ca713dbb07133fde6b274"),
}
FILES = ("cua-driver.exe", "cua-driver-uia.exe", "LICENSE", "THIRD_PARTY_NOTICES.md")
ENV = {"DO_NOT_TRACK": "1"}


def architecture():
    native = os.getenv("PROCESSOR_ARCHITEW6432") or platform.machine()
    return {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64"}.get(native.lower())


def supported():
    return sys.platform == "win32" and sys.getwindowsversion().major >= 10 and architecture() in BUILDS


def artifact():
    if not supported():
        raise RuntimeError("需 Windows 10 / Server 2016 或更高版本及 x64/ARM64。Requires Windows 10+ x64/ARM64.")
    arch = architecture()
    size, digest = BUILDS[arch][:2]
    name = f"cua-driver-rs-{VERSION}-windows-{arch}"
    url = f"https://github.com/trycua/cua/releases/download/cua-driver-rs-v{VERSION}/{name}.zip"
    return dict(name=name, url=url, size=size, sha256=digest, mirrors=[f"{m}/{url}" for m in UPDATE_MIRRORS])


def home():
    return Path(os.environ["LOCALAPPDATA"]) / "WindowsBatchScriptManager" / "Cua"


def executable(root):
    return root / "managed" / FILES[0]


def _owned(path):
    return (_regular(path, stat.S_ISDIR) and _regular(path / "wbsm.json", stat.S_ISREG)
            and (path / "wbsm.json").read_bytes() == b'{"owner":"WBSM-Cua"}'
            and all(p.name in (*FILES, "wbsm.json") and _regular(p, stat.S_ISREG)
                    for p in path.iterdir()))


def _validate(path):
    if not _owned(path):
        raise ValueError("非 WBSM 安装目录或有额外文件 / Unmanaged files")
    for name, digest in zip(FILES, BUILDS[architecture()][2:]):
        if hashlib.sha256((path / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"{name} 校验失败，请重新安装 / Invalid SHA-256. Reinstall.")


def installed(root):
    try:
        return (supported() and _regular(root, stat.S_ISDIR) and _owned(root / "managed")
                and all(_regular(root / "managed" / n, stat.S_ISREG) for n in FILES)
                and (root / "verified").read_text("ascii") == VERSION)
    except (OSError, ValueError):
        return False


def local_config(root):
    _validate(executable(root).parent)
    return {"mcpServers": {"cua-driver": {"command": str(executable(root)), "args": ["mcp"], "env": ENV}}}


def _retry_busy(operation, *args, **kwargs):
    """Windows can briefly deny access after extracting or executing a binary."""
    for delay in (0.1, 0.25, 0.5, 1, 2):
        try:
            return operation(*args, **kwargs)
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33, 145):
                raise
            time.sleep(delay)
    return operation(*args, **kwargs)


def driver_rpc(driver, message):
    driver.stdin.write((json.dumps(message, allow_nan=False) + "\n").encode())
    driver.stdin.flush()
    if "id" not in message:
        return
    while True:
        response = driver.stdout.readline(32 * 1024 * 1024)
        if not response:
            raise ValueError("Cua Driver disconnected")
        reply = json.loads(response)
        if not isinstance(reply, dict):
            raise ValueError("Invalid Cua Driver response")
        if reply.get("id") == message["id"]:
            return reply


def initialize_app_driver(driver, *, catalog=False, timeout=10):
    """Bound the live MCP handshake even when a driver starts but never replies."""
    expired = threading.Event()

    def expire():
        expired.set()
        driver.terminate()

    timer = threading.Timer(timeout, expire)
    timer.start()
    try:
        hello = driver_rpc(driver, dict(jsonrpc="2.0", id=1, method="initialize",
            params=dict(protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="WBSM", version="1"))))
        info = hello.get("result", {}).get("serverInfo", {})
        if info.get("name") != "cua-driver" or info.get("version") != VERSION:
            raise ValueError("Cua Driver identity or version mismatch")
        driver_rpc(driver, dict(jsonrpc="2.0", method="notifications/initialized"))
        if catalog:
            reply = driver_rpc(driver, dict(jsonrpc="2.0", id=2, method="tools/list"))
            tools = reply.get("result", {}).get("tools", [])
            if (not isinstance(tools, list) or len(tools) != 1 or tools[0].get("name") != "computer"
                    or not isinstance(tools[0].get("inputSchema", {}).get("properties"), dict)):
                raise ValueError("Invalid Cua single-app tool list")
            return tools[0]
    except (AttributeError, TypeError) as exc:
        raise ValueError("Invalid Cua handshake") from exc
    finally:
        timer.cancel()
        timer.join()
        if expired.is_set():
            raise TimeoutError(f"Cua MCP 握手超时 / Handshake timed out ({timeout}s)")


def check_stdio(exe, pid=None, *, return_schema=False):
    """Negotiate real MCP without reading a user's windows or performing actions."""
    def rpc(method, **data):
        return json.dumps(dict(jsonrpc="2.0", method=method, **data)) + "\n"
    requests = rpc("initialize", id=1, params=dict(protocolVersion="2025-06-18", capabilities={},
                   clientInfo={"name": "WBSM", "version": "1"}))
    requests += rpc("notifications/initialized") + rpc("tools/list", id=2)
    mode = "单应用 / App" if pid else "本机 / Local"
    try:
        result = _retry_busy(subprocess.run, [str(exe), "mcp", *(["--pid", str(pid)] if pid else [])],
                             cwd=exe.parent, input=requests.encode(), capture_output=True, timeout=15,
                             env=dict(os.environ, **ENV), creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Cua MCP · {mode} · 验收超时 / Timed out (15s)") from exc
    except OSError as exc:
        raise RuntimeError(f"Cua MCP · {mode} · 启动失败 / Launch failed: {exc}") from exc
    try:
        messages = {r.get("id"): r.get("result", {}) for r in map(json.loads, result.stdout.splitlines())}
        info = messages.get(1, {}).get("serverInfo", {})
        tools = {t["name"] for t in messages.get(2, {}).get("tools", [])}
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise RuntimeError(f"Cua MCP · {mode} · 响应无效 / Invalid response ({result.returncode})") from exc
    if (result.returncode or not isinstance(info, dict) or info.get("name") != "cua-driver" or info.get("version") != VERSION
            or not (tools == {"computer"} if pid else {"computer", "apps"} <= tools)):
        raise RuntimeError(f"Cua MCP · {mode} · 验收失败 / Verification failed (exit {result.returncode})")
    if return_schema and pid:
        return messages[2]["tools"][0]
    return sorted(tools)


def verify(path):
    _retry_busy(_validate, path)
    tools = check_stdio(path / FILES[0])
    check_stdio(path / FILES[0], os.getpid())
    return tools


def install(root, report, offline=None):
    spec = artifact()
    root = Path(root).absolute()
    root.mkdir(parents=True, exist_ok=True)
    with _runtime_lock(root):
        dest = executable(root).parent
        if os.path.lexists(dest) and not _owned(dest):
            raise ValueError("非托管目录，保留原文件 / Unmanaged directory")
        if not offline and installed(root):
            try:
                report("verify", VERSION)
                return verify(dest)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass
        # Python 3.10 TemporaryDirectory can recurse into a locked EXE as if
        # it were a directory, masking the actual error with WinError 267.
        work = Path(tempfile.mkdtemp(prefix=".cua-install-", dir=root))
        old, marker = work / "old", root / "verified"
        preserve_work = False
        try:
            archive = work / "driver.zip"
            if offline:
                report("verify ZIP", VERSION)
                if (offline.stat().st_size != spec["size"]
                        or hashlib.sha256(offline.read_bytes()).hexdigest() != spec["sha256"]):
                    raise ValueError("请选择匹配版本和架构的官方 ZIP / Wrong ZIP or SHA-256")
                shutil.copyfile(offline, archive)
            else:
                _download(spec, archive, report)
            if hashlib.sha256(archive.read_bytes()).hexdigest() != spec["sha256"]:
                raise ValueError("Invalid Cua ZIP SHA-256")
            stage = work / "new"
            stage.mkdir()
            with zipfile.ZipFile(archive) as package:
                for name in FILES:
                    with package.open(spec["name"] + "/" + name) as src, (stage/name).open("xb") as dst:
                        shutil.copyfileobj(src, dst)
            (stage / "wbsm.json").write_bytes(b'{"owner":"WBSM-Cua"}')
            _retry_busy(_validate, stage)
            # Probe at the permanent path so success needs no directory move
            # while Windows may still hold a handle to the driver.
            (work / "verified").write_text(VERSION, encoding="ascii")
            previous_marker = work / "old-verified"
            moved = False
            try:
                if os.path.lexists(marker):
                    if not _regular(marker, stat.S_ISREG):
                        raise ValueError("Invalid Cua verification marker")
                    _retry_busy(marker.rename, previous_marker)
                if dest.exists():
                    _retry_busy(dest.rename, old)
                _retry_busy(stage.rename, dest)
                moved = True
                report("verify MCP", VERSION)
                tools = verify(dest)
                _retry_busy((work / "verified").replace, marker)
            except Exception as failure:
                preserve_work = True
                try:
                    if moved:
                        _retry_busy(dest.rename, stage)
                    if old.exists():
                        _retry_busy(old.rename, dest)
                    if previous_marker.exists():
                        _retry_busy(previous_marker.rename, marker)
                except OSError as rollback:
                    raise RuntimeError(f"{failure}\n回滚未完成 / Rollback incomplete: {rollback}\n{work}") from failure
                preserve_work = False
                raise
            return tools
        finally:
            # A rollback failure must not destroy the previous installation.
            if not preserve_work:
                try:
                    _retry_busy(shutil.rmtree, work)
                except OSError:
                    # A busy file must not mask probe errors or invalidate a successful install.
                    report("临时文件暂被占用 / Cleanup pending", str(work))


def uninstall(root):
    if not root.exists():
        return
    with _runtime_lock(root):
        path = executable(root).parent
        if os.path.lexists(path):
            if not _owned(path):
                raise ValueError("目录有额外文件，已保留 / Unmanaged files")
            shutil.rmtree(path)
        (root / "verified").unlink(missing_ok=True)
