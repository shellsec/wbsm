"""Window share handoffs with isolated enrollment data and synthetic peers."""
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, call, patch

import app_snapshots as apps
import main
from management_actions import Operations
from management_service import Enrollment, protect
from management_ui import Management
import window_share as ws
from window_picker import Selection


class ShareTests(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.row = dict(id="12" * 8, name="editor.exe", path="editor.exe", sha256="0"*64,
                        titleId="original", windowClass="Editor", revision="rev01",
                        paused=False, systemPicker=True, exactWindow=True)
        self.proc = SimpleNamespace(pid=123)
        self.policy = dict(account="demo", sid="sid", key="mock", appSnapshots=[self.row])
        self.store = SimpleNamespace(folder=Path(stack.enter_context(TemporaryDirectory())),
                                     instance="sample", read=Mock(return_value=self.policy))
        self.record = dict(account="demo", target=123, hwnd=42, grant=self.row["id"], version=1,
                           pipe="a"*32, proof="b"*64, pid=777)
        self.old = self.instance()
        self.old._peer = ws.WindowShare(self.record, self.stream([b"Y", b"H"]))
        self.old._binding = (self.old._identity(self.row), self.proc, 42)
        self.new = self.instance()
        stack.enter_context(patch.object(apps, "selection", self.new))
        self.online = stack.enter_context(patch.object(apps.cs, "desktop_open", return_value=True))
        self.revision = stack.enter_context(patch.object(apps.cs, "grant_revision", return_value="rev01"))
        stack.enter_context(patch.object(apps.cs.psutil, "Process", return_value=self.proc))
        self.find = stack.enter_context(patch.object(apps, "resolve", return_value=(self.proc, 42, 1)))
        self.connect = stack.enter_context(patch.object(ws, "_connect", return_value=self.stream([b"Y", b"Y"])))

    @staticmethod
    def stream(replies):
        stream = Mock()
        stream.poll.return_value = True
        stream.recv_bytes.side_effect = replies
        return stream

    def instance(self):
        obj = Selection(independent=True)
        self.stack.callback(obj.close)
        return obj

    def transfer(self, snapshot=None):
        self.old.commit(self.policy)
        self.assertTrue(self.old.detach(self.store, self.policy, snapshot=snapshot))
        self.assertIsNone(self.old._binding)
        self.assertNotIn(self.record["proof"].encode(), (self.store.folder / "window-share.dpapi").read_bytes())

    def gui_store(self):
        # Real per-test DPAPI and pause DB. The listener has no actual pipe,
        # remote account, system picker or graphics API.
        self.root = self.store.folder
        self.store = Enrollment(self.root, self.root)
        self.policy = self.store.save(self.policy)
        self.api = dict(auth_enabled=True, api_key="fixture" * 5)
        self.stack.enter_context(patch.object(Operations, "check_identity", return_value={}))
        self.stack.enter_context(patch.object(apps.cs, "create_pipe", return_value=101))
        self.stack.enter_context(patch.object(apps.cs, "identity", return_value=("owner", False)))
        self.stack.enter_context(patch.object(apps.cs, "kernel", Mock()))

    def manager(self, snapshot=None, *, widget=1):
        core = SimpleNamespace(CONFIG_PATH=self.root / "tasks.json",
                               read_api_server_launch_settings=Mock(return_value=self.api))
        manager = Management(core, lambda: False, data=self.root, main_widget=widget,
                             restart_snapshot=snapshot)
        self.stack.callback(manager.close)
        self.assertTrue(manager.service.ready.wait(3))
        self.assertTrue(manager.active(), manager.service.fault)
        return manager

    def keep_store(self):
        self.stack.enter_context(patch.object(ws.WindowShare, "pick", side_effect=AssertionError))
        self.row["keepSharing"] = self.record["keepSharing"] = True
        self.old._binding = (self.old._identity(self.row), self.proc, 42)
        self.old._peer.stream = self.stream([b"Y", b"K"])
        self.gui_store()

    def kept_exit(self, snapshot=None):
        self.keep_store()
        manager = self.manager()
        stream = self.old._peer.stream
        with patch.object(apps, "selection", self.old):
            self.old.commit(manager.settings)
            if snapshot:
                manager.close(restart=snapshot)
            else:
                manager.close(exiting_gui=True)
        self.assertEqual(stream.send_bytes.call_args_list, [call(b"S"), call(b"K"), call(b"D")])
        self.assertIsNone(self.old._binding)
        self.ticket = self.store.folder / "window-share.dpapi"
        blob = self.ticket.read_bytes()
        self.assertNotIn(self.record["proof"].encode(), blob)
        ticket = json.loads(protect(blob, decrypt=True))
        self.assertEqual(ticket["version"], 3)
        self.assertIs(ticket["keepSharing"], True)
        self.assertNotIn("expires", ticket)
        self.assertNotIn("snapshot", ticket)
        return ticket

    def check_kept_reopen(self, snapshot=None):
        ticket = self.kept_exit(snapshot)
        with patch.object(ws.time, "time", return_value=time.time() + 3600):
            manager = self.manager(snapshot)
        self.connect.assert_called_once_with(ticket)
        self.find.assert_called_once_with(self.row, verify_binary=True)
        self.assertTrue(self.new._peer.saved)
        self.new.verify(self.row, self.proc, 42)
        self.assertFalse(self.ticket.exists())
        manager.close()  # listener shutdown alone must not renew the ticket
        self.assertFalse(self.new.reconnect(self.store, self.policy, keep=True))
        self.connect.assert_called_once()

    def test_opted_in_gui_exit_resumes_same_visible_share_once(self):
        self.check_kept_reopen()

    def test_opted_in_upgrade_uses_kept_ticket_instead_of_short_handoff(self):
        self.check_kept_reopen("snapshot")

    def test_gui_exit_without_opt_in_does_not_keep_a_committed_selection(self):
        self.gui_store()
        manager = self.manager()
        stream = self.old._peer.stream
        with patch.object(apps, "selection", self.old):
            self.old.commit(self.policy)
            manager.close(exiting_gui=True)
        self.assertEqual(stream.send_bytes.call_args_list, [call(b"S")])
        self.assertFalse((self.store.folder / "window-share.dpapi").exists())
        self.connect.assert_not_called()

    def test_keep_requires_explicit_consent_on_both_row_and_owner(self):
        for flag in (None, False, 1, "true"):
            row = dict(self.row, keepSharing=flag)
            self.assertFalse(ws.keep_selected(dict(self.policy, appSnapshots=[row])))
        for row_flag, host_flag in ((True, False), (False, True)):
            row = dict(self.row, keepSharing=row_flag)
            peer = ws.WindowShare(dict(self.record, keepSharing=host_flag), self.stream([]))
            self.old._peer = peer
            self.old._binding = (self.old._identity(row), self.proc, 42)
            self.old.commit(dict(self.policy, appSnapshots=[row]))
            self.assertIsNone(self.old._binding)
            peer.stream.send_bytes.assert_not_called()
            peer.stream.close.assert_called_once()

    def test_disabled_api_prevents_kept_exit(self):
        self.keep_store()
        manager = self.manager()
        self.api["auth_enabled"] = False
        stream = self.old._peer.stream
        with patch.object(apps, "selection", self.old):
            self.old.commit(self.policy)
            manager.close(exiting_gui=True)
        self.assertEqual(stream.send_bytes.call_args_list, [call(b"S")])
        self.assertFalse((self.store.folder / "window-share.dpapi").exists())

    def assert_kept_reopen_denied(self, snapshot=None):
        self.manager(snapshot)
        self.assertFalse(self.ticket.exists())
        self.assertIsNone(self.new._binding)
        self.connect.assert_not_called()
        self.find.assert_not_called()

    def test_even_confirmed_default_api_key_cannot_reconnect_kept_owner(self):
        self.kept_exit()
        self.api.update(api_key="change-me-in-production", default_key_confirmed=True)
        self.assert_kept_reopen_denied()

    def test_kept_owner_requires_current_ssh_keys(self):
        self.kept_exit()
        self.revision.return_value = "changed"
        self.assert_kept_reopen_denied()

    def test_kept_owner_requires_unlocked_desktop(self):
        self.kept_exit()
        self.online.return_value = False
        self.assert_kept_reopen_denied()

    def test_kept_owner_cannot_revive_revoked_grant(self):
        self.kept_exit()
        self.store.save(dict(self.policy, appSnapshots=[]), expected=self.policy)
        self.assert_kept_reopen_denied()

    def test_disabled_computer_use_rejects_kept_ticket_after_upgrade(self):
        self.kept_exit("snapshot")
        self.store.save(dict(self.policy, computerUseEnabled=False), expected=self.policy)
        self.assert_kept_reopen_denied("snapshot")

    def test_kept_owner_cannot_resume_after_keep_consent_removed(self):
        self.kept_exit()
        row = dict(self.row, keepSharing=False)
        self.store.save(dict(self.policy, appSnapshots=[row]), expected=self.policy)
        self.assert_kept_reopen_denied()

    def test_kept_owner_in_different_windows_session_is_rejected(self):
        import cua_desktop as desktop

        ticket = self.kept_exit()
        def server_pid(handle, pid):
            pid._obj.value = ticket["pid"]
            return True

        self.connect.side_effect = lambda record: ws._server(77, record)
        with patch.object(desktop, "kernel") as kernel, patch.object(desktop, "_process"), \
                patch.object(desktop.st, "process_token"), \
                patch.object(desktop.st, "same_session_user", return_value=False) as same_session:
            kernel.GetNamedPipeServerProcessId.side_effect = server_pid
            self.manager()
        same_session.assert_called_once()
        self.assertFalse(self.ticket.exists())
        self.assertIsNone(self.new._binding)
        self.find.assert_not_called()

    def test_kept_owner_respects_persisted_api_pause(self):
        self.kept_exit()
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("INSERT INTO app_pauses VALUES(?)", (self.row["id"],))
        self.assert_kept_reopen_denied()

    def test_unavailable_kept_owner_is_not_recreated_or_retried(self):
        self.kept_exit()
        self.connect.side_effect = FileNotFoundError()
        self.manager().close()
        self.assertFalse(self.ticket.exists())
        self.manager()
        self.connect.assert_called_once()
        self.find.assert_not_called()
        self.assertIsNone(self.new._binding)

    def test_kept_owner_cannot_commit_a_replacement_window(self):
        self.kept_exit()
        self.find.return_value = self.proc, 43, 1
        self.manager()
        self.assertFalse(self.ticket.exists())
        self.assertIsNone(self.new._binding)
        self.connect.return_value.send_bytes.assert_not_called()
        self.connect.return_value.close.assert_called_once()

    def test_v110_ticket_survives_update_through_real_gui_startup(self):
        self.gui_store()
        self.transfer()  # v1.3.110 ticket had no snapshot field
        exe = self.root / "wbsm.exe"
        snapshot = self.root / ".wbsm-update-abcdefgh.tasks.json"
        snapshot.write_text("[]", encoding="utf-8")
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app.items = []
        app.root = Mock()
        app.root.winfo_id.return_value = 42
        app._init_task_features = app._refresh_remote_access_title = Mock()
        app._should_start_minimized = app._update_executable = Mock(return_value=None)
        app._maintenance_state, app._maintenance_active = None, False

        def mainloop():
            service = app._management.service
            self.assertTrue(service.ready.wait(3))
            self.assertTrue(app._management.active(), service.fault)
            self.new.verify(self.row, self.proc, 42)
            self.assertTrue(self.new._peer.saved)
            self.assertFalse(snapshot.exists())

        app.root.mainloop.side_effect = mainloop
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root), WBSM_UPDATE_TASKS=str(snapshot)), \
                patch.object(main, "CONFIG_PATH", self.root / "tasks.json"), \
                patch.object(main, "get_app_path", return_value=str(exe)), \
                patch.object(ws.WindowShare, "pick", side_effect=AssertionError):
            app.run()
        self.connect.assert_called_once()
        self.assertIsNone(self.new._peer)  # ordinary GUI exit

    def test_cold_gui_discards_stale_ticket_but_non_gui_never_touches_it(self):
        self.gui_store()
        self.transfer()
        path = self.store.folder / "window-share.dpapi"
        self.manager("unused", widget=None).close()
        self.assertTrue(path.exists())
        self.manager()
        self.assertFalse(path.exists())
        self.connect.assert_not_called()

    def test_missing_or_invalid_snapshot_never_qualifies_as_gui_handoff(self):
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app.items = []
        exe = self.store.folder / "wbsm.exe"
        snapshot = self.store.folder / ".wbsm-update-abcdefgh.tasks.json"
        for content in (None, "{", "{}"):
            if content is not None:
                snapshot.write_text(content, encoding="utf-8")
            with patch.dict(os.environ, WBSM_UPDATE_TASKS=str(snapshot)), \
                    patch.object(main, "get_app_path", return_value=str(exe)):
                self.assertTrue(app._restore_restarted_tasks())  # still suppress duplicate task launches
            self.assertIsNone(getattr(app, "_restart_snapshot_name", None))

    def test_new_ticket_is_bound_to_exact_restart_and_consumed_on_mismatch(self):
        self.transfer("first")
        self.assertFalse(self.new.reconnect(self.store, self.policy, snapshot="second"))
        self.assertFalse(self.new.reconnect(self.store, self.policy, snapshot="first"))
        self.connect.assert_not_called()

    def test_api_pause_loaded_before_v110_ticket_can_connect(self):
        self.gui_store()
        self.transfer()
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("CREATE TABLE app_pauses (grant_id TEXT PRIMARY KEY)")
            db.execute("INSERT INTO app_pauses VALUES(?)", (self.row["id"],))
        manager = self.manager("upgrade")
        self.assertEqual(manager.service.paused_apps, {self.row["id"]})
        self.connect.assert_not_called()
        self.assertFalse((self.store.folder / "window-share.dpapi").exists())

    def test_computer_use_off_ends_picker_and_never_recreates_it(self):
        self.gui_store()
        manager = self.manager()
        with patch.object(apps, "selection", self.old), patch.object(ws.WindowShare, "pick", side_effect=AssertionError):
            self.old.commit(self.policy)
            stream = self.old._peer.stream
            self.assertTrue(manager.set_computer_use("demo", False))
            self.assertIsNone(self.old._binding)
            stream.close.assert_called_once()
            self.assertEqual(self.store.read()["appSnapshots"], [self.row])
            self.assertFalse(manager.set_computer_use("demo", True))
            self.assertFalse(self.store.read()["computerUseEnabled"])
            manager.close(restart="replacement")
        self.assertFalse((self.store.folder / "window-share.dpapi").exists())
        with patch.object(ws.WindowShare, "pick", side_effect=AssertionError):
            replacement = self.manager("replacement")
            self.assertFalse(replacement.settings["computerUseEnabled"])
            self.assertEqual(replacement.handoff("demo")["appSnapshots"][0]["state"], "local-pause")
            self.assertFalse(replacement.set_computer_use("demo", True))
            self.connect.assert_not_called()

    def test_even_a_matching_ticket_cannot_attach_while_switch_is_off(self):
        self.gui_store()
        self.old.commit(self.policy)
        disabled = self.store.save(dict(self.policy, computerUseEnabled=False), expected=self.policy)
        # Simulate a leftover, unexpired DPAPI ticket matching every field,
        # bypassing the normal Selection.detach precondition only in this fixture.
        self.assertTrue(self.old._peer.detach(self.store, disabled, snapshot="replacement"))
        with patch.object(ws.WindowShare, "pick", side_effect=AssertionError):
            replacement = self.manager("replacement")
            self.assertFalse(replacement.handoff("demo")["computerUseEnabled"])
            self.assertIsNone(self.new._binding)
            self.assertFalse((self.store.folder / "window-share.dpapi").exists())
            self.connect.assert_not_called()
            self.find.assert_not_called()

    def test_live_picker_still_needs_custom_api_and_exact_target(self):
        self.gui_store()
        manager = self.manager()
        manager.core.read_api_server_launch_settings = Mock(return_value={"auth_enabled": True, "api_key": ""})
        with patch.object(apps, "selection", self.old):
            self.old.commit(self.policy)
            self.assertFalse(manager.set_computer_use("demo", True))
            self.find.assert_not_called()
            manager.core.read_api_server_launch_settings.return_value["api_key"] = "fixture"*5
            self.find.side_effect = PermissionError("picker-ended")
            self.assertFalse(manager.set_computer_use("demo", True))
            self.find.assert_called_once_with(self.row, verify_binary=True)
            self.assertEqual(self.store.read(), self.policy)

    def test_disabled_policy_blocks_picker_commit_detach_and_reconnect(self):
        self.old.commit(self.policy)
        for flag in (False, 1, "true"):
            disabled = dict(self.policy, computerUseEnabled=flag)
            self.assertFalse(self.old.transferable(disabled, ()))
            self.assertFalse(self.old.detach(self.store, disabled))
            with patch.object(ws, "take_ticket", return_value=self.record):
                self.assertFalse(self.new.reconnect(self.store, disabled))
        self.old.commit(disabled)
        self.assertIsNone(self.old._binding)
        self.connect.assert_not_called()

    def test_unreadable_ticket_does_not_break_management(self):
        self.gui_store()
        path = self.store.folder / "window-share.dpapi"
        path.write_bytes(b"not-a-dpapi-blob")
        self.manager("upgrade")
        self.assertFalse(path.exists())
        self.connect.assert_not_called()

    def test_lock_during_reconnect_prevents_commit(self):
        self.transfer()
        self.online.side_effect = [True, False]
        self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.connect.return_value.send_bytes.assert_not_called()
        self.connect.return_value.close.assert_called_once()

    def test_revoked_policy_does_not_even_open_the_channel(self):
        self.transfer()
        self.store.read.return_value = None
        self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.connect.assert_not_called()

    def test_only_committed_share_resumes_once_without_selecting_again(self):
        self.transfer()
        with patch.object(ws.WindowShare, "pick", side_effect=AssertionError):
            self.assertTrue(self.new.reconnect(self.store, self.policy))
            self.new.verify(self.row, self.proc, 42)
            self.find.assert_called_once_with(self.row, verify_binary=True)
            self.assertTrue(self.new._peer.saved)
            self.new.close()
            self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.assertFalse((self.store.folder / "window-share.dpapi").exists())

    def test_uncommitted_and_cold_start_never_open_channel(self):
        self.assertFalse(self.old.detach(self.store, self.policy))
        self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.connect.assert_not_called()

    def test_changed_account_key_or_policy_cannot_resume(self):
        self.transfer()
        self.assertFalse(self.new.reconnect(self.store, dict(self.policy, key="new")))
        self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.connect.assert_not_called()

    def test_key_revision_cannot_change_across_restart(self):
        self.transfer()
        self.revision.return_value = "new-key"
        with self.assertRaises(PermissionError):
            self.new.reconnect(self.store, self.policy)
        self.connect.assert_not_called()

    def test_locked_desktop_discards_ticket(self):
        self.transfer()
        self.online.return_value = False
        self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.connect.assert_not_called()

    def test_expired_ticket_is_not_replayed(self):
        self.transfer()
        with patch.object(ws.time, "time", return_value=time.time()+121):
            self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.connect.assert_not_called()

    def test_replaced_target_is_rejected_and_peer_closed(self):
        self.transfer()
        self.find.return_value = self.proc, 43, 1
        self.assertFalse(self.new.reconnect(self.store, self.policy))
        self.connect.return_value.close.assert_called_once()
        self.assertIsNone(self.new._binding)

    def test_pause_and_revoke_close_the_original_share(self):
        for replacement in ([], [dict(self.row, paused=True)], [dict(self.row, id="other")]):
            old = self.instance()
            old._binding = (old._identity(self.row), self.proc, 42)
            old._peer = peer = Mock(record=self.record)
            old.commit(dict(self.policy, appSnapshots=replacement))
            peer.close.assert_called_once()
            self.assertIsNone(old._binding)

    def test_stopped_host_cannot_be_recreated(self):
        self.transfer()
        self.connect.side_effect = FileNotFoundError()
        with patch.object(ws.WindowShare, "pick", side_effect=AssertionError):
            with self.assertRaises(FileNotFoundError):
                self.new.reconnect(self.store, self.policy)
            self.assertFalse(self.new.reconnect(self.store, self.policy))

    def test_manager_quit_and_active_requests_do_not_transfer(self):
        self.gui_store()
        for restart, active, expected in ((False, False, 0), ("snapshot", True, 0), ("snapshot", False, 1)):
            manager = self.manager()
            manager.service.active = active
            with patch.object(apps, "selection") as item:
                manager.close(restart=restart)
                self.assertEqual(item.detach.call_count, expected)
                item.close.assert_called_once()

    def test_restart_serializes_with_exchanges_and_publishes_ticket_before_shutdown(self):
        self.gui_store()
        manager = self.manager()
        service = manager.service
        with patch.object(apps, "selection", self.old):
            self.old.commit(self.policy)
            service.active = "inflight"
            self.assertFalse(manager.reserve_restart())
            service.active = None
            service._frame = ("pending", 1, "fixture")
            service._frame_deadline = time.monotonic() + 60
            self.assertFalse(manager.reserve_restart())
            service._frame_deadline = time.monotonic() - 1
            with patch.object(service, "lock", threading.Lock()):
                with service.lock:
                    self.assertFalse(manager.reserve_restart())  # synchronous request
                self.assertTrue(manager.reserve_restart())
                self.assertTrue(service.lock.locked())
                manager.cancel_restart()
                self.assertFalse(service.lock.locked())
            self.assertTrue(manager.reserve_restart())

            service_close = service.close

            def assert_published_before_stop():
                self.assertTrue((self.store.folder / "window-share.dpapi").is_file())
                service_close()

            with patch.object(service, "close", side_effect=assert_published_before_stop):
                manager.close(restart="replacement")
            self.assertFalse(service.thread.is_alive())
            self.assertIsNone(manager._restart_lock)
        self.assertTrue(self.new.reconnect(self.store, self.policy, snapshot="replacement"))

    def test_no_transfer_or_wait_on_paused_grant_or_dead_listener(self):
        self.gui_store()
        manager = self.manager()
        service = manager.service
        with patch.object(apps, "selection", self.old):
            self.old.commit(self.policy)
            service._frame = ("pending", 1, "fixture")
            service._frame_deadline = time.monotonic() + 60
            service.paused_apps = frozenset([self.row["id"]])
            self.assertTrue(manager.reserve_restart())
            self.assertIsNone(manager._restart_lock)
            self.assertFalse(self.old.detach(self.store, self.policy, paused=service.paused_apps))
            service.stopped.set()
            service.paused_apps = frozenset()
            self.assertTrue(manager.reserve_restart())
            manager.close(restart="replacement")
        self.assertFalse((self.store.folder / "window-share.dpapi").exists())

    def test_failed_launch_releases_reservation_and_preserves_original_selection(self):
        self.gui_store()
        manager = self.manager()
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app._management, app._maintenance_active, app._restart_pending = manager, False, True
        app._save_config_before_restart = Mock()
        app._running_tasks_for_restart = Mock(return_value=[])
        app._show_update_progress = Mock()
        app._lang, app._current_language, app.root = main.LANGUAGES["en-US"], "en-US", Mock()
        exe = self.root / "wbsm.exe"
        staged = self.root / ".wbsm-update-abcdefgh.exe"
        with patch.object(apps, "selection", self.old), patch.object(main, "get_app_path", return_value=str(exe)), \
                patch.object(main, "launch_child_process", side_effect=OSError("fixture")) as launch, \
                patch.object(main.messagebox, "showerror"):
            self.old.commit(self.policy)
            app._restart_self_when_ready()
            self.assertIsNone(manager._restart_lock)
            staged.touch()
            app._install_program_update(exe, staged)
            self.assertEqual(launch.call_count, 2)
            self.assertIsNone(manager._restart_lock)
            self.assertTrue(self.old._peer.saved)
        app.root.quit.assert_not_called()
        self.assertFalse((self.store.folder / "window-share.dpapi").exists())

    def test_no_private_fields_in_api(self):
        self.transfer()
        self.assertTrue(self.new.reconnect(self.store, self.policy))
        result = apps.summary(self.policy, set())
        self.assertEqual(result, [dict(grant=self.row["id"], app="editor.exe", state="saved")])


if __name__ == "__main__":
    unittest.main()
