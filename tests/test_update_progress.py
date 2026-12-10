import hashlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import main
import program_update

class UpdateProgressTests(unittest.TestCase):
    def test_missing_frozen_runtime_stops_update_before_download(self):
        with TemporaryDirectory() as directory, patch.object(
            program_update.sys, "frozen", True, create=True,
        ), patch.object(program_update.sys, "_MEIPASS", directory, create=True):
            with self.assertRaisesRegex(RuntimeError, "Close and reopen WBSM"):
                program_update.stage_update(Mock(), Mock())
            (Path(directory) / "base_library.zip").touch()
            program_update.require_update_runtime()

    def test_update_snapshot_is_consumed_once(self):
        with TemporaryDirectory() as directory:
            executable = Path(directory) / "wbsm.exe"
            staged = Path(directory) / ".wbsm-update-check.exe"
            records = [{"id": 1, "path": "worker.cmd", "pid": 123, "created": 10.0}]
            program_update.write_running_tasks(staged, records)
            snapshot = program_update.task_snapshot_path(staged)
            with patch.dict(program_update.os.environ, {"WBSM_UPDATE_TASKS": str(snapshot)}):
                self.assertEqual(program_update.read_running_tasks(executable), records)
                self.assertIsNone(program_update.read_running_tasks(executable))
            self.assertFalse(snapshot.exists())

    def test_download_reports_bytes_and_verification(self):
        data = b'update package'
        response = io.BytesIO(data)
        response.headers = {'Content-Length': str(len(data))}
        events = []
        with patch.object(program_update, '_open', return_value=response):
            output = io.BytesIO()
            program_update._download_package('https://github.com/test', output, hashlib.sha256(data).hexdigest(), progress=lambda stage, details: events.append((stage, details)))
        self.assertEqual(output.getvalue(), data)
        self.assertEqual(events[0][0], 'download')
        self.assertEqual(events[0][1]['bytes'], len(data))
        self.assertEqual(events[0][1]['total'], len(data))
        self.assertEqual(events[-1][0], 'verifying')

    def test_failure_is_visible_in_status_and_log(self):
        app = main.BatchManagerApp.__new__(main.BatchManagerApp)
        app.status_var = Mock()
        app._append_disk_cleanup_log = Mock()
        app._show_update_progress('failed', {'error': 'timed out'})
        message = app.status_var.set.call_args.args[0]
        self.assertIn('timed out', message)
        app._append_disk_cleanup_log.assert_called_once_with(message)

if __name__ == '__main__':
    unittest.main()
