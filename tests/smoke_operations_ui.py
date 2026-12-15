"""Exercise real Tk controls against temporary records without launching production tasks."""
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main
import run_center
import ai_operations as ops


def descendants(parent):
    for widget in parent.winfo_children():
        yield widget
        yield from descendants(widget)


def wait(root, condition):
    deadline = time.monotonic()+5
    while not condition():
        assert time.monotonic()<deadline
        root.update()
        time.sleep(.02)
    root.update()


def check(folder):
    root = tk.Tk()
    root.withdraw()
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)
    app = main.BatchManagerApp.__new__(main.BatchManagerApp)
    app.root = root
    app._current_language = "zh-CN"
    app.items = [{"id":1,"name":"测试任务","path":str(folder/"test.py")}]
    app._execution_history = {1:[{"start_time":123,"status":"failed","trigger":"manual"}]}
    Path(app.items[0]["path"]).write_text("print(42)")
    db = folder/"ai_operations.sqlite3"
    op,_ = ops.reserve_operation(db, actor="test", action="start", target="1",
                                 parameters=app.items[0], request_key="ui")
    ident = op["operationId"]
    ops.transition_operation(db,ident,actor="test",event="request_approval",expires_at=time.time()+90)
    try:
        with patch.object(main,"CONFIG_PATH",folder/"tasks.json"), patch.object(main,"load_api_config",return_value={}), patch.object(main,"load_cli_task_items",return_value=app.items):
            win = run_center.show(app,main,lambda:None)
            win.withdraw()
            table = next(w for w in descendants(win) if isinstance(w,ttk.Treeview))
            wait(root, lambda: len(table.get_children())==2)
            assert "SHA256" in next(w for w in descendants(win) if isinstance(w,tk.Text)).get("1.0","end")
            next(w for w in descendants(win) if isinstance(w,ttk.Button) and w.cget("text")=="查看审批").invoke()
            review = next(w for w in root.winfo_children() if isinstance(w,tk.Toplevel) and w!=win)
            review.withdraw()
            root.update()
            next(w for w in descendants(review) if isinstance(w,ttk.Entry)).insert(0,"local UI review")
            next(w for w in descendants(review) if isinstance(w,ttk.Button) and "Reject" in w.cget("text")).invoke()
            assert ops.read_operation(db,ident)["events"][-1]["note"]=="local UI review"
            combo = [w for w in descendants(win) if isinstance(w,ttk.Combobox)][2]
            combo.set("失败")
            combo.event_generate("<<ComboboxSelected>>")
            wait(root,lambda:len(table.get_children())==1)
            assert table.item(table.get_children()[0],"values")[3]=="失败"
            assert not errors, errors
            print("Tk approval selection, signed rejection note, legacy history and filter OK")
    finally:
        root.destroy()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
