"""Disposable desktop target. No SSH/service changes, personal app or screen capture."""
import json
import os
from pathlib import Path
import psutil
import queue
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


def run(folder, archive, control=False, *, direct=False):
    rt.install(folder, print, archive)
    assert rt.installed(folder)
    assert rt.install(folder, print) == ["apps", "browser", "computer", "recording"]
    account = psutil.Process().username().split("\\")[-1]
    assert cs.account_sid(account) == cs.identity()[0]
    print("interactive:",cs.desktop_open(), "elevated:",cs.identity()[1],flush=True)
    with subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--target", str(folder),
                           str(int(control))], creationflags=subprocess.CREATE_NO_WINDOW) as target:
        try:
            deadline = time.monotonic()+15
            while not (folder / "ready").exists():
                assert target.poll() is None and time.monotonic() < deadline
                time.sleep(.1)
            # A venv launcher may have a different PID than the actual window.
            pid = int((folder / "window.pid").read_text())
            check_share(folder, account, psutil.Process(pid), control, direct)
        finally:
            (folder / "stop").touch()
            try:
                target.wait(timeout=4)
            except subprocess.TimeoutExpired:
                target.terminate()
    rt.uninstall(folder)
    assert not rt.installed(folder)
    print("Stopped and uninstalled OK")


def test_window(folder, control):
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
        assert edit
        root.update()
        def check_value():
            value = c.create_unicode_buffer(64)
            cs.user.GetWindowTextW(edit, value, len(value))
            if value.value == "WBSM测试":
                (folder / "confirmed").touch()
            else:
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
    root.after(90000, root.destroy)
    root.mainloop()


def check_share(folder, account, target, control, direct=False):
    replies = queue.Queue()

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
            print("reply",rid,flush=True)
            assert response["id"] == rid
            return response

    with patch.object(rt,"home",return_value=folder):
        apps = None
        if direct:
            with patch.object(cs, "windows", return_value=[(target, "WBSM disposable test")]):
                apps = cs.session_apps()
            assert apps == {target.pid:target}
        share = cs.Share(account,lambda name:name==account,apps=apps)
        share.start()
        proxy = None
        try:
            wait_until(lambda: share.state=="waiting" and (folder / "ready").exists())
            proxy = subprocess.Popen(cs.client_args(share.name),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
            def read():
                for line in proxy.stdout:
                    replies.put(line)
            threading.Thread(target=read,daemon=True).start()
            init=send("initialize",1,protocolVersion="2025-06-18",capabilities={},clientInfo={"name":"Test","version":"1"})
            assert init["result"]["serverInfo"]["name"]=="wbsm-app"
            send("notifications/initialized")
            tools = send("tools/list",2)["result"]["tools"]
            assert [t["name"] for t in tools]==["find_app","request_app","computer"]
            assert send("tools/call",3,name="apps",arguments={})["result"]["isError"]
            assert send("tools/call",10,name="computer",arguments={})["result"]["isError"]
            matches = send("tools/call",11,name="find_app",arguments={"query":"WBSM disposable test"})
            rows = json.loads(matches["result"]["content"][0]["text"])
            ref = next(row["ref"] for row in rows if share.matches[row["ref"]][0] == target)
            assert all(set(row)=={"ref","app"} for row in rows)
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
            if direct:
                assert share.preapproved and share.request is None
                print("Local enable consent, one-app binding without second dialog OK",flush=True)
            assert send("tools/call",13,name="find_app",arguments=dict(query="test"))["result"]["isError"]
            if not control:
                assert send("tools/call",4,name="computer",arguments={"actions":[]})["result"]["isError"]
            print("MCP handshake, PID scope and permission checks passed",flush=True)
            result=send("tools/call",5,name="computer",arguments={})["result"]
            assert not result.get("isError"),str(result.get("content"))[:260]
            assert any(part.get("type")=="image" for part in result["content"]),str(result)[:270]
            print("Selected test app image returned",flush=True)
            if control:
                text = " ".join(part.get("text","") for part in result["content"])
                assert "WBSM disposable test" in text and "[0] Edit" in text and "Current view 1" in text
                result=send("tools/call",6,name="computer",arguments=dict(view=1,actions=[{"set":{"row":0,"value":"WBSM测试"}}]))["result"]
                assert not result.get("isError"), str(result)[:200]
                wait_until(lambda: (folder / "confirmed").exists())
                print("Confirmed interaction in disposable text box",flush=True)
            proxy.stdin.close()
            wait_until(lambda: share.state=="ended")
            assert not share.valid() and share.stop.is_set()
            print("SSH client disconnect ended the share",flush=True)
        finally:
            share.close()
            if proxy and proxy.poll() is None:
                proxy.terminate()
                proxy.wait(4)
            wait_until(lambda: share.state=="ended")


if __name__=="__main__":
    if sys.argv[1] == "--target":
        test_window(Path(sys.argv[2]), bool(int(sys.argv[3])))
    else:
        with tempfile.TemporaryDirectory(dir="build") as temp:
            run(Path(temp).resolve(),Path(sys.argv[1]).resolve(),control='--interact' in sys.argv,
                direct='--direct' in sys.argv)
