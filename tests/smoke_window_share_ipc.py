"""Windows-only, local IPC smoke. No real UI, picker, grants, screenshots or network.

From a signed-in Windows session with VS 2022 and SDK 26100, run:
    python -B tests/smoke_window_share_ipc.py
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import window_share


# Five whole packets plus a short final packet exceed the outbound pipe buffer.
PACKETS = tuple(bytes([n]) * 32768 for n in range(1, 6)) + (b"\x06" * 17,)
STUB = r"""
#pragma once
#include <windows.h>
#include <algorithm>
#include <atomic>
#include <string>
#include <thread>

// Never pass the fake HWND to a Windows UI API. No user32 or picker libraries.
inline bool synthetic(HWND value) { return reinterpret_cast<UINT_PTR>(value) == 17; }
#define IsWindowVisible(h) synthetic(h)
#define IsIconic(h) false
#define PostMessageW(h, message, wp, lp) ((void)(h))
extern "C" int WINAPI WbsmActive(HWND target) noexcept { return synthetic(target); }
extern "C" int WINAPI WbsmGrab(HWND target, LPCWSTR title, BYTE* dest, UINT cap, UINT* size) noexcept {
    constexpr UINT length = 32768 * 5 + 17;
    if (!synthetic(target) || wcscmp(title, L"Fixture") || cap < length) return 0;
    for (UINT i = 0; i < length; ++i) dest[i] = static_cast<BYTE>(1 + i / 32768);
    *size = length;
    return 1;
}
inline int RunWindowShare(HWND target, const std::wstring& title, const std::wstring& app,
                          const std::wstring& account, std::atomic<bool>& cancelled,
                          std::atomic<bool>& ready, std::atomic<bool>&,
                          std::atomic<HWND>& indicator) {
    if (!synthetic(target) || title != L"Fixture" || app != L"Demo.exe" || account != L"qa") return 1;
    indicator = target;
    ready = true;
    while (!cancelled) Sleep(10);
    return 0;
}
"""


def build(work):
    from build_window_picker import _compiler_environment
    env = _compiler_environment()
    tools = Path(env["VCTOOLSINSTALLDIR"]) / "bin/Hostx64/x64"
    shutil.copyfile(ROOT / "WindowShareHost.cpp", work / "WindowShareHost.cpp")
    (work / "WindowShareUI.h").write_text(STUB, encoding="utf-8")
    exe = work / "SyntheticIPC.exe"
    subprocess.run([
        str(tools / "cl.exe"), "/nologo", "/std:c++20", "/permissive-", "/utf-8",
        "/W4", "/WX", "/EHsc", "/O2", "/MT", "/DUNICODE", "/D_UNICODE", "/DNOMINMAX",
        "/DWIN32_LEAN_AND_MEAN", "WindowShareHost.cpp", "/Fe:" + exe.name,
        "/link", "/SUBSYSTEM:WINDOWS", "/NODEFAULTLIB:user32.lib", "kernel32.lib", "advapi32.lib",
    ], cwd=work, env=env, timeout=90, check=True)
    return exe


@contextmanager
def session(exe):
    ident, proof = secrets.token_hex(16), secrets.token_hex(32)
    fields = ("WBSM1", str(os.getpid()), "17", ident, proof, "Demo.exe", "qa", "Fixture", "")
    with subprocess.Popen([str(exe)], cwd=exe.parent, stdin=subprocess.PIPE) as host:
        try:
            host.stdin.write("\0".join(fields).encode("utf-16le"))
            host.stdin.close()
            yield {"pipe": ident, "proof": proof, "pid": host.pid}
            # Closing a client without a handoff must end the share promptly.
            assert host.wait(timeout=5) == 0
        finally:
            if host.poll() is None:
                host.kill()


def connect(exe, record, *, starting=True):
    # Only substitute the path of this build's test binary. Exercise the real
    # _winapi / PipeConnection handshake including peer PID, image and logon checks.
    with patch.object(window_share, "_verified_path", return_value=exe):
        return window_share._connect(record, starting=starting)


def read(pipe, limit=1):
    if not pipe.poll(5):
        raise TimeoutError("Synthetic IPC response missing")
    return pipe.recv_bytes(limit)


def rejected(pipe):
    try:
        read(pipe, 32768)
    except EOFError:
        return
    except OSError as exc:
        if exc.winerror in (109, 232, 233):
            return
        raise
    raise AssertionError("Unexpected response to a denied action")


def save_and_read(pipe, record):
    client = window_share.WindowShare(record, pipe)
    assert client.check() and not client.saved
    try:
        client.frame()
    except PermissionError:
        pass
    else:
        raise AssertionError("Client allowed a frame before save")
    assert client.check(commit=True) and client.saved
    assert client.frame() == b"".join(PACKETS)
    # Also verify the individual message sizes rather than just their concatenation.
    pipe.send_bytes(b"F")
    assert read(pipe, 4) == struct.pack("<I", sum(map(len, PACKETS)))
    for packet in PACKETS:
        assert read(pipe, 32768) == packet


def check(exe):
    # Run the production staging, handshake and DPAPI transfer against the inert fixture.
    with patch.dict(os.environ, LOCALAPPDATA=str(exe.parent)), patch.object(
            window_share, "_host", return_value=(exe, hashlib.sha256(exe.read_bytes()).hexdigest())):
        store = SimpleNamespace(folder=exe.parent, instance="fixture")
        policy = {"account": "qa", "key": "fixture"}
        owner = window_share.WindowShare.pick(dict(name="Demo.exe", id="fixture"), SimpleNamespace(pid=17),
                                             17, "Fixture", "qa")
        try:
            assert owner.check(commit=True)
            assert owner.detach(store, policy)
            ticket = window_share.take_ticket(store, policy)
            assert ticket and window_share.take_ticket(store, policy) is None
            with window_share._connect(ticket) as pipe:
                save_and_read(pipe, ticket)
        finally:
            owner.close()
    print("Verified staging, pipe peers, one-use DPAPI transfer and chunk delivery", flush=True)
    with session(exe) as record:
        with connect(exe, record) as pipe:
            pipe.send_bytes(b"F")
            rejected(pipe)
    print("Frame before save rejected", flush=True)
    with session(exe) as record:
        proof = record["proof"]
        record["proof"] = ("1" if proof[0] == "0" else "0") + proof[1:]
        try:
            with connect(exe, record):
                raise AssertionError("Incorrect proof was accepted")
        except EOFError:
            pass
    print("Wrong proof rejected", flush=True)
    with session(exe) as record:
        with connect(exe, record) as pipe:
            assert window_share.WindowShare(record, pipe).check(commit=True)
            pipe.send_bytes(b"H")
            assert read(pipe) == b"H"
            # Disconnection before D must not leave a reattachable share.
    print("Incomplete handoff closed the host", flush=True)
    with session(exe) as record:
        with connect(exe, record) as pipe:
            save_and_read(pipe, record)
            pipe.send_bytes(b"H")
            assert read(pipe) == b"H"
            pipe.send_bytes(b"D")
        # Match production's immediate close after D. Send the fixture proof only
        # via inherited stdin, never argv, the environment, or a persistent store.
        subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--takeover"],
                       input=json.dumps(record).encode("ascii"), cwd=exe.parent,
                       check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    print("Six synthetic packets verified before and after H/D. Ordinary disconnect closed the host.")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run this smoke test without -O")
    if sys.argv[1:] == ["--takeover"]:
        handoff = json.load(sys.stdin)
        with connect(Path.cwd() / "SyntheticIPC.exe", handoff, starting=False) as pipe:
            save_and_read(pipe, handoff)
    else:
        with tempfile.TemporaryDirectory() as temp:
            check(build(Path(temp)))
