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
import ops_ui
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
            panels=[fn(app,main) for fn in (ops_ui.keys,ops_ui.versions,ops_ui.handoffs,ops_ui.artifacts,ops_ui.nodes)]
            for panel in panels:
                panel.win.withdraw()
            wait(root,lambda:not any(p.busy for p in panels))
            assert not errors, errors
            print("Tk approval selection, signed rejection note, legacy history and filter OK")
    finally:
        root.destroy()


def desktop(folder):
    with patch.multiple(main, CONFIG_PATH=folder/"tasks-ui.json", HISTORY_PATH=folder/"history-ui.json",
                        APP_CONFIG_PATH=folder/"app.json", API_CONFIG_PATH=folder/"api_config.json",
                        NOTIFICATION_CONFIG_PATH=folder/"notifications.json", LANGUAGE_CONFIG_PATH=folder/"language.json"), \
            patch.multiple(main.BatchManagerApp, _start_adopt_scan=lambda _:None,
                           _start_refresh_loop=lambda _:None, _start_schedule_check_loop=lambda _:None,
                           _raise_window=lambda _:None):
        app=main.BatchManagerApp(maintenance_cli=True)
        app.root.withdraw()
        try:
            app.root.update_idletasks()
            assert app.batch_menu.index("end")==4
            assert app.batch_menu.entrycget(0,"accelerator")=="F6"
            assert len(app._operations_menu_items)==2
            app.fleet_button.invoke()
            assert any(isinstance(w,tk.Toplevel) for w in app.root.winfo_children())
            print("Main window construction, toolbar, shortcuts and fleet launcher OK")
        finally:
            app.root.destroy()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
        desktop(Path(directory))
