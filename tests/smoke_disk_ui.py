"""Run manually on Windows. Writes only to an isolated test directory."""
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main
import disk_space as ds


def wait(panel):
    deadline=time.monotonic()+15
    while panel.busy:
        assert time.monotonic()<deadline
        panel.win.update()
        time.sleep(.02)
    panel.win.update()


def check(folder):
    root=tk.Tk()
    root.withdraw()
    errors=[]
    root.report_callback_exception=lambda *args:errors.append(args)
    app=main.BatchManagerApp.__new__(main.BatchManagerApp)
    app.root=root
    app._current_language="zh-CN"
    logs=[]
    app._append_disk_cleanup_log=logs.append
    cache=folder/"dummy"
    cache.mkdir()
    test=cache/"a.tmp"
    test.write_bytes(b"x"*1000000)
    with patch.object(main,"CONFIG_PATH",folder/"test.json"),patch.object(ds,"catalog",lambda:[ds.Rule("Temp",cache,days=0)]),patch.object(ds,"protected",return_value=()),patch("disk_ui.messagebox.askyesno",return_value=True):
        panel=app._on_scan_caches()
        wait(panel)
        if folder.drive!=panel.drive.get():
            panel.drive.set(folder.drive)
            panel.scan()
            wait(panel)
        panel.recommend()
        panel.clean()
        wait(panel)
        assert not test.exists(),(logs,errors,panel.status.get())
        test.write_bytes(b"abc")
        plan=ds.query(main,"api:"+"a"*64,"preview_disk_cleanup",{"drive":folder.drive})
        ds.query(main,plan["actor"],"request_disk_cleanup",{"id":plan["id"]})
        panel.book.select(5)
        root.update()
        panel.tables[5].selection_set(panel.tables[5].get_children())
        panel.approve()
        wait(panel)
        assert not test.exists() and not errors,(logs,errors)
        assert len(logs)==2
        print(logs)
        panel.close()
    root.destroy()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as folder:
        check(Path(folder))
