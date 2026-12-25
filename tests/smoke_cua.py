"""Disposable desktop target. No SSH/service changes, personal app or screen capture."""
import json
import os
from pathlib import Path
import psutil
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cua_runtime as rt
import cua_session as cs


def run(folder, archive, control=False, *, direct=False, long_idle=False):
    rt.install(folder, print, archive)
    assert rt.installed(folder)
    assert rt.install(folder, print) == ["apps", "browser", "computer"]
    account = psutil.Process().username().split("\\")[-1]
    assert cs.account_sid(account) == cs.identity()[0]
    print("interactive:",cs.desktop_open(), "elevated:",cs.identity()[1],flush=True)
    with subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--target", str(folder),
                           str(int(control)), str(int(long_idle))], creationflags=subprocess.CREATE_NO_WINDOW) as target:
        try:
            deadline = time.monotonic()+15
            while not (folder / "ready").exists():
                assert target.poll() is None and time.monotonic() < deadline
                time.sleep(.1)
            # A venv launcher may have a different PID than the actual window.
            pid = int((folder / "window.pid").read_text())
            check_share(folder, account, psutil.Process(pid), control, direct, long_idle)
        finally:
            (folder / "stop").touch()
            try:
                target.wait(timeout=4)
            except subprocess.TimeoutExpired:
                target.terminate()
    rt.uninstall(folder)
    assert not rt.installed(folder)
    print("Stopped and uninstalled OK")


def test_window(folder, control, long_idle):
    root = tk.Tk()
    root.title("WBSM disposable test")
    tk.Label(root,text="Test window for WBSM").pack()
    root.update()
    if control:
        import ctypes as c
        from ctypes import wintypes as w
        root.geometry("340x140")
        root.update()
        cs.user.CreateWindowExW.restype=w.HWND
        edit=w.HWND(cs.user.CreateWindowExW(0,"EDIT","sample",0x50810080,12,40,290,32,
                    w.HWND(root.winfo_id()),None,None,None))
        box=w.HWND(cs.user.CreateWindowExW(0,"BUTTON","Confirm test",0x50010003,12,82,200,32,
                    w.HWND(root.winfo_id()),None,None,None))
        assert edit and box
        root.update()
        def check_value():
            if cs.user.SendMessageW(box, 0x00F0, 0, 0) == 1:  # BM_GETCHECK
                (folder / "clicked").touch()
            value = c.create_unicode_buffer(64)
            cs.user.GetWindowTextW(edit, value, len(value))
            if value.value == "WBSM测试":
                (folder / "confirmed").touch()
            if not ((folder / "clicked").exists() and (folder / "confirmed").exists()):
                root.after(100, check_value)
        root.after(100, check_value)
    def watch():
        if (folder / "stop").exists() or not folder.exists():
            root.destroy()
        else:
            root.after(100, watch)
    (folder / "window.pid").write_text(str(os.getpid()))
    (folder / "ready").touch()
    watch()
    root.after(720000 if long_idle else 90000, root.destroy)
    root.mainloop()


