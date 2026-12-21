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


def check(folder):
    root=tk.Tk()
    root.withdraw()
    try:
        app=main.BatchManagerApp.__new__(main.BatchManagerApp)
        app.root=root
        app._current_language="zh-CN"
        app._disk_jobs={}
        logs=[]
        app._append_disk_cleanup_log=logs.append
        app._set_execution_status=lambda message: None
        cache=folder/"dummy"
        cache.mkdir()
        sample=cache/"a.tmp"
        sample.write_bytes(b"abc")
        assert not hasattr(app,"_on_scan_caches")
        with patch.object(main,"CONFIG_PATH",folder/"test.json"), \
             patch.object(ds,"catalog",lambda:[ds.Rule("Temp",cache,days=0)]), \
             patch.object(ds,"extra_rules",return_value=[]),patch.object(ds,"protected",return_value=()), \
             patch("disk_ui.messagebox.askyesnocancel",side_effect=[None,False,True]):
            def request():
                plan=ds.query(main,"api:"+"a"*64,"preview_disk_cleanup",{"drive":folder.drive})
                ds.query(main,plan["actor"],"request_disk_cleanup",{"id":plan["id"]})
            request()
            app._review_cleanup_requests()
            assert sample.exists() and len(ds.history(main,pending=True))==1
            app._review_cleanup_requests()
            assert sample.exists() and not ds.history(main,pending=True)
            request()
            app._review_cleanup_requests()
            deadline=time.monotonic()+10
            while app._disk_jobs:
                assert time.monotonic()<deadline
                root.update()
                time.sleep(.02)
            assert not sample.exists() and len(logs)==1,logs
            print("Remote cleanup cancel, reject, approval OK")
    finally:
        root.destroy()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as folder:
        check(Path(folder))
