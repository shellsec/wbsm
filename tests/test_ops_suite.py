import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

import main
import ops_store as data
import ops_fleet as fleet
import WindowsBatchScriptManager_api_server as api


class OpsSuite(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.cfg=self.root/"tasks.json"
        p=patch.multiple(main,CONFIG_PATH=self.cfg,HISTORY_PATH=self.root/"execution_history.json")
        p.start()
        self.addCleanup(p.stop)
        self.tasks=[{"id":1,"name":"task","path":"test.py"}]

    def test_version_restore_is_reversible(self):
        self.assertTrue(main.save_config(self.tasks))
        original=self.cfg.read_bytes()
        self.assertTrue(main.save_config(self.tasks))
        self.assertEqual(data.rows(self.root,"SELECT * FROM versions"),[])
        self.assertTrue(main.save_config([]))
        self.assertFalse(main.save_config(self.tasks,expected=original))
        self.assertEqual(data.revision(self.root,1),self.tasks)
        self.assertTrue(main.save_config(data.revision(self.root,1),expected=self.cfg.read_bytes()))
        self.assertEqual(data.revision(self.root,2),[])

    def test_versions_cannot_restore_damaged_body(self):
        main.save_config(self.tasks)
        main.save_config([])
        with data.store(self.root,True) as db:
            db.execute("UPDATE versions SET body=?",(b"[]",))
        with self.assertRaises(ValueError):
            data.revision(self.root,1)

    def test_key_isolation(self):
        with patch.object(api,"ROOT",self.root):
            key=data.issue(self.root,"test","request",[1],5)
            user=api._independent_key(key)
            self.assertFalse(api._route_allowed(user,"POST","/start"))
            self.assertTrue(api._route_allowed(user,"POST","/task-operations"))
            self.assertFalse(api._route_allowed(user,"POST","/program/update"))
            self.assertFalse(api._tool_allowed(user,"import_ssh_public_key"))
            token=api._principal.set(user)
            try:
                with self.assertRaises(api.HTTPException):
                    api._check_scope(2)
                self.assertEqual(api.task_operation_actor(),user["actor"])
            finally:
                api._principal.reset(token)
            data.revoke(self.root,user["actor"])
            self.assertIsNone(api._independent_key(key))
            self.assertNotIn(key.encode(),(self.root/"operations-store.sqlite3").read_bytes())

    def test_expired_key(self):
        with patch.object(api,"ROOT",self.root):
            key=data.issue(self.root,"test","read",[],1)
            with patch("time.time",return_value=time.time()+90000):
                self.assertIsNone(api._independent_key(key))

    def test_handoff_state_and_identity(self):
        data.issue(self.root,"test","request",[1],5)
        recipient=data.rows(self.root,"SELECT actor FROM credentials")[0]["actor"]
        obj=data.transfer(self.root,"local",dict(action="send",recipient=recipient,run_id="a"*32,note="review"))
        self.assertEqual(data.transfer(self.root,"wrong",{}),[])
        claim=dict(action="claim",id=obj["id"])
        with self.assertRaises(ValueError):
            data.transfer(self.root,"wrong",claim)
        self.assertEqual(data.transfer(self.root,recipient,claim)["state"],"claimed")
        with self.assertRaises(ValueError):
            data.transfer(self.root,recipient,claim)
        self.assertEqual(data.transfer(self.root,recipient,dict(claim,action="done"))["state"],"done")

    def history(self):
        log=self.root/"logs"/"example_123.log"
        log.parent.mkdir()
        log.write_text("ModuleNotFoundError: demo")
        main.save_history({1:[dict(run_id="a"*32,status="success",start_time=1,stop_time=2,snapshot={"type":"python"}),
                              dict(run_id="b"*32,status="failed",start_time=3,stop_time=4,log_file=log.name,
                                   snapshot={"type":"node"}),
                              dict(run_id="c"*32,status="running",start_time=5,log_file="active_22.log")]})
        return log

    def test_diagnose(self):
        self.history()
        result=data.diagnose(main,"b"*32)
        self.assertEqual(result["changedFields"],["type"])
        self.assertIn("dependencies",result["checks"][0])
        with self.assertRaises(PermissionError):
            data.diagnose(main,"b"*32,allowed=[2])

    def test_verified_archive_cleanup(self):
        log=self.history()
        entries=data.file_inventory(main)
        self.assertEqual(len(entries),1)
        self.assertEqual(data.cleanup_plan(entries,1,0),[])
        dest=self.root/"archive.zip"
        data.archive(main,entries,dest,True)
        with zipfile.ZipFile(dest) as z:
            self.assertIn("manifest.json",z.namelist())
            self.assertIn(b"demo",z.read("logs/"+log.name))
        self.assertFalse(log.exists())

    def test_changed_preview_never_deletes(self):
        log=self.history()
        entries=data.file_inventory(main)
        log.write_text("updated")
        with self.assertRaises(ValueError):
            data.archive(main,entries,self.root/"archive.zip",True)
        self.assertTrue(log.exists())

    def test_fleet_update_not_complete_until_verified(self):
        with patch.object(fleet,"request",side_effect=[
            dict(current_version="1",available_version="2",can_request_install=True),
            {"status":"queued"},dict(wbsmVersion="1"),dict(wbsmVersion="2")]) as request:
            state,detail=fleet.operate({},"upgrade","batch")
            self.assertEqual(state,"queued")
            self.assertEqual(fleet.operate({},"upgrade","batch",detail)[0],"unconfirmed")
            self.assertEqual(fleet.operate({},"upgrade","batch",detail)[0],"verified")
            self.assertEqual(request.call_count,4)

    def test_fleet_same_batch_is_idempotent(self):
        with self.assertRaises(ValueError):
            fleet.endpoint("http://example.com:8765")
        fleet.save_node(self.root,"node","http://127.0.0.1:9999","KEY","group",1)
        nodes=data.rows(self.root,"SELECT * FROM nodes")
        with patch.object(fleet,"request",return_value={"operationId":"d"*32,"status":"pending_approval"}) as fn:
            batch=fleet.dispatch(self.root,nodes,"deploy")
            fleet.dispatch(self.root,nodes,"deploy",batch)
            self.assertEqual(fn.call_args.args[1],"/task-operations/"+"d"*32)
            with self.assertRaises(ValueError):
                fleet.dispatch(self.root,[dict(nodes[0],task=2)],"deploy",batch)


    def test_fifty_node_dispatch_caps_concurrency_and_retries_only_errors(self):
        from threading import Lock
        nodes=[dict(name=f"n{i}",endpoint=f"http://127.0.0.1:{12000+i}",credential="TEST",task=i+1)
               for i in range(50)]
        active=peak=0
        lock=Lock()
        calls=[]
        def mock_request(node,route):
            nonlocal active,peak
            with lock:
                active+=1
                peak=max(peak,active)
                calls.append(node["name"])
            time.sleep(.01)
            with lock:
                active-=1
            if node["name"] in {"n3","n37"} and calls.count(node["name"])==1:
                raise TimeoutError()
            return dict(current_version="1",available_version="2")
        with patch.object(fleet,"request",side_effect=mock_request):
            batch=fleet.dispatch(self.root,nodes,"check")
            errors={r["name"] for r in data.rows(self.root,"SELECT name FROM jobs WHERE state='error'")}
            self.assertEqual(errors,{"n3","n37"})
            fleet.dispatch(self.root,[n for n in nodes if n["name"] in errors],"check",batch)
        self.assertLessEqual(peak,5)
        self.assertEqual(len(calls),52)
        self.assertEqual(len(data.rows(self.root,"SELECT name FROM jobs WHERE state='checked'")),50)
