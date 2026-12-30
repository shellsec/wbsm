"""Exercise the remote access screen without touching system services or the clipboard."""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import remote_access as ra
from smoke_key_manager import widgets


def check(snapshot=lambda name, window: None):
    root = tk.Tk()
    root.geometry("5x5")
    root.update()
    errors, copies = [], []
    root.report_callback_exception = lambda *args: errors.append(args)
    info = dict(enabled=True, account="wbsm-demo", host="demo-pc",
                addresses=["192.0.2.20"], ports=[22])

    def until(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            root.update()
            assert not errors, errors
            if predicate():
                return
            time.sleep(.02)
        raise TimeoutError(predicate)

    def button(text):
        return next(w for w in widgets(root) if isinstance(w, ttk.Button) and w.cget("text").startswith(text))

    def visible(text):
        return button(text).winfo_viewable()

    def has_label(text):
        return any(isinstance(w, ttk.Label) and w.winfo_viewable() and text in str(w.cget("text"))
                   for w in widgets(root))

    def capture(name):
        window = root._wbsm_remote_window
        window.update_idletasks()
        print(name, window.winfo_width(), window.winfo_height(), flush=True)
        snapshot(name, window)

    with ExitStack() as stack:
        stack.callback(root.destroy)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        from management_ui import Management
        from types import SimpleNamespace
        core = SimpleNamespace(CONFIG_PATH=folder / "tasks.json",
                               read_api_server_launch_settings=lambda: dict(auth_enabled=False))
        root.wbsm_management = Management(core, lambda: False, data=folder)
        stack.callback(root.wbsm_management.close)
        for module, key, value in [
            (ra, "starts_with_wbsm", False), (ra, "_browser_root", folder / "browser"),
            (ra, "_detect_tailscale", {"status":"missing"}), (ra.cua_ui.rt, "home", folder / "cua"),
            (ra.cua_session, "desktop_open", True), (ra.cua_ui.rt, "supported", True),
            (tk.Misc, "clipboard_clear", None),
        ]:
            stack.enter_context(patch.object(module, key, return_value=value))
        for method in ("showwarning","showerror","showinfo"):
            stack.enter_context(patch.object(ra.messagebox,method,side_effect=lambda *a,**kw:errors.append(a)))
        stack.enter_context(patch.object(tk.Misc, "clipboard_append", side_effect=copies.append))
        load = stack.enter_context(patch.object(ra, "_load_connection_info", return_value={}))
        status = stack.enter_context(patch.object(ra, "_service_status", return_value="Missing"))
        setup = stack.enter_context(patch.object(ra, "_configure"))
        browser = stack.enter_context(patch.object(ra, "_browser_handoff", return_value=dict(status="not-ready")))
        ra.show_remote_access(root)
        until(lambda: visible("启用 SSH"))
        window = root._wbsm_remote_window
        ra.show_remote_access(root)
        assert root._wbsm_remote_window is window
        assert not visible("复制 AI") and not visible("安装并允许本次") and not visible("启动服务")
        capture("first")
        status.return_value = "Running"
        load.return_value = info
        setup.return_value = dict(info, password="sample-only")
        button("启用 SSH").invoke()
        until(lambda: visible("复制 AI"))
        assert setup.call_args.args[0]["action"] == "enable"
        assert not visible("启用 SSH") and visible("安装并允许本次")
        assert visible("启用浏览器") and not visible("修复或更新")
        setup.return_value = {"keys":[]}
        reads = []
        def read_saved():
            reads.append(threading.current_thread())
            return load.return_value
        load.side_effect = read_saved
        button("复制 AI").invoke()
        until(lambda: len(copies) == 1)
        assert reads and all(worker is not threading.main_thread() for worker in reads)
        assert json.loads(copies.pop())["password"] == "sample-only"
        status.return_value = "Stopped"
        button("刷新").invoke()
        until(lambda: visible("启动服务"))
        assert not visible("启用 SSH") and not visible("安装并允许本次")
        capture("stopped")
        status.return_value = "Running"
        setup.return_value = dict(serviceStatus="Running")
        browser.return_value = dict(status="ready", browserSource="system", playwrightVersion="1.65.2")
        button("启动服务").invoke()
        until(lambda: visible("安装并允许本次") and not visible("启用浏览器"))
        assert setup.call_args.args[0]["action"] == "service-start"
        assert not visible("停止新截图") and not visible("停止服务")
        capture("running")
        button("更多设置").invoke()
        until(lambda: visible("修复或更新") and visible("停止服务") and visible("停止新截图"))
        button("查看密码").invoke()
        until(lambda: visible("隐藏密码"))
        view = root.grab_current()
        field = next(w for w in widgets(view) if isinstance(w, ttk.Entry))
        assert field.get() == "sample-only" and field.instate(["readonly"]) and not copies
        button("隐藏密码").invoke()
        assert field.cget("show") == "*"
        view.tk.call(view.protocol("WM_DELETE_WINDOW"))
        button("修改密码").invoke()
        editor = root.grab_current()
        field = next(w for w in widgets(editor) if isinstance(w, ttk.Entry))
        assert not field.get() and field.cget("show") == "*"
        field.insert(0, "test-only")
        next(w for w in widgets(editor) if isinstance(w, ttk.Button) and w.cget("text")=="查看密码").invoke()
        assert field.cget("show") == "" and field.get() == "test-only"
        editor.destroy()
        assert not copies
        assert all("sample-only" not in w.get("1.0","end") for w in widgets(root) if isinstance(w, tk.Text))
        capture("more")
        with patch.object(ra.browser_runtime, "toggle_captures") as toggle:
            ready = browser.return_value
            browser.return_value = dict(status="stopped")
            button("停止新截图").invoke()
            button("收起设置").invoke()
            until(lambda: visible("继续接入") and not visible("修复或更新"))
            browser.return_value = ready
            button("继续接入").invoke()
            until(lambda: not visible("停止新截图"))
            assert toggle.call_count == 2
        load.return_value = dict(info, account="wbsm-other")
        button("复制 AI").invoke()
        until(lambda: has_label("账号已变化") and has_label("wbsm-other"))
        assert not button("查看密码").winfo_manager()
        assert not copies
        button("复制 AI").invoke()
        until(lambda: len(copies) == 1)
        refreshed = json.loads(copies.pop())
        assert refreshed["account"] == "wbsm-other" and "password" not in refreshed
        load.side_effect = RuntimeError("failed to resolve hostname")
        button("复制 AI").invoke()
        until(lambda: has_label("读取接入信息失败"))
        assert not copies and button("刷新").instate(["!disabled"])
        load.side_effect = None
        button("刷新").invoke()
        until(lambda: visible("安装并允许本次") and button("刷新").instate(["!disabled"]))
        root._wbsm_remote_window.destroy()
        load.return_value = info
        ra.show_remote_access(root, tr=lambda zh,en:en)
        until(lambda: visible("Copy AI"))
        assert visible("Install & allow") and not visible("Enable SSH")
        capture("english")
        print("First use, service recovery, credential refresh, browser actions, English UI OK")


if __name__ == "__main__":
    check()
