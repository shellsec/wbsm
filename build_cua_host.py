"""Compile the normal desktop companion at Windows build time. No compiler on user machines."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys

from cua_runtime import BUILDS, PREVIOUS_BUILDS
from version import __version__


def build(destination):
    dest = Path(destination).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not compiler.is_file():
        raise RuntimeError("Build requires the Windows .NET Framework 4.x C# compiler.")
    source = Path(__file__).resolve().with_name("CuaDesktopHost.cs")
    host = dest / "WBSM.CuaHost.exe"
    # Use the exact same driver / UIA pairs as the main verifier. Do not accept mixed versions.
    pairs = sorted({row[2] + row[3] for releases in (BUILDS, PREVIOUS_BUILDS) for row in releases.values()})
    if not all(len(bytes.fromhex(pair)) == 64 for pair in pairs):
        raise ValueError("Invalid Cua checksums")
    pins = dest / "CuaPins.cs"
    pins.write_text('internal static class CuaPins { internal const string Version = "' + __version__ +
                    '"; internal static readonly string[] Pairs = {'
                    + ",".join('"' + pair + '"' for pair in pairs) + "}; }\n", encoding="ascii")
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:anycpu", "/optimize+",
                    "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
                    "/debug-", "/warnaserror+", "/out:" + str(host), str(source), str(pins)],
                   cwd=dest, check=True)
    digest = hashlib.sha256(host.read_bytes()).hexdigest()
    (dest / "_wbsm_cua_host.py").write_text("SHA256 = '" + digest + "'\n", encoding="ascii")
    return host


if __name__ == "__main__":
    print(build(sys.argv[1]))
