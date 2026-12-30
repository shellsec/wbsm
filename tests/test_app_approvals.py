"""No user applications, enrolled credentials, screenshot or disk access."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import app_approvals as approval
import app_snapshots as apps
import management_client as wire


class AppApprovalsTests(unittest.TestCase):
    ident = "1" * 32
    name = "sample_editor.exe"

    def stub(self, mod, key, value=None):
        context = patch.object(mod, key, return_value=value)
        self.addCleanup(context.stop)
        return context.start()

    def setUp(self):
        self.queue = approval.Queue()
        self.policy = dict(account="demo", sid="S-1-5-7", appSnapshots=[])
        self.proc = SimpleNamespace(pid=22, exe=lambda: self.entry[2], create_time=Mock(return_value=10))
        self.entry = (self.proc, 42, "D:/private/sample_editor.exe", "Editor", "Test document")
        self.sid = self.stub(apps.cs, "account_sid", self.policy["sid"])
        self.revision = self.stub(apps.cs, "grant_revision", "rev1")
        self.stub(apps.cs, "desktop_open", True)
        self.candidates = self.stub(apps, "candidates")
        self.candidates.side_effect = lambda **kwargs: [self.entry]
        self.stub(apps, "_window").side_effect = lambda *a, **kw: (self.entry[1], *self.entry[3:])
        self.digest = self.stub(apps, "_digest", "d" * 64)
        self.resolve = self.stub(apps, "resolve")
        self.resolve.side_effect = lambda *a, **kw: self.entry[:2] + ("stamp",)
        self.save = Mock(return_value=None)
        self.monotonic = self.stub(approval.time, "monotonic", 100.)
        self.wall = self.stub(approval.time, "time", 1000.)

    def request(self):
        return self.queue.request(self.policy, self.name, self.ident)

    def review(self):
        return self.queue.review(self.policy, self.ident)

    def approve(self, challenge):
        return self.queue.decide(self.policy, self.ident, "approve", challenge, self.save)

    def test_request_review_approval_preserves_others_and_only_shows_title_at_review(self):
        existing = dict(id="f" * 16, name="Other.exe", paused=True)
        self.policy["appSnapshots"].append(existing)
        self.assertEqual(self.request(), dict(requestId=self.ident, state="pending",
                                              app=self.name, expiresAt=1600))
        self.candidates.assert_not_called()
        self.sid.assert_not_called()
        result = self.review()
        self.assertEqual(set(result), {"requestId", "state", "app", "expiresAt", "account",
                                       "sha256", "windowTitle", "challenge"})
        self.assertEqual(result["windowTitle"], self.entry[-1])
        self.assertEqual(result["account"], self.policy["account"])
        self.assertEqual(result["sha256"], self.digest.return_value)
        self.assertRegex(result["challenge"], r"^[a-f0-9]{32}$")
        self.assertNotIn("private", repr(result))
        self.assertNotIn("private", repr(self.queue._pending))
        self.assertNotIn("Test document", repr(self.queue._pending))
        self.save.assert_not_called()
        approved = self.approve(result["challenge"])
        self.save.assert_called_once()
        old, new = self.save.call_args.args[0]
        self.assertEqual(old, existing)
        self.assertEqual(self.policy["appSnapshots"], [existing])
        self.assertEqual(new["titleId"], apps._title_id(self.entry[-1]))
        self.assertTrue(new["exactWindow"])
        self.assertFalse(new["paused"])
        self.assertEqual(approved, dict(requestId=self.ident, state="approved", grant=new["id"]))
        self.assertEqual(self.digest.call_count, 2)
        with self.assertRaises(PermissionError):
            self.approve(result["challenge"])
        with self.assertRaises(RuntimeError):
            self.request()
        self.save.assert_called_once()

    def test_requires_lower_case_plain_safe_names_and_valid_ids(self):
        for value in ("Sample.exe", ".exe", "dir/sub.exe", "a\nb.exe", "a.exe ", "a..exe", "a b.exe",
                      "a.bat", "cmd.exe", "chrome.exe", "password.exe", {}, None, 4):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.queue.request(self.policy, value, self.ident)
        for value in ("", None, 4, "b" * 16, self.ident + "\n"):
            with self.assertRaises(ValueError):
                self.queue.request(self.policy, self.name, value)
        self.candidates.assert_not_called()

    def test_pending_quota_duplicates_and_expiry_with_clock_rollback(self):
        self.request()
        with self.assertRaises(RuntimeError):
            self.queue.request(self.policy, self.name, "2"*32)
        with self.assertRaises(RuntimeError):
            self.queue.request(self.policy, "other.exe", self.ident)
        for i in range(7):
            self.queue.request(self.policy, f"sample{i}.exe", f"{i:032x}")
        with self.assertRaises(RuntimeError):
            self.queue.request(self.policy, "overflow.exe", "9"*32)
        self.wall.return_value = 0
        self.monotonic.return_value += 600
        with self.assertRaises(PermissionError):
            self.review()
        self.queue.request(self.policy, self.name, "2"*32)
        self.candidates.assert_not_called()

    def test_challenge_changes_each_review_and_invalidated_by_failed_review(self):
        self.request()
        for value in (None, "", "1"*32):
            with self.assertRaises(PermissionError):
                self.approve(value)
        old = self.review()["challenge"]
        fresh = self.review()["challenge"]
        self.assertNotEqual(old, fresh)
        with self.assertRaises(PermissionError):
            self.approve(old)
        self.candidates.side_effect = RuntimeError("private contents")
        with self.assertRaisesRegex(RuntimeError, "^inventory-unavailable$"):
            self.review()
        with self.assertRaisesRegex(PermissionError, "^review-required$"):
            self.approve(fresh)
        self.save.assert_not_called()

    def test_deny_before_review_never_inspects_windows_and_is_final(self):
        self.request()
        denied = self.queue.decide(self.policy, self.ident, "deny", None, self.save)
        self.assertEqual(denied, {"requestId": self.ident, "state": "denied"})
        with self.assertRaises(PermissionError):
            self.review()
        self.save.assert_not_called()
        self.candidates.assert_not_called()

    def test_elevated_status_is_reported_to_owner_only(self):
        def elevated(*, blocked):
            blocked.add((self.name, "elevated"))
            return []
        self.candidates.side_effect = elevated
        self.assertEqual(self.request()["state"], "pending")
        self.candidates.assert_not_called()
        with self.assertRaisesRegex(PermissionError, "^app-elevated$"):
            self.review()
        self.save.assert_not_called()

    def test_api_consent_is_bound_to_review_and_expires(self):
        self.request()
        issue = lambda challenge: self.queue.owner_consent(self.policy, self.ident, challenge, "1"*20)
        def consume(key):
            return self.queue.take_consent(self.ident, wire.sign(key, b"consent:", {"id": self.ident}))
        with self.assertRaises(PermissionError):
            issue("b"*32)
        challenge = self.review()["challenge"]
        first = issue(challenge)
        self.assertNotIn(first, repr(self.queue._pending))
        with self.assertRaises(PermissionError):
            issue(challenge)
        self.monotonic.return_value += 30
        with self.assertRaises(PermissionError):
            consume(first)
        second = issue(self.review()["challenge"])
        challenge = self.review()["challenge"]
        with self.assertRaises(PermissionError):
            consume(second)
        current = issue(challenge)
        with self.assertRaises(PermissionError):
            consume(first)
        proof, decision = consume(current)
        self.assertEqual(proof, current)
        self.assertNotEqual(proof, first)
        self.assertNotEqual(decision, challenge)
        with self.assertRaises(PermissionError):
            consume(current)
        self.digest.return_value = "a"*64
        with self.assertRaisesRegex(PermissionError, "^window-changed$"):
            self.approve(decision)
        self.save.assert_not_called()

    def test_review_declines_ambiguous_paths_blocked_sibling_and_minimized(self):
        self.request()
        for candidates in ([], [self.entry, self.entry],
                           [self.entry, (*self.entry[:2], "E:/Sample_Editor.exe", *self.entry[3:])]):
            self.candidates.side_effect = lambda **kw: candidates
            with self.assertRaises((PermissionError, RuntimeError)):
                self.review()

        def blocked_sibling(*, blocked):
            blocked.add(("Sample_Editor.exe", "multiple-windows"))
            return [self.entry]
        self.candidates.side_effect = blocked_sibling
        with self.assertRaises(PermissionError):
            self.review()
        self.candidates.side_effect = lambda **kw: [self.entry]

        def minimized(*args, for_picker=False):
            if not for_picker:
                raise RuntimeError("minimized")
            return self.entry[:2]
        self.resolve.side_effect = minimized
        with self.assertRaises(PermissionError):
            self.review()
        self.save.assert_not_called()

    def test_deny_unprintable_and_direction_control_titles(self):
        self.request()
        for title in ("one\nsecond", "one\033[H", "one\u202eexe", "\0", "\u2028", " "):
            self.entry = (*self.entry[:-1], title)
            with self.assertRaisesRegex(PermissionError, "^unsafe-title$"):
                self.review()

    def test_changes_between_review_and_decision_fail_closed(self):
        for target in ("process", "hwnd", "path", "class", "title", "hash", "pid-reuse",
                       "key", "sid", "identity", "paused-grant", "expired", "grant-limit"):
            with self.subTest(target=target):
                self.queue = approval.Queue()
                self.entry = (self.proc, 42, "D:/private/sample_editor.exe", "Editor", "Test document")
                self.proc.pid = 22
                self.proc.create_time.return_value = 10
                self.wall.return_value = 1000
                self.revision.return_value = "rev1"
                self.digest.return_value = "d"*64
                self.sid.return_value = "S-1-5-7"
                self.policy.update(sid=self.sid.return_value, appSnapshots=[])
                self.request()
                challenge = self.review()["challenge"]
                if target == "process":
                    self.proc.pid += 1
                elif target == "pid-reuse":
                    self.proc.create_time.return_value += 1
                elif target in ("hwnd", "path", "class", "title"):
                    entry = list(self.entry)
                    index, value = {"hwnd":(1, 45), "path":(2, "E:/sample_editor.exe"),
                                    "class":(3, "Other"), "title":(4, "Other")}[target]
                    entry[index] = value
                    self.entry = tuple(entry)
                elif target == "hash":
                    self.digest.return_value = "f"*64
                elif target == "key":
                    self.revision.return_value = "rev2"
                elif target == "sid":
                    self.policy["sid"] = "S-1-5-8"
                elif target == "identity":
                    self.sid.return_value = "S-1-5-8"
                elif target == "paused-grant":
                    self.policy["appSnapshots"] = [dict(name="Sample_Editor.exe", paused=True)]
                elif target == "expired":
                    self.wall.return_value = 1600
                elif target == "grant-limit":
                    self.policy["appSnapshots"] = [dict(name="Other.exe")] * apps.MAX_GRANTS
                with self.assertRaises((PermissionError, RuntimeError)):
                    self.approve(challenge)
                self.save.assert_not_called()

    def test_expiration_during_approval_and_write_failure_do_not_permit_replay(self):
        self.request()
        challenge = self.review()["challenge"]
        def delay(path):
            self.wall.return_value += 600
            return "d"*64
        self.digest.side_effect = delay
        with self.assertRaises(PermissionError):
            self.approve(challenge)
        self.save.assert_not_called()
        self.digest.side_effect = None
        self.ident = "2"*32
        self.request()
        challenge = self.review()["challenge"]
        self.save.side_effect = OSError("D:/private/access.dpapi")
        with self.assertRaisesRegex(RuntimeError, "^save-failed$"):
            self.approve(challenge)
        with self.assertRaises(PermissionError):
            self.approve(challenge)
        self.save.assert_called_once()

    def test_concurrent_approval_only_saves_once(self):
        self.request()
        challenge = self.review()["challenge"]
        with ThreadPoolExecutor(max_workers=2) as workers:
            attempts = [workers.submit(self.approve, challenge) for _ in range(2)]
        self.assertEqual(sum(item.exception() is None for item in attempts), 1)
        self.save.assert_called_once()
