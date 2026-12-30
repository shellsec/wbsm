"""Build the x64 picker DLL and visible share companion with VS 2022 and SDK 26100."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile


def _compiler_environment():
    installer = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer"
    vswhere = installer / "vswhere.exe"
    if not vswhere.is_file():
        raise RuntimeError("Install VS 2022 C++ build tools and Windows SDK 10.0.26100.0.")
    install = subprocess.check_output([
        str(vswhere), "-latest", "-products", "*", "-version", "[17.0,18.0)",
        "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "-property", "installationPath", "-utf8",
    ], encoding="utf-8-sig").strip()
    setup = Path(install) / "Common7/Tools/VsDevCmd.bat"
    if not install or not setup.is_file():
        raise RuntimeError("VS 2022 C++ x64 build tools not found.")
    # Only the toolchain setup runs in cmd. Source and output paths go directly to cl.
    command = ("call VsDevCmd.bat -no_logo -arch=x64 -host_arch=x64 "
               "-winsdk=10.0.26100.0 >nul && set")
    output = subprocess.check_output(
        [str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe"), "/d", "/u", "/c", command],
        cwd=setup.parent, encoding="utf-16le",
    )
    return {key.upper(): value for line in output.splitlines()
            for key, sep, value in [line.partition("=")] if key and sep}


def build(destination):
    dest = Path(destination).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parent
    dll = dest / "WBSM.WindowPicker.dll"
    host = dest / "WBSM.WindowShare.exe"
    env = _compiler_environment()
    tools = Path(env["VCTOOLSINSTALLDIR"]) / "bin/Hostx64/x64"
    with tempfile.TemporaryDirectory(dir=dest) as scratch:
        # Compile the picker once. The companion links it directly and never
        # needs to load a DLL from a previous WBSM extraction directory.
        subprocess.run([
            str(tools / "cl.exe"), "/nologo", "/c", "/std:c++20", "/permissive-", "/utf-8",
            "/W4", "/WX", "/EHsc", "/O2", "/MT", "/DUNICODE", "/D_UNICODE", "/DNOMINMAX",
            "/DWIN32_LEAN_AND_MEAN", str(root / "WbsmWindowPicker.cpp"),
            str(root / "WindowShareHost.cpp"),
        ], cwd=scratch, env=env, check=True)
        link = [
            str(tools / "link.exe"), "/NOLOGO", "/WX", "/MACHINE:X64", "/INCREMENTAL:NO",
            "/Brepro", "WbsmWindowPicker.obj", "kernel32.lib", "windowsapp.lib", "user32.lib",
            "ole32.lib", "advapi32.lib", "dwmapi.lib", "d3d11.lib", "windowscodecs.lib",
        ]
        subprocess.run([*link, "/DLL", "/OUT:" + dll.name], cwd=scratch, env=env, check=True)
        subprocess.run([
            *link, "/SUBSYSTEM:WINDOWS", "/MANIFEST:EMBED",
            "/MANIFESTUAC:level='asInvoker' uiAccess='false'", "/OUT:" + host.name,
            "WindowShareHost.obj", "wtsapi32.lib", "gdi32.lib",
        ], cwd=scratch, env=env, check=True)
        for output in (dll, host):
            (Path(scratch) / output.name).replace(output)
    return dll, host


if __name__ == "__main__":
    print(*build(sys.argv[1]), sep="\n")
