"""Install and activate a verified, portable browser runtime."""

from contextlib import contextmanager
import hashlib
import hmac
from http.client import HTTPException
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import sys
import tarfile
import tempfile
from urllib.error import URLError
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen
import zipfile

import program_update
from version import __version__

VERSION = "1.65.2"
RELEASE_ZIP = f"WBSM-Browser-Runtime-Playwright-{VERSION}-win-x64.zip"
NODE = Path("node/node-v24.15.0-win-x64/node.exe")
PLAYWRIGHT = Path("playwright/package")
WINDOWS_X64 = {
    "version": VERSION,
    "artifacts": (
        {
            "name": "Node.js 24.15.0",
            "url": "https://nodejs.org/dist/v24.15.0/node-v24.15.0-win-x64.zip",
            "mirrors": ("https://npmmirror.com/mirrors/node/v24.15.0/node-v24.15.0-win-x64.zip",),
            "size": 36465163,
            "sha256": "cc5149eabd53779ce1e7bdc5401643622d0c7e6800ade18928a767e940bb0e62",
            "component": "node",
            "componentDigest": "3331e1ffe19874215472217c5e94f5a0c6d8e18c4ac7111d3937aa0ad5e9b4a5",
            "directory": "node",
            "format": "zip",
        },
        {
            "name": "Playwright 1.65.2",
            "url": "https://registry.npmjs.org/playwright-core/-/playwright-core-1.65.2.tgz",
            "mirrors": ("https://registry.npmmirror.com/playwright-core/-/playwright-core-1.65.2.tgz",),
            "size": 3232971,
            "sha256": "7430e43aaff66666975cef27e2268c670d79ad35da50215e654d9cb7be53643e",
            "component": "playwright",
            "componentDigest": "380c7d92a6cc54bd0fd2abf436a941b9a87dc511166d9f0f178f50f16129d4ed",
            "directory": "playwright",
            "format": "tar.gz",
        },
    ),
    "browser": {
        "name": "Chrome for Testing 159.0.8154.6",
        "url": "https://storage.googleapis.com/chrome-for-testing-public/159.0.8154.6/win64/chrome-win64.zip",
        "mirrors": ("https://registry.npmmirror.com/-/binary/chrome-for-testing/159.0.8154.6/win64/chrome-win64.zip",),
        "size": 217364368,
        "sha256": "3e2514fddb71f6727e2079369e03a6a4e105adcb28f05a6bfd875b782bddc431",
        "component": "browser",
        "componentDigest": "2c84cd38b8fad5b7a6244ae98c48318372e9794a462e3dabbb8a7d3017074661",
        "directory": "chromium",
        "format": "zip",
        "executable": "chromium/chrome-win64/chrome.exe",
    },
}


class BrowserDownloadError(RuntimeError):
    """All configured upstream sources were unreachable or unavailable."""


def browser_platform():
    """Identify the Windows host and reject platforms the available runtime cannot use."""
    if sys.platform != "win32":
        raise RuntimeError("浏览器组件需要 Windows / The browser runtime requires Windows.")
    version = sys.getwindowsversion()
    major, minor, build = version.platform_version
    family = "Windows" if version.product_type == 1 else "Windows Server"
    architecture = (os.environ.get("PROCESSOR_ARCHITEW6432")
                    or os.environ.get("PROCESSOR_ARCHITECTURE") or "unknown").upper()
    detected = f"{family} {major}.{minor}.{build} ({architecture})"
    if (major, minor, build) < (10, 0, 10240) or (
        version.product_type != 1 and (major, minor, build) < (10, 0, 14393)
    ) or architecture != "AMD64":
        raise RuntimeError(
            f"检测到 {detected}。当前浏览器组件需要 x64 Windows 10 或 Windows Server 2016 及以上。\n"
            "Browser runtime requires x64 Windows 10 or Windows Server 2016 or later."
        )
    return detected


def system_browsers():
    """Find Edge, Chrome and Chromium installed for the machine or WBSM operator."""
    relative_paths = (
        Path("Microsoft/Edge/Application/msedge.exe"),
        Path("Google/Chrome/Application/chrome.exe"),
        Path("Chromium/Application/chrome.exe"),
    )
    roots = dict.fromkeys(
        value for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
        if (value := os.environ.get(name))
    )
    return tuple(
        executable for relative in relative_paths for root in roots
        if (executable := Path(root) / relative).is_file()
    )


