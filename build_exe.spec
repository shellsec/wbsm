# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for WindowsBatchScriptManager GUI exe (不含 FastAPI/uvicorn)。"""
import hashlib
import os
from pathlib import Path
from zipfile import ZipFile
from ui_language import LOCALE_MODULES

# 嵌套平台目录已清理，无需再放大递归深度
ROOT = os.path.dirname(os.path.abspath(SPEC))
ICON = os.path.join(ROOT, "tray_icon_5728293646040626821.ico")
DATAS = [(ICON, ".")] if os.path.isfile(ICON) else []
DATAS.append((os.path.join(ROOT, "remote_access.ps1"), "."))
DATAS.append((os.path.join(ROOT, "browser_probe.cjs"), "."))
DATAS.append((os.path.join(ROOT, "skills", "wbsm-browser", "SKILL.md"), "skills/wbsm-browser"))
DATAS.append((os.path.join(ROOT, "WindowsBatchScriptManager_api_server.py"), "."))
for filename in ("LICENSE", "NOTICE", "SOURCE.txt", "THIRD_PARTY_NOTICES.md"):
    DATAS.append((os.path.join(ROOT, filename), "."))
DATAS.append((os.path.join(ROOT, "third_party_licenses"), "third_party_licenses"))
from build_cua_host import build as build_cua_host
CUA_HOST = build_cua_host(Path(workpath) / "cua-host")
DATAS.append((str(CUA_HOST), "cua-host"))
from build_window_picker import build as build_picker
PICKER, SHARE_HOST = build_picker(Path(workpath) / "window-picker")
(CUA_HOST.parent / "_wbsm_picker_hash.py").write_text(
    f"SHA256 = '{hashlib.sha256(PICKER.read_bytes()).hexdigest()}'\n"
    f"HOST_SHA256 = '{hashlib.sha256(SHARE_HOST.read_bytes()).hexdigest()}'\n", encoding="ascii")
DATAS.append((str(PICKER), "window-picker"))
DATAS.append((str(SHARE_HOST), "window-picker"))
SSH_INSTALLER = os.environ.get("WBSM_OPENSSH_MSI")
if SSH_INSTALLER:
    installer = Path(SSH_INSTALLER).resolve()
    expected = os.environ.get("WBSM_OPENSSH_SHA256", "").strip().lower()
    if installer.suffix.lower() != ".msi" or hashlib.sha256(installer.read_bytes()).hexdigest() != expected:
        raise ValueError("Set WBSM_OPENSSH_SHA256 to the official x64 MSI SHA-256.")
    DATAS.append((str(installer), "openssh-installer"))
SSH_CLIENT_ZIP = os.environ.get("WBSM_OPENSSH_CLIENT_ZIP")
if SSH_CLIENT_ZIP:
    archive = Path(SSH_CLIENT_ZIP).resolve()
    expected = "b67ff8becd203502190ec42ac7787c24c2cd3325ed7700485fe7a1c83d2a7957"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise ValueError("Use the official OpenSSH 10.4.0.0 x64 ZIP for the bundled verification client.")
    client = Path(workpath) / "openssh-client"
    client.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive) as package:
        for filename in ("ssh.exe", "libcrypto.dll"):
            target = client / filename
            target.write_bytes(package.read(f"OpenSSH-Win64/{filename}"))
            DATAS.append((str(target), "openssh-client"))
ONEFILE = os.environ.get("WBSM_ONEFILE", "1") == "1"

EXCLUDES = [
    "win32com", "pythoncom", "pywintypes", "win32api", "win32gui", "win32con",
    "fastapi", "uvicorn", "starlette", "pydantic", "pydantic_core", "anyio",
    "matplotlib", "numpy", "pandas", "scipy", "IPython", "jupyter", "notebook",
    "pytest", "sphinx", "docutils", "babel", "pygments",
    "windnd",
    "macBatchScriptManager", "linuxBatchScriptManager",
    "web_dashboard", "api_server", "WindowsBatchScriptManager_api_server",
]

a = Analysis(
    [os.path.join(ROOT, "main.py")],
    pathex=[ROOT, str(CUA_HOST.parent)],
    binaries=[],
    datas=DATAS,
    hiddenimports=["psutil", "_wbsm_cua_host", "_wbsm_picker_hash", *LOCALE_MODULES.values()],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=2,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries if ONEFILE else [],
    a.datas if ONEFILE else [],
    [],
    name="wbsm",
    exclude_binaries=not ONEFILE,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[ICON] if os.path.isfile(ICON) else None,
)

if not ONEFILE:
    coll = COLLECT(
        exe, a.binaries, a.datas,
        strip=False, upx=False, name="wbsm",
    )
