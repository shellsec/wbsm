"""Save real Tk authentication settings against a disposable Windows API process."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import Mock, patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import main
import runtime_checks

HOST = "127.0.0.1"


def prepare_script(folder):
    if folder == ROOT or any(folder.iterdir()):
        raise RuntimeError("Expected an empty temporary directory")
    with socket.socket() as sock:
        for port in secrets.SystemRandom().sample(range(49152, 65536), 32):
            try:
                sock.bind((HOST, port))
                break
            except OSError:
                continue
        else:
            raise RuntimeError("No free high loopback port")
        script = folder / main.API_SERVER_SCRIPT_NAME
        source = (ROOT / script.name).read_text(encoding="utf-8")
        # Keep the managed launch arguments intact. Skip the startup banner's LAN probe.
        option = 'add_argument("--port", type=int, default=8765'
        probe = 'lan_ip = get_lan_ip()'
        if source.count(option) != 1 or source.count(probe) != 2:
            raise RuntimeError("Review the API script's port and LAN detection before running")
        source = source.replace(option, option.replace("8765", str(port)))
        script.write_text(source.replace(probe, 'lan_ip = ""'), encoding="utf-8")
    return script, port


def descendants(parent):
    for widget in parent.winfo_children():
        yield widget
        yield from descendants(widget)


def save_key(app, previous, key, errors):
    app._on_api_auth_settings()
    dialog = app.root.grab_current()
    dialog.withdraw()
    entry = next(w for w in descendants(dialog) if isinstance(w, ttk.Entry))
    assert entry.get() == previous
    entry.delete(0, tk.END)
    entry.insert(0, key)
    next(w for w in descendants(dialog) if isinstance(w, ttk.Button) and w.cget("text") == "Save").invoke()
    deadline = time.monotonic() + 30
    while True:
        app.root.update()
        if errors:
            raise errors[0]
        if not app._sync_busy:
            break
        if time.monotonic() > deadline:
            raise TimeoutError("API authentication save did not complete")
        time.sleep(.02)
    main.messagebox.showerror.assert_not_called()
    main.messagebox.showwarning.assert_not_called()
    assert not dialog.winfo_exists()
    saved = main.load_api_config()
    assert saved["auth"]["key"] == key and saved["call"]["api_key"] == key


def check_server(process, port, accepted, rejected):
    assert runtime_checks.check_started(main, process, port), "API did not own a healthy listener"
    assert main.find_api_server_pids() == [process.pid]
    for key, expected in ((accepted, 200), (rejected, 401)):
        for method, path, body in (("GET", "/program/update/status", None),
                                   ("POST", "/mcp", '{"jsonrpc":"2.0","method":"initialize","id":1}')):
            connection = HTTPConnection(HOST, port, timeout=3)
            try:
                connection.request(method, path, body, {"X-API-Key": key, "Content-Type": "application/json"})
                with connection.getresponse() as response:
                    assert response.status == expected, (path, response.status, expected)
                    if path == "/mcp" and expected == 200:
                        assert "serverInfo" in json.load(response)["result"]
            finally:
                connection.close()


def stop_fixture(process):
    if process.poll() is None:
        # A Windows venv launcher can have a Python child and a console host.
        # Only terminate the interpreter running our exact temporary script.
        try:
            for child in psutil.Process(process.pid).children():
                if child.cmdline()[1:] == process.args[1:]:
                    child.terminate()
                    child.wait(timeout=5)
        except psutil.NoSuchProcess:
            pass
        if process.poll() is None:
            process.terminate()
    process.wait(timeout=5)


def run(folder):
    script, port = prepare_script(folder)
    old, new, stopped = (secrets.token_urlsafe(32) for _ in range(3))
    launched = []
    launch = main.launch_child_process
    find = main.find_api_server_pids

    def guarded_launch(args, **kwargs):
        if (Path(kwargs["cwd"]).resolve() != folder or Path(args[1]).resolve() != script
                or args[2:] != ["--docs", "--host", HOST]
                or kwargs["env"]["API_KEY"] not in (old, new, stopped)):
            raise RuntimeError("Refusing a launch outside the test fixture")
        process = launch(args, **kwargs)
        launched.append(process)
        return process

    def guarded_find(owned_popen=None):
        pids = find(owned_popen)
        if not set(pids).issubset(p.pid for p in launched):
            raise RuntimeError("Refusing to manage an unrelated process")
        return pids

    with patch.multiple(main, CONFIG_PATH=folder / main.SCRIPT_LIST_CONFIG_FILENAME,
                        API_CONFIG_PATH=folder / "api_config.json", get_app_path=lambda: str(folder / "main.py"),
                        launch_child_process=guarded_launch, find_api_server_pids=guarded_find,
                        messagebox=Mock(), get_local_ip=lambda: HOST), \
            patch.dict(os.environ, API_KEY="", WBSM_SSH_ENROLLMENT_KEY="", PYTHONIOENCODING="utf-8"):
        assert Path(main.get_api_server_script_path()).resolve() == script
        assert main.read_api_server_launch_settings()["port"] == port
        assert not main.find_api_server_pids()
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app.root = tk.Tk()
        app.root.withdraw()
        errors = []
        app.root.report_callback_exception = lambda kind, error, tb: errors.append(error)
        app._current_language = "en-US"
        app._lang = main.LANGUAGES["en-US"]
        app._sync_busy = False
        app.status_var = Mock()
        app._update_api_status_label = Mock()
        app._api_config = {"access_scope": "local", "auth": {"enabled": True, "key": old}}
        try:
            assert main.save_api_config(app._api_config)
            app._persist_api_call_config()
            initial = app._api_server_popen = main.start_api_server("local")
            assert initial is not None, main.get_last_start_error()
            check_server(initial, port, old, new)
            save_key(app, old, new, errors)
            assert len(launched) == 2 and initial.poll() is not None, "Expected one automatic restart"
            replacement = app._api_server_popen
            assert replacement is launched[1] and replacement.pid != initial.pid
            check_server(replacement, port, new, old)
            print("Running API restarted once, healthy, new key accepted and old key rejected")

            stop_fixture(replacement)
            app._api_server_popen = None
            assert replacement.poll() is not None and not main.find_api_server_pids()
            save_key(app, new, stopped, errors)
            assert len(launched) == 2 and not main.find_api_server_pids()
            print("Stopped API stayed stopped after saving another key")
        finally:
            for process in reversed(launched):
                stop_fixture(process)
            app.root.destroy()


if __name__ == "__main__":
    if sys.platform != "win32" or not __debug__:
        raise SystemExit("Run on Windows with assertions enabled")
    with tempfile.TemporaryDirectory(prefix="wbsm-api-auth-") as temp:
        run(Path(temp).resolve())
