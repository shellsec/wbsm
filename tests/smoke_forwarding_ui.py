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
    return next(w for w in children(root) if isinstance(w,(ttk.Button,ttk.Checkbutton)) and w.cget("text").startswith(prefix))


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
         patch.object(ra,"_detect_tailscale",return_value={"status":"missing"}),patch.object(ra.messagebox,"askyesno",side_effect=[False,True]), \
         patch.object(ra,"_configure",return_value=dict(info,forwarding={"mode":"api","ports":[9876],"share":True})) as apply:
        ra.show_remote_access(root,get_task_api=lambda:{"status":"stopped"})
        wait()
        toggle=button("启用 SSH 转发")
        toggle.invoke()
        assert not apply.called and not toggle.instate(["selected"])
        toggle.invoke()
        wait()
        assert apply.call_args.args[0]==dict(action="forwarding",account="wbsm-test",enabled=True)
        assert toggle.instate(["selected"])
        assert not errors,errors
        print("Tk OK")
    root.destroy()
