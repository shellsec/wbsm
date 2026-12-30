"""Build the x64 in-process Windows window picker with VS 2022 and the 26100 SDK."""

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
    source = Path(__file__).resolve().with_name("WbsmWindowPicker.cpp")
    dll = dest / "WBSM.WindowPicker.dll"
    env = _compiler_environment()
    compiler = Path(env["VCTOOLSINSTALLDIR"]) / "bin/Hostx64/x64/cl.exe"
    with tempfile.TemporaryDirectory(dir=dest) as scratch:
        subprocess.run([
            str(compiler), "/nologo", "/std:c++20", "/permissive-", "/utf-8", "/W4", "/WX",
            "/EHsc", "/O2", "/MT", "/LD", "/DUNICODE", "/D_UNICODE", "/DNOMINMAX",
            "/DWIN32_LEAN_AND_MEAN", str(source), "/link", "/MACHINE:X64", "/OUT:" + dll.name,
            "windowsapp.lib", "user32.lib", "ole32.lib", "advapi32.lib", "dwmapi.lib",
            "d3d11.lib", "windowscodecs.lib",
        ], cwd=scratch, env=env, check=True)
        (Path(scratch) / dll.name).replace(dll)
    return dll


if __name__ == "__main__":
    print(build(sys.argv[1]))
