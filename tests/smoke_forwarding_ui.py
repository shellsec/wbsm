"""Real Tk forwarding controls with an isolated configuration callback."""
from pathlib import Path
import sys
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import remote_access as ra


def children(root):
    for child in root.winfo_children():
        yield child
        yield from children(child)


def button(prefix):
    return next(w for w in children(root) if isinstance(w,(ttk.Button,ttk.Radiobutton)) and w.cget("text").startswith(prefix))


def wait():
    for _ in range(35):
        root.update()
        time.sleep(.015)


if __name__=="__main__":
    root=tk.Tk()
    root.withdraw()
    errors=[]
    root.report_callback_exception=lambda *args:errors.append(args)
    info=dict(enabled=True,host="test",account="wbsm-test",ports=[22],addresses=["127.0.0.1"])
    with patch.object(ra,"_load_connection_info",return_value=info),patch.object(ra,"_service_status",return_value="Running"), \
         patch.object(ra,"_detect_tailscale",return_value={"status":"missing"}),patch.object(ra.messagebox,"askyesno",return_value=True), \
         patch.object(ra,"_configure",return_value=dict(info,forwarding={"mode":"api","ports":[9876],"share":True})) as apply:
        ra.show_remote_access(root,get_task_api=lambda:{"status":"stopped"},get_api_port=lambda:9876)
        wait()
        button("SSH 转发").invoke()
        wait()
        button("仅 API / MCP · TCP 9876").invoke()
        button("保存并生效").invoke()
        wait()
        assert apply.call_args.args[0]==dict(action="forwarding",account="wbsm-test",mode="api",ports=[9876],share=True)
        assert "API" in button("SSH 转发").cget("text")
        assert not errors,errors
        print("Tk OK")
    root.destroy()
