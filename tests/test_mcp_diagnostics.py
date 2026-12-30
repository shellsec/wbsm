import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import main
import WindowsBatchScriptManager_api_server as api

class MCPDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.patch = patch.object(main, 'CONFIG_PATH', self.root / 'tasks.json')
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.items = [{'id': 1, 'name': '中文任务'}]

    def test_unicode_tail_and_read_only(self):
        logs = self.root / 'logs'
        logs.mkdir()
        path = logs / '中文任务_123.log'
        content = '第一行\n第二行\n第三行\n'
        path.write_text(content, encoding='utf-8')
        result = main.read_task_diagnostics(self.items, '1', lines=2)
        self.assertEqual(result['text'], '第二行\n第三行')
        self.assertTrue(result['truncated'])
        self.assertEqual(path.read_text(encoding='utf-8'), content)

    def test_output_is_bounded(self):
        logs = self.root / 'logs'
        logs.mkdir()
        (logs / '中文任务_123.log').write_bytes(b'x' * 100000 + b'\nlast\n')
        result = main.read_task_diagnostics(self.items, '1')
        self.assertEqual(result['text'], 'last')
        self.assertTrue(result['truncated'])

    def test_absent_log_and_history_are_not_success(self):
        self.assertFalse(main.read_task_diagnostics(self.items, '1')['available'])
        with patch.object(main, 'load_history', return_value={}):
            self.assertIsNone(main.read_task_diagnostics(self.items, '1', result_only=True)['record'])
        self.assertFalse((self.root / 'logs').exists())

    def test_ambiguous_names_and_paths_rejected(self):
        with self.assertRaises(ValueError):
            main.read_task_diagnostics(self.items * 2, '中文任务')
        with self.assertRaises(ValueError):
            main.read_task_diagnostics(self.items, '../secret')
        with self.assertRaises(ValueError):
            main.read_task_diagnostics(self.items, '1', lines=True)

    def test_record_fields_are_filtered(self):
        record = {'exit_code': 2, 'status': 'failed', 'env_vars': 'SECRET'}
        with patch.object(main, 'load_history', return_value={1: [record]}):
            result = main.read_task_diagnostics(self.items, '1', result_only=True)
        self.assertEqual(result['record']['exit_code'], 2)
        self.assertNotIn('env_vars', result['record'])

    def test_mcp_validation_and_cli(self):
        for arguments in ({'id': '1', 'lines': 0}, {'id': '1', 'lines': True}, {'id': '1', 'path': 'secret'}, {'id': 1}):
            with patch.object(api, 'run_cli') as run:
                self.assertTrue(api.execute_mcp_tool('get_task_logs', arguments)[1])
                run.assert_not_called()
        with patch.object(api, 'run_cli', return_value=('{}', '', 0)) as run:
            self.assertFalse(api.execute_mcp_tool('get_task_logs', {'id': '1', 'lines': 20})[1])
            run.assert_called_once_with('--task-log', '1', '--log-lines', '20')

    def test_apache_source_info_matches_version(self):
        text, error = api.execute_mcp_tool('get_source_info', {})
        self.assertFalse(error)
        info = json.loads(text)
        self.assertEqual(info['license'], 'Apache-2.0')
        self.assertIn(api.__version__, info['source'])
        self.assertTrue(info['source'].endswith('-source.zip'))

    def test_mcp_transport_rejects_untrusted_host_and_origin_even_without_auth(self):
        from types import SimpleNamespace

        def request(host, origin=None, address="127.0.0.1"):
            headers = {"host": host}
            if origin is not None:
                headers["origin"] = origin
            return SimpleNamespace(headers=headers, scope={"server": (address, 8765)},
                                   url=SimpleNamespace(scheme="http"))

        with patch.object(api, "DISABLE_AUTH", True):
            api.require_mcp_auth(request("127.0.0.1:8765"))
            api.require_mcp_auth(request("192.0.2.10:8765", "http://192.0.2.10:8765", "192.0.2.10"))
            for invalid in (request("untrusted.example:8765"),
                            request("127.0.0.1:8765", "http://untrusted.example"),
                            request("127.0.0.1:8765", "null")):
                with self.assertRaises(api.HTTPException) as error:
                    api.require_mcp_auth(invalid)
                self.assertEqual(error.exception.status_code, 403)

    def test_network_cli_rejects_no_auth_and_default_key(self):
        for args in ([], ["--no-auth", "--api-key", "test-custom-api-key"]):
            with patch.object(api, "API_KEY", "change-me-in-production"), patch.object(
                api, "DISABLE_AUTH", False
            ), patch.object(api.sys, "argv", ["server.py", "--host", "0.0.0.0", *args]), patch(
                "sys.stderr"
            ):
                with self.assertRaises(SystemExit) as error:
                    api.main()
                self.assertEqual(error.exception.code, 2)

    def test_public_docs_do_not_disclose_api_key(self):
        from types import SimpleNamespace
        request = SimpleNamespace(headers={'host': 'localhost:8765'}, url=SimpleNamespace(port=8765))
        with patch.object(api, 'API_KEY', 'private-test-secret'), patch.object(api, 'DISABLE_AUTH', False), patch.object(api, 'get_lan_ip', return_value='127.0.0.1'):
            html = api.build_docs_html(request)
        self.assertNotIn('private-test-secret', html)
        self.assertIn('YOUR_API_KEY', html)

    def test_diagnostics_key_visibility(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Optional Playwright browser test")

        with sync_playwright() as web:
            if not Path(web.chromium.executable_path).is_file():
                self.skipTest("Playwright Chromium is unavailable")
            browser = web.chromium.launch()
            page = browser.new_page(viewport={"width": 360, "height": 720})
            config = {"authEnabled": False}
            requests = []

            def mock_diagnostics(route):
                requests.append(route.request.headers.get("x-api-key"))
                route.fulfill(json={})

            page.route("**/*", lambda route: route.abort())
            page.route("**/host/diagnostics", mock_diagnostics)
            page.route("http://127.0.0.1/", lambda route: route.fulfill(
                content_type="text/html", body=api.DOCS_HTML.replace("__CFG_JSON__", json.dumps(config))
            ))
            page.goto("http://127.0.0.1/")
            key = page.locator("#diagKey")
            toggle = page.locator("#diagKeyToggle")
            self.assertTrue(key.is_disabled())
            self.assertTrue(toggle.is_disabled())
            config["authEnabled"] = True
            page.reload()
            self.assertEqual(key.get_attribute("type"), "password")
            self.assertEqual(key.input_value(), "")
            key.fill("test-key")
            for action in ("click", "visibilitychange", "pagehide", "submit"):
                with self.subTest(action=action):
                    self.assertEqual(toggle.inner_text(), "查看密钥")
                    toggle.click()
                    self.assertEqual(key.get_attribute("type"), "text")
                    self.assertEqual(toggle.inner_text(), "隐藏密钥")
                    self.assertEqual(requests, [])
                    if action == "click":
                        toggle.click()
                    elif action == "visibilitychange":
                        page.evaluate("""() => {
                            Object.defineProperty(document, 'hidden', {value:true, configurable:true});
                            document.dispatchEvent(new Event('visibilitychange'));
                            delete document.hidden;
                        }""")
                    elif action == "pagehide":
                        page.evaluate("window.dispatchEvent(new Event('pagehide'))")
                    else:
                        key.press("Enter")
                        page.wait_for_selector("#diagCopy:enabled")
                    self.assertEqual(key.get_attribute("type"), "password")
                    self.assertEqual(toggle.inner_text(), "查看密钥")
                    self.assertEqual(key.input_value(), "test-key")
            self.assertEqual(requests, ["test-key"])
            self.assertNotIn("test-key", page.content())
            browser.close()

    def test_name_collision_does_not_leak_another_log(self):
        items = [{'id': 1, 'name': 'same?'}, {'id': 2, 'name': 'same*'}]
        with self.assertRaises(ValueError):
            main.read_task_diagnostics(items, '1')

    def test_ssh_enrollment_requires_both_credentials_and_rejects_extra_arguments(self):
        enrollment_key = "separate-ssh-enrollment-test-key"
        body = {"account": "wbsm-test", "publicKey": "ssh-ed25519 AAAA demo"}
        result = {"account": "wbsm-test", "importedKeyFingerprint": "SHA256:example"}
        with patch.multiple(api, API_KEY="non-default-api-secret", SSH_ENROLLMENT_KEY=enrollment_key,
                            DISABLE_AUTH=False), patch.object(api, "run_cli", return_value=(json.dumps(result), "", 0)) as cli:
            app = api.create_app()
            endpoint = next(route.endpoint for route in app.routes if route.path == "/remote-access/ssh-keys")
            for api_key, enroll_key in (("wrong", enrollment_key), ("non-default-api-secret", None)):
                with self.assertRaises(api.HTTPException) as error:
                    endpoint(body, api_key, enroll_key)
                self.assertEqual(error.exception.status_code, 401)
            self.assertEqual(api.enroll_ssh_key({**body, "action": "disable"}, enrollment_key)["status"], 400)
            cli.assert_not_called()
            self.assertEqual(endpoint(body, "non-default-api-secret", enrollment_key), result)
            command, encoded = cli.call_args.args
            self.assertEqual(command, "--import-ssh-public-key")
            self.assertEqual(json.loads(base64.b64decode(encoded)), body)
            text, failed = api.execute_mcp_tool("import_ssh_public_key", body, enrollment_key)
            self.assertFalse(failed)
            self.assertEqual(json.loads(text), result)
            with patch.object(api, "DISABLE_AUTH", True):
                self.assertEqual(api.enroll_ssh_key(body, enrollment_key)["status"], 403)

if __name__ == '__main__':
    unittest.main()
