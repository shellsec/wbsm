# Third-party notices and compatibility review

WBSM is licensed under **Apache-2.0**. Third-party components retain their original licenses. Attribution notices for incorporated code are kept in `third_party_licenses/historical/`.

## Winapp2 cache data

[Winapp2](https://github.com/MoscaDotTo/Winapp2) contributors license their data under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
The separate dataset in winapp2_cache_data.py retains this license. It is derived from
[Winapp2.ini v251109 distributed with WindowsCleaner v6.6.4](https://github.com/darkmatter2048/WindowsCleaner/blob/v6.6.4/src-tauri/resources/Winapp2.ini).
WBSM filters cache directory entries, normalizes paths, removes duplicates and omits commands
and registry operations. Run `python build_cache_catalog.py path/to/Winapp2.ini` to regenerate the data.
The executable includes the generated data and this notice.

## Review scope and result

Repository commit authors at this review were shellsec (two email identities). No other commit authors appeared in the available Git history. This checks recorded provenance, not a guarantee that every historical line's origin can be established. The original MIT notice is retained. No dependency licensing conflict was identified in the components reviewed below. Optional components installed separately must still be reviewed for the versions actually deployed.

| Component | License / treatment |
| --- | --- |
| CPython 3.10.20 and bundled standard library | PSF license and component notices in `third_party_licenses/Python-LICENSE.txt` |
| Tcl/Tk 8.6 | Permissive Tcl/Tk terms, preserved separately |
| psutil 7.2.2 | BSD-3-Clause |
| Pillow 12.3.0 | MIT-CMU and bundled component notices; included conservatively if collected by the build |
| PyInstaller 6.22.3 | GPL with bootloader/bundling exception; the exception allows generated applications to use their own license |
| PyInstaller hooks and build tools | Original licenses retained; build dependencies are not all runtime components |
| FastAPI, Pydantic and optional API dependencies | MIT, BSD, PSF or dual permissive terms; exact installed versions and license files are listed in the manifest |
| OpenSSH Windows 10.4.0.0 | Unmodified Microsoft installer and portable client files, with original LICENSE and NOTICE |
| Microsoft VC/UCRT runtime libraries | Windows-only system runtime components; retain vendor notices and the Python Windows binary redistribution conditions in `Python-LICENSE.txt`. |

`third_party_licenses/manifest.json` records reviewed Python package versions and retained license files. The API script is distributed as source and its Python packages are installed separately. The manifest covers installed core API/build dependencies, not every possible optional extra such as uvloop, watchfiles or websockets. The desktop build excludes FastAPI/uvicorn, windnd, matplotlib and platform-specific managers.

The offline OpenSSH installer is `OpenSSH-Win64-v10.4.0.0.msi`, SHA-256 `788d8643464a01eb63640a2fd746f9ed23d106b5a901a35f88dc8cd40e446ac9`, from upstream tag **10.4.0.0p1-Preview**. It remains a preview upstream component, reused from the previous release; this release does not install or update system OpenSSH merely by starting WBSM.

The optional [Cua Driver 0.86.0 prerelease](https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.86.0) (MIT, copyright 2025 Cua AI, Inc.) is downloaded separately. Verified installations of the [0.85.0 prerelease](https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.85.0) remain supported. WBSM retains the driver's LICENSE and THIRD_PARTY_NOTICES.md alongside its files.

## Corresponding source and build

The GitHub release includes a source ZIP containing project source, tests, build configuration, license notices and instructions. See `PYINSTALLER.md`, `requirements-build.txt`, `build_exe.spec` and `docs/WINDOWS_REMOTE_ACCESS.md`. Build with Python 3.10 on Windows. Set `WBSM_ONEFILE=1` for the portable EXE. The optional offline installer is verified using `WBSM_OPENSSH_MSI` and `WBSM_OPENSSH_SHA256`. Set `WBSM_OPENSSH_CLIENT_ZIP` to the official `OpenSSH-Win64.zip` from the same release to include the portable verification client. The build checks the ZIP against its pinned SHA-256 before extracting `ssh.exe` and `libcrypto.dll`. No production credentials or machine configuration are needed to build.

API `/source`, MCP `get_source_info`, and the release's `SOURCE.txt` provide source and license information.

References: [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0), [PyInstaller bundling exception](https://pyinstaller.org/en/stable/license.html), [OpenSSH release](https://github.com/PowerShell/Win32-OpenSSH/releases/tag/10.4.0.0p1-Preview).
