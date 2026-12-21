"""Run against a packaged wbsm.exe in an isolated folder on Windows."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import psutil


def run(binary, folder):
    exe = folder / "wbsm.exe"
    shutil.copyfile(binary, exe)
    worker = folder / "scheduled_restart_worker.py"
    worker.write_text("""import os, time
from pathlib import Path
with Path(__file__).with_suffix('.pids').open('a') as output:
    print(os.getpid(), file=output)
while not Path(__file__).with_suffix('.done').exists():
    time.sleep(.2)
""", encoding="utf-8")
    target = (datetime.now() + timedelta(seconds=75)).replace(second=0, microsecond=0)
    config = folder / "WindowsBatchScriptManager_scripts.json"
    tasks = [dict(id=1, name="Worker", path=str(worker), script_type="python",
                  interpreter=sys.executable, work_dir=str(folder), hide_console=True,
                  restart_on_app_start=True),
             dict(id=2, name="WBSM restart", path="(wbsm:restart)", script_type="restart_wbsm",
                  schedule_action="start", schedule_enabled=True, schedule_type="once",
                  schedule_time=target.strftime("%H:%M"), schedule_once_date=target.date().isoformat())]
    config.write_text(json.dumps(tasks), encoding="utf-8")
    (folder / "app_config.json").write_text('{"start_minimized":true}', encoding="utf-8")
    history = folder / "execution_history.json"
    pids = worker.with_suffix(".pids")
    def managers():
        return [p for p in psutil.process_iter(["exe"]) if p.info["exe"] and Path(p.info["exe"]) == exe]
    original = subprocess.Popen([str(exe)], cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW)
    print("Initial manager", original.pid, "target", target, flush=True)
    try:
        while datetime.now() < target and not pids.exists():
            time.sleep(.25)
        assert pids.exists(), "startup task missing"
        pid = int(pids.read_text().strip())
        proc = psutil.Process(pid)
        assert proc.is_running()
        print("Running worker", pid, flush=True)
        while datetime.now() < target + timedelta(seconds=45):
            runs = json.loads(history.read_text(encoding="utf8")).get("2", []) if history.exists() else []
            if runs and runs[-1]["status"] == "success" and original.poll() is not None:
                break
            time.sleep(.5)
        else:
            raise RuntimeError((runs, original.poll(), list(folder.iterdir())))
        time.sleep(12)
        assert len(json.loads(history.read_text(encoding="utf8"))["2"]) == 1
        assert json.loads(config.read_text(encoding="utf8"))[1]["schedule_enabled"] is False
        assert proc.is_running() and pids.read_text().splitlines() == [str(pid)]
        active = [p.pid for p in managers()]
        assert active and original.pid not in active
        assert not list(folder.glob(".wbsm-update-*.tasks.json"))
        print("New manager processes", active, "unchanged worker", pid, "one successful scheduled restart")
    finally:
        worker.with_suffix(".done").touch()
        time.sleep(1)
        for p in managers():
            try:
                if Path(p.exe()) == exe:
                    p.terminate()
                    p.wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
        original.wait(timeout=10)


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=binary.parent) as tmp:
        run(binary, Path(tmp))