def check_sample(share, *, stop=None):
    """Exercise the externally visible contract without reading any other window."""
    deadline = time.monotonic() + 100
    def wait_for(state):
        while share.state != state:
            assert not share.error and time.monotonic() < deadline, (share.state, share.startup_diagnostics, share.error)
            time.sleep(.06)

    try:
        wait_for("waiting")
        target = share.process
        assert share.test_window and share.capture_verified and share.view_only
        assert not share.can_control and share.apps == {target.pid:target} and target.is_running()
        requests = [
            ("initialize", dict(protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="test", version="1"))),
            ("notifications/initialized", {}),
            ("tools/list", {}),
            ("tools/call",dict(name="computer",arguments={"actions":[]})),
            ("tools/call",dict(name="find_app",arguments={"query":"other"})),
            ("tools/call",dict(name="computer",arguments={"image_only":True,"format":"png","max_width":880})),
        ]
        lines = []
        for n, (method, params) in enumerate(requests, 1):
            message = dict(jsonrpc="2.0",method=method,params=params)
            if n != 2:
                message["id"] = n
            lines.append(json.dumps(message)+"\n")
        command = cs.client_args(share.name)
        for _ in range(2):
            result = subprocess.run(command,input="".join(lines).encode(),capture_output=True,timeout=48,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            assert result.returncode == 0, result.returncode
            replies = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
            assert [r["id"] for r in replies] == [1,3,4,5,6]
            assert "test window already bound" in replies[0]["result"]["instructions"]
            tools = replies[1]["result"]["tools"]
            assert [t["name"] for t in tools] == ["computer"]
            assert "actions" not in tools[0]["inputSchema"]["properties"]
            assert all(r["result"]["isError"] for r in replies[2:4])
            rt.check_test_frame(replies[4]["result"])
            wait_for("waiting")
            assert share.process == target and not share.control
        (stop or share.close)()
        wait_for("ended")
        assert not target.is_running()
        print("Read-only diagnostic window, verified PNG twice, input/switch denied, reconnect and cleanup OK",flush=True)
    finally:
        share.close()


def check_share(folder, account, target, control, direct=False, long_idle=False, *, existing=None, stop=None):
    replies = queue.Queue()
    notifications = []

    def wait_until(check):
        limit = time.monotonic()+20
        while not check():
            time.sleep(.02)
            if share.error or time.monotonic() > limit:
                raise RuntimeError(share.state, share.error)

    def send(method, rid=None, **kwargs):
        print("request",method,rid,flush=True)
        data = dict(jsonrpc="2.0",method=method,params=kwargs)
        if rid:
            data["id"] = rid
        proxy.stdin.write((json.dumps(data)+"\n").encode())
        proxy.stdin.flush()
        if rid:
            wait_until(lambda: not replies.empty() or proxy.poll() is not None)
            if replies.empty():
                raise RuntimeError(proxy.stderr.read()[:500])
            response = json.loads(replies.get())
            if response.get("method") == "notifications/tools/list_changed":
                notifications.append(response)
                wait_until(lambda: not replies.empty())
                response = json.loads(replies.get())
            print("reply",rid,flush=True)
            assert response["id"] == rid
            return response

    # Advance only the share's clock. Keep the SSH connection and driver timeouts real.
    offset = 0
    with patch.object(rt,"home",return_value=folder), patch.object(cs, "time", wraps=time) as clock:
        clock.monotonic.side_effect = lambda: time.monotonic() + offset
        apps = None
        if direct:
            with patch.object(cs, "windows", return_value=[(target, "WBSM disposable test")]):
                apps = cs.session_apps()
            assert apps == {target.pid:target}
        share = existing or cs.Share(account,lambda name:name==account,apps=apps,view_only=direct and not control)
        if not existing:
            share.start()
        proxy = None
        try:
            wait_until(lambda: share.state=="waiting" and (folder / "ready").exists())
            if not long_idle:
                offset += 3600
            assert share.valid(), "the waiting session expired"
            command = cs.client_args(share.name)
            def connect():
                child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
                def read():
                    for line in child.stdout:
                        replies.put(line)
                threading.Thread(target=read,daemon=True).start()
                return child
            proxy = connect()
            init=send("initialize",1,protocolVersion="2025-06-18",capabilities={},clientInfo={"name":"Test","version":"1"})
            assert init["result"]["serverInfo"]["name"]=="wbsm-app"
            assert init["result"]["capabilities"]["tools"]["listChanged"]
            send("notifications/initialized")
            tools = send("tools/list",2)["result"]["tools"]
            assert [t["name"] for t in tools]==["find_app","request_app","computer"]
            assert send("tools/call",3,name="apps",arguments={})["result"]["isError"]
            assert send("tools/call",10,name="computer",arguments={})["result"]["isError"]
            matches = send("tools/call",11,name="find_app",arguments={"query":"WBSM disposable test"})
            rows = json.loads(matches["result"]["content"][0]["text"])
            ref = next(row["ref"] for row in rows if share.matches[row["ref"]][0] == target)
            assert all(set(row)=={"ref","app"} for row in rows)
            if direct and not control:
                denied = send("tools/call", 31, name="request_app", arguments=dict(ref=ref, permission="interact"))
                assert denied["result"]["isError"] and not share.process and not notifications
            def approve_test_app():
                wait_until(lambda: share.request is not None)
                req = share.request
                if req.process == target and req.control == control:
                    req.decide("interact" if control else "view")
            if not direct:
                threading.Thread(target=approve_test_app, daemon=True).start()
            grant = send("tools/call",12,name="request_app",
                         arguments=dict(ref=ref,permission="interact" if control else "view"))
            assert not grant["result"]["isError"] and share.process == target and share.control == control, grant
            assert len(notifications) == 1
            bound = send("tools/list", 32)["result"]["tools"]
            assert [t["name"] for t in bound] == ["computer"]
            assert ("actions" in bound[0]["inputSchema"]["properties"]) == control
            if direct:
                assert share.preapproved and share.request is None
                print("Local enable consent, one-app binding without second dialog OK",flush=True)
            assert send("tools/call",13,name="find_app",arguments=dict(query="test"))["result"]["isError"]
            if not control:
                assert send("tools/call",4,name="computer",arguments={"actions":[]})["result"]["isError"]
            print("MCP handshake, PID scope and permission checks passed",flush=True)
            if long_idle:
                first = send("tools/call", 14, name="computer", arguments={})["result"]
                assert any(item.get("type") == "image" for item in first["content"])
                driver = share.driver
                before = time.monotonic()
                print("First capture OK. Leaving this connection idle for 610 seconds.", flush=True)
                assert not share.stop.wait(610), (share.state, share.error)
                assert share.driver is driver and driver.poll() is None and proxy.poll() is None
                print(f"Same client and driver after {time.monotonic()-before:.1f}s of real idle time", flush=True)
            else:
                offset += 86400
                print("Session clock advanced by 1h waiting and 24h connected", flush=True)
            assert share.valid(), "the bound app session expired"
            result=send("tools/call",5,name="computer",arguments={})["result"]
            assert not result.get("isError"),str(result.get("content"))[:260]
            assert any(part.get("type")=="image" for part in result["content"]),str(result)[:270]
            print("Selected test app image returned",flush=True)
            if control:
                def view_id(observation):
                    text = " ".join(part.get("text","") for part in observation["content"])
                    view = re.search(r"Current view (\d+)", text)
                    assert "WBSM disposable test" in text and view, text[:550]
                    return int(view[1])
                click = dict(view=view_id(result),actions=[{"click":{"name":"Confirm test"}}])
                if direct and share.worker_mode == "standard":
                    old = share.driver
                    old.terminate()
                    wait_until(lambda: old.poll() is not None)
                    denied = send("tools/call",33,name="computer",arguments=click)["result"]
                    assert denied["isError"] and not (folder / "clicked").exists()
                    result = send("tools/call",34,name="computer",arguments={})["result"]
                    assert share.driver is not old and share.process == target and not (folder / "clicked").exists()
                    click["view"] = view_id(result)
                    print("Worker exit: stale click blocked, observation recovered same PID", flush=True)
                result=send("tools/call",35,name="computer",arguments=click)["result"]
                assert not result.get("isError"),str(result)[:250]
                wait_until(lambda: (folder / "clicked").exists())
                print("Confirmed checkbox click in disposable app",flush=True)
                result=send("tools/call",36,name="computer",arguments={})["result"]
                text = " ".join(part.get("text","") for part in result["content"])
                row = re.search(r"\[(\d+)\] Edit", text)
                assert row, text[:550]
                result=send("tools/call",6,name="computer",arguments=dict(view=view_id(result),actions=[{"set":{"row":int(row[1]),"value":"WBSM测试"}}]))["result"]
                assert not result.get("isError"), str(result)[:200]
                wait_until(lambda: (folder / "confirmed").exists())
                print("Confirmed interaction in disposable text box",flush=True)
            proxy.stdin.close()
            proxy.wait(10)
            if direct:
                wait_until(lambda: share.state == "waiting")
                assert share.driver is None and share.process == target and share.control == control
                proxy = connect()
                hello = send("initialize", 21, protocolVersion="2025-06-18", capabilities={},
                             clientInfo={"name":"Reconnect","version":"1"})
                assert "already bound" in hello["result"]["instructions"]
                send("notifications/initialized")
                tools = send("tools/list", 22)["result"]["tools"]
                assert [t["name"] for t in tools] == ["computer"]
                assert ("actions" in tools[0]["inputSchema"]["properties"]) == control
                assert send("tools/call", 23, name="find_app", arguments={"query":"other"})["result"]["isError"]
                image = send("tools/call", 24, name="computer", arguments={})["result"]
                assert any(part["type"] == "image" for part in image["content"])
                assert share.process == target and share.control == control
                (stop or share.close)()
                print("Reconnected with same command and original app scope, fresh view OK", flush=True)
            wait_until(lambda: share.state=="ended")
            assert not share.valid() and share.stop.is_set()
            print("Explicit stop ended share" if direct else "Per-app client disconnect ended share",flush=True)
        finally:
            share.close()
            if proxy and proxy.poll() is None:
                proxy.terminate()
                proxy.wait(4)
            wait_until(lambda: share.state=="ended")


if __name__=="__main__":
    if sys.argv[1] == "--target":
        test_window(Path(sys.argv[2]), bool(int(sys.argv[3])), bool(int(sys.argv[4])))
    else:
        with tempfile.TemporaryDirectory(dir="build") as temp:
            run(Path(temp).resolve(),Path(sys.argv[1]).resolve(),control='--interact' in sys.argv,
                direct='--direct' in sys.argv, long_idle='--long-idle' in sys.argv)
