"""A normal desktop may read the verified Cua runtime, never arbitrary files."""
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ADMIN_DIR = "O:BAD:(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)(A;OICIID;FA;;;OW)"
ADMIN_FILE = ADMIN_DIR.replace("OICIID", "ID")
SID = "S-1-5-21-1-2-3-500"


@unittest.skipUnless(os.name == "nt", "Windows desktop")
class CuaAccessTests(unittest.TestCase):
    def setUp(self):
        import cua_access as access
        import cua_session as cs
        self.a = access
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "managed"
        self.folder.mkdir()
        (self.root / "verified").write_text(access.rt.VERSION, encoding="ascii")
        for file in (*access.rt.FILES, "wbsm.json"):
            (self.folder / file).touch()
        self.start = lambda target, name, **kwargs: self.enter_patch(patch.object(target, name, **kwargs))
        self.start(access.rt, "home", return_value=self.root)
        self.start(cs, "identity", return_value=(SID, True))
        self.change = self.start(access, "_set_dacl")

    def enter_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def fake_handles(self):
        self.start(self.a, "_pin", side_effect=lambda path, **_: nullcontext(path))
        self.start(self.a, "_security", side_effect=lambda h: ADMIN_DIR if h == self.folder else ADMIN_FILE)

    def test_desktop_host_requires_original_bundled_file_and_elevated_parent(self):
        import cua_session as cs
        source = self.root / "cua-host" / "WBSM.CuaHost.exe"
        source.parent.mkdir()
        source.write_bytes(b"changed companion")
        pins = SimpleNamespace(SHA256=hashlib.sha256(b"original companion").hexdigest())
        with patch.object(sys, "_MEIPASS", str(self.root), create=True), \
                patch.dict(sys.modules, {"_wbsm_cua_host": pins}), \
                patch.object(self.a.kernel, "CreateDirectoryW") as create:
            with self.assertRaisesRegex(PermissionError, "desktop-host-corrupt"):
                with self.a.desktop_host():
                    self.fail("Unverified companion")
            source.write_bytes(b"original companion")
            with patch.object(cs, "identity", return_value=(SID, False)), self.assertRaises(PermissionError):
                with self.a.desktop_host():
                    self.fail("Unnecessary helper for standard desktop")
            create.assert_not_called()
        self.assertFalse(list(self.root.glob("wbsm-cua-*")))
        self.change.assert_not_called()

    def test_recognizes_only_inherited_admin_private_temp_permissions(self):
        for original in (ADMIN_DIR, ADMIN_FILE):
            self.assertTrue(self.a._staged_admin_acl(original))
            for other in (original.replace("O:BA", "O:"+SID), original.replace(";;;OW", ";;;AU"),
                          original.replace(";;;BA", ";;;SY"), original+"(D;;FA;;;WD)",
                          original.replace("ID", ""), original.replace("FA", "FR")):
                self.assertFalse(self.a._staged_admin_acl(other), other)

    def test_only_pinned_binaries_and_markers_get_non_inherited_read_rights(self):
        self.fake_handles()
        check = self.start(self.a.rt, "_validate")
        self.assertTrue(self.a.repair_staged_runtime())
        self.assertEqual(check.call_count, 2)
        self.assertEqual(self.change.call_count, 5)
        updated = dict(call.args for call in self.change.call_args_list)
        for path in [self.folder, self.folder / "cua-driver.exe", self.folder / "cua-driver-uia.exe"]:
            self.assertTrue(updated[path].startswith("D:(A;;0x1200a9;;;" + SID + ")"))
        for path in [self.root / "verified", self.folder / "wbsm.json"]:
            self.assertEqual(updated[path], "D:(A;;0x120089;;;" + SID + ")" + ADMIN_FILE[6:])
        self.assertNotIn(self.root, updated)
        self.assertNotIn(self.folder / "LICENSE", updated)

    def test_do_not_repair_modified_binaries_or_an_unrecognized_install(self):
        self.fake_handles()
        for extra in (False, True):
            if extra:
                (self.folder / "other.txt").touch()
            with self.assertRaises(ValueError):
                self.a.repair_staged_runtime()
        self.change.assert_not_called()

    def test_never_change_a_link_or_a_custom_acl(self):
        self.start(self.a, "_security", return_value=ADMIN_FILE+"(D;;FA;;;WD)")
        self.assertFalse(self.a.repair_staged_runtime())
        os.link(self.folder / "cua-driver.exe", self.root / "other.exe")
        with self.assertRaises(PermissionError):
            self.a.repair_staged_runtime()
        self.change.assert_not_called()

    def test_failure_restores_only_applied_dacls_in_reverse_order(self):
        self.fake_handles()
        self.start(self.a.rt, "_validate")
        self.change.side_effect = [None, None, PermissionError("policy"), None, None]
        with self.assertRaises(PermissionError):
            self.a.repair_staged_runtime()
        self.assertEqual([call.args for call in self.change.call_args_list[-2:]],
                         [(self.root / "verified", ADMIN_FILE[4:]), (self.folder, ADMIN_DIR[4:])])
