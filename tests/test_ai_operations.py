from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_operations import (list_reviewable_operations, OperationConflict, read_operation, record_running_operation, recover_interrupted_operations,
                           reserve_operation, task_launch_guard, transition_operation)


class AiOperationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "operations.sqlite"
        self.intent = {
            "actor": "requester", "request_key": "retry-key", "action": "restart",
            "target": "42", "parameters": {},
        }
        receipt, self.created = reserve_operation(self.database, **self.intent)
        self.operation_id = receipt["operationId"]

    def transition(self, event, actor="requester", **kwargs):
        return transition_operation(self.database, self.operation_id, actor=actor, event=event, **kwargs)

    def test_list_and_detail_expire_without_an_execution_attempt(self):
        now = time.time()
        self.transition("request_approval", expires_at=now + 20)
        self.transition("approve", actor="reviewer")
        with patch("ai_operations.time.time", return_value=now + 20):
            self.assertEqual(list_reviewable_operations(self.database)[0]["status"], "expired")
            self.assertEqual(read_operation(self.database, self.operation_id)["status"], "expired")

    def test_pending_request_stays_visible_after_history_limit(self):
        self.transition("request_approval", expires_at=time.time() + 300)
        with sqlite3.connect(self.database) as db:
            db.executemany("INSERT INTO operations VALUES (?, 'owner', ?, 'digest', 'start', '9', 'succeeded', ?)",
                           [(str(i), str(i), time.time() + i) for i in range(260)])
        rows = list_reviewable_operations(self.database)
        self.assertEqual(rows[0]["operationId"], self.operation_id)
        self.assertEqual(len(rows), 251)

    def test_changed_requester_cannot_read_receipt(self):
        self.transition("request_approval", expires_at=time.time() + 60)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE operations SET actor='other'")
        with self.assertRaises(OperationConflict):
            read_operation(self.database, self.operation_id, actor="other")

    def test_retry_returns_same_operation_and_conflicting_intent_is_rejected(self):
        self.assertTrue(self.created)
        receipt, created = reserve_operation(self.database, **self.intent)
        self.assertFalse(created)
        self.assertEqual(receipt["operationId"], self.operation_id)
        with self.assertRaises(OperationConflict):
            reserve_operation(self.database, **(self.intent | {"target": "43"}))

    def test_approval_can_be_claimed_once_under_concurrency(self):
        with patch("ai_operations.time.time", return_value=10):
            self.assertEqual(self.transition("request_approval", expires_at=60), "pending_approval")
            self.assertIsNone(self.transition("claim_without_approval"))
            self.assertEqual(self.transition("approve", actor="reviewer"), "approved")
            self.assertIsNone(self.transition("claim", actor="other"))
            with ThreadPoolExecutor(max_workers=8) as pool:
                claims = list(pool.map(lambda _: self.transition("claim"), range(16)))
            self.assertEqual(claims.count("executing"), 1)
            self.assertEqual(claims.count(None), 15)
            self.assertEqual(self.transition("succeed"), "succeeded")
        receipt, _ = reserve_operation(self.database, **self.intent)
        self.assertEqual(receipt["status"], "succeeded")

    def test_approval_that_expires_before_claim_cannot_execute(self):
        with patch("ai_operations.time.time", return_value=10):
            self.transition("request_approval", expires_at=60)
            self.transition("approve", actor="reviewer")
        with patch("ai_operations.time.time", return_value=60):
            self.assertEqual(self.transition("claim"), "expired")
            self.assertIsNone(self.transition("claim"))

    def test_owner_can_read_ordered_events_without_exposing_request_parameters(self):
        with patch("ai_operations.time.time", return_value=10):
            self.transition("request_approval", expires_at=60)
            self.transition("approve", actor="reviewer")
            self.transition("claim")
            self.transition("fail")
        self.assertIsNone(read_operation(self.database, self.operation_id, actor="other"))
        receipt = read_operation(self.database, self.operation_id, actor="requester")
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual([event["event"] for event in receipt["events"]],
                         ["request_approval", "approve", "claim", "fail"])
        self.assertNotIn("request_key", receipt)
        self.assertNotIn("parameters", receipt)

    def test_query_does_not_create_a_database(self):
        missing = self.database.with_name("missing.sqlite")
        self.assertIsNone(read_operation(missing, self.operation_id))
        self.assertFalse(missing.exists())

    def test_approval_checks_current_task_configuration(self):
        with patch("ai_operations.time.time", return_value=10):
            self.transition("request_approval", expires_at=60)
            with self.assertRaises(OperationConflict):
                self.transition("approve", actor="reviewer", parameters={"path": "changed.cmd"})
            self.assertEqual(read_operation(self.database, self.operation_id)["status"], "pending_approval")
            self.assertEqual(self.transition("approve", actor="reviewer", parameters={}), "approved")

    def test_requester_cannot_approve_own_operation(self):
        with patch("ai_operations.time.time", return_value=10):
            self.transition("request_approval", expires_at=60)
            self.assertIsNone(self.transition("approve"))
            self.assertEqual(read_operation(self.database, self.operation_id)["status"], "pending_approval")

    def test_approved_status_without_approval_event_cannot_execute(self):
        with patch("ai_operations.time.time", return_value=10):
            self.transition("request_approval", expires_at=60)
            with sqlite3.connect(self.database) as connection:
                connection.execute("UPDATE operations SET status = 'approved' WHERE id = ?", (self.operation_id,))
            with self.assertRaises(OperationConflict):
                self.transition("claim")

    def test_modified_approval_event_cannot_execute(self):
        with patch("ai_operations.time.time", return_value=10):
            self.transition("request_approval", expires_at=60)
            self.transition("approve", actor="reviewer")
            with sqlite3.connect(self.database) as connection:
                connection.execute("UPDATE operation_events SET actor = 'different-reviewer' WHERE event = 'approve'")
            with self.assertRaisesRegex(OperationConflict, "integrity"):
                self.transition("claim")
            with self.assertRaisesRegex(OperationConflict, "integrity"):
                read_operation(self.database, self.operation_id)

    def test_modified_execution_result_is_not_returned(self):
        with patch("ai_operations.time.time", return_value=10):
            self.transition("request_approval", expires_at=60)
            self.transition("approve", actor="reviewer")
            self.transition("claim")
            self.transition("succeed", result={"exitCode": 0})
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE operation_results SET result_json = ?", ('{"exitCode":7}',))
        with self.assertRaisesRegex(OperationConflict, "result failed integrity"):
            read_operation(self.database, self.operation_id)

    def test_second_operation_waits_until_first_records_its_process(self):
        second, _ = reserve_operation(self.database, **(self.intent | {"request_key": "another"}))
        second_id = second["operationId"]
        with patch("ai_operations.time.time", return_value=10):
            for operation_id in (self.operation_id, second_id):
                transition_operation(self.database, operation_id, actor="requester",
                                     event="request_approval", expires_at=60)
                transition_operation(self.database, operation_id, actor="reviewer", event="approve")
            self.assertEqual(self.transition("claim"), "executing")
            self.assertIsNone(transition_operation(self.database, second_id, actor="requester", event="claim"))
            self.assertEqual(read_operation(self.database, second_id)["status"], "approved")
            record_running_operation(self.database, self.operation_id, {"runId": "a" * 32, "pid": 42})
            self.assertEqual(transition_operation(self.database, second_id, actor="requester",
                                                  event="claim"), "executing")

    def test_launch_lock_blocks_same_task_but_not_other_tasks(self):
        instance = self.database.parent
        with task_launch_guard(instance, 42) as first:
            self.assertTrue(first)
            with task_launch_guard(instance, 42) as duplicate, task_launch_guard(instance, 43) as independent:
                self.assertFalse(duplicate)
                self.assertTrue(independent)
        with task_launch_guard(instance, 42) as retry:
            self.assertTrue(retry)

    def test_recovery_distinguishes_unknown_worker_from_confirmed_exit(self):
        with patch("ai_operations.time.time", return_value=10):
            self.transition("request_approval", expires_at=60)
            self.transition("approve", actor="reviewer")
            self.transition("claim", worker=(15, 8.0))
        self.assertEqual(recover_interrupted_operations(self.database, lambda pid, created: None), 0)
        self.assertEqual(recover_interrupted_operations(self.database, lambda pid, created: False), 1)
        self.assertEqual(recover_interrupted_operations(self.database, lambda pid, created: False), 0)
        receipt = read_operation(self.database, self.operation_id)
        self.assertEqual(receipt["status"], "interrupted")
        self.assertEqual(receipt["events"][-1]["event"], "worker_interrupted")
        self.assertIsNone(self.transition("claim"))

    @unittest.skipUnless(sys.platform == "win32", "Windows task execution")
    def test_approved_windows_process_is_run_once_and_has_exact_receipt(self):
        import main

        if not main.HAS_PSUTIL:
            self.skipTest("Process identity verification requires psutil")
        root = self.database.parent
        script = root / "receipt_probe.py"
        script.write_text(
            "import os\n"
            "from pathlib import Path\n"
            "artifact = Path(os.environ['WBSM_ARTIFACT_DIR']) / 'report.txt'\n"
            "artifact.write_text('receipt', encoding='ascii')\n"
            "print('exact execution log')\n",
            encoding="utf-8",
        )
        log = root / "logs" / "receipt_1.log"
        log.parent.mkdir()
        task = {"id": 42, "name": "Receipt probe", "path": str(script), "script_type": "python",
                "interpreter": sys.executable, "work_dir": str(root)}
        database = root / "ai_operations.sqlite3"
        actor = "api:shared"
        operation, _ = reserve_operation(database, actor=actor, request_key="receipt-probe",
                                         action="start", target="42", parameters=task)
        operation_id = operation["operationId"]
        transition_operation(database, operation_id, actor=actor, event="request_approval",
                             expires_at=time.time() + 60)
        transition_operation(database, operation_id, actor="desktop:tester", event="approve", parameters=task)
        for _ in range(2):
            main.execute_approved_task_operation(database, operation_id, task, lambda: {}, lambda _: str(log))
        result = read_operation(database, operation_id, actor=actor)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual([event["event"] for event in result["events"]],
                         ["request_approval", "approve", "claim", "succeed"])
        self.assertEqual(len(list((root / "run-artifacts").iterdir())), 1)
        with patch.object(main, "CONFIG_PATH", root / "tasks.json"):
            receipt = main.read_execution_receipt(result["result"]["runId"], actor=actor)
        self.assertEqual(receipt["operationId"], operation_id)
        self.assertEqual(receipt["run"]["exit_code"], 0)
        self.assertEqual(receipt["log_tail"], "exact execution log")
        self.assertEqual(receipt["artifacts"], [{"name": "report.txt", "size": 7, "sha256": __import__("hashlib").sha256(b"receipt").hexdigest()}])
