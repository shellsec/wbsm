"""Windows-only packaged update and failed-launch rollback in disposable folders."""
import base64
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import program_update as update


def digest(path):
    return hashlib.sha256(path.read_bytes()).digest()


def run(root, previous, current, fail):
    target = root / "wbsm.exe"
    staged = root / ".wbsm-update-test1234.exe"
    backup = staged.with_suffix(".exe.bak")
    historical = root / ".wbsm-update-old12345.exe.bak"
    other = root / "config.json.bak"
    shutil.copyfile(previous, target)
    shutil.copyfile(current, staged)
    shutil.copyfile(previous, historical)
    future = time.time() + 3600
    os.utime(historical, (future, future))
    other.write_bytes(b"config")
    (root / "app_config.json").write_text('{"start_minimized":true}')
    update.write_running_tasks(staged, [])

    def launch(command, **kwargs):
        # The test driver stays alive. Substitute only the wait and interactive UI.
        script = base64.b64decode(command[-1]).decode("utf-16le")
        script = script.replace("$guiPid = $paths[2]", "$guiPid = $null").replace(
            "$gui = Get-Process -Id $guiPid -ErrorAction SilentlyContinue", "$gui = $null")
        script = script.replace("    Add-Type -AssemblyName System.Windows.Forms",
                                "    [Console]::Error.WriteLine($reason); exit 31")
        if fail:
            script = script.replace("Start-Process @launch", "throw 'simulated launch failure'")
        command[-1] = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        result = subprocess.run(command, timeout=40, capture_output=True, **kwargs)
        if fail:
            assert b"simulated launch failure" in result.stderr, result.stderr[:600]
        elif result.returncode:
            raise RuntimeError(result.stderr[:600])
        return result.returncode

    try:
        code = update.launch_installer(launch, target, staged, maintenance=True)
        if fail:
            assert code == 31 and digest(target) == digest(previous), (code, list(root.iterdir()))
            assert historical.exists() and not backup.exists()
            print("Failed launch restored previous EXE, historical backup untouched")
        else:
            assert code == 0
            end = time.monotonic() + 30
            while historical.exists() and time.monotonic() < end:
                time.sleep(.2)
            assert not historical.exists() and digest(backup) == digest(previous)
            assert digest(target) == digest(current)
            print("New GUI started, previous EXE retained, future-dated stale backup removed")
        assert not update.task_snapshot_path(staged).exists()
        assert other.read_bytes() == b"config"
    finally:
        # Only this test's own PyInstaller GUI and its bootloader.
        for proc in psutil.process_iter(["exe"]):
            if proc.info["exe"] and Path(proc.info["exe"]) == target:
                try:
                    proc.terminate()
                    proc.wait(timeout=8)
                except psutil.NoSuchProcess:
                    pass


if __name__ == "__main__":
    old, new = [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
    for simulate_failure in (True, False):
        with tempfile.TemporaryDirectory(dir="build") as tmp:
            run(Path(tmp).resolve(), old, new, simulate_failure)
