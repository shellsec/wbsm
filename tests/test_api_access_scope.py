import unittest
from unittest.mock import patch

import main


class ApiAccessScopeTests(unittest.TestCase):
    def test_server_starts_on_loopback_until_network_scope_is_selected(self):
        with patch.object(main, "get_api_server_script_path", return_value="api.py"), patch.object(
            main, "load_api_config", return_value={"auth": {"enabled": True, "key": "test-custom-api-key"}}
        ), patch.object(main, "start_script") as launch:
            main.start_api_server()
            self.assertEqual(launch.call_args.kwargs["extra_args"], "--docs --host 127.0.0.1")
            main.start_api_server("network")
            self.assertEqual(launch.call_args.kwargs["extra_args"], "--docs --host 0.0.0.0")
            self.assertEqual(launch.call_args.kwargs["env_vars"], "API_KEY=test-custom-api-key")
            main.start_api_server("unexpected value")
            self.assertEqual(launch.call_args.kwargs["extra_args"], "--docs --host 127.0.0.1")

    def test_network_launch_requires_custom_key_and_authentication(self):
        with patch.object(main, "get_api_server_script_path", return_value="api.py"), patch.object(
            main, "read_api_server_launch_settings", return_value={
                "api_key": "change-me-in-production", "auth_enabled": True,
            }
        ) as settings, patch.object(main, "start_script") as launch:
            self.assertIsNone(main.start_api_server("network"))
            settings.return_value = {"api_key": "test-custom-api-key", "auth_enabled": False}
            self.assertIsNone(main.start_api_server("network"))
            launch.assert_not_called()
            main.start_api_server("local")
            self.assertIn("--no-auth", launch.call_args.kwargs["extra_args"])

    def test_explicit_default_key_consent(self):
        config={"auth":{"enabled":True,"key":"change-me-in-production","default_key_confirmed":True}}
        with patch.object(main,"get_api_server_script_path",return_value="api.py"), patch.object(
                main,"load_api_config",return_value=config), patch.object(main,"start_script") as launch:
            main.start_api_server("network")
            self.assertIn("--allow-default-key",launch.call_args.kwargs["extra_args"])
            self.assertNotIn("--no-auth",launch.call_args.kwargs["extra_args"])
            config["auth"]["default_key_confirmed"]=False
            launch.reset_mock()
            main.start_api_server("network")
            launch.assert_not_called()

    def test_legacy_saved_lan_address_does_not_override_local_scope(self):
        existing = {"call": {"base_url": "http://192.0.2.10:8765"}}
        with patch.object(main, "load_api_config", return_value=existing), patch.object(
            main, "read_api_server_launch_settings", return_value={"port": 8765, "auth_enabled": True}
        ):
            self.assertEqual(main.resolve_api_call_config()["base_url"], "http://127.0.0.1:8765")
            existing["access_scope"] = "network"
            self.assertEqual(main.resolve_api_call_config("192.0.2.10")["base_url"], existing["call"]["base_url"])

    def test_copied_mcp_url_reflects_running_process_not_pending_scope(self):
        app = object.__new__(main.BatchManagerApp)
        app._api_config = {"access_scope": "network"}
        with patch.object(app, "_api_running_host", return_value="127.0.0.1"), patch.object(
            main, "read_api_server_launch_settings", return_value={"port": 8765}
        ):
            self.assertEqual(app._mcp_url([123]), "http://127.0.0.1:8765/mcp")

    def test_task_api_handoff_uses_running_arguments_and_omits_credentials(self):
        app = object.__new__(main.BatchManagerApp)
        with patch.object(app, "_get_api_server_pids_for_ui", return_value=[123]), patch.object(
            main, "get_api_server_script_path", return_value="api.py"
        ), patch.object(main, "read_api_server_launch_settings", return_value={
            "port": 8765, "auth_enabled": True, "api_key": "file-key",
        }), patch.object(main.psutil, "Process") as process:
            process.return_value.cmdline.return_value = [
                "python", "api.py", "--host=127.0.0.1", "--port", "8877", "--api-key", "process-key",
            ]
            self.assertEqual(app._api_connection_handoff(), {
                "status": "process-running", "accessScope": "local", "port": 8877,
                "targetLocalBaseUrl": "http://127.0.0.1:8877",
                "targetLocalMcpUrl": "http://127.0.0.1:8877/mcp",
                "authEnabled": True, "authHeader": "X-API-Key",
            })

    def test_task_api_handoff_distinguishes_stopped_from_ambiguous(self):
        app = object.__new__(main.BatchManagerApp)
        with patch.object(app, "_get_api_server_pids_for_ui", return_value=[]):
            self.assertEqual(app._api_connection_handoff(), {"status": "stopped"})
        with patch.object(app, "_get_api_server_pids_for_ui", return_value=[123, 456]):
            self.assertEqual(app._api_connection_handoff(), {"status": "unknown"})
