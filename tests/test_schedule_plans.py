import contextlib
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import main
import schedule_runtime as runtime
from schedule_engine import Plan
import WindowsBatchScriptManager_api_server as api


class Scheduling(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        p = patch.multiple(main, CONFIG_PATH=root/"tasks.json", HISTORY_PATH=root/"history.json")
        p.start()
        self.addCleanup(p.stop)
        self.now = datetime(2032, 1, 31, 9)
        self.item = dict(id=42, path="(wbsm:restart)", script_type="restart_wbsm", name="test",
                         schedule_enabled=True, schedule_type="interval", schedule_interval=7,
                         schedule_options=dict(anchor="2032-01-31 09:00:00", unit="days"))
        self.app = app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app.items = [self.item]
        app.root = Mock()
        app.status_var = Mock()
        app._lang = main.LANGUAGES["zh-CN"]
        app._schedule_last_run = {}
        app._execution_history = {}
        app._schedule_paused = app._maintenance_active = app._refresh_paused = False

    def test_intervals(self):
        for unit, delta in (("weeks", timedelta(weeks=7)), ("days", timedelta(days=7)),
                            ("hours", timedelta(hours=7)), ("minutes", timedelta(minutes=7)),
                            ("seconds", timedelta(seconds=7))):
            self.item["schedule_options"]["unit"] = unit
            times = Plan(dict(self.item, script_type="python"), self.now).preview(self.now)
            self.assertEqual(len(times), 5)
            self.assertEqual(times[0], str(self.now+delta))
        with self.assertRaises(ValueError):
            Plan(self.item, self.now)
        self.item["schedule_options"]["unit"] = "months"
        plan = Plan(dict(self.item, schedule_interval=1), self.now)
        self.assertEqual(plan.preview(self.now)[:2], ["2032-02-29 09:00:00", "2032-03-31 09:00:00"])
        self.assertEqual(plan.slot(datetime(2032,3,1),-1),datetime(2032,2,29,9))

    def test_cron(self):
        spec = dict(schedule_type="cron",schedule_options={"cron":"*/20 8,10 * * 1-5"})
        self.assertEqual(Plan(spec,self.now).preview(self.now)[0],"2032-02-02 08:00:00")
        spec["schedule_options"]["cron"]="0 12 * * 7"
        self.assertEqual(Plan(spec,self.now).preview(self.now)[0],"2032-02-01 12:00:00")
        for expr in ("* * *", "0 0 30 2 *", "*/0 * * * *", "60 * * * *","0 0 * * 8"):
            with self.assertRaises(ValueError):
                Plan(dict(spec, schedule_options=dict(cron=expr)),self.now)

    def test_persisted_catch_up_and_restart(self):
        self.item["schedule_options"]["catch_up"] = True
        for at in (self.now, self.now, self.now+timedelta(days=30)):
            self.app._plan_cursors = {}
            self.app._restart_pending = False
            runtime.tick(self.app,main,self.item,at)
        self.assertEqual(self.app.root.after_idle.call_count,2)
        self.assertEqual(self.app._plan_cursors[42].next,self.now+timedelta(days=35))

    def test_skip_missed(self):
        self.app._execute_schedule_action = Mock()
        runtime.tick(self.app,main,self.item,self.now-timedelta(seconds=1))
        self.app._plan_cursors = {}
        runtime.tick(self.app,main,self.item,self.now+timedelta(days=3))
        self.app._execute_schedule_action.assert_not_called()

    def test_busy_and_retries(self):
        self.item["schedule_options"].update(skip_running=False, retries=1, retry_delay=10)
        self.app._execute_schedule_action = Mock()
        self.item["_queued"] = True
        runtime.tick(self.app,main,self.item,self.now)
        self.item.pop("_queued")
        t = self.now+timedelta(seconds=20)
        runtime.tick(self.app,main,self.item,t)
        self.assertTrue(runtime.finish(self.app,self.item,False,t))
        runtime.tick(self.app,main,self.item,t+timedelta(seconds=9))
        self.app._execute_schedule_action.assert_called_once()
        runtime.tick(self.app,main,self.item,t+timedelta(seconds=10))
        self.assertEqual(self.app._execute_schedule_action.call_count,2)
        self.assertFalse(runtime.finish(self.app,self.item,False,t))

    def test_editor(self):
        root = tk.Tk()
        root.withdraw()
        try:
            for lang in ("zh-CN","en-US"):
                with patch.object(main,"load_language",return_value=lang),patch.object(main,"messagebox"):
                    d = main.AddEditDialog(root,"edit",self.item)
                    self.assertEqual(d._schedule_next_preview["text"].count("09:00:00"), 5)
                    d._do_on_ok()
                    self.assertEqual(d.result["schedule_options"]["unit"],"days")
                    self.assertEqual(d.result["schedule_type"],"interval")
        finally:
            root.update_idletasks()
            root.destroy()

    def test_mcp_to_cli(self):
        import disk_automation
        def invoke(*args):
            out,err = io.StringIO(),io.StringIO()
            with contextlib.redirect_stdout(out),contextlib.redirect_stderr(err):
                code=main.cli_main([*args,"--json"])
            return out.getvalue(),err.getvalue(),code
        with patch.object(api,"run_cli",invoke), patch.object(api,"task_approval_required",return_value=False), \
                patch.object(api,"_maintenance_auth_enabled",return_value=True):
            body = dict(schedule_type="cron",schedule_options={"cron":"0 9 * * 1-5"})
            text, failed = api.execute_mcp_tool("preview_schedule",body)
            self.assertFalse(failed,text)
            self.assertEqual(len(json.loads(text)["nextRuns"]),5)
            for kind in ("restart_wbsm","disk_cleanup"):
                task = dict(self.item,script_type=kind,path=main.BUILTIN_TASK_PATHS[kind])
                if kind == "disk_cleanup":
                    task.update(cleanup_policy=disk_automation.defaults(main.CONFIG_PATH.drive), schedule_remote=True)
                    task["cleanup_seal"] = disk_automation.seal(main,task,True)
                self.assertTrue(main.save_config([main.config_item_to_save(task)]))
                text, failed = api.execute_mcp_tool("set_task_schedule",dict(body,task_id=42))
                self.assertFalse(failed,text)
                saved = main.load_cli_task_items()[0]
                self.assertEqual(saved["schedule_type"],"cron")
                if kind == "disk_cleanup":
                    self.assertTrue(disk_automation.approved(main,saved))
                    saved.pop("schedule_remote")
                    saved["cleanup_seal"] = disk_automation.seal(main,saved,True)
                    self.assertTrue(main.save_config([saved]))
                    self.assertTrue(api.execute_mcp_tool("set_task_schedule",dict(task_id=42,schedule_enabled=False))[1])
            with patch.object(api,"task_approval_required",return_value=True):
                self.assertTrue(api.execute_mcp_tool("set_task_schedule",dict(body,task_id=42))[1])
