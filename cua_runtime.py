"""Private, opt-in Cua Driver. No system installer, service, or global MCP edits."""
from contextlib import contextmanager
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib

from browser_runtime import _download, _regular, _open_runtime_lock, _runtime_lock as _exclusive_lock
from program_update import UPDATE_MIRRORS
from windows_launch import child_start
from version import __version__ as APP_VERSION

VERSION = "0.86.0"
PREVIOUS_VERSION = "0.85.0"
CALL_TIMEOUT = 45


class DriverBusy(OSError):
    """An incompatible operation already holds this installation."""


@contextmanager
def _driver_lock_byte(handle, offset):
    import ctypes as c
    from ctypes import wintypes as w

    class Overlapped(c.Structure):
        _fields_ = [("internal", c.c_size_t), ("internal_high", c.c_size_t),
                    ("offset", w.DWORD), ("offset_high", w.DWORD), ("event", w.HANDLE)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    region = Overlapped(offset=offset)
    # LOCKFILE_FAIL_IMMEDIATELY. The shared byte protects the driver files,
    # the exclusive byte limits each kind of user to one live operation.
    flags = 0x01 | (0x02 if offset else 0)
    if not kernel.LockFileEx(w.HANDLE(handle), flags, 0, 1, 0, c.byref(region)):
        code = c.get_last_error()
        if code == 33:  # ERROR_LOCK_VIOLATION
            raise DriverBusy("Cua 正在使用或更新，请稍后重试。 / Cua is busy. Retry later.")
        raise c.WinError(code)
    try:
        yield
    finally:
        if not kernel.UnlockFileEx(w.HANDLE(handle), 0, 1, 0, c.byref(region)):
            raise c.WinError(c.get_last_error())


@contextmanager
def _runtime_lock(root, *, usage=None):
    """One isolated worker per use, none during runtime replacement."""
    if usage is None or os.name != "nt":
        # Install, remove and previous WBSM releases exclusively lock byte zero.
        with _exclusive_lock(root):
            yield
        return
    import msvcrt
    # A desktop share keeps its slot even while waiting for the SSH client.
    # A separately approved app snapshot has its own short-lived PID-bound worker.
    slot = {"share": 1, "test": 2, "wbsm": 3, "app": 4}[usage]
    with _open_runtime_lock(root) as stream:
        handle = msvcrt.get_osfhandle(stream.fileno())
        with _driver_lock_byte(handle, 0), _driver_lock_byte(handle, slot):
            yield


BUILDS = {
    "x86_64": (32786504, "26f2ff7ec32917113cbc72bdd3f85c5a62890df053a17a8e760c2bdd371a87f1",
               "929b51c995f11e658d53dfe84a8b2ab1122f9ce7f037bd6661c270fd1e25dc6b",
               "3fb54602b97cfe9bafb22147f49ee86abfe5a7275975ed012a4c69887c6a5ccd"),
    "arm64": (30637134, "ae6d545bf740b063fbf45de4b4a6dc3cf1e620cfcb41f0c3b3990114e3d81c4a",
              "64ac984bf1b3742ab18aaf5007c3c20185e5b0dc0c6c333f553120bb29e974c2",
              "92f82666546dc0b5867c8e1587cee58d5df12fb8a444411abb45b60c616ff0cf"),
}
PREVIOUS_BUILDS = {
    "x86_64": (33117139, "1e351a02c6166c6199ecbf11faf32b44e99482b0cd6d9c1e9f76d5edd39a13bc",
               "e84fedbda19b9a1db4fbbecf1efcefe5196d60ead2578bfcdd9bdb78881fcade",
               "a5bc9f1dc98afa53209e98fcd2f84ad2b866ff1905c4b902e0df41bda71410e5"),
    "arm64": (30900918, "a8d874d09995f4d12ad3dc3dac460925e009ee046bca3b552b604e8c0b404a4a",
              "a909817f92b06984d6f77d42f53a88f42857d528b02f9862732af390e39563f8",
              "817468c90558715366ce1bee9fa43670a855458e3e0ca713dbb07133fde6b274"),
}
FILES = ("cua-driver.exe", "cua-driver-uia.exe", "LICENSE", "THIRD_PARTY_NOTICES.md")
ENV = {"DO_NOT_TRACK": "1"}
DLL_INIT_FAILED = 0xC0000142


def startup_report(stage, driver_version, modes, results):
    """Only fixed labels, numeric errors and version numbers may leave the desktop."""
    return dict(stage=stage, wbsm=APP_VERSION, driver=driver_version, architecture=architecture(),
                windowsBuild=sys.getwindowsversion().build, modes=list(modes), results=dict(results))


class DriverStartupError(OSError):
    """Preserve the NTSTATUS instead of reporting a subsequent broken stdio pipe."""
    def __init__(self, status):
        self.status = status & 0xFFFFFFFF
        self.modes = ()
        self.results = {}
        meaning = {
            DLL_INIT_FAILED: "Windows DLL 初始化失败 / Windows DLL initialization failed.",
            0xC0000135: "缺少依赖的 DLL / Required DLL missing.",
            0xC000007B: "程序或依赖与系统不兼容 / Invalid executable or DLL format.",
            0xC0000022: "Windows 拒绝访问 / Windows denied access.",
        }.get(self.status, "驱动启动失败 / Driver startup failed.")
        super().__init__(f"Cua 0x{self.status:08X} · {meaning}")

    def diagnostics(self, stage, driver_version):
        # Send only fixed labels, numeric errors and version numbers. No command, SID, path or environment.
        modes = [mode or "attended-view" for mode in self.modes] or ["standard"]
        return startup_report(stage, driver_version, modes,
                              self.results or {modes[-1]: f"0x{self.status:08X}"})


def exit_status(driver, timeout=.35):
    # Pipes can reach EOF slightly before Windows signals the process handle.
    until = time.monotonic() + timeout
    code = driver.poll()
    while code is None and time.monotonic() < until:
        time.sleep(.01)
        code = driver.poll()
    return code if type(code) is int else None


def start_with_retry(start, *, stop=None):
    """Only retry a native loader failure, before an application can receive actions."""
    try:
        return start(False)
    except DriverStartupError as exc:
        if exc.status != DLL_INIT_FAILED:
            raise
        if stop is None:
            time.sleep(.25)
        elif stop.wait(.25):
            raise
    return start(True)


def _profile_environment(token=None):
    """Build a fresh block for this logged-in user, without inheriting WBSM's process environment."""
    import ctypes as c
    from ctypes import wintypes as w
    kernel = c.WinDLL("kernel32", use_last_error=True)
    userenv = c.WinDLL("userenv", use_last_error=True)
    userenv.CreateEnvironmentBlock.argtypes = [c.POINTER(c.c_void_p), w.HANDLE, w.BOOL]
    userenv.DestroyEnvironmentBlock.argtypes = [c.c_void_p]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    own = w.HANDLE()
    block = c.c_void_p()
    if token is None:
        adv = c.WinDLL("advapi32", use_last_error=True)
        adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)]
        kernel.GetCurrentProcess.restype = w.HANDLE
        # TOKEN_QUERY | TOKEN_DUPLICATE. We only need the process's own user environment.
        if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 0xA, c.byref(own)):
            raise c.WinError(c.get_last_error())
        token = own
    try:
        if not userenv.CreateEnvironmentBlock(c.byref(block), token, False) or not block.value:
            raise c.WinError(c.get_last_error())
        env = {}
        address = block.value
        while entry := c.wstring_at(address):
            key, sep, value = entry.partition("=")
            if sep and key:  # Ignore per-drive current-directory entries such as =C:=...
                env[key.upper()] = value
            address += len(entry.encode("utf-16-le", errors="surrogatepass")) + 2
        return env
    finally:
        if block.value:
            userenv.DestroyEnvironmentBlock(block)
        if own.value:
            kernel.CloseHandle(own)