def active_runtime(root):
    """Read the last verified runtime, treating missing files as an inactive install."""
    root = Path(root)
    try:
        record = json.loads((root / "active.json").read_text(encoding="utf-8"))
        name = record["directory"]
        if re.fullmatch(r"runtime-[a-z0-9_]+", name) and _regular(root / name, stat.S_ISDIR):
            return record
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _regular(path, mode_test):
    info = path.lstat()
    return mode_test(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _file_digest(path):
    if not _regular(path, stat.S_ISREG):
        raise ValueError(f"Invalid reused component file: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.digest()


def _package_digest(directory):
    if not _regular(directory, stat.S_ISDIR):
        raise ValueError(f"Invalid reused component directory: {directory}")
    paths = []
    for base, dirs, files in os.walk(directory):
        root = Path(base)
        if any(not _regular(root / name, stat.S_ISDIR) for name in dirs):
            raise ValueError("Reused Playwright package contains a directory link.")
        paths.extend(root / name for name in files)
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda item: item.relative_to(directory).as_posix()):
        digest.update(path.relative_to(directory).as_posix().encode("utf-8") + b"\0")
        digest.update(_file_digest(path))
    return digest.digest()


def _component_candidates(component, previous):
    if component == "node":
        if previous:
            yield previous / NODE
        for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if value := os.environ.get(name):
                yield Path(value) / "nodejs" / "node.exe"
        if node := shutil.which("node.exe"):
            yield Path(node)
    elif component == "playwright":
        if previous:
            yield previous / PLAYWRIGHT
        if appdata := os.environ.get("APPDATA"):
            npm = Path(appdata) / "npm" / "node_modules"
            yield npm / "playwright-core"
            yield npm / "playwright" / "node_modules" / "playwright-core"
    elif component == "browser" and previous:
        yield previous / Path(WINDOWS_X64["browser"]["executable"]).parent


def installation_preview(root):
    """Report discovered candidates and the maximum payload before verification."""
    root = Path(root)
    active = active_runtime(root)
    previous = root / active["directory"] if active else None
    artifacts = WINDOWS_X64["artifacts"]
    components = [{
        "name": artifact["name"],
        "candidates": list(dict.fromkeys(
            str(path) for path in _component_candidates(artifact["component"], previous) if path.exists()
        )),
    } for artifact in artifacts]
    browsers = []
    for executable in system_browsers():
        try:
            versions = [
                tuple(map(int, child.name.split("."))) for child in executable.parent.iterdir()
                if child.is_dir() and re.fullmatch(r"\d+(?:\.\d+){3}", child.name)
            ]
        except OSError:
            versions = []
        version = ".".join(map(str, max(versions))) if versions else None
        browsers.append({"path": str(executable), "version": version})
    libraries = sum(artifact["size"] for artifact in artifacts)
    return {
        "components": components,
        "browsers": browsers,
        "libraryBytes": libraries,
        "fullBytes": libraries + WINDOWS_X64["browser"]["size"],
    }


def _reuse_component(artifact, candidate, previous, report):
    component = artifact.get("component")
    if not component:
        return False
    is_node = component == "node"
    target = candidate / {
        "node": NODE, "playwright": PLAYWRIGHT, "browser": Path(WINDOWS_X64["browser"]["executable"]).parent,
    }[component]
    digest = _file_digest if is_node else _package_digest
    expected = artifact["componentDigest"]
    for source in dict.fromkeys(_component_candidates(component, previous)):
        try:
            if not hmac.compare_digest(digest(source).hex(), expected):
                continue
            if is_node:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            else:
                shutil.copytree(source, target, symlinks=True)
            if hmac.compare_digest(digest(target).hex(), expected):
                report("reuse", f"{artifact['name']} · {source}")
                return True
        except (OSError, ValueError):
            pass
        if is_node:
            target.unlink(missing_ok=True)
        elif target.is_dir():
            shutil.rmtree(target)
    return False


def _open_runtime_lock(root):
    if not _regular(root, stat.S_ISDIR):
        raise OSError("Browser runtime root must be a regular directory.")
    lock_path = root / "runtime.lock"
    if os.path.lexists(lock_path) and not _regular(lock_path, stat.S_ISREG):
        raise OSError("Browser runtime lock must be a regular file.")
    return lock_path.open("a+b")


@contextmanager
def _runtime_lock(root):
    with _open_runtime_lock(root) as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise OSError("Another WBSM window is changing the browser environment.") from error
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise OSError("Another WBSM window is changing the browser environment.") from error
        yield


def uninstall(root):
    """Remove runtime files while leaving all remote-account browser data alone."""
    root = Path(root).absolute()
    if not root.is_dir():
        return
    with _runtime_lock(root):
        _uninstall(root)


def _uninstall(root):
    resolved_root = root.resolve(strict=True)
    candidates = [
        path for path in root.iterdir()
        if re.fullmatch(r"runtime-[a-z0-9_]+", path.name)
    ]
    for path in candidates:
        metadata = path.lstat()
        if path.resolve(strict=True).parent != resolved_root or not stat.S_ISDIR(metadata.st_mode) or (
            getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise OSError(f"Browser runtime is not a regular directory: {path.name}")
    (root / "active.json").unlink(missing_ok=True)
    for path in candidates:
        shutil.rmtree(path)


def toggle_captures(root, account, *, enabled=None):
    root = Path(root).absolute()
    with _runtime_lock(root):
        record = active_runtime(root)
        if not record or record.get("account") != account:
            raise OSError("No verified browser environment for this remote account.")
        runtime = root / record["directory"]
        if not _regular(runtime, stat.S_ISDIR):
            raise OSError("Browser runtime must be a regular directory.")
        marker = runtime / "stopped"
        if enabled is not None and enabled == (not marker.exists()):
            return
        if marker.exists():
            marker.unlink()
        else:
            marker.touch(exist_ok=False)


def _download(artifact, target, report, offline=None):
    url = artifact["url"]
    expected = artifact["sha256"]
    if urlsplit(url).scheme != "https" or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("Browser artifacts require HTTPS and a pinned SHA-256.")
    if offline is not None:
        name = Path(unquote(urlsplit(url).path)).name
        digest = hashlib.sha256()
        with offline.open(name) as source, target.open("wb") as stream:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
                stream.write(chunk)
        if not hmac.compare_digest(digest.hexdigest(), expected):
            raise ValueError("Offline browser artifact failed SHA-256 verification.")
        return
    sources = (url, *artifact.get("mirrors", ()))
    failures = []
    for source in (*sources, url):
        origin = urlsplit(source)
        if origin.scheme != "https":
            raise ValueError("Browser artifact sources require HTTPS.")
        digest = hashlib.sha256()
        size = artifact.get("size")
        total = f" / {size / 1048576:.1f} MiB" if size else ""
        label = f"{artifact['name']} · {origin.hostname}"
        report("download", f"{label} (0{total})")
        try:
            with urlopen(source, timeout=20) as response, target.open("wb") as stream:
                if urlsplit(response.geturl()).scheme != "https":
                    raise ValueError("Browser artifact redirected outside HTTPS.")
                downloaded = 0
                while chunk := response.read(1024 * 1024):
                    downloaded += len(chunk)
                    if size and downloaded > size:
                        raise ValueError("Browser artifact exceeded its pinned size.")
                    digest.update(chunk)
                    stream.write(chunk)
                    if downloaded == size or downloaded // 1048576 != (downloaded - len(chunk)) // 1048576:
                        report("download", f"{label} ({downloaded / 1048576:.1f}{total})")
        except (URLError, TimeoutError, ConnectionError, HTTPException) as error:
            failures.append(f"{origin.hostname}: {error}")
            report("retry", label)
            continue
        if not hmac.compare_digest(digest.hexdigest(), expected):
            raise ValueError("Browser artifact failed SHA-256 verification.")
        return
    raise BrowserDownloadError(f"Download: {artifact['name']}: {' | '.join(failures)}")


def _member_path(directory, name):
    path = PureWindowsPath(name)
    if (not path.parts or path.anchor or ".." in path.parts or
            any(":" in part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                for part in path.parts)):
        raise ValueError(f"Invalid browser archive member: {name}")
    return directory.joinpath(*path.parts)


def _write_member(target, source):
    target.parent.mkdir(parents=True, exist_ok=True)
    with source, target.open("xb") as stream:
        shutil.copyfileobj(source, stream)


def _unpack(archive, format_name, directory):
    if format_name == "zip":
        with zipfile.ZipFile(archive) as package:
            for member in package.infolist():
                target = _member_path(directory, member.filename)
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    _write_member(target, package.open(member))
        return
    if format_name == "tar.gz":
        with tarfile.open(archive, "r:gz") as package:
            for member in package:
                target = _member_path(directory, member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isreg():
                    _write_member(target, package.extractfile(member))
                else:
                    raise ValueError(f"Unsupported browser archive member: {member.name}")
        return
    raise ValueError(f"Unsupported browser archive format: {format_name}")


def _install_artifact(artifact, destination, archive, report, offline):
    report("offline" if offline else "download", artifact["name"])
    try:
        _download(artifact, archive, report, offline)
    except ValueError as error:
        raise RuntimeError(f"Verification: {artifact['name']}: {error}") from error
    report("extract", artifact["name"])
    _unpack(archive, artifact["format"], _member_path(destination, artifact["directory"]))
    archive.unlink()


def _select_browser(runtime, artifact, archive, verify, report, offline, previous):
    for executable in system_browsers():
        report("verify", executable.name)
        try:
            verify(runtime, executable)
        except RuntimeError:
            continue
        return {"browser": str(executable), "browserSource": "system"}

    if not _reuse_component(artifact, runtime, previous, report):
        _install_artifact(artifact, runtime, archive, report, offline)
    executable = _member_path(runtime, artifact["executable"])
    report("verify", artifact["name"])
    verify(runtime, executable)
    return {"browser": str(executable.relative_to(runtime)), "browserSource": "download"}


def install(root, manifest, verify, report, *, account=None, offline=None):
    """Stage the runtime, call the caller's account-specific probe, then activate it."""
    if manifest is WINDOWS_X64:
        browser_platform()
    root = Path(root).absolute()
    root.mkdir(parents=True, exist_ok=True)
    with _runtime_lock(root):
        if offline is not None:
            with zipfile.ZipFile(offline) as package:
                return _install(root.resolve(), manifest, verify, report, account, package)
        return _install(root.resolve(), manifest, verify, report, account, None)


def install_online(root, verify, report, *, account):
    """Use upstream packages, then an official release ZIP if it is published."""
    try:
        return install(root, WINDOWS_X64, verify, report, account=account)
    except BrowserDownloadError as first_error:
        with tempfile.TemporaryDirectory(prefix="wbsm-browser-release-") as directory:
            bundle = Path(directory) / RELEASE_ZIP
            try:
                _download_release_bundle(bundle, report)
            except (OSError, RuntimeError, HTTPException, ValueError) as fallback_error:
                raise BrowserDownloadError(f"{first_error}\nGitHub backup: {fallback_error}") from fallback_error
            return install(root, WINDOWS_X64, verify, report, account=account, offline=bundle)


def _download_release_bundle(target, report):
    tag = f"v{__version__}"
    release = program_update.release_metadata(f"tags/{tag}")
    if release.get("draft") or release.get("prerelease") or release.get("tag_name") != tag:
        raise ValueError("No matching official browser runtime release.")
    asset = next((entry for entry in release.get("assets", [])
                  if program_update.official_asset_url(entry, tag, RELEASE_ZIP)), {})
    url = program_update.official_asset_url(asset, tag, RELEASE_ZIP)
    match = re.fullmatch(r"sha256:([a-fA-F0-9]{64})", asset.get("digest") or "")
    if not url or not match:
        raise ValueError("The official release has no browser runtime ZIP with a SHA-256 digest.")
    maximum = 300 * 1024 * 1024
    for source in (url, *(f"{mirror}/{url}" for mirror in program_update.UPDATE_MIRRORS)):
        host = urlsplit(source).hostname
        report("download", f"{RELEASE_ZIP} · {host}")
        try:
            with target.open("wb") as payload:
                program_update._download_package(
                    source, payload, match[1].lower(), max_bytes=maximum,
                    progress=lambda phase, info: report(
                        phase, f"{host} · {info['bytes'] / 1048576:.1f} MiB"
                    ) if phase == "download" else None,
                )
            return
        except (OSError, HTTPException, ValueError):
            report("retry", host)
    raise BrowserDownloadError("GitHub and configured GitHub mirrors failed.")


def _install(root, manifest, verify, report, account, offline):
    active = root / "active.json"
    current = active_runtime(root)
    previous = root / current["directory"] if current else None
    with tempfile.TemporaryDirectory(prefix=".install-", dir=root) as staging_path:
        staging = Path(staging_path)
        candidate = staging / "runtime"
        candidate.mkdir()
        archive = staging / "download"
        for artifact in manifest["artifacts"]:
            if not _reuse_component(artifact, candidate, previous, report):
                _install_artifact(artifact, candidate, archive, report, offline)

        # Probe at its permanent path so the active runtime does not move after verification.
        runtime = root / ("runtime-" + staging.name.removeprefix(".install-"))
        candidate.rename(runtime)
        try:
            record = {"version": manifest["version"], "directory": runtime.name}
            if account:
                record["account"] = account
            if "browser" in manifest:
                record.update(_select_browser(runtime, manifest["browser"], archive, verify, report, offline, previous))
            else:
                report("verify", manifest["version"])
                verify(runtime)
            pointer = staging / "active.json"
            pointer.write_text(json.dumps(record), encoding="utf-8")
            os.replace(pointer, active)
        except BaseException:
            shutil.rmtree(runtime, ignore_errors=True)
            raise
    return record
