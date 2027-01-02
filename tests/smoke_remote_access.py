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

    def checkbox(text):
        return next(w for w in widgets(root) if isinstance(w, ttk.Checkbutton) and w.cget("text") == text)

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
            (ra, "_desktop_mcp_root", folder / "legacy"),
            (ra, "_detect_tailscale", {"status":"missing"}), (ra.cua_ui.rt, "home", folder / "cua"),
            (ra.cua_session, "desktop_open", True), (ra.cua_ui.rt, "supported", True),
            (ra.cua_session, "session_apps", {}), (ra.cua_session, "identity", ("test", False)),
            (ra.cua_session, "account_sid", "test"), (ra.cua_session, "grant_revision", "keys"),
            (tk.Misc, "clipboard_clear", None),
        ]:
            stack.enter_context(patch.object(module, key, return_value=value))
        for method in ("showwarning","showerror","showinfo"):
            stack.enter_context(patch.object(ra.messagebox,method,side_effect=lambda *a,**kw:errors.append(a)))
        stack.enter_context(patch.object(tk.Misc, "clipboard_append", side_effect=copies.append))
        install = stack.enter_context(patch.object(ra.cua_ui.rt, "install"))
        share = stack.enter_context(patch.object(ra.cua_session, "Share"))
        load = stack.enter_context(patch.object(ra, "_load_connection_info", return_value={}))
        status = stack.enter_context(patch.object(ra, "_service_status", return_value="Missing"))
        setup = stack.enter_context(patch.object(ra, "_configure"))
        browser = stack.enter_context(patch.object(ra, "_browser_handoff", return_value=dict(status="not-ready")))
        ra.show_remote_access(root)
        until(lambda: visible("启用 SSH"))
        window = root._wbsm_remote_window
        ra.show_remote_access(root)
        assert root._wbsm_remote_window is window
        assert not visible("复制 AI") and not visible("临时控制") and not visible("启动服务")
        capture("first")
        status.return_value = "Running"
        load.return_value = info
        setup.return_value = dict(info, password="sample-only")
        button("启用 SSH").invoke()
        until(lambda: visible("复制 AI"))
        assert setup.call_args.args[0]["action"] == "enable"
        assert not visible("启用 SSH") and not visible("临时控制")
        panel, = (w for w in widgets(window) if isinstance(w, ttk.LabelFrame)
                  and w.cget("text") == "Computer Use · AI 桌面操作")
        enabled = checkbox("启用 Computer Use")
        assert enabled.instate(["!disabled", "!selected"])
        for action in (enabled, button("权限设置")):
            assert action.winfo_viewable() and action in widgets(panel)
        assert not visible("仅安装离线 ZIP") and not visible("启用桌面操作")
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
        assert not visible("启用 SSH") and not visible("临时控制")
        assert panel.winfo_viewable() and visible("权限设置") and button("权限设置").instate(["!disabled"])
        assert enabled.winfo_viewable() and enabled.instate(["disabled", "!selected"])
        capture("stopped")
        status.return_value = "Running"
        setup.return_value = dict(serviceStatus="Running")
        browser.return_value = dict(status="ready", browserSource="system", playwrightVersion="1.65.2")
        button("启动服务").invoke()
        until(lambda: enabled.instate(["!disabled"]) and not visible("启用浏览器"))
        assert setup.call_args.args[0]["action"] == "service-start"
        assert not visible("临时控制") and not visible("停止新截图") and not visible("停止服务")
        capture("running")
        button("更多设置").invoke()
        until(lambda: visible("修复或更新") and visible("停止服务") and visible("停止新截图"))
        advanced, = (w for w in widgets(window) if isinstance(w, ttk.LabelFrame)
                     and w.cget("text") == "Computer Use · 高级设置")
        for action in ("临时控制", "仅安装离线 ZIP", "启用桌面操作"):
            assert visible(action) and button(action) in widgets(advanced)
        assert not any(isinstance(w, ttk.Button) and w.winfo_viewable() and w.cget("text").startswith("允许 API")
                       for w in widgets(window))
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
        saved = dict(id="demo-grant", name="report.exe", paused=False, revision="keys")
        paused = dict(id="other-grant", name="editor.exe", paused=True, revision="keys")
        settings = dict(account=load.return_value["account"], appSnapshots=[saved, paused])
        with patch.object(root.wbsm_management, "active", return_value=True), \
                patch.object(root.wbsm_management, "settings", settings):
            button("刷新").invoke()
            until(lambda: enabled.instate(["selected"]) and button("刷新").instate(["!disabled"]))
            assert has_label("已保存截图授权 2 项") and has_label("暂停 1 项")
            assert not visible("临时控制") and not visible("允许 API 启动本次控制")
            button("更多设置").invoke()
            until(lambda: visible("允许 API 启动本次控制"))
            checkbox("仅查看").invoke()
            assert visible("临时查看") and visible("允许 API 启动本次查看")
            button("收起设置").invoke()
            until(lambda: not visible("允许 API 启动本次查看"))
            assert not visible("临时查看") and enabled.instate(["selected"]) and not copies

            # Reopening with saved grants must not require another click or a temporary session.
            window.destroy()
            ra.show_remote_access(root, tr=lambda zh,en:en)
            until(lambda: visible("Copy AI"))
            enabled = checkbox("Enable Computer Use")
            assert enabled.winfo_viewable() and enabled.instate(["selected"]) and visible("Permissions")
            assert not visible("Temporary control") and not visible("Enable SSH")
            capture("english")
            button("More").invoke()
            until(lambda: visible("Temporary control"))
            button("Less").invoke()
            settings["computerUseEnabled"] = False
            button("Refresh").invoke()
            until(lambda: enabled.instate(["!selected"]) and button("Refresh").instate(["!disabled"]))
            assert not visible("Temporary control") and not copies
        ra.cua_session.session_apps.assert_not_called()
        install.assert_not_called()
        share.assert_not_called()
        print("First use, service recovery, credential refresh, browser actions, Computer Use and English UI OK")


if __name__ == "__main__":
    check()