def driver_environment(*, fresh=False, token=None):
    env = dict(os.environ)
    if fresh:
        try:
            profile = _profile_environment(token)
            if profile.get("SYSTEMROOT"):
                env = profile
        except OSError:
            # Some policies disallow reading a token's profile. Keep the same token
            # and still allow the existing desktop retry.
            pass
    env.update(ENV)
    frozen = getattr(sys, "_MEIPASS", None)
    if frozen:
        base = os.path.normcase(os.path.abspath(frozen))
        def bundled(entry):
            path = os.path.normcase(os.path.normpath(entry.strip('"')))
            return path == base or path.startswith(base + os.sep)
        if "PATH" in env:
            env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep) if not bundled(p))
        for name in ("TCL_LIBRARY", "TK_LIBRARY"):
            if name in env and bundled(env[name]):
                env.pop(name)
    return env


def _spawn(exe, pid, fresh=False):
    command = [str(exe), "mcp", *(["--pid", str(pid)] if pid else [])]
    env = driver_environment(fresh=fresh)
    with child_start(quiet=True):
        driver = subprocess.Popen(command, cwd=exe.parent, env=env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
    # A buffered stdin can re-flush an already broken pipe on context exit,
    # masking the original startup exception. Keep the large stdout reads buffered.
    driver.stdin = driver.stdin.detach()
    return driver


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


def installed_version(root):
    """Use the marker only to select a pin set. Always hash both binaries before use."""
    marker = root / "verified"
    try:
        if _regular(marker, stat.S_ISREG) and marker.stat().st_size < 32:
            version = marker.read_text("ascii")
            if version in (VERSION, PREVIOUS_VERSION):
                return version
    except (OSError, ValueError):
        pass
    return None


def expected_version(exe):
    # An installation being probed has no marker until both real handshakes pass.
    return installed_version(Path(exe).parent.parent) or VERSION


def _validate(path):
    if not _owned(path):
        raise ValueError("非 WBSM 安装目录或有额外文件 / Unmanaged files")
    pins = PREVIOUS_BUILDS if installed_version(path.parent) == PREVIOUS_VERSION else BUILDS
    for name, digest in zip(FILES, pins[architecture()][2:]):
        if hashlib.sha256((path / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"{name} 校验失败，请重新安装 / Invalid SHA-256. Reinstall.")


def installed(root):
    try:
        return (supported() and _regular(root, stat.S_ISDIR) and _owned(root / "managed")
                and all(_regular(root / "managed" / n, stat.S_ISREG) for n in FILES)
                and installed_version(root) is not None)
    except (OSError, ValueError):
        return False


def local_config(root):
    _validate(executable(root).parent)
    return {"mcpServers": {"cua-driver": {"command": str(executable(root)), "args": ["mcp"], "env": ENV}}}


def _retry_busy(operation, *args, cancel=None, **kwargs):
    """Windows can briefly deny access after extracting or executing a binary."""
    for delay in (0.1, 0.25, 0.5, 1, 2):
        try:
            return operation(*args, **kwargs)
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33, 145):
                raise
            if cancel is None:
                time.sleep(delay)
            elif cancel.wait(delay):
                raise RuntimeError("Cua session stopped") from None
    return operation(*args, **kwargs)


class DriverFrameError(ValueError):
    """A fixed diagnostic code. Do not forward driver output or JSON fragments."""
    def __init__(self, reason):
        self.reason = reason
        super().__init__("Cua Driver disconnected" if reason == "driver-eof" else reason)


def check_test_frame(result):
    """Bounded validation for the driver's 8-bit RGB/RGBA test-window PNG only."""
    return _check_png_frame(result, 880, 960)


def check_wbsm_frame(result, hwnd):
    """Only the exact native window, with no input or screen/crop fallback."""
    meta = result.get("_meta") if isinstance(result, dict) else None
    live = meta.get("ai.cua/live") if isinstance(meta, dict) else None
    if (not isinstance(live, dict) or type(live.get("window")) is not int
            or live["window"] != hwnd or live.get("source") != "Windows Graphics Capture"
            or any(live.get(k) != 0 for k in ("requested", "attempted", "completed"))):
        raise DriverFrameError("wrong-window")
    return _check_png_frame(result, 2560, 4096)


def checked_window_png(raw):
    """Apply the same image size, CRC and blank-frame checks to a consented native frame."""
    image = dict(type="image", data=base64.b64encode(raw).decode("ascii"))
    return _check_png_frame({"content": [image]}, 2560, 4096)


def _check_png_frame(result, max_width, max_height):
    if not isinstance(result, dict) or result.get("isError"):
        raise DriverFrameError("tool-error")
    items = result.get("content")
    frames = [v for v in items if isinstance(v, dict) and v.get("type") == "image"] if isinstance(items, list) else []
    if len(frames) != 1:
        raise DriverFrameError("no-image")
    data = frames[0].get("data")
    if not isinstance(data, str) or len(data) > 5_000_000:
        raise DriverFrameError("invalid-image")
    try:
        png = base64.b64decode(data, validate=True)
        if not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
            raise ValueError
        width, height, bits, mode, comp, filt, interlace = struct.unpack(">IIBBBBB", png[16:29])
        if not (200 <= width <= max_width and 100 <= height <= max_height and bits == 8
                and mode in (2,6) and comp == filt == interlace == 0):
            raise ValueError
        offset, blocks = 8, []
        while offset + 12 <= len(png):
            size, kind = struct.unpack_from(">I4s", png, offset)
            end = offset + 8 + size
            if end + 4 > len(png) or zlib.crc32(png[offset+4:end]) != struct.unpack_from(">I", png, end)[0]:
                raise ValueError
            if kind == b"IDAT":
                blocks.append(png[offset+8:end])
            offset = end + 4
            if kind == b"IEND":
                if size or offset != len(png):
                    raise ValueError
                break
        else:
            raise ValueError
        channels = 4 if mode == 6 else 3
        stride = 1 + width * channels
        decoder = zlib.decompressobj()
        rows = decoder.decompress(b"".join(blocks), stride * height + 1)
        if (len(rows) != stride * height or not decoder.eof or decoder.unused_data
                or any(f > 4 for f in rows[::stride])):
            raise ValueError
        # A uniform frame has identical filtered pixels after the left edge,
        # including with Sub, Average and Paeth. The test contains several text rows.
        pixels = range(1 + channels, stride, channels)
        if not any(len(set(rows[i+p:i+p+channels] for p in pixels)) > 1
                   for i in range(0, len(rows), stride)):
            raise DriverFrameError("blank-image")
        return data
    except DriverFrameError:
        raise
    except (ValueError, struct.error, zlib.error) as exc:
        raise DriverFrameError("invalid-image") from exc


def driver_rpc(driver, message):
    data = (json.dumps(message, allow_nan=False) + "\n").encode()
    written = driver.stdin.write(data)
    if type(written) is int and written != len(data):
        raise BrokenPipeError("Incomplete Cua request")
    driver.stdin.flush()
    if "id" not in message:
        return
    while True:
        limit = 32 * 1024 * 1024
        response = driver.stdout.readline(limit)
        if not response:
            raise DriverFrameError("driver-eof")
        if len(response) == limit and not response.endswith(b"\n"):
            raise DriverFrameError("frame-too-large")
        try:
            reply = json.loads(response)
        except (ValueError, RecursionError) as exc:
            raise DriverFrameError("invalid-json") from exc
        if not isinstance(reply, dict):
            raise DriverFrameError("invalid-reply")
        if reply.get("id") == message["id"]:
            return reply


@contextmanager
def rpc_deadline(driver, timeout, stop, phase):
    """Interrupt a blocked pipe by terminating only the private worker for this request."""
    if timeout is None and stop is None:
        yield
        return
    expired = threading.Event()
    done = threading.Event()

    def expire():
        # communicate() owns its timeout and only needs the stop watcher.
        deadline = time.monotonic() + timeout if timeout is not None else float("inf")
        while not done.is_set():
            if stop is not None and stop.is_set():
                driver.terminate()
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                expired.set()
                driver.terminate()
                return
            done.wait(min(.1, remaining) if stop is not None else remaining)

    timer = threading.Thread(target=expire, daemon=True)
    timer.start()
    try:
        yield
    finally:
        done.set()
        timer.join()
        if expired.is_set():
            raise TimeoutError(f"Cua MCP · {phase} timed out ({timeout}s)")


class HandshakeTimeout(TimeoutError):
    """The local worker was authenticated but the MCP hello/catalog did not complete."""


def initialize_app_driver(driver, *, catalog=False, timeout=None, stop=None, version=None):
    """Bound the live MCP handshake even when a driver starts but never replies."""
    code = driver.poll()
    if type(code) is int:
        if code:
            raise DriverStartupError(code)
        raise ValueError("Cua Driver exited before the MCP handshake")
    if timeout is None:
        deadline = getattr(driver, "startup_deadline", None)
        timeout = 10
        if type(deadline) in (int, float):
            timeout = min(30, deadline - time.monotonic())
            if timeout <= 0:
                raise HandshakeTimeout("Cua startup budget exhausted")
    try:
        with rpc_deadline(driver, timeout, stop, "握手超时 / Handshake"):
            return _handshake(driver, catalog, version or VERSION)
    except TimeoutError as exc:
        raise HandshakeTimeout(str(exc)) from exc


def _handshake(driver, catalog, version):
    try:
        hello = driver_rpc(driver, dict(jsonrpc="2.0", id=1, method="initialize",
            params=dict(protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="WBSM", version="1"))))
        info = hello.get("result", {}).get("serverInfo", {})
        if info.get("name") != "cua-driver" or info.get("version") != version:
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
    except (ValueError, OSError) as exc:
        status = exit_status(driver)
        if status:
            raise DriverStartupError(status) from exc
        raise


