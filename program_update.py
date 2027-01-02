"""Check official releases and replace the Windows single-file executable."""
import base64
from codecs import utf_16_le_encode
from dataclasses import dataclass
import hashlib
from http.client import HTTPException, IncompleteRead
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import update_receipts
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

REPO = "shellsec/wbsm"
RELEASES = f"https://github.com/{REPO}/releases"
EXE_NAME = "wbsm.exe"
BACKUP_NAME = re.compile(r"\.wbsm-update-[a-z0-9_]{8}\.exe\.bak")
# File.Replace preserves file timestamps. The handoff identifies the actual
# previous executable even when the machine's clock or file dates changed.
rollback_backup = None
MAX_PACKAGE_BYTES = 64 * 1024 * 1024
UPDATE_MIRRORS = (
    "https://gh-proxy.com",
    "https://ghfast.top",
    "https://gh.monlor.com",
    "https://gh.acmsz.top",
)


@dataclass(frozen=True)
class Release:
    version: str
    package_url: str
    checksum_url: str
    package_digest: str = ""


class _GitHubRedirect(HTTPRedirectHandler):
    def __init__(self, mirror_host=None, *, metadata=False):
        self.mirror_host = mirror_host
        self.metadata = metadata

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        host = target.hostname or ""
        if target.scheme != "https" or not (
            host == "github.com" or host.endswith(".githubusercontent.com") or host == self.mirror_host
            or (self.metadata and host == "api.github.com")
        ):
            raise ValueError("The update was redirected outside GitHub.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url):
    request = Request(url, headers={"User-Agent": "WindowsBatchScriptManager"})
    host = urlsplit(url).hostname
    accelerated = host in {urlsplit(mirror).hostname for mirror in UPDATE_MIRRORS}
    return build_opener(_GitHubRedirect(host if accelerated else None, metadata=host == "api.github.com")).open(
        request, timeout=6 if accelerated else 15,
    )


def _version(value):
    return tuple(map(int, value.split(".")))


def installed_executable():
    import sys

    bundle = Path(getattr(sys, "_MEIPASS", ""))
    if sys.platform == "win32" and getattr(sys, "frozen", False) and bundle.name.startswith("_MEI"):
        return Path(sys.executable).resolve()
    return None


def request_update(executable, current, version):
    """Serialize requests with the GUI consumer, including while a download is running."""
    if version != "latest" and (not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or _version(version) <= _version(current)):
        raise ValueError("Expected a version newer than the installed version.")
    return update_receipts.enqueue(executable, current, version,
                                   require_manager=installed_executable() is not None)


def take_update_request(executable, current, *, with_id=False):
    job = update_receipts.claim(executable, current)
    if job:
        return job if with_id else job[1]
    # Consume a pending request left by older releases after an in-place upgrade.
    request = executable.with_suffix(".update-request.json")
    try:
        payload = request.read_bytes()
        request.unlink()
    except FileNotFoundError:
        return None
    try:
        data = json.loads(payload.decode("utf-8-sig"))
        version = data["version"]
        if (data["current"] == current and data["expires"] > time.time()
                and (version == "latest" or (re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
                     and _version(version) > _version(current)))):
            return (None, version) if with_id else version
    except (ValueError, KeyError, TypeError):
        pass
    return None


def release_metadata(resource):
    with _open(f"https://api.github.com/repos/{REPO}/releases/{resource}") as response:
        return json.loads(response.read(1024 * 1024 + 1))


def official_asset_url(asset, tag, name):
    url = asset.get("browser_download_url")
    if not isinstance(url, str) or not url.startswith("https://github.com/"):
        return ""
    repo, separator, suffix = url.removeprefix("https://github.com/").partition("/releases/download/")
    if separator and repo.casefold() == REPO.casefold() and suffix == f"{tag}/{name}":
        return url
    return ""


def _check_release_from_page(current):
    with _open(f"{RELEASES}/latest") as response:
        destination = urlsplit(response.geturl())
    match = re.fullmatch(r"/([^/]+/[^/]+)/releases/tag/(v[0-9]+\.[0-9]+\.[0-9]+)", destination.path)
    if (destination.scheme != "https" or destination.netloc != "github.com" or not match
            or match[1].casefold() != REPO.casefold()):
        raise ValueError("The official latest release page did not identify a supported release.")
    tag = match[2]
    version = tag[1:]
    if _version(version) <= _version(current):
        return None
    package = f"{RELEASES}/download/{tag}/WindowsBatchScriptManager-{version}-windows-x64.zip"
    return Release(version, package, package + ".sha256")


def _transient(error):
    if isinstance(error, HTTPError):
        return error.code in (408, 500, 502, 503, 504)
    reason = error.reason if isinstance(error, URLError) else error
    return isinstance(reason, (TimeoutError, ConnectionError, socket.gaierror, IncompleteRead))


def check_release(current, *, progress=None):
    if progress:
        progress('checking', {'source': 'api.github.com'})
    try:
        data = release_metadata("latest")
    except (OSError, HTTPException) as error:
        limited = False
        if isinstance(error, HTTPError):
            headers = error.headers or {}
            limited = error.code == 429 or (error.code == 403 and (
                headers.get("X-RateLimit-Remaining") == "0" or headers.get("Retry-After")
                or "rate limit" in str(error.reason).lower()
            ))
            error.close()
        if not limited and not _transient(error):
            raise
        if progress:
            progress('checking_release_page', {"limited": limited})
        return _check_release_from_page(current)
    tag = data["tag_name"]
    if not isinstance(tag, str) or not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise ValueError("Unsupported release tag.")
    version = tag[1:]
    if data.get("draft") or data.get("prerelease") or _version(version) <= _version(current):
        return None
    name = f"WindowsBatchScriptManager-{version}-windows-x64.zip"
    assets = {asset["name"]: asset for asset in data["assets"]}
    package_asset = assets.get(name, {})
    package = official_asset_url(package_asset, tag, name)
    if not package:
        raise ValueError("The release is missing the Windows ZIP.")
    checksum = official_asset_url(assets.get(name + ".sha256", {}), tag, name + ".sha256")
    digest = package_asset.get("digest")
    match = re.fullmatch(r"sha256:([a-fA-F0-9]{64})", digest) if isinstance(digest, str) else None
    if not match and not checksum:
        raise ValueError("The release is missing the Windows ZIP checksum.")
    return Release(version, package, checksum, match[1].lower() if match else "")


def _download_package(url, payload, expected_digest, *, progress=None, max_bytes=MAX_PACKAGE_BYTES):
    digest = hashlib.sha256()
    total = 0
    with _open(url) as response:
        length = response.headers.get('Content-Length', '')
        expected_size = int(length) if length.isdigit() else 0
        started = last_report = time.monotonic()
        while chunk := response.read(128 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Update package is too large.")
            digest.update(chunk)
            payload.write(chunk)
            now = time.monotonic()
            if progress and now - last_report >= 0.5:
                progress('download', {'bytes': total, 'total': expected_size, 'speed': total / max(now - started, 0.001)})
                last_report = now
        if progress:
            progress('download', {'bytes': total, 'total': expected_size, 'speed': total / max(time.monotonic() - started, 0.001)})
            progress('verifying', {})
    if digest.hexdigest() != expected_digest:
        raise ValueError("SHA-256 verification failed.")


def require_update_runtime(language="en-US"):
    """A frozen process cannot safely update after losing its extracted runtime."""
    bundle = getattr(sys, "_MEIPASS", None)
    if not getattr(sys, "frozen", False) or not bundle:
        return
    if not (Path(bundle) / "base_library.zip").is_file():
        message = (
            "WBSM 临时运行文件已丢失。请退出并重新打开 WBSM，再检查更新。"
            if language.startswith("zh")
            else "WBSM's temporary runtime is missing. Close and reopen WBSM, then check for updates again."
        )
        raise RuntimeError(message)


def stage_update(release, executable, *, language="en-US", progress=None):
    require_update_runtime(language)
    name = release.package_url.rsplit("/", 1)[-1]
    expected = release.package_digest
    if not expected:
        if progress:
            progress('checksum', {'source': 'github.com'})
        # Never use a download mirror as the source of the expected hash.
        for attempt in range(2):
            try:
                with _open(release.checksum_url) as response:
                    checksum = response.read(4096).decode("ascii").split()
                break
            except (OSError, HTTPException) as error:
                if isinstance(error, HTTPError):
                    error.close()
                if attempt or not _transient(error):
                    raise
                if progress:
                    progress("retry_checksum", {})
        if len(checksum) != 2 or checksum[1].lstrip("*") != name or not re.fullmatch(r"[a-fA-F0-9]{64}", checksum[0]):
            raise ValueError("Invalid SHA-256 checksum file.")
        expected = checksum[0].lower()

    with tempfile.TemporaryFile() as payload:
        urls = [release.package_url]
        if language in ("zh-CN", "zh-TW"):
            urls = [f"{mirror}/{release.package_url}" for mirror in UPDATE_MIRRORS] + urls
        for index, url in enumerate(urls):
            payload.seek(0)
            payload.truncate()
            try:
                if progress:
                    progress('source', {'source': urlsplit(url).hostname})
                    _download_package(url, payload, expected, progress=progress)
                else:
                    _download_package(url, payload, expected)
                break
            except (OSError, HTTPException, ValueError) as exc:
                if isinstance(exc, HTTPError):
                    exc.close()
                if index == len(urls) - 1:
                    raise
                if progress:
                    progress('retry', {'source': urlsplit(url).hostname, 'error': str(exc)})
        with ZipFile(payload) as archive:
            if progress:
                progress('extracting', {})
            entries = [entry for entry in archive.infolist() if entry.filename == EXE_NAME]
            if len(entries) != 1 or not 2 <= entries[0].file_size <= MAX_PACKAGE_BYTES:
                raise ValueError("Invalid executable in the update package.")
            with archive.open(entries[0]) as source:
                if source.read(2) != b"MZ":
                    raise ValueError("The update is not a Windows executable.")
                with tempfile.NamedTemporaryFile(
                    dir=executable.parent, prefix=".wbsm-update-", suffix=".exe", delete=False,
                ) as output:
                    staged = Path(output.name)
                    try:
                        output.write(b"MZ")
                        shutil.copyfileobj(source, output)
                        output.close()
                    except BaseException:
                        output.close()
                        staged.unlink(missing_ok=True)
                        raise
    return staged


def task_snapshot_path(staged):
    return staged.with_suffix(".tasks.json")


def write_running_tasks(staged, running):
    task_snapshot_path(staged).write_text(json.dumps(running), encoding="utf-8")


def create_restart_snapshot(executable, running):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=executable.resolve().parent,
        prefix=".wbsm-update-", suffix=".tasks.json", delete=False,
    ) as output:
        json.dump(running, output)
        return Path(output.name)


def read_running_tasks(executable):
    return read_restart_snapshot(executable)[0]


def read_restart_snapshot(executable):
    """Return task records and the filename of a valid one-use restart snapshot."""
    global rollback_backup
    value = os.environ.pop("WBSM_UPDATE_TASKS", "")
    if not value:
        return None, None
    snapshot = Path(value)
    if snapshot.parent != executable.resolve().parent or not re.fullmatch(r"\.wbsm-update-[a-z0-9_]+\.tasks\.json", snapshot.name):
        return None, None
    try:
        records = json.loads(snapshot.read_text(encoding="utf-8"))
        backup = snapshot.with_name(snapshot.name.removesuffix(".tasks.json") + ".exe.bak")
        if BACKUP_NAME.fullmatch(backup.name):
            rollback_backup = backup
        if not isinstance(records, list):
            return [], None
        valid = [item for item in records if isinstance(item, dict)]
        return valid, snapshot.name if len(valid) == len(records) else None
    except (OSError, ValueError):
        return [], None
    finally:
        try:
            snapshot.unlink(missing_ok=True)
        except OSError:
            pass


def launch_installer(launch_process, executable, staged, *, maintenance=False, operation_id=None):
    """Wait for GUI exit, replace atomically, and retain the old EXE for recovery."""
    powershell = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32/WindowsPowerShell/v1.0/powershell.exe"
    args = base64.b64encode(json.dumps([
        str(executable), str(staged), os.getpid(), str(task_snapshot_path(staged)), maintenance, operation_id,
    ]).encode()).decode("ascii")
    script = r"""
$ErrorActionPreference = 'Stop'
$paths = ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__ARGS__')))
$target = $paths[0]
$staged = $paths[1]
$guiPid = $paths[2]
$backup = $staged + '.bak'
$replaced = $false
$exited = $false
function Start-WbsmUpdatedManager {
    Remove-Item Env:_PYI_APPLICATION_HOME_DIR -ErrorAction SilentlyContinue
    $env:PYINSTALLER_RESET_ENVIRONMENT = '1'
    $env:WBSM_UPDATE_TASKS = $paths[3]
    if ($paths[5]) { $env:WBSM_PROGRAM_UPDATE_ID = $paths[5] }
    $launch = @{ FilePath = $target; WorkingDirectory = ([IO.Path]::GetDirectoryName($target)) }
    if ($paths[4]) { $launch.ArgumentList = '-m' }
    Start-Process @launch
}
try {
    $gui = Get-Process -Id $guiPid -ErrorAction SilentlyContinue
    if ($gui -and -not $gui.WaitForExit(30000)) { throw 'The application did not exit.' }
    $exited = $true
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        try {
            [IO.File]::Replace($staged, $target, $backup)
            $replaced = $true
            break
        } catch [IO.IOException] {
            if ($attempt -eq 29) { throw }
            Start-Sleep -Milliseconds 500
        }
    }
    Start-WbsmUpdatedManager
} catch {
    $reason = $_.Exception.Message
    if ($replaced) {
        # Windows PowerShell can coerce $null into an empty backup path.
        # Put the failed build back at its original staging path for cleanup.
        try { [IO.File]::Replace($backup, $target, $staged); $replaced = $false }
        catch { $reason += " (Backup: $backup)" }
    }
    Remove-Item -LiteralPath $staged -ErrorAction SilentlyContinue
    if ($paths[5]) {
        if ($exited -and -not $replaced) {
            try { Start-WbsmUpdatedManager; exit 1 } catch { }
        }
        exit 1
    }
    Remove-Item -LiteralPath $paths[3] -ErrorAction SilentlyContinue
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show($reason, 'WindowsBatchScriptManager Update')
}
""".replace("__ARGS__", args)
    # Use the builtin encoder directly. A late codec lookup can reopen the
    # one-file runtime's base_library.zip during the updater handoff.
    encoded = base64.b64encode(utf_16_le_encode(script)[0]).decode("ascii")
    return launch_process(
        [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        cwd=executable.parent, creationflags=subprocess.CREATE_NO_WINDOW,
    )
