"""Warm transfer invariants. No real windows, enrollment store, or images."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

import app_snapshots as apps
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

    def transfer(self):
        self.old.commit(self.policy)
        self.assertTrue(self.old.detach(self.store, self.policy))
        self.assertIsNone(self.old._binding)
        self.assertNotIn(self.record["proof"].encode(), (self.store.folder / "window-share.dpapi").read_bytes())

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
        for restart, active, expected in ((False,False,0), (True,True,0), (True,False,1)):
            manager = Mock(main_widget=1, settings=self.policy, store=self.store)
            manager.service.active = active
            manager.active.return_value = True
            with patch.object(apps, "selection") as item:
                Management.close(manager, restart=restart)
                self.assertEqual(item.detach.call_count, expected)
                item.close.assert_called_once()

    def test_no_private_fields_in_api(self):
        self.transfer()
        self.assertTrue(self.new.reconnect(self.store, self.policy))
        result = apps.summary(self.policy, set())
        self.assertEqual(result, [dict(grant=self.row["id"], app="editor.exe", state="saved")])


if __name__ == "__main__":
    unittest.main()
