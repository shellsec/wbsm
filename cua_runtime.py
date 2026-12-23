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


def check_stdio(exe, pid=None):
    """Negotiate real MCP without reading a user's windows or performing actions."""
    def rpc(method, **data):
        return json.dumps(dict(jsonrpc="2.0", method=method, **data)) + "\n"
    requests = rpc("initialize", id=1, params=dict(protocolVersion="2025-06-18", capabilities={},
                   clientInfo={"name": "WBSM", "version": "1"}))
    requests += rpc("notifications/initialized") + rpc("tools/list", id=2)
    result = subprocess.run([str(exe), "mcp", *(["--pid", str(pid)] if pid else [])],
                            cwd=exe.parent, input=requests.encode(), capture_output=True, timeout=15,
                            env=dict(os.environ, **ENV), creationflags=subprocess.CREATE_NO_WINDOW)
    messages = {r.get("id"): r.get("result", {}) for r in map(json.loads, result.stdout.splitlines())}
    info = messages.get(1, {}).get("serverInfo", {})
    tools = {t["name"] for t in messages.get(2, {}).get("tools", [])}
    if (result.returncode or info.get("name") != "cua-driver" or info.get("version") != VERSION
            or not (tools == {"computer"} if pid else {"computer", "apps"} <= tools)):
        raise RuntimeError(f"Cua MCP 验收失败 / Verification failed ({result.returncode})")
    return sorted(tools)


def verify(path):
    _validate(path)
    tools = check_stdio(path / FILES[0])
    check_stdio(path / FILES[0], os.getpid())
    return tools


def install(root, report, offline=None):
    spec = artifact()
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
        with tempfile.TemporaryDirectory(dir=root) as temp:
            work = Path(temp)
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
            report("verify MCP", VERSION)
            tools = verify(stage)
            old = work / "old"
            if dest.exists():
                dest.rename(old)
            try:
                stage.rename(dest)
                (work / "verified").write_text(VERSION, encoding="ascii")
                (work / "verified").replace(root / "verified")
            except OSError:
                if dest.exists():
                    dest.rename(stage)
                if old.exists():
                    old.rename(dest)
                raise
            return tools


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
