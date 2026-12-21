import json
import os
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch,Mock
import disk_automation as auto
import disk_space as ds
import runtime_guard
import main


@unittest.skipUnless(os.name=="nt","Windows only")
class Cleanup(unittest.TestCase):
    original_catalog = staticmethod(ds.catalog)

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.base=self.root/"instance"
        self.base.mkdir()
        self.cache=self.root/"cache"
        self.cache.mkdir()
        self.drive=self.cache.drive
        self.old=self.cache/"old.tmp"
        self.old.write_bytes(b"a"*10000)
        self.fixed=time.time()+40*86400
        self.running=set()
        self.rules=[ds.Rule("Temp",self.cache)]
        for p in (patch.object(ds,"catalog",lambda:iter(self.rules)),
                  patch.object(ds,"running",lambda:self.running),
                  patch.object(ds,"protected",lambda core:(self.cache/"work",)),
                  patch.multiple(main,CONFIG_PATH=self.base/"tasks.json",HISTORY_PATH=self.base/"history.json"),
                  patch.dict(os.environ,LOCALAPPDATA=str(self.root)),
                  patch.object(ds.time,"time",return_value=self.fixed)):
            p.start()
            self.addCleanup(p.stop)
        self.policy=auto.defaults(self.drive)
        self.item=dict(id=1,name="clean",script_type="disk_cleanup",path="(wbsm:disk-cleanup)",
                       schedule_enabled=True,schedule_type="daily",cleanup_policy=self.policy)
        self.save()

    def save(self):
        self.item["cleanup_seal"]=auto.seal(main,self.item,True)
        self.assertTrue(main.save_config([main.config_item_to_save(self.item)]))
        self.assertTrue(auto.approved(main,main.load_cli_task_items()[0]))

    def clean(self,trigger="schedule"):
        return auto.run(main,self.item,trigger,threading.Event())

    def test_category_retention_busy_and_task_protection(self):
        for name in ["work/test.tmp","keep.txt","_MEI123/file.tmp","wbsm-update.tmp"]:
            p=self.cache/name
            p.parent.mkdir(exist_ok=True)
            p.touch()
        self.policy.update(days=90)
        self.save()
        self.assertEqual(self.clean()["state"],"empty")
        self.policy.update(days=7)
        self.save()
        self.rules[:]=[ds.Rule("Temp",self.cache,busy=("x.exe",))]
        self.running.add("x.exe")
        self.assertEqual(self.clean()["state"],"empty")
        self.running.clear()
        r=self.clean()
        self.assertEqual(r["deleted"],1)
        self.assertEqual(r["breakdown"],{"Temp":10000})
        self.assertFalse(self.old.exists())
        self.assertEqual(r["net"],r["freeAfter"]-r["freeBefore"])
        self.assertEqual(len(list(self.cache.rglob("*.tmp"))),3)
        exported=ds.query(main,"api:"+"1"*64,"get_disk_cleanup_history",{"id":r["id"]})
        self.assertEqual(exported["plans"],[])
        self.assertEqual(exported["automatic"][0]["logical"],10000)
        self.assertNotIn(str(self.cache),json.dumps(exported))

    def test_unauthorized_config_and_cancellation(self):
        self.policy.update(categories=["logs"])
        self.assertRaises(ValueError,self.clean)
        self.policy.update(categories=["temp"])
        self.save()
        self.item["schedule_time"]="12:00"
        self.assertFalse(auto.approved(main,self.item))
        self.save()
        stop=threading.Event()
        stop.set()
        self.assertRaises(ValueError,auto.run,main,self.item,"schedule",stop)
        self.assertTrue(self.old.exists())

    def test_monitor_threshold_cooldown(self):
        self.policy.update(only_low=True,low=1,alert=1,monitor=True)
        self.save()
        with patch.object(auto.shutil,"disk_usage",return_value=type(auto.shutil.disk_usage(self.cache))(10*auto.GIB,0,9*auto.GIB)):
            self.assertEqual(self.clean()["state"],"skipped")
        self.assertTrue(self.old.exists())
        self.policy.update(low=999999)
        self.save()
        self.assertEqual(self.clean("low_space")["deleted"],1)
        self.old.touch()
        self.assertEqual(self.clean("low_space")["reasons"],{"cooldown":1})
        self.assertTrue(self.old.exists())

    def test_cancel_paused_and_alarm_dedup(self):
        self.policy.update(low=999999,alert=999999,monitor=True)
        self.save()
        app=Mock(items=[self.item],_maintenance_active=False,_schedule_paused=True,
                 _task_closing=False,_disk_alerts={},_notification_config={})
        app._task_text=lambda zh,en:en
        with patch.object(auto,"start") as launch:
            auto.watch(app,main)
            launch.assert_not_called()
            app._schedule_paused=False
            auto.watch(app,main)
            auto.watch(app,main)
            app._append_disk_cleanup_log.assert_called_once()
            self.assertEqual(ds.history(main)[0]["state"],"alert")

    def test_unclassified_and_unsubmitted_reports_stay_out_of_automation(self):
        with patch.object(ds, "catalog", self.__class__.original_catalog):
            queue = next(r for r in ds.catalog() if r.name=="WER queue")
            self.assertEqual(queue.group, "info")
        self.assertIsNone(auto.category(ds.Rule("Unknown", self.cache, "optional")))

    def test_other_instance_busy_does_not_consume_cooldown(self):
        results = []
        with ds.drive_guard(self.drive):
            other = threading.Thread(target=lambda: results.append(self.clean("low_space")))
            other.start()
            other.join()
        self.assertEqual(results[0]["state"], "skipped")
        self.assertEqual(results[0]["reasons"], {"drive_busy":1})
        self.assertTrue(auto.due(self.drive,24))
        self.assertTrue(self.old.exists())

    def test_drive_exclusion(self):
        errors=[]
        def check():
            try:
                with ds.drive_guard(self.drive):
                    errors.append("unexpected")
            except BlockingIOError:
                errors.append("blocked")
        with ds.drive_guard(self.drive):
            other=threading.Thread(target=check)
            other.start()
            other.join()
        self.assertEqual(errors,["blocked"])

    def test_closed_logs_only(self):
        log=self.base/"logs"
        log.mkdir()
        names=[f"worker_{1000000000000000000+i}.log" for i in range(3)]
        for name in names:
            (log/name).touch()
        main.save_history({9:[dict(log_file=names[0],status="failed",stop_time=3),
                              dict(log_file=names[1],status="running")]})
        self.policy.update(categories=["logs"])
        self.save()
        self.assertEqual(self.clean()["deleted"],1)
        self.assertEqual(sorted(p.name for p in log.iterdir()),names[1:])

    def test_stale_owner_exact_files(self):
        root=self.cache/"_MEI123"
        root.mkdir()
        tracked=root/"LICENSE"
        tracked.touch()
        other=root/"other.dll"
        other.touch()
        recorded={"LICENSE":runtime_guard.identity(tracked.stat())}
        self.policy.update(categories=["runtime"])
        self.save()
        with patch.object(runtime_guard,"stale",return_value=[(root,recorded)]):
            self.assertEqual(self.clean()["deleted"],1)
            self.assertTrue(other.exists())
        with patch.object(runtime_guard.tempfile,"gettempdir",return_value=str(self.cache)):
            (root/runtime_guard.MARKER).write_text('["tampered","bad"]')
            self.assertFalse(list(runtime_guard.stale(self.base,7)))

    def test_actual_editor_and_scheduled_trigger(self):
        root=tk.Tk()
        root.withdraw()
        try:
            app=object.__new__(main.BatchManagerApp)
            app.root=root
            app._lang=main.LANGUAGES["zh-CN"]
            app.status_var=Mock()
            app._refresh_paused=True
            app._schedule_paused=app._maintenance_active=False
            app._sync_tree=app._append_disk_cleanup_log=Mock()
            app._next_id=3
            app.items=[]
            app._schedule_last_run={}
            app._execution_history={}
            def edit():
                d=next(w for w in root.winfo_children() if isinstance(w,main.AddEditDialog))
                panel=d.cleanup_editor
                self.assertEqual(panel.categories(),list(auto.RECOMMENDED))
                panel.mode.current(0)
                panel.preset()
                self.assertEqual(panel.categories(),list(auto.SAFE))
                d.var_schedule_type.set(d._lang["schedule_type_once"])
                d._do_on_ok()
            root.after(100,edit)
            watchdog = root.after(5000,lambda:[w.destroy() for w in root.winfo_children()])
            with patch("disk_ui.messagebox.askyesno",return_value=True):
                app._do_add_manual(cleanup_drive=self.drive)
                root.after_cancel(watchdog)
            app._load_config()
            item=app.items[0]
            self.assertTrue(auto.approved(main,item))
            self.assertEqual(item["id"],3)
            app._execute_schedule_action(item,"start","启动","once")
            deadline=time.monotonic()+6
            while app._disk_jobs:
                root.update()
                time.sleep(.01)
                self.assertLess(time.monotonic(),deadline)
            self.assertFalse(self.old.exists())
            self.assertFalse(main.load_config()[0]["schedule_enabled"])
            self.assertTrue(auto.approved(main,main.load_cli_task_items()[0]))
            self.assertEqual(main.load_history()[3][0]["status"],"success")
        finally:
            root.update_idletasks()
            root.destroy()