def check_stdio(exe, pid=None, *, return_schema=False, stop=None, guard=None):
    """Negotiate real MCP without reading a user's windows or performing actions."""
    def rpc(method, **data):
        return json.dumps(dict(jsonrpc="2.0", method=method, **data)) + "\n"
    requests = rpc("initialize", id=1, params=dict(protocolVersion="2025-06-18", capabilities={},
                   clientInfo={"name": "WBSM", "version": "1"}))
    requests += rpc("notifications/initialized") + rpc("tools/list", id=2)
    mode = "单应用 / App" if pid else "本机 / Local"

    def check_stop(process=None):
        if stop is not None and stop.is_set():
            if process is not None and process.poll() is None:
                process.terminate()
            raise RuntimeError("Cua session stopped")

    def run_probe(retry):
        check_stop()
        if guard:
            guard()
            check_stop()
        with _retry_busy(_spawn, exe, pid, retry, cancel=stop) as process:
            check_stop(process)
            try:
                with rpc_deadline(process, None, stop, mode):
                    output, _ = process.communicate(input=requests.encode(), timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
                raise
            except OSError as exc:
                check_stop(process)
                code = exit_status(process)
                if code:
                    raise DriverStartupError(code) from exc
                if code is None:
                    process.kill()
                raise
            check_stop()
            if process.returncode:
                raise DriverStartupError(process.returncode)
            return output
    try:
        output = start_with_retry(run_probe, stop=stop)
    except DriverStartupError:
        raise
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Cua MCP · {mode} · 验收超时 / Timed out (15s)") from exc
    except OSError as exc:
        raise RuntimeError(f"Cua MCP · {mode} · 启动失败 / Launch failed: {exc}") from exc
    try:
        messages = {r.get("id"): r.get("result", {}) for r in map(json.loads, output.splitlines())}
        info = messages.get(1, {}).get("serverInfo", {})
        tools = {t["name"] for t in messages.get(2, {}).get("tools", [])}
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise RuntimeError(f"Cua MCP · {mode} · 响应无效 / Invalid response") from exc
    if (not isinstance(info, dict) or info.get("name") != "cua-driver" or info.get("version") != expected_version(exe)
            or not (tools == {"computer"} if pid else {"computer", "apps"} <= tools)):
        raise RuntimeError(f"Cua MCP · {mode} · 验收失败 / Verification failed")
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
        if not offline and installed(root) and installed_version(root) != PREVIOUS_VERSION:
            try:
                report("verify", VERSION)
                return verify(dest)
            except DriverStartupError:
                # Re-downloading an identical, hash-verified binary cannot repair the desktop.
                raise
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
