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
    with patch.object(ra,"_saved_targets",return_value=[]) as saved,patch.object(ra,"_load_connection_info",return_value=info),patch.object(ra,"_service_status",return_value="Running"), \
         patch.object(ra,"_detect_tailscale",return_value={"status":"missing"}),patch.object(ra.messagebox,"askyesno",side_effect=[False,True,True]), \
         patch.object(ra,"_configure",return_value=dict(info,forwarding={"mode":"api","ports":[9876],"share":True})) as apply:
        ra.show_remote_access(root,get_task_api=lambda:{"status":"stopped"})
        wait()
        toggle=button("启用 SSH 转发")
        toggle.invoke()
        wait()
        entries=[w for w in children(root) if isinstance(w,ttk.Entry) and w.winfo_toplevel().title().startswith("SSH 转发授权")]
        assert entries[1].get()=="22"
        entries[0].insert(0,"localhost")
        button("保存并生效").invoke()
        assert not apply.called and not toggle.instate(["selected"])
        button("保存并生效").invoke()
        wait()
        assert apply.call_args.args[0]==dict(action="forwarding",account="wbsm-test",enabled=True,targets=["localhost:22"],previous=[])
        assert toggle.instate(["selected"])
        saved.return_value=["localhost:22"]
        button("管理授权").invoke()
        wait()
        view=next(w for w in children(root) if isinstance(w,ttk.Treeview) and w.winfo_toplevel().title().startswith("SSH 转发授权"))
        view.selection_set(view.get_children())
        wait()
        button("删除 / Remove").invoke()
        button("保存并生效").invoke()
        wait()
        assert apply.call_args.args[0]["targets"]==[] and not apply.call_args.args[0]["enabled"]
        assert not errors,errors
        print("Tk OK")
    root.destroy()
