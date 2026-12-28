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
import program_update
import runtime_guard
import main


@unittest.skipUnless(os.name=="nt","Windows only")
class Cleanup(unittest.TestCase):
    original_catalog = staticmethod(ds.catalog)
    original_protected = staticmethod(ds.protected)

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
        # Never change host power settings, even on an elevated test runner.
        power=patch.object(ds,"hibernation_status",return_value={"state":"absent","bytes":0})
        self.power=power.start()
        self.addCleanup(power.stop)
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

    def update_backups(self):
        exe = self.base/"wbsm.exe"
        exe.write_bytes(b"MZcurrent")
        mock = patch.object(program_update,"installed_executable",return_value=exe)
        mock.start()
        self.addCleanup(mock.stop)
        backups = []
        for i in range(3):
            path = self.base/f".wbsm-update-ab_cd00{i}.exe.bak"
            path.write_bytes(b"MZold")
            os.utime(path,(1700000000+i,)*2)
            backups.append(path)
        return backups

    def test_update_handoff_beats_clock_and_protects_unrelated_files(self):
        previous,old,newer_date = self.update_backups()
        staged = previous.with_suffix("")
        program_update.write_running_tasks(staged,[{"id":42}])
        snapshot = program_update.task_snapshot_path(staged)
        other = self.root/old.name
        keep = [other,self.base/"config.json.bak",self.base/".wbsm-update-invalid.exe.bak",
                self.base/".wbsm-update-12345678.exe",self.base/".wbsm-update-12345678.tasks.json",
                self.base/".wbsm-update-12345678.exe.bak",self.base/".wbsm-update-87654321.exe.bak"]
        for file in keep:
            file.write_bytes(b"MZother")
        keep[-1].write_bytes(b"not executable")
        with patch.object(program_update,"rollback_backup",None), patch.dict(
                os.environ,WBSM_UPDATE_TASKS=str(snapshot)):
            self.assertNotIn(previous,ds.obsolete_update_backups(lambda:False))
            self.assertEqual(program_update.read_running_tasks(self.base/"wbsm.exe"),[{"id":42}])
            ds.prune_update_backups()
            self.assertTrue(all(p.exists() for p in [previous,*keep]))
            self.assertFalse(old.exists() or newer_date.exists())
            ds.prune_update_backups()
            self.assertTrue(previous.exists())

    def test_locked_update_backup_retries_on_schedule(self):
        locked,old,newest = self.update_backups()
        self.policy.update(categories=["runtime"])
        self.save()
        with locked.open("rb"):
            ds.prune_update_backups()
            self.assertTrue(locked.exists() and newest.exists())
            self.assertFalse(old.exists())
        result = self.clean()
        self.assertEqual(result["byCategory"]["updateBackups"],{"files":1,"bytes":5})
        self.assertEqual(result["state"],"completed")
        self.assertFalse(locked.exists())
        self.assertTrue(newest.exists())
        self.assertEqual(self.clean()["state"],"empty")

    def test_update_backup_scope_and_fresh_inventory(self):
        first,second,newest = self.update_backups()
        self.policy.update(categories=["logs"])
        self.save()
        self.assertEqual(self.clean()["state"],"empty")
        self.assertFalse(ds.obsolete_update_backups(lambda:True))
        policy = auto.defaults(self.drive)
        policy.update(categories=["runtime"])
        data,files = ds.scan(main,self.drive,ds.Walk(),policy=policy)
        self.assertEqual(set(files),{str(first),str(second)})
        plan = ds.preview(main,"automatic",self.drive,files,data["rows"])
        newest.unlink()
        first.write_bytes(b"MZchanged")
        os.utime(first,(1700000000,)*2)  # Changed size, still older than second.
        result = ds._execute(main,plan,ds.Walk(),policy,lambda:True)
        self.assertEqual(result["deleted"],0)
        self.assertTrue(first.exists() and second.exists())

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

    def test_local_one_click_matches_existing_schedules(self):
        first,second,newest = self.update_backups()
        root = tk.Tk()
        root.withdraw()
        try:
            app = object.__new__(main.BatchManagerApp)
            app.root = root
            app._lang = main.LANGUAGES["zh-CN"]
            app._current_language = "zh-CN"
            app.btn_disk_cleanup = Mock()
            app._maintenance_active = False
            app._set_execution_status = app._append_disk_cleanup_log = Mock()
            cached = self.cache/"stale.cache"
            cached.write_bytes(b"abc")
            (self.cache/"keep.docx").touch()
            with patch("tkinter.messagebox.askyesno",side_effect=AssertionError("unexpected prompt")), \
                    patch("tkinter.messagebox.showinfo") as show, \
                    patch("tkinter.messagebox.showerror") as error, \
                    patch.object(auto,"one_click",return_value=auto.one_click(self.drive)), \
                    patch.object(ds,"drive_guard",wraps=ds.drive_guard) as guard:
                app._on_disk_cleanup()
                deadline = time.monotonic()+8
                while app._disk_jobs:
                    root.update()
                    time.sleep(.01)
                    self.assertLess(time.monotonic(),deadline)
                guard.assert_called_once_with("C:")
                error.assert_not_called()
                show.assert_not_called()
                self.assertEqual(10013,ds.history(main)[0]["logical"])
                self.assertTrue(newest.exists())
                self.assertFalse(first.exists() or second.exists())
                self.assertIn("WBSM 旧升级备份",app._append_disk_cleanup_log.call_args.args[0])
                self.assertIn("剩余", app._append_disk_cleanup_log.call_args.args[0])
            self.assertFalse(cached.exists())
            self.assertFalse(self.old.exists())
            self.assertTrue((self.cache/"keep.docx").exists())
            cached.write_bytes(b"abc")
            self.assertEqual(self.clean()["logical"],3)
        finally:
            root.destroy()

    def test_wps_backups_only_and_application_busy(self):
        self.rules[:] = [ds.Rule("WPS backups",self.cache,"optional",30,ds.WPS_PROCESSES)]
        backups = ["archive.BAK","notes/recovery.wbk","office/BACKUP/old/recover.docx"]
        others = ["backup-copy/a.docx","work/protected.wbk","notes.bak.pdf"]
        for name in backups+others:
            f=self.cache/name
            f.parent.mkdir(exist_ok=True,parents=True)
            f.write_bytes(b"sample")
        self.policy.update(categories=["wps"])
        self.save()
        self.running.add("wps.exe")
        self.assertEqual(self.clean()["state"],"empty")
        self.running.clear()
        self.policy.update(days=90)
        self.save()
        self.assertEqual(self.clean()["state"],"empty")
        self.policy.update(days=7)
        self.save()
        self.assertEqual(self.clean()["breakdown"],{"WPS backups":18})
        self.assertTrue(all(not (self.cache/n).exists() for n in backups))
        self.assertTrue(all((self.cache/n).exists() for n in others))

    def test_hibernation_without_files_and_redacted_results(self):
        self.rules.clear()
        self.policy.update(categories=["hibernate"])
        self.save()
        self.power.return_value={"state":"disabled","bytes":1234}
        with patch.dict(os.environ,SystemRoot=str(self.root)):
            r=self.clean()
        self.power.assert_called_once_with(self.drive,apply=True)
        self.assertEqual(r["state"],"completed")
        self.assertEqual(r["logical"],0)
        self.assertEqual(r["hibernation"]["bytes"],1234)
        history=ds.query(main,"api:"+"0"*64,"get_disk_cleanup_history",{"id":r["id"]})
        self.assertEqual(history["automatic"][0]["hibernation"],r["hibernation"])

    def test_no_silent_system_action_from_old_policy_or_other_drive(self):
        self.clean()
        self.power.assert_not_called()
        with patch.dict(os.environ,SystemRoot="Y:\\Windows" if self.drive!="Y:" else "Z:\\Windows"):
            self.assertNotIn("hibernate",auto.one_click(self.drive)["categories"])
            self.policy.update(categories=["hibernate"])
            self.save()
            self.clean()
        self.power.assert_not_called()

    def test_permission_failure_and_cancel(self):
        self.policy.update(categories=["hibernate","temp"])
        self.save()
        self.power.return_value={"state":"admin_required","bytes":0}
        with patch.dict(os.environ,SystemRoot=str(self.root)):
            r=self.clean()
            self.assertEqual(r["state"],"partial")
            self.assertEqual(r["deleted"],1)
            self.assertEqual(r["hibernation"]["state"],"admin_required")
            self.power.reset_mock()
            stop=threading.Event()
            stop.set()
            r=auto.clean_files(main,self.item,"manual",self.policy,stop,lambda:False)
            self.assertEqual(r["state"],"cancelled")
            self.power.assert_not_called()

    def test_no_broader_remote_deletion(self):
        (self.cache/"app.cache").touch()
        data,files=ds.scan(main,self.drive,ds.Walk(),("safe",))
        self.assertEqual(list(files),[str(self.old)])

    def test_extended_cache_rules_and_second_service_check(self):
        cabs=["CbsPersist_20261112004523.cab","CBS.log","user.cab","keep.zip"]
        for name in cabs:
            (self.cache/name).write_bytes(b"abc")
        self.rules[:]=[ds.Rule("CBS archives",self.cache,"extended",30,services=("abc",))]
        with patch.object(ds,"services_busy",return_value=True):
            self.assertEqual(self.clean()["state"],"empty")
        with patch.object(ds,"services_busy",side_effect=[False,False,True]):
            self.assertEqual(self.clean()["reasons"],{"app_running":1})
        with patch.object(ds,"services_busy",return_value=False):
            self.assertEqual(self.clean()["logical"],3)
        self.assertFalse((self.cache/cabs[0]).exists())
        self.assertTrue(all((self.cache/name).exists() for name in cabs[1:]))

    def test_shared_temp_root_keeps_explicit_workdir(self):
        local = self.root/"Temp"
        worker = local/"used"
        holder = Mock(info={"cwd":str(local),"exe":str(local/"other.exe")})
        child = Mock(info={"cwd":str(worker),"exe":None})
        core=Mock(CONFIG_PATH=self.base/"tasks.json")
        core.load_cli_task_items.return_value=[]
        with patch.object(ds.psutil,"process_iter",return_value=[holder,child]):
            self.assertNotIn(local,self.original_protected(core))
            self.assertIn(worker,self.original_protected(core))
            core.is_builtin_task.return_value=core._is_http_task_item.return_value=False
            core.load_cli_task_items.return_value=[{}]
            core.resolve_script_file_path.return_value=None
            core.effective_work_dir.return_value=local
            self.assertIn(local,self.original_protected(core))

    def test_quick_cache_root_coverage(self):
        with patch.dict(os.environ,ProgramFiles=str(self.root/"programs"),ProgramData=str(self.root/"data")):
            rules=list(ds.extended_rules(self.root,self.root/"windows"))
        paths={(r.name,r.path) for r in rules}
        self.assertIn(("NVIDIA debug",self.root/"programs/NVIDIA Corporation"),paths)
        for root in (self.root,self.root/"data"):
            self.assertIn(("WER temp",root/"Microsoft/Windows/WER/Temp"),paths)
        self.assertIn(("Internet cache",self.root/"Microsoft/Windows/INetCache/Low/IE"),paths)

    def test_volume_filter_and_nested_busy_cache(self):
        volume=self.root/"volume"
        target=volume/"Tool"/"Temp"
        target.mkdir(parents=True)
        sample=target/"7A951293.tmp"
        sample.write_bytes(b"disposable")
        protected=["Downloads/Temp/963521ae.tmp","Tool/Temp/notes.tmp","other/45322781.tmp",
                   "Job/Temp/45612345.tmp","_MEI987/Temp/ABCDEF12.tmp","Busy/Temp/00000000.tmp"]
        for name in protected:
            p=volume/name
            p.parent.mkdir(exist_ok=True,parents=True)
            p.touch()
        self.rules[:]=[ds.Rule("Volume temp",volume,"extended",14,report="temp"),
                       ds.Rule("Temp",volume/"Busy","extended",2,("busy.exe",))]
        self.running.add("busy.exe")
        with patch.object(ds,"protected",return_value=(volume/"Job",)):
            self.assertEqual(ds.scan(main,self.drive,ds.Walk())[1],{})
            result=self.clean()
        self.assertFalse(sample.exists())
        self.assertTrue(all((volume/n).exists() for n in protected))
        self.assertEqual(result["byCategory"],{"temp":{"files":1,"bytes":10}})

    def test_parallel_nested_roots_and_exclusions(self):
        sub=self.cache/"GPUCache"
        sub.mkdir()
        (sub/"cache.tmp").write_bytes(b"gpu")
        (sub/"cookies.tmp").touch()
        (sub/"db.sqlite").touch()
        (sub/"keep.pdf").touch()
        import cleanup_rules
        app=ds.Rule("Electron",sub,"extended",7,exclude=cleanup_rules.KEEP)
        self.rules.extend([self.rules[0],app,app])
        r=self.clean()
        self.assertEqual(r["deleted"],2)
        self.assertEqual(r["byCategory"],{"temp":{"files":1,"bytes":10000},"apps":{"files":1,"bytes":3}})
        self.assertEqual(sorted(p.name for p in sub.iterdir()),["cookies.tmp","db.sqlite","keep.pdf"])
        self.assertEqual(r["logical"],sum(row["bytes"] for row in r["byCategory"].values()))

    def test_minimum_age_and_recheck_new_workdir(self):
        self.rules.append(ds.Rule("DISM archives",self.root/"logs","extended",30,patterns=("dism.log.bak",)))
        (self.root/"logs").mkdir()
        (self.root/"logs"/"dism.log.bak").touch()
        (self.root/"logs"/"dism.log").touch()
        p=auto.one_click(self.drive)
        with patch.object(ds.time,"time",return_value=self.old.stat().st_mtime+3*86400):
            self.assertEqual(ds.scan(main,self.drive,ds.Walk(),policy=p)[0]["eligible"],10000)
            self.assertEqual(ds.scan(main,self.drive,ds.Walk(),policy=dict(p,days=7))[0]["eligible"],0)
        with patch.object(ds,"protected",side_effect=[(),(),(self.cache,)]):
            r=self.clean()
        self.assertEqual(r["deleted"],1)
        self.assertEqual(r["breakdown"],{"DISM archives":0})
        self.assertTrue(self.old.exists())
        self.assertTrue((self.root/"logs"/"dism.log").exists())

    def test_quick_worker_failure_is_silent(self):
        app=Mock(_maintenance_active=False,_task_closing=False,_update_busy=False,_disk_jobs={})
        app._task_text=lambda zh,en:zh
        with patch.object(ds,"drive_guard",side_effect=ds.DriveBusy("busy")), \
             patch("tkinter.messagebox._show",side_effect=AssertionError("unexpected dialog")):
            auto.quick(app,main)
            deadline=time.monotonic()+3
            while app._disk_jobs:
                self.assertLess(time.monotonic(),deadline)
                time.sleep(.02)
                app.root.after.call_args.args[1]()
        app._append_disk_cleanup_log.assert_called_once()
        self.assertTrue(self.old.exists())

    def test_bundled_cache_patterns_and_recheck(self):
        import cleanup_rules
        from build_cache_catalog import collect
        self.assertGreater(len(cleanup_rules.PATHS),350)
        self.assertEqual(collect("[bad]\nWarning=stop\nFileKey1=%AppData%\\A\\Cache|*|RECURSE\n"
                                 "[good]\nFileKey1=%AppData%\\B\\GPUCache|*|RECURSE\n"
                                 "FileKey2=%AppData%\\B\\Service Worker\\Cache|*|RECURSE\n"
                                 "FileKey3=%AppData%\\..\\Cache|*|RECURSE\n"
                                 "[excluded]\nExcludeKey1=FILE\nFileKey1=%AppData%\\C\\Cache|*|RECURSE\n"),
                         ["APPDATA/B/GPUCache"])
        profile=self.root/"Chromium/User Data/Profile 3"
        gpu=profile/"GPUCache"
        gpu.mkdir(parents=True)
        sample=gpu/"data_2"
        sample.write_bytes(b"test")
        keep=["OfflineCache/data_1","Service Worker/CacheStorage/data_1","GPUCache/Cookies",
              "GPUCache/accounts.sqlite","GPUCache/screenshot.png","GPUCache/readme.txt"]
        for name in keep:
            p=profile/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.touch()
        with patch.dict(os.environ,APPDATA=str(self.root)):
            self.rules[:]=list(cleanup_rules.winapp2_rules(ds.Rule))
        self.assertIn(gpu,[r.path for r in self.rules])
        self.policy.update(auto.one_click(self.drive))
        self.save()
        self.running.add("chrome.exe")
        self.assertEqual(self.clean()["deleted"],0)
        self.running.clear()
        with patch.object(ds,"running",side_effect=[set(),set(),set(),{"chrome.exe"},{"chrome.exe"}]):
            self.assertEqual(self.clean()["deleted"],0)
        with patch.object(ds.time,"time",return_value=sample.stat().st_mtime+1):
            self.assertEqual(self.clean()["logical"],4)
        self.assertFalse(sample.exists())
        self.assertTrue(all((profile/f).exists() for f in keep))

    def test_fast_cache_retention_does_not_apply_to_backups(self):
        browser=self.root/"browser"
        browser.mkdir()
        data=browser/"data_0"
        data.write_bytes(b"x")
        backup=self.root/"office"
        backup.mkdir()
        (backup/"backup.bak").touch()
        self.rules.extend([ds.Rule("Edge",browser,busy=("msedge.exe",)),
                           ds.Rule("WPS backups",backup,"optional",30,ds.WPS_PROCESSES)])
        with patch.object(ds.time,"time",return_value=time.time()-40*86400+2):
            p=auto.one_click(self.drive)
            self.assertEqual(ds.scan(main,self.drive,ds.Walk(),policy=p)[0]["eligible"],1)
            self.assertFalse(ds.scan(main,self.drive,ds.Walk(),policy=dict(p,days=7))[1])
            self.running.add("msedge.exe")
            self.assertFalse(ds.scan(main,self.drive,ds.Walk(),policy=p)[1])

    def test_machine_cache_extension_on_volume(self):
        import cleanup_rules
        self.assertTrue(cleanup_rules.volume_candidate(self.root/"cache/ffccddee.cache"))
        for filepath in ("notes/ffccddee.cache","tmp/user.cache","tmp/study.tmp","cache/ffccddee.docx"):
            self.assertFalse(cleanup_rules.volume_candidate(self.root/filepath))

    def test_interval_dispatch_only_cleans_fixture_once(self):
        from datetime import datetime
        import schedule_runtime
        now = datetime.now().replace(microsecond=0)
        self.item.update(schedule_type="interval", schedule_interval=7,
                         schedule_options=dict(unit="days", anchor=str(now), catch_up=True))
        self.save()
        root = tk.Tk()
        root.withdraw()
        try:
            app = object.__new__(main.BatchManagerApp)
            app.root = root
            app.items = [self.item]
            app._schedule_paused = app._maintenance_active = False
            app._sync_tree = app._append_disk_cleanup_log = app._set_execution_status = Mock()
            app._schedule_last_run = {}
            app._execution_history = {}
            app._lang = main.LANGUAGES["zh-CN"]
            schedule_runtime.tick(app, main, self.item, now)
            deadline = time.monotonic() + 6
            while app._disk_jobs:
                root.update()
                time.sleep(.01)
                self.assertLess(time.monotonic(), deadline)
            self.assertFalse(self.old.exists())
            self.assertFalse(app._plan_cursors[1].active)
            app._plan_cursors.clear()
            schedule_runtime.tick(app, main, self.item, now)
            self.assertEqual(len(app._execution_history[1]), 1)
            self.assertTrue(auto.approved(main, self.item))
        finally:
            root.update_idletasks()
            root.destroy()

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
                d.var_task_type.set(d._lang["task_type_disk_cleanup"])
                d._on_task_type_changed()
                d.var_schedule_enabled.set(True)
                panel=d.cleanup_editor
                panel.fields["drive"].set(self.drive)
                self.assertFalse(hasattr(panel,"mode"))
                self.assertEqual(panel.policy(),auto.one_click(self.drive))
                d.var_schedule_type.set(d._lang["schedule_type_once"])
                d._do_on_ok()
            root.after(100,edit)
            watchdog = root.after(5000,lambda:[w.destroy() for w in root.winfo_children()])
            with patch("disk_ui.messagebox.askyesno",side_effect=AssertionError("unexpected prompt")):
                app._do_add_manual()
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
