import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import disk_space as ds
import ops_fleet
import WindowsBatchScriptManager_api_server as api


@unittest.skipUnless(os.name=="nt","Windows file disposition")
class Space(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.folder=self.root/"cache"
        self.folder.mkdir()
        self.core=SimpleNamespace(CONFIG_PATH=self.root/"tasks.json")
        self.drive=self.folder.drive
        self.rules=[ds.Rule("Temp",self.folder,days=0)]
        for mock in (patch.object(ds,"catalog",lambda:iter(self.rules)),
                     patch.object(ds,"protected",lambda _: (self.folder/"job",)),
                     patch.object(ds,"running",return_value=set())):
            mock.start()
            self.addCleanup(mock.stop)
        self.file=self.folder/"old.tmp"
        self.file.write_bytes(b"a"*40000)
        # Windows creation timestamps may lead the Python wall clock by one tick.
        clock=patch.object(ds.time,"time",return_value=time.time()+1)
        clock.start()
        self.addCleanup(clock.stop)
        self.actor="api:"+"0"*64

    def plan(self):
        return ds.query(self.core,self.actor,"preview_disk_cleanup",dict(drive=self.drive))

    def request(self):
        return ds.query(self.core,self.actor,"request_disk_cleanup",dict(id=self.plan()["id"]))

    def test_approve(self):
        for name in ["a.log","_MEI123/a.tmp","wbsm-update.tmp","job/t.tmp","dump.dmp"]:
            p=self.folder/name
            p.parent.mkdir(exist_ok=True)
            p.touch()
        plan=self.request()
        self.assertEqual(plan["count"],1)
        self.assertTrue(self.file.exists())
        extra=self.folder/"added.tmp"
        extra.touch()
        result=ds.execute(self.core,plan,ds.Walk())
        self.assertEqual(result["logical"],40000,result)
        self.assertFalse(self.file.exists())
        self.assertTrue(extra.exists())
        self.assertEqual(ds.history(self.core)[0]["state"],"completed")
        with self.assertRaises(ValueError):
            ds.execute(self.core,plan,ds.Walk())

    def test_changes_and_locks(self):
        plan=self.request()
        self.file.write_bytes(b"new")
        self.assertEqual(ds.execute(self.core,plan,ds.Walk())["skipped"],1)
        plan=self.request()
        with self.file.open("rb"):
            self.assertEqual(ds.execute(self.core,plan,ds.Walk())["skipped"],1)
        self.assertTrue(self.file.exists())

    def test_deny(self):
        plan=self.plan()
        with self.assertRaises(ValueError):
            ds.transition(self.core,plan["id"],"other","preview","pending_approval")
        with self.assertRaises(ValueError):
            ds.execute(self.core,plan,ds.Walk())
        plan=self.request()
        ds.transition(self.core,plan["id"],self.actor,"pending_approval","rejected")
        with self.assertRaises(ValueError):
            ds.execute(self.core,plan,ds.Walk())
        self.assertTrue(self.file.exists())

    def test_age_busy_links(self):
        self.rules[:]=[ds.Rule("Temp",self.folder)]
        self.assertNotIn("id",self.plan())
        self.rules[:]=[ds.Rule("Edge",self.folder,days=0,busy=("msedge.exe",))]
        with patch.object(ds,"running",return_value={"msedge.exe"}):
            self.assertNotIn("id",self.plan())
        os.link(self.file,self.folder/"linked.tmp")
        self.assertNotIn("id",self.plan())

    def test_growth(self):
        def run():
            with patch.object(ds.Walk,"files",return_value=[(self.file,self.file.stat())]):
                return ds.usage(self.core,self.drive,ds.Walk(),0)
        self.assertTrue(run()["files"])
        self.file.write_bytes(b"x"*41000)
        rows=run()["directories"]
        self.assertEqual(next(i["growth"] for i in rows if i["path"]==str(self.folder)),1000)

    def test_invalid_target(self):
        with self.assertRaises(ValueError):
            ds.query(self.core,self.actor,"preview_disk_cleanup",{"path":"C:"})
        with self.assertRaises(ValueError):
            ds.query(self.core,self.actor,"preview_disk_cleanup",{"drive":"C:/Temp"})

    def test_cancel(self):
        plan=self.request()
        cancel=threading.Event()
        cancel.set()
        self.assertEqual(ds.execute(self.core,plan,ds.Walk(cancel))["state"],"cancelled")
        self.assertTrue(self.file.exists())

    def test_tamper_expire(self):
        plan=self.request()
        with ds.connect(self.core) as db:
            db.execute("UPDATE plans SET manifest='{}'")
        with self.assertRaises(ValueError):
            ds.execute(self.core,plan,ds.Walk())
        plan=self.request()
        with patch.object(ds.time,"time",return_value=time.time()+901):
            with self.assertRaises(ValueError):
                ds.execute(self.core,plan,ds.Walk())
        self.assertTrue(self.file.exists())


class Interfaces(unittest.TestCase):
    def test_api(self):
        self.assertEqual(len([p for p in api.create_app().openapi()["paths"] if p.startswith("/disk/")]),6)
        for role in ["request","upgrade","read","disk"]:
            key={"role":role,"tasks":[]}
            self.assertEqual(api._route_allowed(key,"POST","/disk/cleanup"),role=="disk")
            self.assertEqual(api._tool_allowed(key,"get_disk_usage"),role=="disk")
        with self.assertRaises(api.HTTPException):
            api.extra_query("request_disk_cleanup",{"path":"C:"})
        with patch.object(api,"DISABLE_AUTH",True),self.assertRaises(api.HTTPException):
            api.extra_query("get_disk_status",{})

    def test_fleet(self):
        ident="f"*32
        with patch.object(ops_fleet,"request",side_effect=[{"id":ident},{"id":ident,"state":"pending_approval"},
                {"plans":[{"id":ident,"state":"completed","net":100}]}]) as req:
            state,info=ops_fleet.operate({},"disk-request","b")
            self.assertEqual(state,"pending_approval")
            self.assertEqual(ops_fleet.operate({},"disk-request","b",info)[1]["net"],100)
            self.assertEqual(req.call_count,3)
