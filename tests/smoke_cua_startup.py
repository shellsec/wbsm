"""Inject desktop startup faults using a disposable Cua installation.

Run with an official Cua ZIP. Optional --openssh DIR also runs the SSH/SFTP
loopback test and captures and edits only the fixture application.
"""
import argparse
import ctypes as c
from contextlib import contextmanager
from pathlib import Path
import secrets
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cua_runtime as runtime
import cua_session as session
import cua_standard as standard


def directory():
    value = c.create_unicode_buffer(32768)
    n = standard.kernel.GetDllDirectoryW(len(value), value)
    assert n < len(value)
    return value.value


@contextmanager
def current_standard_token():
    # Only model the split-token selection. Use our own genuine standard user,
    # never the access token of another process or an elevated test driver.
    with standard.process_token(standard.kernel.GetCurrentProcess(), 0x0B) as own:
        standard.validate_worker(own, own)
        yield own


@contextmanager
def unavailable_desktop(*fail_on):
    # Override only these test child startups. Neither a desktop nor an ACL is created.
    original = standard.adv.CreateProcessAsUserW
    calls = []

    def create(*args):
        startup = args[9]._obj
        calls.append((startup.desktop, directory(), standard.kernel.GetErrorMode()))
        assert calls[-1][2] & 3 == 3, "no Windows error dialogs allowed in negative tests"
        if len(calls) in fail_on:
            startup.desktop = "WinSta0\\wbsm-missing-" + secrets.token_hex(10)
        return original(*args)

    with patch.object(standard.adv, "CreateProcessAsUserW", side_effect=create):
        yield calls


def run(archive):
    kernel = standard.kernel
    old_path, old_mode = directory(), kernel.GetErrorMode()
    assert session.desktop_open(), "Run on the unlocked test desktop."
    with tempfile.TemporaryDirectory(dir="build") as temp:
        root = Path(temp).resolve()
        frozen = root / "_MEI fixture"
        frozen.mkdir()
        # The launch helper must scope the flags itself, including on the retry.
        original = old_mode & ~3
        kernel.SetErrorMode(original)
        try:
            runtime.install(root, lambda *_: None, archive)
            exe = runtime.executable(root)
            assert standard.check_limited_driver(exe, "restricted")["name"] == "computer"
            print("Known-good package and real restricted single-app handshake OK", flush=True)
            assert kernel.SetDllDirectoryW(str(frozen))
            with patch.object(sys, "_MEIPASS", str(frozen), create=True):
                with unavailable_desktop(1) as starts:
                    tool = standard.check_limited_driver(exe, "restricted")
                assert tool["name"] == "computer" and len(starts) == 2, starts
                assert starts[0][0].lower() == "winsta0\\default"
                assert starts[1][0] is None
                assert all(not path and mode & 3 == 3 for _, path, mode in starts)
                assert directory() == str(frozen) and kernel.GetErrorMode() == original
                print("Real transient desktop startup failure recovered, original DLL path restored", flush=True)
                with unavailable_desktop(1, 2) as starts:
                    try:
                        standard.check_limited_driver(exe, "restricted")
                    except runtime.DriverStartupError as exc:
                        assert exc.status == 0xC0000142 and "0xC0000142" in str(exc), str(exc)
                    else:
                        raise AssertionError("Persistent fault was accepted")
                assert len(starts) == 2 and directory() == str(frozen) and kernel.GetErrorMode() == original
                print("Persistent 0xC0000142 reported after exactly two attempts", flush=True)
                with patch.object(standard, "limited_token", side_effect=standard.NoSplitToken("no split")), \
                        unavailable_desktop(1, 2) as starts:
                    mode, schema = standard.prepare_worker(True, exe)
                    assert mode == "safer" and schema["name"] == "computer" and len(starts) == 3
                    assert directory() == str(frozen) and kernel.GetErrorMode() == original
                    print("No split token; restricted startup failed twice; real SAFER worker verified.", flush=True)
                with patch.object(standard, "limited_token", side_effect=standard.NoSplitToken("no split")), \
                        unavailable_desktop(1, 2, 3, 4) as starts:
                    try:
                        standard.prepare_worker(True, exe)
                    except runtime.DriverStartupError as exc:
                        assert exc.results == {"linked": "no-split-token", "restricted": "0xC0000142",
                                               "safer": "0xC0000142"}
                    else:
                        raise AssertionError("Unusable normal-user desktop was accepted")
                    assert len(starts) == 4
                if not session.identity()[1]:
                    with patch.object(standard, "limited_token", side_effect=current_standard_token), \
                            unavailable_desktop(1, 2) as starts:
                        mode, schema = standard.prepare_worker(True, exe)
                    assert mode == "restricted" and schema["name"] == "computer" and len(starts) == 3
                    assert directory() == str(frozen) and kernel.GetErrorMode() == original
                    print("Both linked starts failed. Verified restricted worker recovered.", flush=True)
                    with patch.object(standard, "limited_token", side_effect=current_standard_token), \
                            unavailable_desktop(1, 2, 3, 4, 5, 6) as starts:
                        try:
                            standard.prepare_worker(True, exe)
                        except runtime.DriverStartupError as exc:
                            assert exc.status == runtime.DLL_INIT_FAILED and exc.modes == standard.LIMITED_MODES
                        else:
                            raise AssertionError("All desktop candidates failed but the share was allowed")
                    assert len(starts) == 6 and directory() == str(frozen) and kernel.GetErrorMode() == original
                    print("All paths failed. Native status preserved, no elevated launch.", flush=True)
                assert standard.check_limited_driver(exe, "restricted")["name"] == "computer"
                assert "computer" in runtime.verify(exe.parent)
                assert directory() == str(frozen)
                print("New session and both verification modes work without reinstalling")
        finally:
            kernel.SetDllDirectoryW(old_path or None)
            kernel.SetErrorMode(old_mode)


def run_loopback(archive, openssh, *, no_split=True):
    if getattr(sys, "frozen", False) or session.identity()[1]:
        raise RuntimeError("Run the loopback fixture from source as a standard user.")
    import smoke_management

    # Simulate only the elevated parent selection. The restricted worker,
    # process identity checks, SSH client and desktop interaction are real.
    linked = standard.NoSplitToken("no split") if no_split else current_standard_token
    with patch.object(standard, "limited_token", side_effect=linked), \
            patch.object(standard, "safer_token", wraps=standard.safer_token) as fallback, \
            patch.object(session, "identity", return_value=(session.identity()[0], True)), \
            unavailable_desktop(1, 2, 4, 6) as starts:
        smoke_management.check(openssh, archive)
    assert [start[0] for start in starts] == [r"WinSta0\Default", None, r"WinSta0\Default"] + \
        [r"WinSta0\Default", None] * 2, starts
    assert fallback.call_count == (5 if no_split else 0), fallback.call_count
    print("Recovered over SSH during preflight, application binding and reconnection",
          "with SAFER" if no_split else "with restricted token")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--openssh", type=Path, help="Directory containing the Microsoft OpenSSH executables")
    args = parser.parse_args()
    archive = args.archive.resolve(strict=True)
    run(archive)
    if args.openssh:
        run_loopback(archive, args.openssh.resolve(strict=True))
