"""Exercise Windows PowerShell and OpenSSH in a temporary, non-system key store."""
import base64
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import remote_access as ra


def check():
    source = Path(ra.__file__).with_suffix(".ps1").read_text("utf-8-sig")
    helpers = source[:source.index("\ntry {\n    $request = Read-WbsmJson")]
    # Override storage before invoking key functions. Precreate the file to avoid changing ACLs.
    script = helpers + """
$sshData = $PSScriptRoot
$keygen = Join-Path $env:ProgramFiles 'OpenSSH/ssh-keygen.exe'
$request = Read-WbsmJson ([IO.File]::ReadAllText($RequestPath)) 'test'
if ($request.action -eq 'key') {
    $fingerprint = Import-DeploymentKey $request.publicKey 'unused' $keygen
}
Write-Result (Manage-DeploymentKeys $request)
"""
    with tempfile.TemporaryDirectory(prefix="wbsm test '") as directory:
        root = Path(directory)
        ps = root / "remote_access.ps1"
        ps.write_text(script, encoding="utf-8-sig")
        (root / "wbsm-deploy_authorized_keys").touch()
        with patch.object(ra, "__file__", str(root / "remote_access.py")):
            def invoke(action, **args):
                result = ra._configure(dict(action=action, account="wbsm-deploy", **args), elevate=False)
                assert not result.get("error"), result.get("error")
                return result["keys"]

            blob = bytes.fromhex("0000000b") + b"ssh-ed25519" + bytes.fromhex("00000020") + os.urandom(32)
            key = "ssh-ed25519 " + base64.b64encode(blob).decode() + " smoke"
            assert invoke("key-list") == []
            keys = invoke("key", publicKey=key)
            assert len(keys) == 1 and keys[0]["publicKey"] == key
            assert invoke("key", publicKey=key) == keys
            assert invoke("key-list") == keys
            blocked = ra._configure(dict(action="key-revoke", account="wbsm-deploy",
                                         fingerprint=keys[0]["fingerprint"], keepOne=True), elevate=False)
            assert blocked.get("error") and invoke("key-list") == keys
            assert invoke("key-revoke", fingerprint=keys[0]["fingerprint"]) == []
            print("PowerShell temporary key store: empty, import, deduplicate, list, revoke OK")


if __name__ == "__main__":
    check()
