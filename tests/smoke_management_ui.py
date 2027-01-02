"""Drive local enrollment without using real keys, accounts, registry or clipboard."""
import ctypes
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smoke_key_manager import widgets
import remote_access as ra
import management_ui as ui
from management_client import call


def check(snapshot=lambda name, dialog: None):
    with ExitStack() as stack:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="build"))).resolve()
        root = tk.Tk()
        stack.callback(root.destroy)
        root.geometry("5x5")
        root.update()
        errors, copies = [], []
        root.report_callback_exception = lambda *args: errors.append(args)
        config = folder / "api_config.json"
        api_config = {}
        core = SimpleNamespace(CONFIG_PATH=folder / "tasks.json", API_CONFIG_PATH=config, HAS_PSUTIL=True,
                               find_api_server_pids=lambda: [],
                               read_api_server_launch_settings=lambda: dict(auth_enabled=True, port=8765,
                                   api_key=api_config.get("auth", {}).get("key", "change-me-in-production")),
                               save_api_config=lambda value: config.write_text(json.dumps(value)))
        manager = ui.Management(core, lambda: False, data=folder, api_settings=api_config)
        manager.notices.poll(root)
        root.wbsm_management = manager
        stack.callback(manager.close)
        info = dict(enabled=True, account="wbsm-demo", host="test-host", addresses=["192.0.2.10"], ports=[22])
        for module, name, value in [
                (ra, "_load_connection_info", info), (ra, "_saved_targets", ["linux.example.com:22"]),
                (ra, "_service_status", "Running"), (ra, "_configure", {"keys": []}),
                (ra, "_browser_root", folder / "browser"), (ra, "starts_with_wbsm", False),
                (ra.cua_ui.rt, "home", folder / "cua"), (ra.cua_session, "desktop_open", True),
                (ra.cua_session, "account_sid", ra.cua_session.identity()[0]),
                (ra.cua_session, "grant_revision", "fixture-key-revision"),
                (tk.Misc, "clipboard_clear", None), (ra.messagebox, "askyesno", True)]:
            stack.enter_context(patch.object(module, name, return_value=value))
        stack.enter_context(patch.object(tk.Misc, "clipboard_append", side_effect=copies.append))
        for method in ("showerror", "showinfo", "showwarning"):
            stack.enter_context(patch.object(ra.messagebox, method, side_effect=lambda *a, **kw: errors.append(a)))

        def button(text):
            return next((w for w in widgets(root) if isinstance(w, ttk.Button)
                         and (not root.grab_current() or w.winfo_toplevel() == root.grab_current())
                         and w.winfo_viewable() and w.cget("text").startswith(text)), None)

        def until(predicate):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                root.update()
                assert not errors, errors
                if predicate():
                    return
                time.sleep(.025)
            raise TimeoutError("Timeout waiting for " + str(predicate))

        def click(label):
            until(lambda: button(label) and button(label).instate(["!disabled"]))
            button(label).invoke()
            root.update()

        cancelled = []
        def request_notice():
            try:
                manager.notices.request("DemoOne.exe", info["account"])
            except RuntimeError as exc:
                cancelled.append(str(exc))
        worker = threading.Thread(target=request_notice)
        worker.start()
        click("取消本次只读截图")
        worker.join(2)
        assert cancelled == ["local-cancelled"]
        ra.show_remote_access(root)
        click("远程管理")
        top = button("启用远程管理").winfo_toplevel()
        assert button("查看管理密钥").instate(["disabled"])
        notebook = next(w for w in widgets(top) if isinstance(w, ttk.Notebook))
        snapshot("manage", top)
        click("生成本机 API Key")
        api_key = api_config["auth"]["key"]
        assert api_key != "change-me-in-production"
        next(w for w in widgets(top) if isinstance(w, ttk.Checkbutton)
             and w.cget("text").startswith("允许 SSH 账号通过 API")).invoke()
        notebook.select(1)
        click("填入现有中转目标")
        entry = next(w for w in widgets(top) if isinstance(w, ttk.Entry) and w.winfo_viewable())
        entry.insert(0, "22, 5020")
        snapshot("manage-forward", top)
        import app_snapshots
        notebook.select(4)
        entries = [(None,1,"DemoOne.exe","DemoClass","Demo One"),(None,2,"DemoTwo.exe","DemoClass","Demo Two")]
        def enroll(entry,revision):
            if entry[1] == 3:
                raise RuntimeError("window-changed")
            return dict(id=f"{entry[1]:016x}", name=entry[2], path=entry[2], revision=revision, paused=False,
                        titleId=app_snapshots._title_id(entry[4]), windowClass=entry[3])
        available = []
        rejected = set()
        def scan(*, blocked=None, system_choices=None):
            assert isinstance(system_choices, list) and not system_choices
            if blocked is not None:
                blocked.update(rejected)
            return available
        with patch.object(app_snapshots,"candidates",side_effect=scan),patch.object(app_snapshots,"enroll",side_effect=enroll):
            click("添加应用")
            picker = button("添加选中").winfo_toplevel()
            choices = next(w for w in widgets(picker) if isinstance(w, ttk.Treeview))
            assert "未检测到应用窗口" in str(choices.item(choices.get_children()[0],"values"))
            assert button("全选").instate(["disabled"])
            rejected.update({("ClosedDemo.exe","minimized"),("PrivateDemo.exe","protected"),
                             ("iOA.exe","security-client"), ("AdminDemo.exe","elevated"),
                             ("Dialog.exe","dialog"), ("SessionDemo.exe","different-session")})
            click("刷新")
            assert len(choices.get_children()) == len(rejected), "Empty picker hides the reasons for rejected apps"
            assert any("最小化" in str(choices.item(row,"values")) for row in choices.get_children())
            assert button("添加选中").instate(["disabled"])
            assert button("添加全部").instate(["disabled"])
            assert any("安全客户端" in str(choices.item(row,"values")) for row in choices.get_children())
            available.extend(entries)
            click("刷新")
            assert len(choices.get_children())==len(rejected)+len(entries)
            click("全选")
            assert len(choices.selection())==2
            choices.selection_add(choices.get_children()[-1])
            root.update()
            assert len(choices.selection())==2
            add = button("添加选中")
            assert add.instate(["!disabled"])
            click("取消全选")
            assert add.instate(["disabled"])
            with patch.object(ui.messagebox,"askyesno",return_value=False) as ask:
                click("添加全部")
                ask.assert_called_once()
                assert not choices.selection()
            available.append((None,3,"Closing.exe","DemoClass","Closing"))
            click("刷新")
            with patch.object(ui.messagebox,"askyesno",return_value=True) as ask, \
                    patch.object(ui.messagebox,"showwarning") as warning:
                click("添加全部")
                assert all(e[2] in ask.call_args.args[1] for e in entries)
                assert all(name not in ask.call_args.args[1] for name,_ in rejected)
                assert "Closing.exe" in warning.call_args.args[1]
            available.pop()
            click("添加应用")
            assert button("添加全部").instate(["disabled"])
            picker = button("添加全部").winfo_toplevel()
            picker.tk.call(picker.protocol("WM_DELETE_WINDOW"))
            root.update()
        assert not manager.settings
        click("全选")
        click("暂停选中")
        click("全选")
        click("恢复选中")
        click("全选")
        click("取消全选")
        click("撤销选中")
        click("启用远程管理")
        until(manager.active)
        click("查看管理密钥")
        view = button("隐藏密钥").winfo_toplevel()
        entry = next(w for w in widgets(view) if isinstance(w, ttk.Entry))
        assert entry.instate(["readonly"]) and entry.get() == manager.settings["key"]
        assert entry.cget("show") == "" and not copies
        click("隐藏密钥")
        assert entry.cget("show") == "*"
        click("查看密钥")
        view.event_generate("<FocusOut>")
        root.update()
        assert entry.cget("show") == "*" and not copies
        view.tk.call(view.protocol("WM_DELETE_WINDOW"))
        assert root.grab_current() == top
        click("复制管理密钥")
        key = copies.pop()
        result = call(key, "status")
        assert result["allowedPorts"] == [22, 5020] and result["allowedTargets"] == ["linux.example.com:22"]
        assert result["api"]["customAuthentication"]
        until(lambda: manager.ssh_window_granted(info["account"]))
        assert any(isinstance(w, ttk.Label) and w.winfo_viewable() and "已保存的授权和密钥继续有效" in str(w.cget("text"))
                   for w in widgets(top))
        assert len(manager.store.read()["appSnapshots"]) == 2
        assert not any(r["paused"] for r in manager.store.read()["appSnapshots"])
        original = manager.store.file.read_bytes()
        with patch.object(ui.messagebox, "askyesno", return_value=False) as confirm:
            click("停用管理并作废密钥")
            confirm.assert_called_once()
            assert confirm.call_args.kwargs["default"] == "no"
            assert manager.active() and top.winfo_exists()
            click("关闭窗口")
            assert not top.winfo_exists() and manager.store.file.read_bytes() == original
            assert manager.ssh_window_granted(info["account"])
            click("远程管理")
            top = button("保存范围").winfo_toplevel()
            # Invoke the actual title-bar close callback with an unsaved edit.
            next(w for w in widgets(top) if isinstance(w, ttk.Checkbutton)
                 and w.cget("text").startswith("允许 SSH 账号通过 API")).invoke()
            top.tk.call(top.protocol("WM_DELETE_WINDOW"))
            root.update()
            assert not top.winfo_exists() and manager.store.file.read_bytes() == original
            assert manager.ssh_window_granted(info["account"])
            confirm.assert_called_once()
        switch = next(w for w in widgets(root) if isinstance(w, ttk.Checkbutton)
                      and w.cget("text") == "启用 Computer Use")
        until(lambda: switch.instate(["selected", "!disabled"]))
        remembered = manager.store.read()["appSnapshots"]
        switch.invoke()
        until(lambda: switch.instate(["!selected"]))
        disabled = manager.store.read()
        assert disabled["computerUseEnabled"] is False and disabled["key"] == key
        assert disabled["appSnapshots"] == remembered and manager.ssh_window_granted(info["account"])
        click("权限设置")
        assert next(w for w in widgets(root.grab_current()) if isinstance(w, ttk.Checkbutton)
                    and w.cget("text") == "启用应用截图").instate(["!selected"])
        click("关闭窗口")
        with patch.object(ra.cua_ui.rt, "installed", return_value=True), patch.object(
                app_snapshots, "has_saved_application", return_value=True):
            click("刷新")
            until(lambda: switch.instate(["!disabled"]) and button("刷新").instate(["!disabled"]))
            switch.invoke()
            until(lambda: switch.instate(["selected"]))
        restored = manager.store.read()
        assert restored["computerUseEnabled"] is True and restored["key"] == key
        assert restored["appSnapshots"] == remembered and manager.ssh_window_granted(info["account"])
        click("复制 AI 接入信息")
        until(lambda: len(copies) == 1)
        payload = copies.pop()
        assert key not in payload and api_key not in payload and json.loads(payload)["remoteManagement"]["keyIncluded"] is False
        assert "--app-snapshots" in payload and "DemoOne.exe" in payload and "Demo One" not in payload
        assert len(json.loads(payload)["remoteManagement"]["appSnapshots"])==2
        app = SimpleNamespace(pid=235, name=lambda:"fixture.exe", is_running=lambda:True)
        with patch.object(ra.cua_session,"session_apps",return_value={app.pid:app}):
            assert "Computer Use" in payload and "权限设置" in payload
            click("更多设置")
            click("允许 API 启动本次控制")
            until(lambda: manager.share() and manager.share().state == "armed")
            session = manager.share()
            summary = call(key,"status")
            assert not summary["desktop"]["controlAllowed"]
            assert "desktop.start" in summary["actions"] and summary["desktop"]["state"] == "armed"
            assert "desktop.start" in ra.cua_session.instructions({"remote":"armed"})
            assert not copies
        # Tcl keeps 'after' timers even after the underlying widget is gone.
        # Check the actual Tcl queue, not just Tk's Python callback registry.
        dialog = root._wbsm_remote_window
        pending = set(dialog._pending)
        assert pending
        dialog.destroy()
        assert session.stop.is_set()
        assert "desktop.start" not in call(key,"status")["actions"]
        assert pending.isdisjoint(root.tk.call("after", "info"))
        assert len(manager.handoff(info["account"])["appSnapshots"])==2
        assert call(key, "status")["host"] == info["host"]
        ra.show_remote_access(root, tr=lambda zh, en: en)
        click("Management")
        top = button("Save scope").winfo_toplevel()
        snapshot("manage-en", top)
        assert button("Close window") and button("Disable and revoke key")
        click("Reset key")
        until(manager.active)
        click("Copy key")
        rotated = copies.pop()
        assert key != rotated
        try:
            call(key, "status")
            raise AssertionError("Old key accepted")
        except PermissionError:
            pass
        assert call(rotated, "status")["host"] == "test-host"
        click("Disable and revoke key")
        assert not manager.active() and not manager.store.file.exists() and not errors
        print("Local enable, API preparation, target and port policy, prompt redaction, panel close, rotation and disable OK")


if __name__ == "__main__":
    check()
