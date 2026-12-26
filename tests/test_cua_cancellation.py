"""Cancellation of the standard-user Cua catalog probe, using only fake workers."""
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch

import cua_runtime as rt


class ProbeCancellationTests(unittest.TestCase):
    def setUp(self):
        self.exe = Path("fixture/cua-driver.exe")
        self.stop = threading.Event()
        self.worker = Mock(returncode=None)
        self.worker.poll.side_effect = lambda: self.worker.returncode
        spawn = patch.object(rt, "_spawn", return_value=nullcontext(self.worker))
        self.spawn = spawn.start()
        self.addCleanup(spawn.stop)

    def test_already_stopped_or_revoked_by_guard_never_launches(self):
        guard = Mock(side_effect=self.stop.set)
        self.stop.set()
        with self.assertRaisesRegex(RuntimeError, "session stopped"):
            rt.check_stdio(self.exe, 10, stop=self.stop, guard=guard)
        guard.assert_not_called()
        self.stop.clear()
        with self.assertRaisesRegex(RuntimeError, "session stopped"):
            rt.check_stdio(self.exe, 10, stop=self.stop, guard=guard)
        guard.assert_called_once()
        self.spawn.assert_not_called()

    def test_stop_during_launch_terminates_worker_before_sending(self):
        def launch(*_):
            self.stop.set()
            return nullcontext(self.worker)
        self.spawn.side_effect = launch
        with self.assertRaisesRegex(RuntimeError, "session stopped"):
            rt.check_stdio(self.exe, 10, stop=self.stop)
        self.worker.terminate.assert_called_once()
        self.worker.communicate.assert_not_called()
        self.spawn.assert_called_once()

    def test_stop_on_busy_executable_cancels_backoff(self):
        def busy(*_):
            self.stop.set()
            exc = PermissionError("busy")
            exc.winerror = 32
            raise exc
        self.spawn.side_effect = busy
        with patch.object(rt.time, "sleep") as sleep, self.assertRaisesRegex(RuntimeError, "session stopped"):
            rt.check_stdio(self.exe, 10, stop=self.stop)
        sleep.assert_not_called()
        self.spawn.assert_called_once()

    def test_stop_interrupts_blocked_communication_without_retry(self):
        for broken_pipe in (False, True):
            with self.subTest(broken_pipe=broken_pipe):
                self.stop.clear()
                self.worker.reset_mock()
                self.worker.returncode = None
                self.spawn.reset_mock()
                terminated = threading.Event()
                def terminate():
                    self.worker.returncode = rt.DLL_INIT_FAILED
                    terminated.set()
                def communicate(*, input, timeout):
                    self.assertEqual(timeout, 15)
                    self.stop.set()
                    self.assertTrue(terminated.wait(1), "Cancellation did not interrupt the probe")
                    if broken_pipe:
                        raise BrokenPipeError()
                    return b"", None
                self.worker.terminate.side_effect = terminate
                self.worker.communicate.side_effect = communicate
                with self.assertRaisesRegex(RuntimeError, "session stopped"):
                    rt.check_stdio(self.exe, 10, stop=self.stop)
                self.spawn.assert_called_once()
                self.worker.terminate.assert_called_once()
                self.worker.communicate.assert_called_once()
                self.worker.kill.assert_not_called()

    def test_normal_timeout_still_kills_and_waits_for_probe(self):
        self.worker.communicate.side_effect = subprocess.TimeoutExpired("probe", 15)
        with self.assertRaisesRegex(RuntimeError, r"Timed out \(15s\)"):
            rt.check_stdio(self.exe, 10, stop=self.stop)
        self.worker.kill.assert_called_once()
        self.worker.wait.assert_called_once_with(timeout=3)
        self.worker.terminate.assert_not_called()
        self.spawn.assert_called_once()

    def test_success_returns_schema_without_terminating_worker(self):
        schema = {"name": "computer", "inputSchema": {"properties": {}}}
        hello = {"serverInfo": {"name": "cua-driver", "version": rt.VERSION}}
        output = b"".join((json.dumps({"id": i, "result": data}) + "\n").encode()
                          for i, data in enumerate((hello, {"tools": [schema]}), 1))
        self.worker.communicate.return_value = (output, None)
        self.worker.returncode = 0
        with patch.object(rt, "expected_version", return_value=rt.VERSION):
            self.assertEqual(rt.check_stdio(self.exe, 10, stop=self.stop, return_schema=True), schema)
        self.worker.terminate.assert_not_called()
        self.worker.kill.assert_not_called()
