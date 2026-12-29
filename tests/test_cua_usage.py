"""Live Cua session boundaries. Only mocks or a dedicated test application are used."""
from contextlib import ExitStack, nullcontext
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import cua_runtime as rt


def tool_schema():
    return dict(name="computer", description="Test app", inputSchema=dict(type="object", properties={
        "format": {"type":"string"}, "view": {"type":"integer"}, "actions": {"type":"array"},
        "stop": {"type":"boolean"}, "replay": {"type":"boolean"},
    }))


@unittest.skipUnless(os.name == "nt", "Windows desktops")
class SessionTests(unittest.TestCase):
    def setUp(self):
        import cua_session as cs
        self.cs = cs
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(cs, "account_sid", return_value="test"))
        self.revision = self.stack.enter_context(patch.object(cs, "grant_revision", return_value="old"))
        self.stack.enter_context(patch.object(cs, "desktop_open", return_value=True))
        self.stack.enter_context(patch.object(cs, "identity", return_value=("test",False)))
        self.stack.enter_context(patch.object(cs.standard, "standard_target", return_value=True))
        self.stack.enter_context(patch.object(rt, "_validate"))
        self.stack.enter_context(patch.object(rt, "initialize_app_driver", side_effect=lambda *a, **k: tool_schema()))
        self.spawn = self.stack.enter_context(patch.object(rt, "_spawn", side_effect=self.spawn_child))
        self.proc = Mock(pid=123)
        self.proc.is_running.return_value = True
        self.granted = True
        self.share = cs.Share("wbsm-test",lambda _: self.granted,apps={123:self.proc})
        self.share.exe = Path("C:/fixture/managed/cua-driver.exe")
        self.share.stack = self.stack.enter_context(ExitStack())
        self.share.worker_mode, self.share.can_control = "standard", True
        self.share.state = "connected"
        self.share.initialized = True
        self.share.catalog = cs.tools(tool_schema(), True, True)

    @staticmethod
    def spawn_child(*args):
        child = Mock()
        child.poll.return_value = None
        return nullcontext(child)

    def call(self, **kwargs):
        data = {"method":"tools/call","jsonrpc":"2.0","id":5,
                "params":{"name":"computer","arguments":kwargs}}
        return json.loads(self.share._dispatch(None, data))["result"]

    def test_app_snapshot_uses_own_worker_while_desktop_shared(self):
        import app_snapshots as apps

        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(rt._runtime_lock(root, usage="share"))
        self.share._connect(self.proc, False)
        live = self.share.driver
        target = (Mock(pid=456), 777, ())
        worker = Mock()
        authorize, notice = Mock(), Mock()
        with patch.object(rt, "home", return_value=root), \
                patch.object(rt, "supported", return_value=True), \
                patch.object(rt, "installed", return_value=True), \
                patch.object(apps, "resolve", return_value=target), \
                patch.object(self.cs.standard, "prepare_worker", return_value=("standard", None)), \
                patch.object(rt, "_spawn", return_value=nullcontext(worker)) as spawn, \
                patch.object(rt, "driver_rpc", return_value={"result": {}}) as rpc, \
                patch.object(rt, "check_wbsm_frame", return_value="png") as check:
            entry = {"name": "sample.exe"}
            self.assertEqual(apps.capture(entry, authorize, notice, threading.Event()), ("png", target))
            spawn.assert_called_once_with(rt.executable(root), 456, fresh=True)
            notice.assert_called_once_with("sample.exe")
            self.assertIs(rpc.call_args.args[0], worker)
            check.assert_called_once_with({}, 777)
            worker.terminate.assert_called_once()
            live.terminate.assert_not_called()
            self.assertIs(self.share.driver, live)
            self.assertIs(self.share.process, self.proc)
            self.assertTrue(self.share.valid())
            authorize.reset_mock()
            authorize.side_effect = PermissionError("revoked")
            with self.assertRaises(PermissionError):
                apps.capture(entry, authorize, notice, threading.Event())
            spawn.assert_called_once()

    def test_bound_catalog_and_info_are_only_the_granted_mode(self):
        s = self.share
        s._connect(self.proc, False)
        tools = json.loads(s._dispatch(None, {"method":"tools/list","jsonrpc":"2.0","id":7}))["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["computer"])
        self.assertEqual(set(tools[0]["inputSchema"]["properties"]), {"format"})
        with patch.object(self.cs, "inventory", side_effect=lambda _:dict(installed=True, controlAllowed=True)):
            info = self.cs.session_inventory(s.account,s)
            self.assertEqual(info["permission"],"view")
            self.assertFalse(info["controlAllowed"])
            self.assertNotIn("pipe",info)
            s.close()
            self.assertFalse(self.cs.session_inventory(s.account,s)["controlAllowed"])
        with patch.object(rt, "driver_rpc") as rpc:
            self.assertTrue(self.call(view=1,actions=[{"click":{"row":0}}])["isError"])
            rpc.assert_not_called()

    def test_input_toolbar_and_preview_are_never_normal_direct_targets(self):
        windows = []
        for i, name in enumerate(("wind_input.exe", "TextInputHost.exe", "WBSM.CuaHost.exe", "notepad.exe")):
            p = Mock(pid=i + 4)
            p.name.return_value = name
            p.is_running.return_value = True
            windows.append((p, name))
        with patch.object(self.cs, "windows", return_value=windows):
            self.assertEqual(self.cs.session_apps(), {7: windows[-1][0]})

    def test_preview_requires_a_separate_empty_grant_and_cannot_accept_input(self):
        for scope in (None, {123:self.proc}):
            with self.assertRaises(ValueError):
                self.cs.Share("wbsm-test",lambda _: True, apps=scope, test_window=True)
        check = self.cs.Share("wbsm-test", lambda _:True, apps={}, test_window=True)
        self.assertTrue(check.view_only)
        self.assertTrue(check.preapproved)
        self.assertFalse(self.cs.Share("wbsm-test",lambda _:True, apps={}).test_window)
        check.apps = {123:self.proc}
        check.process = self.proc
        check.initialized = True
        self.share = check
        self.assertTrue(self.call(actions=[{"type":"hello"}])["isError"])
        self.spawn.assert_not_called()

    def test_capture_disconnect_reports_only_fixed_labels_and_code(self):
        s = self.share
        s._connect(self.proc,False)
        s.driver.stdout = io.BytesIO(b'not-json PRIVATE-DATA\n')
        with patch.object(rt,"exit_status",return_value=0xC0000005):
            error = self.call()
        self.assertTrue(error["isError"])
        self.assertTrue(s.need_view)
        self.assertNotIn("PRIVATE-DATA",json.dumps(error))
        with patch.object(self.cs, "inventory", return_value=dict(installed=True)):
            details = self.cs.session_inventory(s.account,s)["captureDiagnostics"]
        self.assertEqual(details["stage"],"capture")
        self.assertEqual(details["reason"],"invalid-json")
        self.assertEqual(details["workerExit"], "0xC0000005")
        self.assertNotIn("PRIVATE-DATA",json.dumps(details))
        self.assertIs(s.process,self.proc)
        with patch.object(rt, "driver_rpc", return_value={"id":5,"result":self.cs.result("Observed")}):
            self.assertFalse(self.call()["isError"])
        self.assertIsNone(s.capture_diagnostics)

    def test_tool_error_keeps_binding_without_copying_screen_text_to_status(self):
        s = self.share
        s._connect(self.proc, False)
        worker = s.driver
        with patch.object(rt, "driver_rpc", return_value=dict(result=self.cs.result("sensitive text", True))):
            self.assertTrue(self.call()["isError"])
        self.assertEqual(s.capture_diagnostics["reason"], "tool-error")
        self.assertNotIn("sensitive text", json.dumps(s.capture_diagnostics))
        self.assertIs(s.driver, worker)
        self.assertIs(s.process, self.proc)
        self.assertTrue(s.need_view)

    def test_no_pixels_or_corrupt_image_cannot_pass_the_preview(self):
        s = self.share
        s._connect(self.proc, False)
        for reply in ({"content":[]}, {"isError":True, "content":[{"type":"text","text":"secret"}]},
                      {"content":[{"type":"image","data":"bad"}]}):
            with patch.object(rt, "driver_rpc", return_value=dict(result=reply)):
                with self.assertRaisesRegex(RuntimeError,"capture"):
                    s._check_frame()
                self.assertFalse(s.capture_verified)
                self.assertNotIn("secret",json.dumps(s.capture_diagnostics))
                self.assertEqual(s.capture_diagnostics["stage"], "capture")

    def test_hung_action_is_never_replayed_and_new_observation_recovers(self):
        s = self.share
        s._connect(self.proc, True)
        old = s.driver
        finished = threading.Event()
        old.terminate.side_effect = finished.set
        requests = []
        def respond(driver, message):
            args=message["params"]["arguments"]
            requests.append(args)
            if "actions" in args:
                if not finished.wait(.8):
                    self.fail("Unbounded computer request")
                raise OSError("fixture exit")
            return {"id":5, "result":self.cs.result("Observed")}
        action=dict(view=1,actions=[{"click":{"row":0}}])
        with patch.object(rt,"driver_rpc", side_effect=respond), patch.object(rt,"CALL_TIMEOUT",.05,create=True):
            self.assertFalse(self.call()["isError"])
            reply = self.call(**action)
            self.assertTrue(reply["isError"])
            self.assertIn("timed out",reply["content"][0]["text"])
            self.assertTrue(self.call(**action)["isError"])
            self.assertFalse(self.call()["isError"])
            self.assertEqual(requests,[{},action,{}])
            self.assertIsNot(old,s.driver)
            self.assertIs(s.process,self.proc)
            self.assertTrue(s.control)
            self.assertEqual([c.args[1] for c in self.spawn.call_args_list],[123,123])

    def test_new_session_and_failed_input_require_fresh_view(self):
        s = self.share
        s._connect(self.proc, True)
        action = dict(view=1, actions=[{"set":{"row":0,"value":"demo"}}])
        responses=[{"result":self.cs.result("Observed")},{"result":self.cs.result("stale view",True)}]
        with patch.object(rt,"driver_rpc",side_effect=responses) as rpc:
            self.assertTrue(self.call(**action)["isError"])
            rpc.assert_not_called()
            self.assertFalse(self.call()["isError"])
            self.assertTrue(self.call(**action)["isError"])
            self.assertTrue(self.call(**action)["isError"])
            self.assertEqual(rpc.call_count,2)

    def test_driver_exit_does_not_allow_rebinding_after_revocation(self):
        s = self.share
        s._connect(self.proc,False)
        old = s.driver
        old.poll.return_value = 12
        self.granted=False
        with patch.object(rt,"driver_rpc") as rpc:
            with self.assertRaises((PermissionError,ValueError)):
                self.call()
            rpc.assert_not_called()
            self.spawn.assert_called_once()

    def test_key_change_stops_old_grant_even_if_the_account_sid_did_not_change(self):
        s = self.share
        s._connect(self.proc, True)
        self.revision.return_value = "new"
        with patch.object(rt, "driver_rpc") as rpc:
            with self.assertRaises(PermissionError):
                self.call()
            self.assertTrue(s.stop.is_set() and s.enrollment_changed)
            self.revision.return_value = "old"
            self.assertFalse(s.valid())
            rpc.assert_not_called()
        with patch.object(self.cs, "inventory", return_value=dict(installed=True)):
            info = self.cs.session_inventory(s.account,s)
            self.assertEqual(info["remote"], "keys-changed")
            self.assertIn("公钥",self.cs.instructions(info))

    def test_native_permission_failure_is_actionable_without_disclosing_local_details(self):
        s = self.share
        s.state = "ended"
        with patch.object(self.cs, "inventory", side_effect=lambda _:dict(installed=True)):
            for exc in (PermissionError("private details"),rt.DriverStartupError(0xC0000022)):
                s._record_error(exc)
                info = self.cs.session_inventory(s.account,s)
                self.assertEqual(info["remote"], "permission-denied")
                self.assertFalse(info["controlAllowed"])
                self.assertNotIn("private details",str(info))
                self.assertIn("普通权限",self.cs.instructions(info))
                self.assertNotIn("permission-denied",str(self.cs.session_inventory("other",s)))
        self.assertIn("解锁",self.cs.instructions({"status":"desktop-unavailable"}))

    def test_cli_reports_an_unavailable_grant_without_starting_a_connection(self):
        import remote_cli
        for status, hint in [("permission-denied","access denied"),("keys-changed","keys changed"),
                             ("connected","already in use"),("startup-failed","0xC0000142")]:
            with patch.object(remote_cli,"_manage",return_value={"result":{"remote":status}}), \
                    patch.object(remote_cli.subprocess,"call") as connect:
                with self.assertRaisesRegex(PermissionError,hint):
                    remote_cli._desktop(Mock(),{})
                connect.assert_not_called()

    def test_cannot_read_enrollment_or_change_the_bound_pid_and_permission(self):
        s = self.share
        s._connect(self.proc, False)
        with self.assertRaises(ValueError):
            s._connect(self.proc, True)
        with self.assertRaises(ValueError):
            s._connect(Mock(pid=123), False)  # same number, different process identity
        self.spawn.assert_called_once()
        self.revision.side_effect = PermissionError("denied")
        self.assertFalse(s.valid())
        self.assertTrue(s.stop.is_set())

    def test_attended_downgrade_notifies_new_bridges_only(self):
        cs = self.cs
        for modern in (False, True):
            s = cs.Share("wbsm-test", lambda _:True)
            s.stack = self.share.stack
            s.exe = self.share.exe
            s.worker_mode, s.can_control = "standard", True
            s.catalog = cs.tools(tool_schema(), True)
            s.matches["app"] = (self.proc, "eligible", "app.exe", "app")
            if modern:
                greeting = {"jsonrpc":"2.0", "method":cs.DESKTOP_BRIDGE}
                self.assertEqual(s._dispatch(None,greeting), b"\n")
            hello = json.loads(s._dispatch(None, dict(jsonrpc="2.0", id=1, method="initialize")))
            self.assertEqual(hello["result"]["capabilities"]["tools"].get("listChanged", False), modern)
            original_request = cs.Request
            def downgrade(*args):
                req = original_request(*args)
                self.assertTrue(req.control)
                req.decide("view")
                return req
            with patch.object(cs, "windows", return_value=[(self.proc, "eligible")]), \
                    patch.object(cs, "Request", side_effect=downgrade):
                replies = s._dispatch(None, dict(jsonrpc="2.0", id=2, method="tools/call",
                    params=dict(name="request_app", arguments=dict(ref="app", permission="interact"))))
            messages = [json.loads(line) for line in replies.splitlines()]
            self.assertEqual(len(messages), 2 if modern else 1)
            if modern:
                self.assertEqual(messages[0]["method"], "notifications/tools/list_changed")
            self.assertIn("permission=view",messages[-1]["result"]["content"][0]["text"])
            self.assertFalse(s.control)
            self.assertNotIn("actions",s.catalog["tools"][0]["inputSchema"]["properties"])

    def test_remote_management_reports_real_grant_and_stops_only_its_own_account(self):
        import management_actions
        core = Mock(CONFIG_PATH=Path("build/isolated-cua-ops/tasks.json"))
        ops = management_actions.Operations(core, {"account":self.share.account}, share=lambda:self.share)
        with patch.object(self.cs, "inventory", side_effect=lambda _:dict(installed=True, controlAllowed=True)):
            s = self.share
            s._connect(self.proc, False)
            connected = ops._desktop("desktop.info", None)
            self.assertFalse(connected["controlAllowed"])
            self.assertNotIn("pipe",connected)
            s.state = "waiting"
            self.assertEqual(ops._desktop("desktop.info",None)["pipe"],s.name)
            self.assertNotIn("desktop.install",ops.available())
            ops.account = "different"
            self.assertNotIn("pipe",ops._desktop("desktop.stop",None))
            self.assertTrue(s.valid())
            ops.account = s.account
            self.assertNotIn("pipe",ops._desktop("desktop.stop",None))
            self.assertFalse(s.valid())

    def test_remote_start_needs_live_local_scope_and_keeps_view_only(self):
        import management_actions as actions
        cs = self.cs
        core = Mock(CONFIG_PATH=Path("build/isolated-cua-ops/tasks.json"))
        policy = {"account": "wbsm-test"}
        session = cs.Share(policy["account"], lambda _: True, apps={123: self.proc}, view_only=True)
        self.addCleanup(session.close)
        ops = actions.Operations(core, policy, share=lambda: session)
        with patch.object(rt, "installed", return_value=False) as installed, \
                patch.object(rt, "installed_version", return_value=rt.VERSION), \
                patch.object(rt, "install") as install, patch.object(ops, "check_identity"), \
                patch.object(session, "start", side_effect=lambda: setattr(session, "state", "waiting")) as launch:
            self.assertNotIn("desktop.start", ops.available())
            session.arm(lambda: True)
            self.assertEqual(cs.session_inventory(policy["account"],session)["remote"], "armed")
            self.assertIn("desktop.start", ops.available())
            install.side_effect = lambda *_: setattr(installed,"return_value",True)
            result = ops._desktop("desktop.install", Mock())
            self.assertEqual(result["remote"], "waiting")
            self.assertFalse(result["controlAllowed"])
            self.assertEqual(result["pipe"], session.name)
            self.assertEqual(ops._desktop("desktop.start", Mock())["pipe"],session.name)
            launch.assert_called_once()
            install.assert_called_once()
            ops._desktop("desktop.stop", None)
            self.assertNotIn("desktop.start", ops.available())
            self.assertRaises(PermissionError, ops._desktop, "desktop.start", None)

    def test_arm_cannot_be_granted_by_install_or_restored_after_revocation(self):
        import management_actions as actions
        core = Mock(CONFIG_PATH=Path("build/isolated-cua-ops/tasks.json"))
        account = self.share.account
        session = self.cs.Share(account, lambda _: True, apps={123:self.proc})
        self.addCleanup(session.close)
        ops = actions.Operations(core, {"account":account}, share=lambda:None)
        with patch.object(rt, "install") as install, patch.object(rt, "installed", return_value=True), \
                patch.object(ops, "check_identity"), patch.object(session,"start") as launch:
            self.assertEqual(ops._desktop("desktop.install", Mock())["remote"],"requires-local-share")
            self.assertRaises(PermissionError, ops._desktop,"desktop.start",None)
            ops.share = lambda:session
            session.arm(lambda: self.granted)
            def revoke(*_):
                self.granted = False
            install.side_effect = revoke
            self.assertRaises(PermissionError, ops._desktop,"desktop.install",Mock())
            self.assertFalse(session.valid())
            launch.assert_not_called()

    def test_stop_interrupts_live_call_without_replaying_it(self):
        s = self.share
        s._connect(self.proc, True)
        interrupted = threading.Event()
        s.driver.terminate.side_effect = interrupted.set
        def blocked(*args):
            s.close()
            self.assertTrue(interrupted.wait(1))
            raise OSError("stopped")
        with patch.object(rt, "driver_rpc", side_effect=blocked) as rpc:
            self.assertTrue(self.call()["isError"])
            self.assertFalse(s.valid())
            rpc.assert_called_once()
            self.spawn.assert_called_once()

    def test_local_view_only_cannot_be_raised_to_input(self):
        cs = self.cs
        s = cs.Share("wbsm-test",lambda _:True,apps={123:self.proc},view_only=True)
        schema = tool_schema()
        with patch.object(rt,"_runtime_lock",return_value=ExitStack()), \
                patch.object(cs.standard,"prepare_worker",return_value=("standard", schema)), \
                patch.object(cs,"create_pipe",side_effect=ValueError("end probe")):
            s._run()
        self.assertFalse(s.can_control)
        request,computer=s.catalog["tools"][-2:]
        self.assertEqual(request["inputSchema"]["properties"]["permission"]["enum"],["view"])
        self.assertNotIn("actions",computer["inputSchema"]["properties"])


if __name__=="__main__":
    unittest.main()
