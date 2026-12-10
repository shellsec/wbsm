import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError
import zipfile

import browser_runtime
import desktop_mcp


class BrowserRuntimeTests(unittest.TestCase):
    def test_handoff_separates_local_service_from_client_verification(self):
        if os.name != "nt":
            self.skipTest("Windows remote access")
        import remote_access

        connection = {"host": "windows", "account": "ops", "enabled": True, "ports": [5020]}
        with patch.object(remote_access, "_browser_handoff", return_value={"status": "not-ready"}):
            handoff = remote_access._connection_handoff(
                connection, service_status="Running", task_api={"status": "stopped"},
            )
        self.assertEqual(handoff["accessStatus"], {
            "route": "configured-addresses",
            "openSshService": "Running",
            "clientVerification": "pending",
            "sshForwarding": "disabled",
        })
        self.assertEqual(handoff["taskApi"], {"status": "stopped"})
        self.assertEqual(handoff["sshCommands"], ["ssh -p 5020 -l ops windows"])

    def test_tailscale_handoff_uses_selected_private_endpoints_only(self):
        if os.name != "nt":
            self.skipTest("Windows remote access")
        import remote_access

        connection = {"host": "windows", "account": "ops", "addresses": ["192.168.1.10"],
                      "ports": [5020], "hostKeyFingerprints": ["test fingerprint"]}
        with patch.object(remote_access, "_browser_handoff", return_value={"status": "not-ready"}):
            normal = remote_access._connection_handoff(connection)
            tail = remote_access._connection_handoff(connection, tailscale={
                "name": "windows.example.ts.net", "address": "100.101.20.30",
            })
        self.assertEqual(normal["sshCommands"], ["ssh -p 5020 -l ops 192.168.1.10"])
        self.assertEqual(tail["sshCommands"], [
            "ssh -p 5020 -l ops windows.example.ts.net", "ssh -p 5020 -l ops 100.101.20.30",
        ])
        self.assertEqual(tail["sftpCommands"][0], "sftp -P 5020 ops@windows.example.ts.net")
        self.assertEqual(tail["hostKeyFingerprints"], connection["hostKeyFingerprints"])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_desktop_mcp_copy_uses_installed_executable_only_after_verification(self):
        executable = desktop_mcp.executable(self.root)
        executable.parent.mkdir(parents=True)
        executable.touch()
        with patch.object(desktop_mcp.shutil, "which", return_value=None):
            draft = desktop_mcp.config(self.root)["mcpServers"]["windows-mcp"]
            self.assertEqual(draft["command"], "uvx")
            self.assertEqual(draft["args"], [desktop_mcp.PACKAGE, "serve"])
        with patch.object(desktop_mcp, "verify", return_value=21) as verify:
            self.assertEqual(desktop_mcp.install(self.root, lambda *_: None), executable)
            verify.assert_called_once()
        ready = desktop_mcp.config(self.root)["mcpServers"]["windows-mcp"]
        self.assertEqual(ready["command"], str(executable))
        self.assertEqual(ready["args"], ["serve"])

    def test_desktop_mcp_uninstall_removes_only_its_runtime(self):
        root = self.root / "Windows-MCP"
        executable = desktop_mcp.executable(root)
        executable.parent.mkdir(parents=True)
        executable.touch()
        executable.with_suffix(".verified").touch()
        (root / "python").mkdir()
        unrelated = root / "user-settings.json"
        unrelated.write_text("{}")
        browser = self.root / "Browser"
        browser.mkdir()

        self.assertTrue(desktop_mcp.has_installation(root))
        desktop_mcp.uninstall(root)
        desktop_mcp.uninstall(root)

        self.assertFalse(desktop_mcp.has_installation(root))
        self.assertFalse(desktop_mcp.is_ready(root))
        self.assertTrue(unrelated.is_file())
        self.assertTrue(browser.is_dir())

    def install(self, contents, version, probe, *, checksum=None, name="browser.exe"):
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(name, contents)
        payload = package.getvalue()
        download = io.BytesIO(payload)
        download.geturl = lambda: "https://example.test/browser.zip"
        manifest = {
            "version": version,
            "artifacts": [{
                "name": "browser",
                "url": download.geturl(),
                "sha256": checksum or hashlib.sha256(payload).hexdigest(),
                "directory": "browser",
                "format": "zip",
            }],
        }
        with patch.object(browser_runtime, "urlopen", return_value=download):
            return browser_runtime.install(self.root, manifest, probe, lambda *_: None)

    def test_only_verified_runtime_replaces_active_pointer(self):
        def probe(runtime):
            self.assertEqual((runtime / "browser/browser.exe").read_bytes(), b"first")

        active = self.install(b"first", "1", probe)

        def broken_probe(runtime):
            raise RuntimeError("Cannot launch under the remote account")

        with self.assertRaisesRegex(RuntimeError, "Cannot launch"):
            self.install(b"second", "2", broken_probe)
        self.assertEqual(json.loads((self.root / "active.json").read_text()), active)
        self.assertEqual([path.name for path in self.root.glob("runtime-*")], [active["directory"]])

    def test_bad_checksum_never_reaches_probe(self):
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            self.install(b"unverified", "1", lambda _: self.fail("probe called"), checksum="0" * 64)
        self.assertFalse((self.root / "active.json").exists())

    def test_archive_cannot_escape_staging(self):
        with self.assertRaisesRegex(ValueError, "Invalid browser archive member"):
            self.install(b"bad path", "1", lambda _: self.fail("probe called"), name="..\\escape.exe")
        self.assertEqual([path.name for path in self.root.iterdir()], ["runtime.lock"])

    def test_uninstall_cannot_interrupt_installation_probe(self):
        def probe(runtime):
            with self.assertRaisesRegex(OSError, "Another WBSM window"):
                browser_runtime.uninstall(self.root)
            self.assertTrue((runtime / "browser/browser.exe").is_file())

        active = self.install(b"verified browser", "1", probe)
        self.assertEqual(browser_runtime.active_runtime(self.root), active)

    def test_detects_only_machine_wide_browser_locations(self):
        program_files = self.root / "Program Files"
        chrome = program_files / "Google/Chrome/Application/chrome.exe"
        chrome.parent.mkdir(parents=True)
        chrome.touch()
        with patch.dict(os.environ, {
            "ProgramW6432": str(program_files),
            "ProgramFiles": str(program_files),
            "ProgramFiles(x86)": str(self.root / "other"),
        }, clear=True):
            self.assertEqual(browser_runtime.system_browsers(), (chrome,))

    def test_edge_in_x86_program_files_precedes_chrome_in_x64(self):
        program_files = self.root / "Program Files"
        program_files_x86 = self.root / "Program Files (x86)"
        chrome = program_files / "Google/Chrome/Application/chrome.exe"
        edge = program_files_x86 / "Microsoft/Edge/Application/msedge.exe"
        for browser in (chrome, edge):
            browser.parent.mkdir(parents=True)
            browser.touch()
        with patch.dict(os.environ, {
            "ProgramW6432": str(program_files),
            "ProgramFiles": str(program_files),
            "ProgramFiles(x86)": str(program_files_x86),
        }, clear=True):
            self.assertEqual(browser_runtime.system_browsers(), (edge, chrome))

    def test_missing_active_directory_is_not_ready(self):
        (self.root / "active.json").write_text('{"directory":"runtime-gone","version":"1"}')
        self.assertIsNone(browser_runtime.active_runtime(self.root))

    def test_working_system_browser_skips_browser_download(self):
        chrome = self.root / "chrome.exe"
        probed = []
        with patch.object(browser_runtime, "system_browsers", return_value=(chrome,)), patch.object(
            browser_runtime, "urlopen", side_effect=AssertionError("unexpected download")
        ):
            record = browser_runtime.install(
                self.root, {"version": "1", "artifacts": [], "browser": {}},
                lambda _, executable: probed.append(executable), lambda *_: None,
            )
        self.assertEqual(probed, [chrome])
        self.assertEqual(record["browserSource"], "system")

    def test_offline_install_verifies_inner_archive_without_network(self):
        artifact = io.BytesIO()
        with zipfile.ZipFile(artifact, "w") as package:
            package.writestr("browser.exe", b"browser")
        payload = artifact.getvalue()
        offline = self.root / "offline.zip"
        with zipfile.ZipFile(offline, "w") as package:
            package.writestr("browser.zip", payload)
        manifest = {"version": "1", "artifacts": [{
            "name": "browser", "url": "https://example.test/browser.zip",
            "sha256": hashlib.sha256(payload).hexdigest(), "directory": "browser", "format": "zip",
        }]}
        with patch.object(browser_runtime, "urlopen", side_effect=AssertionError("unexpected download")):
            record = browser_runtime.install(
                self.root, manifest,
                lambda runtime: self.assertEqual((runtime / "browser/browser.exe").read_bytes(), b"browser"),
                lambda *_: None, offline=offline,
            )
            manifest["artifacts"][0]["sha256"] = "0" * 64
            with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                browser_runtime.install(self.root, manifest, lambda _: self.fail("probe called"),
                                        lambda *_: None, offline=offline)
        self.assertEqual(browser_runtime.active_runtime(self.root), record)

    def test_uninstall_preserves_profiles_and_screenshots(self):
        installed = self.install(b"browser", "1", lambda _: None)
        for folder in ("WBSM-Browser-Profiles", "WBSM-Screenshots"):
            (self.root / folder).mkdir()
            (self.root / folder / "keep").touch()
        browser_runtime.uninstall(self.root)
        self.assertIsNone(browser_runtime.active_runtime(self.root))
        self.assertFalse((self.root / installed["directory"]).exists())
        self.assertTrue((self.root / "WBSM-Browser-Profiles/keep").is_file())
        self.assertTrue((self.root / "WBSM-Screenshots/keep").is_file())

    def test_network_failure_falls_back_to_mirror_with_same_digest(self):
        payload = b"verified browser package"
        target = self.root / "download.zip"
        source = io.BytesIO(payload)
        source.geturl = lambda: "https://mirror.example.test/download.zip"
        artifact = {
            "name": "browser",
            "url": "https://example.test/download.zip",
            "mirrors": (source.geturl(),),
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
        with patch.object(browser_runtime, "urlopen", side_effect=[URLError("timed out"), source]) as request:
            browser_runtime._download(artifact, target, lambda *_: None)
        self.assertEqual([call.args[0] for call in request.call_args_list], [artifact["url"], source.geturl()])
        self.assertEqual(target.read_bytes(), payload)

    def test_github_browser_bundle_uses_verified_asset_and_existing_mirrors(self):
        from browser_runtime import program_update
        payload = b"verified release archive"
        tag = "v" + browser_runtime.__version__
        official = f"{program_update.RELEASES}/download/{tag}/{browser_runtime.RELEASE_ZIP}"
        metadata = io.BytesIO(json.dumps({
            "tag_name": tag, "assets": [{
                "browser_download_url": official,
                "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
            }],
        }).encode())
        bundle = io.BytesIO(payload)
        bundle.headers = {"Content-Length": str(len(payload))}
        target = self.root / "archive.zip"
        with patch.object(program_update, "_open", side_effect=[metadata, URLError("unreachable"), bundle]) as open_url:
            browser_runtime._download_release_bundle(target, lambda *_: None)
        self.assertEqual(open_url.call_args_list[1].args[0], official)
        self.assertEqual(open_url.call_args_list[2].args[0], f"{program_update.UPDATE_MIRRORS[0]}/{official}")
        self.assertEqual(target.read_bytes(), payload)

    def test_reuse_requires_exact_component_and_copies_to_candidate(self):
        source = self.root / "existing" / browser_runtime.NODE
        source.parent.mkdir(parents=True)
        source.write_bytes(b"known Node binary")
        artifact = {
            "name": "Node.js",
            "component": "node",
            "componentDigest": hashlib.sha256(source.read_bytes()).hexdigest(),
        }
        candidate = self.root / "candidate"
        with patch.object(browser_runtime, "_component_candidates", return_value=(source,)):
            self.assertTrue(browser_runtime._reuse_component(artifact, candidate, None, lambda *_: None))
            self.assertEqual((candidate / browser_runtime.NODE).read_bytes(), source.read_bytes())
            source.write_bytes(b"changed")
            self.assertFalse(browser_runtime._reuse_component(artifact, self.root / "next", None, lambda *_: None))
            self.assertFalse((self.root / "next" / browser_runtime.NODE).exists())

    @unittest.skipUnless(os.name == "nt", "Windows remote access integration")
    def test_ai_handoff_requires_matching_active_account_and_runtime_files(self):
        import remote_access

        directory = self.root / "runtime-test"
        browser = directory / "chrome.exe"
        files = (directory / browser_runtime.NODE, browser, directory / "browser_probe.cjs",
                 directory / browser_runtime.PLAYWRIGHT / "package.json")
        for file in files:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        (self.root / "active.json").write_text(json.dumps({
            "version": browser_runtime.VERSION, "account": "ops", "directory": directory.name,
            "browser": browser.name, "browserSource": "download",
        }), encoding="utf-8")
        with patch.object(remote_access, "_browser_root", return_value=self.root):
            ready = remote_access._connection_handoff({"host": "windows", "account": "ops"})
            environment = ready["browserEnvironment"]
            self.assertEqual(environment["status"], "ready")
            self.assertEqual(environment["playwrightModule"], str(directory / browser_runtime.PLAYWRIGHT))
            self.assertEqual(environment["launchOptions"], {"executablePath": str(browser), "headless": True})
            self.assertIn("SFTP", ready["aiInstructions"])
            self.assertEqual(remote_access._browser_handoff("other"), {"status": "not-ready"})
            (directory / "stopped").touch()
            stopped = remote_access._browser_handoff("ops")
            self.assertEqual(stopped["status"], "stopped")
            self.assertNotIn("powerShellScreenshotExample", stopped)
            browser.unlink()
            self.assertEqual(remote_access._browser_handoff("ops"), {"status": "not-ready"})
