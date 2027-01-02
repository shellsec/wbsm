"""Run with the official Cua driver ZIP. Uses disposable storage and a fake share."""
from contextlib import ExitStack
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cua_runtime as rt
import cua_session as cs
import desktop_mcp
import remote_access as ra
from smoke_key_manager import widgets


def run(archive):
    root = tk.Tk()
    root.geometry("10x10")
    root.update()
    errors, copies = [], []
    root.report_callback_exception = lambda *args: errors.append(args)

    def button(prefix):
        return next((w for w in widgets(root) if isinstance(w, ttk.Button)
                     and w.cget("text").startswith(prefix)), None)

    def until(check):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            root.update()
            assert not errors, errors
            if check():
                return
            time.sleep(.03)
        raise TimeoutError(check)

    info = dict(enabled=True, host="test", account="wbsm-test", ports=[22,2222],
                addresses=["192.0.2.1", "192.0.2.2"])
    proc = Mock(pid=42)
    proc.name.return_value = "report.exe"
    share = Mock(state="waiting", account=info["account"], process=None, control=False,
                 request=None, can_control=True, preapproved=False, has_connected=False,
                 stop=threading.Event(), error="")
    share.name = "wbsm-cua-" + "a"*32

    def end():
        share.stop.set()
        share.state = "ended"

    share.close.side_effect = end
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        legacy = tmp / "Windows-MCP"
        stub = desktop_mcp.executable(legacy)
        stub.parent.mkdir(parents=True)
        stub.touch()
        for module, attr, value in [
            (ra, "_desktop_mcp_root", legacy), (ra, "_load_connection_info", info),
            (ra, "_service_status", "Running"), (ra, "_detect_tailscale", {"status": "missing"}),
            (ra, "starts_with_wbsm", False), (ra, "_browser_root", tmp / "browser"),
            (ra, "_browser_handoff", {"status": "not-ready"}), (cs, "grant_revision", "keys"),
            (ra, "_configure", {"keys": []}), (rt, "home", tmp / "Cua"),
            (cs, "desktop_open", True), (cs, "account_sid", "test"), (cs, "identity", ("test", False)),
            (cs, "windows", [(proc, "test process")]), (cs.standard, "standard_target", True),
            (cs, "Share", share),
            (ra.messagebox, "askyesno", True), (tk.Misc, "clipboard_clear", None),
        ]:
            stack.enter_context(patch.object(module, attr, return_value=value))
        for method in ("showerror", "showwarning", "showinfo"):
            stack.enter_context(patch.object(ra.messagebox, method, side_effect=lambda *a, **k: errors.append(a)))
        stack.enter_context(patch.object(tk.Misc, "clipboard_append", side_effect=copies.append))
        download = stack.enter_context(patch.object(rt, "_download",
            side_effect=lambda spec, dest, report: shutil.copyfile(archive, dest)))
        stack.callback(root.destroy)
        ra.show_remote_access(root)
        until(lambda: button("启用桌面操作").instate(["!disabled"]))
        panel, = (w for w in widgets(root) if isinstance(w, ttk.LabelFrame)
                  and w.cget("text") == "Computer Use · AI 桌面操作")
        assert panel.winfo_viewable() and not button("临时控制").winfo_viewable()
        assert not button("权限设置")
        assert not any(isinstance(w, ttk.Checkbutton) and w.cget("text") == "启用 Computer Use"
                       for w in widgets(panel))
        assert not button("仅安装离线 ZIP").winfo_viewable()
        assert not button("启用 SSH").winfo_viewable()
        assert not button("停止服务").winfo_viewable()
        assert not any(w.winfo_viewable() for w in widgets(root) if isinstance(w, tk.Text))
        ra.show_remote_access(root)
        assert len([w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]) == 1
        assert not button("修改密码").winfo_viewable()
        assert not button("启用桌面操作").winfo_viewable()
        button("更多设置").invoke()
        until(lambda: button("修改密码").winfo_viewable())
        assert button("临时控制").winfo_viewable()
        assert button("停止服务").winfo_viewable()
        assert any(w.winfo_viewable() and "aiInstructions" in w.get("1.0","end")
                   for w in widgets(root) if isinstance(w, tk.Text))
        assert not button("安装本机 Windows-MCP") and not button("复制配置")
        button("卸载 Windows-MCP").invoke()
        until(lambda: not button("卸载 Windows-MCP"))
        assert not stub.exists()
        with patch.object(ra.filedialog, "askopenfilename", return_value="") as choose, \
                patch.object(rt, "install") as install:
            button("仅安装离线 ZIP").invoke()
            choose.assert_called_once()
            install.assert_not_called()
            online = button(f"仅安装 Cua {rt.VERSION}")
            assert online.winfo_viewable()
            online.invoke()
            until(lambda: online.instate(["!disabled"]))
            install.assert_called_once()
            cs.Share.assert_not_called()
            assert not download.called and not copies
        with patch.object(rt, "install", side_effect=rt.DriverStartupError(rt.DLL_INIT_FAILED)):
            button("启用桌面操作").invoke()
            until(lambda: button("复制诊断").winfo_viewable())
            button("复制诊断").invoke()
            setup = json.loads(copies.pop())
            assert setup["stage"] == "verify" and setup["results"] == {"standard": "0xC0000142"}
            assert not download.called and not share.start.called
        button("启用桌面操作").invoke()
        assert not button("开始共享")
        until(lambda: button("复制 Codex").instate(["!disabled"]))
        assert not button("复制诊断").winfo_viewable()
        download.assert_called_once()
        picker = next(w for w in widgets(root) if isinstance(w, ttk.Combobox)
                      and "192.0.2.2:2222" in w.cget("values"))
        picker.set("192.0.2.2:2222")
        picker.event_generate("<<ComboboxSelected>>")
        button("复制 SSH 命令").invoke()
        assert copies.pop() == "ssh -p 2222 -l wbsm-test 192.0.2.2"
        button("复制 Codex").invoke()
        button("复制远程 MCP").invoke()
        button("复制 AI 接入信息").invoke()
        until(lambda: len(copies) == 3)
        desktop = json.loads(copies[2])["desktopEnvironment"]
        assert desktop["singleUse"] and "expiresAtUtc" not in desktop and "expiresInSeconds" not in desktop
        assert json.loads(copies[2])["sftpCommands"][0] == "sftp -P 2222 wbsm-test@192.0.2.2"
        assert desktop["endpoint"] == "192.0.2.2:2222" and desktop["permission"] == "discover"
        assert desktop["processId"] is None and desktop["requiresLocalApproval"]
        assert "find_app" in json.loads(copies[2])["aiInstructions"]
        assert desktop["codexCommand"] == copies[0] and desktop["mcpConfig"] == json.loads(copies[1])
        share.state = "connected"
        until(lambda: button("复制 Codex").instate(["disabled"]))
        assert not button("复制 Codex").winfo_viewable()
        assert button("复制远程 MCP").instate(["disabled"])
        button("复制 AI 接入信息").invoke()
        until(lambda: len(copies) == 4)
        assert "codexCommand" not in copies[3] and "mcpConfig" not in copies[3]
        share.request = cs.Request(proc, "app.exe · test", True, "")
        until(lambda: button("允许点击和输入"))
        button("仅查看").invoke()
        assert share.request.decision == "view"
        share.request = cs.Request(proc, "app.exe · admin", True, "Target elevated")
        until(lambda: button("仅查看"))
        assert not button("允许点击和输入")
        button("拒绝").invoke()
        assert share.request.done.is_set() and not share.request.decision
        share.request = cs.Request(proc, "app.exe · test", True, "")
        until(lambda: button("允许点击和输入"))
        button("允许点击和输入").invoke()
        assert share.request.decision == "interact"
        share.process, share.control, share.request = proc, True, None
        button("复制 AI 接入信息").invoke()
        until(lambda: len(copies) == 5)
        assert json.loads(copies[-1])["desktopEnvironment"]["permission"] == "interact"
        button("停止控制").invoke()
        until(lambda: share.stop.is_set() and button("启用桌面操作").instate(["!disabled"])
              and button("临时控制").winfo_viewable())
        def restart():
            share.process, share.control, share.state, share.preapproved = None, False, "waiting", True
            share.startup_status, share.error, share.has_connected = None, "", False
            share.stop.clear()
        share.start.side_effect = restart
        with patch.object(cs, "session_apps", return_value={42:proc}):
            button("临时控制").invoke()
            until(lambda: len(copies) == 6)
        assert copies[-1].startswith('codex -c ') and "192.0.2.2" in copies[-1] and "'2222'" in copies[-1]
        button("收起设置").invoke()
        until(lambda: not button("修改密码").winfo_viewable())
        for action in ("停止控制", "复制 Codex"):
            assert button(action).winfo_viewable() and button(action) in widgets(panel)
        assert not button("临时控制").winfo_viewable()
        button("复制 AI 接入信息").invoke()
        until(lambda: len(copies) == 7)
        direct = json.loads(copies[-1])
        assert direct["desktopEnvironment"]["requiresLocalApproval"] is False
        assert direct["desktopEnvironment"]["singleUse"] is False
        assert "不设时长上限" in direct["aiInstructions"]
        assert direct["desktopEnvironment"]["codexCommand"] == copies[-2]
        assert "无需回到目标机确认" in direct["aiInstructions"]
        share.state, share.process, share.has_connected = "connected", proc, True
        until(lambda: not button("复制 Codex").winfo_viewable())
        share.state = "waiting"
        until(lambda: button("复制 Codex").winfo_viewable())
        assert len(copies) == 7, "disconnect must not overwrite the clipboard"
        button("复制 Codex").invoke()
        assert copies[-1] == direct["desktopEnvironment"]["codexCommand"]
        button("停止控制").invoke()
        until(lambda: share.stop.is_set() and not button("停止控制").winfo_viewable())
        assert not button("临时控制").winfo_viewable()
        button("更多设置").invoke()
        until(lambda: button("临时控制").winfo_viewable())
        count = len(copies)

        def failed_start():
            share.error = "sensitive diagnostic detail"
            share.startup_status = rt.DLL_INIT_FAILED
            share.startup_diagnostics = rt.DriverStartupError(rt.DLL_INIT_FAILED).diagnostics("bind",rt.VERSION)
            end()

        def startup_failed():
            return any(isinstance(w, ttk.Label) and w.winfo_viewable() and "0xC0000142" in w.cget("text")
                       for w in widgets(root))

        with patch.object(cs, "session_apps", return_value={42:proc}):
            share.start.side_effect = failed_start
            button("临时控制").invoke()
            until(startup_failed)
            assert button("临时控制").instate(["!disabled"])
            assert not button("停止控制").winfo_viewable()
            assert len(copies) == count
            assert button("复制诊断").winfo_viewable()
            button("复制诊断").invoke()
            diagnostics = json.loads(copies.pop())
            assert diagnostics == share.startup_diagnostics
            assert diagnostics["stage"] == "bind" and diagnostics["results"] == {"standard":"0xC0000142"}
            button("复制 AI 接入信息").invoke()
            until(lambda: len(copies) > count)
            failure = json.loads(copies[-1])
            assert failure["desktopEnvironment"]["startupError"] == "0xC0000142"
            assert failure["desktopEnvironment"]["startupDiagnostics"] == diagnostics
            assert not failure["desktopEnvironment"]["controlAllowed"]
            assert not failure["desktopEnvironment"]["controlAvailable"]
            assert "0xC0000142" in failure["aiInstructions"]
            assert "sensitive diagnostic" not in copies[-1] and "codexCommand" not in copies[-1]
            assert failure["sshCommands"] and failure["sftpCommands"]
            def failed_no_split():
                failed_start()
                share.startup_diagnostics.update(stage="preflight", modes=["linked", "restricted", "safer"],
                    results={"linked":"no-split-token", "restricted":"0xC0000142", "safer":"0xC0000142"})
            share.start.side_effect = failed_no_split
            button("临时控制").invoke()
            until(lambda: any(isinstance(w, ttk.Label) and w.winfo_viewable()
                              and "没有配对的普通权限令牌" in w.cget("text") for w in widgets(root)))
            button("复制诊断").invoke()
            assert json.loads(copies.pop())["results"]["linked"] == "no-split-token"
            def failed_desktop():
                share.startup_status = None
                share.startup_diagnostics = rt.startup_report("preflight", rt.VERSION, ["linked", "desktop"],
                    {"linked": "non-primary-token", "desktop": "timeout"})
                end()
            share.start.side_effect = failed_desktop
            button("临时控制").invoke()
            until(lambda: any(isinstance(w, ttk.Label) and w.winfo_viewable()
                              and "普通桌面启动失败" in w.cget("text") for w in widgets(root)))
            button("复制诊断").invoke()
            assert json.loads(copies.pop())["results"]["desktop"] == "timeout"
            share.start.side_effect = restart
            button("临时控制").invoke()
            until(lambda: button("停止控制").winfo_viewable() and not startup_failed())
            assert not button("复制诊断").winfo_viewable()
            assert copies[-1].startswith("codex -c ")
            button("停止控制").invoke()
            until(lambda: share.stop.is_set() and button("临时控制").winfo_viewable())
        print("DLL initialization errors are inline, safe in the handoff and retryable")
        view_only = next(w for w in widgets(root) if isinstance(w, ttk.Checkbutton)
                         and w.cget("text").startswith("仅查看"))
        until(view_only.winfo_viewable)
        view_only.invoke()
        assert button("临时查看").instate(["!disabled"])
        count = len(copies)
        share.view_only, share.can_control = True, False
        with patch.object(cs, "session_apps", return_value={42:proc}):
            button("临时查看").invoke()
            until(lambda: len(copies) > count)
        assert cs.Share.call_args.kwargs["view_only"] and view_only.instate(["disabled"])
        button("复制 AI 接入信息").invoke()
        until(lambda: len(copies) > count+1)
        readonly = json.loads(copies[-1])
        assert not readonly["desktopEnvironment"]["controlAllowed"]
        assert "仅可查看" in readonly["aiInstructions"]
        button("停止控制").invoke()
        until(lambda: share.stop.is_set() and view_only.instate(["!disabled"]))
        print("View-only grant, disabled toggle while active, handoff and stop OK")
        count = len(copies)
        previous = cs.Share.call_count
        share.view_only, share.can_control = False, True
        with patch.object(rt, "installed_version", return_value=rt.PREVIOUS_VERSION), \
                patch.object(rt, "install") as install:
            view_only.invoke()
            assert button("临时控制").instate(["!disabled"])
            update = button(f"仅更新 Cua {rt.VERSION}")
            update.invoke()
            until(lambda: update.instate(["!disabled"]))
            install.assert_called_once()
        with patch.object(ra.filedialog, "askopenfilename", return_value=str(archive)), \
                patch.object(rt, "install", wraps=rt.install) as install:
            offline = button("仅安装离线 ZIP")
            offline.invoke()
            until(lambda: offline.instate(["!disabled"]))
            install.assert_called_once()
            assert install.call_args.args[2] == archive
            verify = button(f"检查 Cua {rt.VERSION}")
            verify.invoke()
            until(lambda: verify.instate(["!disabled"]))
            assert install.call_count == 2 and install.call_args.args[2] is None
        download.assert_called_once()
        assert cs.Share.call_count == previous and len(copies) == count
        print("Offline ZIP, cancellation, online install, update and verification do not grant access")
        with patch.object(cs, "session_apps", return_value={}):
            button("临时控制").invoke()
            until(lambda: any(isinstance(w, ttk.Label) and "无可用窗口" in w.cget("text") for w in widgets(root)))
            assert not button("复制 Codex").winfo_viewable()
            assert cs.Share.call_count == previous and len(copies) == count
        share.start.side_effect = restart
        share.test_window, share.capture_diagnostics = False, None
        button("卸载 Cua").invoke()
        until(lambda: button(f"仅安装 Cua {rt.VERSION}") and button("临时控制").instate(["!disabled"]))
        with patch.object(cs, "session_apps", return_value={42:proc}):
            button("临时控制").invoke()
            until(lambda: len(copies) > count)
        assert download.call_count == 2 and cs.Share.call_count == previous + 1
        assert copies[-1].startswith("codex -c ")
        assert cs.Share.call_args.kwargs["apps"] == {42:proc}
        assert any(isinstance(w, ttk.Label) and "report.exe" in w.cget("text") for w in widgets(root))
        button("复制 AI 接入信息").invoke()
        until(lambda: len(copies) > count+1)
        details = json.loads(copies[-1])["desktopEnvironment"]
        assert not details.get("testWindow") and details["appDiscovery"]
        assert "report.exe" not in copies[-1]
        share.capture_diagnostics = {"stage":"capture", "reason":"driver-eof"}
        until(lambda: button("复制诊断").winfo_viewable())
        button("复制诊断").invoke()
        assert json.loads(copies.pop()) == share.capture_diagnostics
        share.capture_diagnostics = None
        until(lambda: not button("复制诊断").winfo_viewable())
        button("停止控制").invoke()
        until(lambda: share.stop.is_set() and view_only.instate(["!disabled"]))
        print("No eligible app: no fallback, no copy, reopen with a real target and error recovery OK")
        print("Legacy removal, first-use setup, discovery, approvals, SSH endpoint, all copy modes and stop OK")


if __name__ == "__main__":
    run(Path(sys.argv[1]))
