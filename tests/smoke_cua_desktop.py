"""Opt-in regression for a real UAC-elevated WBSM, standard Explorer and loopback SSH.

Build the companion first with build_cua_host.py build/cua-host. When freezing
this file with PyInstaller --onefile, add --paths build/cua-host and
--hidden-import _wbsm_cua_host and bundle WBSM.CuaHost.exe in cua-host.
Run the source as a normal desktop user with that exe, an official Cua ZIP and an OpenSSH folder.
One Windows consent prompt is expected. No real profile or service is changed.
"""
from pathlib import Path
import contextlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

import psutil

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cua_desktop
import cua_session as cs
import cua_runtime as rt
import smoke_cua


def elevated_check(root):
    log = root / "result.log"
    if not rt._regular(log, stat.S_ISREG) or log.stat().st_size:
        raise ValueError("Expected the empty fixture log")
    with log.open("a", encoding="utf8") as out, contextlib.redirect_stdout(out):
        try:
            assert cs.identity()[1] and cs.desktop_open() and cua_desktop.available()
            # A real administrator-created installation must be readable by the
            # standard worker without relaxing the ACL on a parent directory.
            assert not (root / "managed").exists()
            rt.install(root, lambda *_: None, root / "official.zip")
            print("Administrator-installed driver verified", flush=True)
            import cua_access
            with cua_access._pin(root / "managed", directory=True) as pin:
                print("Recognized administrator staging ACL",
                      cua_access._staged_admin_acl(cua_access._security(pin)), flush=True)
            pid = int((root / "window.pid").read_text())
            target = psutil.Process(pid)
            assert (target.cmdline()[-4:] == ["--target", str(root), "1", "0"]
                    and cs.standard.standard_target(target.pid))
            port = int((root / "port").read_text())
            assert 1 <= port <= 65535
            account = psutil.Process().username().split("\\")[-1].lower()
            ssh = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe"
            assert ssh.is_file()
            args = cs.client_args

            def connection(name):
                return [str(ssh), "-F", "none", "-i", str(root / "client"),
                        "-o", "IdentitiesOnly=yes", "-o",
                        'UserKnownHostsFile="' + (root / "known").as_posix().replace("%", "%%") + '"',
                        "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes", "-o", "ForwardAgent=no",
                        "-o", "ClearAllForwardings=yes", "-T", "-p", str(port), "-l", account, "--",
                        "127.0.0.1", *args(name)]
            # Force the launcher to outlive the old ten-second wait. The authenticated
            # child must be able to complete preflight before that process exits.
            # Simulate the production failure where ShellExecute returns success
            # but launching a second full copy of WBSM never supplies a pipe client.
            slow_shell = ("if ($env:WBSM_CUA_APP -eq $env:WBSM_TEST_EXE) {exit 0}\n" +
                          cua_desktop._LAUNCH + "\nStart-Sleep -Seconds 12\n")
            def launch_env(*args, **kwargs):
                env = original_env(*args, **kwargs)
                env["WBSM_TEST_EXE"] = sys.executable
                return env
            original_env = rt.driver_environment
            def record_error(session, exc):
                original_error(session, exc)
                print("Failed startup", session.startup_diagnostics, flush=True)
            original_error = cs.Share._record_error
            original_prepare = cs.standard.prepare_worker
            def measure(*args, **kwargs):
                started = time.monotonic()
                mode, schema = original_prepare(*args, **kwargs)
                print("Verified desktop preflight", mode, round(time.monotonic() - started, 2), "s", flush=True)
                assert mode == "desktop"
                return mode, schema
            with patch.object(cua_desktop, "_LAUNCH", slow_shell), \
                    patch.object(cua_desktop, "_STARTUP_TIMEOUT", 6), \
                    patch.object(rt, "driver_environment", launch_env), \
                    patch.object(cs.Share, "_record_error", record_error), \
                    patch.object(cs, "client_args", connection), \
                    patch.object(cs.standard, "prepare_worker", wraps=measure) as prepare, \
                    patch.object(cua_desktop, "driver", wraps=cua_desktop.driver) as worker:
                for control in (False, True):
                    smoke_cua.check_share(root, account, target, control=control, direct=True)
                    assert not list(root.glob("wbsm-cua-*")), "Temporary desktop helper left behind"
                    print("Verified", "interactive" if control else "read-only", "share and cleanup", flush=True)
                assert prepare.call_args.args[0] is True
                assert worker.call_count >= 6, worker.call_count
                assert not cua_access.repair_staged_runtime(), "Duplicate ACL repair"
                sample = cs.Share(account, lambda name:name==account, apps={}, test_window=True)
                sample.start()
                smoke_cua.check_sample(sample)
                assert not list(root.glob("wbsm-cua-*")), "Temporary sample helper left behind"
                print("Elevated parent, delayed Explorer return, normal desktop helper, SSH and scoped Cua passed.", flush=True)
        except BaseException:
            traceback.print_exc(file=out)
            raise
        finally:
            if rt.installed(root):
                rt.uninstall(root)


def run(exe, archive, ssh):
    import smoke_management
    assert not cs.identity()[1] and cs.desktop_open()
    with tempfile.TemporaryDirectory(dir="build", prefix="desktop test ") as folder:
        path = Path(folder).resolve()
        shutil.copyfile(archive, path / "official.zip")
        app = path / "wbsm desktop test.exe"
        shutil.copyfile(exe, app)
        # Keep the unelevated test runner as the owner, including on UAC desktops.
        (path / "result.log").touch(exist_ok=False)
        with smoke_management.loopback(path, ssh) as info:
            port = info["ports"][0]
            (path / "port").write_text(str(port))
            (path / "known").write_text(f"[127.0.0.1]:{port} " + (path / "host.pub").read_text())
            proc = subprocess.Popen([sys.executable, smoke_cua.__file__, "--target", str(path), "1", "0"],
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                until = time.monotonic() + 10
                while not (path / "ready").exists():
                    assert proc.poll() is None and time.monotonic() < until
                    time.sleep(.05)
                ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
                command = ("$ErrorActionPreference='Stop'; "
                           "$proc=Start-Process -FilePath $env:WBSM_TEST_EXE -Verb RunAs -WindowStyle Hidden "
                           "-PassThru; $proc.WaitForExit(); exit $proc.ExitCode")
                result = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", command],
                                        env=dict(os.environ, WBSM_TEST_EXE=str(app)), timeout=110)
                report = (path / "result.log").read_text(encoding="utf8")
                print(report)
                assert result.returncode == 0 and "scoped Cua passed" in report
            finally:
                (path / "stop").touch()
                proc.wait(6)


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        home = Path(sys.executable).parent
        # Fixtures live next to the smoke executable, never in the operator's profile.
        rt.home = lambda: home
        if sys.argv[1:2] == ["--internal-cua-desktop"]:
            sys.exit(cua_desktop.main(sys.argv[1:]))
        try:
            elevated_check(home)
        except Exception:
            sys.exit(1)  # The parent reads the traceback from result.log.
    else:
        exe, archive, ssh = (Path(p).resolve(strict=True) for p in sys.argv[1:])
        run(exe, archive, ssh)
