import io
import hashlib
import json
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from zipfile import ZipFile

import program_update


class UpdateRepositoryTests(unittest.TestCase):
    def test_transient_api_errors_use_only_the_official_release_page(self):
        for error in (TimeoutError(), URLError(TimeoutError()), HTTPError("", 503, "", {}, None)):
            page = io.BytesIO()
            page.geturl = lambda: program_update.RELEASES + "/tag/v1.3.79"
            stages = []
            with self.subTest(error=error), patch.object(program_update, "_open", side_effect=[error, page]) as get:
                release = program_update.check_release("1.3.78", progress=lambda *event: stages.append(event))
                self.assertEqual(release.version, "1.3.79")
                self.assertEqual(get.call_args.args, (program_update.RELEASES + "/latest",))
                self.assertEqual(stages[-1], ("checking_release_page", {"limited": False}))
        with patch.object(program_update, "_open", side_effect=URLError(ssl.SSLCertVerificationError())) as get:
            self.assertRaises(URLError, program_update.check_release, "1.3.78")
            get.assert_called_once()

    def test_checksum_retries_official_source_only_once_and_verifies_mirror(self):
        payload = io.BytesIO()
        with ZipFile(payload, "w") as z:
            z.writestr("wbsm.exe", b"MZtest")
        payload.seek(0)
        payload.headers = {}
        checksum = io.BytesIO((hashlib.sha256(payload.getvalue()).hexdigest()+"  release.zip\n").encode())
        url = program_update.RELEASES + "/download/v1.3.79/release.zip"
        release = program_update.Release("1.3.79", url, url+".sha256")
        events = []
        with TemporaryDirectory() as directory:
            exe = Path(directory) / "wbsm.exe"
            with patch.object(program_update, "_open", side_effect=[TimeoutError(), checksum, payload]) as get:
                result = program_update.stage_update(release, exe, language="zh-CN",
                                                     progress=lambda stage, _: events.append(stage))
                self.assertEqual(result.read_bytes(), b"MZtest")
                self.assertEqual([call.args[0] for call in get.call_args_list],
                                 [url+".sha256", url+".sha256", program_update.UPDATE_MIRRORS[0]+"/"+url])
                self.assertEqual(events.count("retry_checksum"), 1)
            with patch.object(program_update, "_open", side_effect=TimeoutError()) as get:
                self.assertRaises(TimeoutError, program_update.stage_update, release, exe)
                self.assertEqual(get.call_count, 2)
            with patch.object(program_update, "_open", return_value=io.BytesIO(b"corrupt")) as get:
                self.assertRaises(ValueError, program_update.stage_update, release, exe)
                get.assert_called_once()

    def test_invalid_request_cannot_block_the_next_api_update(self):
        with TemporaryDirectory() as folder:
            exe = Path(folder) / "wbsm.exe"
            exe.with_suffix(".update-request.json").write_bytes(b"\xff")
            self.assertIsNone(program_update.take_update_request(exe, "1.3.78"))
            program_update.request_update(exe, "1.3.78", "latest")
            self.assertEqual(program_update.take_update_request(exe, "1.3.78"), "latest")

    def test_rate_limit_uses_official_page_and_requires_checksum(self):
        limited = HTTPError("", 403, "Forbidden", {"X-RateLimit-Remaining": "0"}, None)
        page = io.BytesIO()
        page.geturl = lambda: "https://github.com/shellsec/wbsm/releases/tag/v1.3.43"
        stages = []
        with patch.object(program_update, "_open", side_effect=[limited, page]) as open_url:
            release = program_update.check_release("1.3.42", progress=lambda stage, _: stages.append(stage))
        self.assertEqual(open_url.call_args_list[1].args, ("https://github.com/shellsec/wbsm/releases/latest",))
        self.assertEqual(release.version, "1.3.43")
        self.assertEqual(release.package_digest, "")
        self.assertEqual(release.checksum_url, release.package_url + ".sha256")
        self.assertEqual(stages, ["checking", "checking_release_page"])

    def test_rate_limit_fallback_rejects_other_repo(self):
        limited = HTTPError("", 429, "Too Many Requests", {}, None)
        page = io.BytesIO()
        page.geturl = lambda: "https://github.com/other/wbsm/releases/tag/v1.3.43"
        with patch.object(program_update, "_open", side_effect=[limited, page]):
            with self.assertRaisesRegex(ValueError, "official latest release page"):
                program_update.check_release("1.3.42")

    def test_permission_error_is_not_treated_as_rate_limit(self):
        denied = HTTPError("", 403, "Forbidden", {}, None)
        with patch.object(program_update, "_open", side_effect=denied) as open_url:
            with self.assertRaises(HTTPError):
                program_update.check_release("1.3.42")
        open_url.assert_called_once()

    def metadata(self, repo, asset_repo=None):
        name = "WindowsBatchScriptManager-1.3.42-windows-x64.zip"
        return io.BytesIO(json.dumps({
            "tag_name": "v1.3.42",
            "assets": [{
                "name": name,
                "browser_download_url": f"https://github.com/{asset_repo or repo}/releases/download/v1.3.42/{name}",
                "digest": "sha256:" + "a" * 64,
            }],
        }).encode())

    def test_missing_release_queries_only_the_current_repository(self):
        missing = HTTPError("", 404, "Not Found", {}, None)
        with patch.object(program_update, "_open", side_effect=missing) as open_url:
            with self.assertRaises(HTTPError):
                program_update.check_release("1.3.41")
        open_url.assert_called_once_with("https://api.github.com/repos/shellsec/wbsm/releases/latest")

    def test_after_rename_uses_new_repo_and_rejects_other_owner(self):
        with patch.object(program_update, "_open", return_value=self.metadata(program_update.REPO)):
            self.assertIn("shellsec/wbsm", program_update.check_release("1.3.41").package_url)
        with patch.object(program_update, "_open", return_value=self.metadata("shellsec/WBSM")):
            self.assertIn("shellsec/WBSM", program_update.check_release("1.3.41").package_url)
        with patch.object(program_update, "_open", return_value=self.metadata(program_update.REPO, "other/WBSM")):
            with self.assertRaisesRegex(ValueError, "missing the Windows ZIP"):
                program_update.check_release("1.3.41")
