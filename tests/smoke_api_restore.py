"""Restore a bundled script through Tk against a disposable Windows HTTP worker."""
from contextlib import ExitStack
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import tkinter as tk
from unittest.mock import Mock, patch

from smoke_api_auth_restart import HOST, ROOT, main, runtime_checks, stop_fixture


def fixture_script(port, version):
    # The launch parser reads the argparse default. The worker keeps its version
    # in memory even when another copy of the script is installed on disk.
    body = json.dumps({"status": "ok", "version": version}).encode()
    return f'''import argparse
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer

parser = argparse.ArgumentParser()
parser.add_argument("--docs", action="store_true")
parser.add_argument("--host", required=True, choices=["{HOST}"])
parser.add_argument("--port", type=int, default={port})
args = parser.parse_args()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response_only(200 if self.path == "/health" else 404)
        self.end_headers()
        self.wfile.write({body!r})

with TCPServer((args.host, args.port), Handler) as server:
    server.serve_forever()
'''.encode()


def check_worker(process, port, version):
    assert runtime_checks.check_started(main, process, port), "Missing healthy listener owned by API"
    assert main.find_api_server_pids() == [process.pid]
    connection = HTTPConnection(HOST, port, timeout=3)
    try:
        connection.request("GET", "/health")
        with connection.getresponse() as response:
            assert response.status == 200
            actual = json.load(response)["version"]
            assert actual == version, (actual, version)
    finally:
        connection.close()


def restore(app, errors, target, bundled):
    previous = target.read_bytes()
    pattern = target.name + ".*.bak"
    backups = set(target.parent.glob(pattern))
    main.messagebox.reset_mock()
    app._on_restore_bundled_api_script()
    deadline = time.monotonic() + 30
    while app._sync_busy:
        app.root.update()
        if errors:
            raise errors[0]
        if time.monotonic() > deadline:
            raise TimeoutError("Restore did not complete")
        time.sleep(.02)
    main.messagebox.askyesno.assert_called_once()
    main.messagebox.showerror.assert_not_called()
    main.messagebox.showwarning.assert_not_called()
    main.messagebox.showinfo.assert_called_once()
    assert target.read_bytes() == bundled.read_bytes()
    created = set(target.parent.glob(pattern)) - backups
    assert len(created) == 1, "Expected one new backup"
    backup = created.pop()
    assert backup.read_bytes() == previous, "Incorrect backup contents"
    assert str(backup) in main.messagebox.showinfo.call_args.args[1]


def run(folder):
    if folder == ROOT or any(folder.iterdir()):
        raise RuntimeError("Expected an empty temporary directory")
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port = probe.getsockname()[1]
    target = folder / main.API_SERVER_SCRIPT_NAME
    bundled = folder / "bundle" / target.name
    bundled.parent.mkdir()
    target.write_bytes(fixture_script(port, "original"))
    bundled.write_bytes(fixture_script(port, "restored"))
    launched = []
    launch = main.launch_child_process
    find = main.find_api_server_pids

    def guarded_launch(args, **kwargs):
        if (Path(kwargs["cwd"]).resolve() != folder or Path(args[1]).resolve() != target
                or args[2:] != ["--docs", "--host", HOST]):
            raise RuntimeError("Refusing a launch outside the loopback fixture")
        process = launch(args, **kwargs)
        cleanup.callback(stop_fixture, process)
        launched.append(process)
        return process

    def guarded_find(owned_popen=None):
        pids = find(owned_popen)
        if not set(pids).issubset(p.pid for p in launched if p.poll() is None):
            raise RuntimeError("Refusing to manage an unrelated process")
        return pids

    dialogs = Mock()
    dialogs.askyesno.return_value = True
    with patch.multiple(main, CONFIG_PATH=folder / main.SCRIPT_LIST_CONFIG_FILENAME,
                        API_CONFIG_PATH=folder / "api_config.json", get_app_path=lambda: str(folder / "main.py"),
                        launch_child_process=guarded_launch, find_api_server_pids=guarded_find,
                        messagebox=dialogs, get_local_ip=lambda: HOST), \
            patch.object(sys, "_MEIPASS", str(bundled.parent), create=True), \
            patch.dict(os.environ, API_KEY="", WBSM_SSH_ENROLLMENT_KEY=""), ExitStack() as cleanup:
        assert Path(main.get_api_server_script_path()).resolve() == target
        assert main.read_api_server_launch_settings()["port"] == port
        assert not main.find_api_server_pids()
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app.root = tk.Tk()
        cleanup.callback(app.root.destroy)
        app.root.withdraw()
        errors = []
        app.root.report_callback_exception = lambda kind, error, tb: errors.append(error)
        app._current_language = "en-US"
        app._lang = main.LANGUAGES["en-US"]
        app._sync_busy = False
        app.status_var = Mock()
        app._update_api_status_label = Mock()
        app._api_config = {"access_scope": "local", "auth": {"enabled": True, "key": "fixture-restore-key"}}
        assert main.save_api_config(app._api_config)
        initial = app._api_server_popen = main.start_api_server("local")
        assert initial is not None, main.get_last_start_error()
        check_worker(initial, port, "original")

        restore(app, errors, target, bundled)
        assert len(launched) == 2 and initial.poll() is not None, "Expected one automatic restart"
        restored = app._api_server_popen
        assert restored is launched[1]
        check_worker(restored, port, "restored")
        print("Running API backed up and restarted with the bundled script")

        # Simulate an update that already replaced the file, then a reopened UI.
        bundled.write_bytes(fixture_script(port, "current"))
        target.write_bytes(bundled.read_bytes())
        app._api_server_popen = None
        check_worker(restored, port, "restored")
        restore(app, errors, target, bundled)
        assert len(launched) == 3 and restored.poll() is not None, "Stale worker was not replaced once"
        current = app._api_server_popen
        assert current is launched[2]
        check_worker(current, port, "current")
        print("Already-current script restored and stale worker restarted")

        stop_fixture(current)
        app._api_server_popen = None
        assert not main.find_api_server_pids()
        target.write_bytes(fixture_script(port, "offline"))
        restore(app, errors, target, bundled)
        assert len(launched) == 3 and not main.find_api_server_pids()
        assert app._api_server_popen is None
        print("Stopped API backed up and restored without starting")


if __name__ == "__main__":
    if sys.platform != "win32" or not __debug__:
        raise SystemExit("Run on Windows with assertions enabled")
    with tempfile.TemporaryDirectory(prefix="wbsm-api-restore-") as temp:
        run(Path(temp).resolve())
