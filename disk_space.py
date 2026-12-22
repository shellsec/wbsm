"""Instance-local disk inventory and bounded, reviewable cleanup plans."""
from dataclasses import dataclass, replace
from pathlib import Path
from contextlib import closing, contextmanager
import heapq
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
import threading
import cleanup_rules
import hmac
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import time
import uuid
import re
import runtime_guard
import program_update

import psutil
import cache_cleanup as cache
from ai_operations import _audit_key


@dataclass(frozen=True)
class Rule:
    name: str
    path: Path
    group: str = "safe"
    days: int = 7
    busy: tuple = ()
    members: dict | None = None
    services: tuple = ()
    patterns: tuple = ()
    exclude: tuple = ()
    report: str = ""


BROWSERS = {"Edge": ("msedge.exe", "msedgewebview2.exe"), "Chrome": ("chrome.exe",),
            "Firefox": ("firefox.exe",)}


WPS_PROCESSES = ("wps.exe", "et.exe", "wpp.exe", "wpspdf.exe", "wpscloudsvr.exe",
                 "wpscenter.exe", "wpswriter.exe", "wpsnotify.exe", "wpsclouddrive.exe")


def hibernation_image(drive):
    root = Path(os.environ["SystemRoot"])
    if drive != root.drive:
        return None
    path = Path(root.anchor) / "hiberfil.sys"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_file_attributes & 0x400 or info.st_nlink != 1:
        raise ValueError("Unexpected hibernation file")
    return cache.Cache("Hibernate",path,[(path,info)],kind="hibernate")


def hibernation_status(drive, *, apply=False):
    """Use the Windows power manager only. Never unlink or truncate hiberfil.sys."""
    if drive != Path(os.environ["SystemRoot"]).drive:
        return {"state":"other_drive","bytes":0}
    try:
        image = hibernation_image(drive)
        if image is None:
            return {"state":"absent","bytes":0}
        if not apply:
            return {"state":"present","bytes":image.size}
        import ctypes
        if not ctypes.windll.shell32.IsUserAnAdmin():
            return {"state":"admin_required","bytes":0}
        count, size, _ = cache.remove(image)
        return {"state":"disabled" if count else "absent","bytes":size}
    except PermissionError:
        return {"state":"admin_required","bytes":0}
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return {"state":"failed","bytes":0}


def extended_rules(local, win):
    # Fixed cache roots only. Never apply a wildcard rule to an entire drive.
    for root in dict.fromkeys((local,Path(os.environ["APPDATA"]))):
        yield Rule("WPS backups",root/"Kingsoft","optional",30,WPS_PROCESSES)
    yield Rule("Old prefetch",win/"Prefetch","extended",30)
    for sub in ("IE", "Low/IE", "Virtualized/Local/Microsoft/Windows/INetCache/IE"):
        yield Rule("Internet cache",local/"Microsoft/Windows/INetCache"/sub,"extended",14,
                   ("iexplore.exe","winword.exe","excel.exe","powerpnt.exe","outlook.exe"),
                   exclude=cleanup_rules.KEEP)
    yield Rule("DirectX shaders",local/"Microsoft/DirectX Shader Cache","extended",14)
    yield Rule("Intel shaders",local/"Intel/ShaderCache","extended",14)
    yield Rule("Intel D3D",local/"Intel/D3DSCache","extended",14)
    yield Rule("NVIDIA GL",local/"NVIDIA Corporation/NV_Cache","extended",14)
    for root in dict.fromkeys(Path(os.environ[k]) for k in
                              ("LOCALAPPDATA","ProgramData","ProgramFiles","ProgramW6432") if os.environ.get(k)):
        yield Rule("NVIDIA debug",root/"NVIDIA Corporation","extended",30,
                   ("nvcontainer.exe","nvidia share.exe","nvidia app.exe"))
    for name,relative,exe in (
        ("WPS web","Kingsoft/WPS Office/office6/webview/Default","wps.exe"),
        ("Opera","Opera Software/Opera Stable","opera.exe"),
        ("Opera GX","Opera Software/Opera GX Stable","opera.exe"),
    ):
        busy = (exe,"et.exe","wpp.exe","wpscloudsvr.exe") if name=="WPS web" else (exe,)
        for sub in ("Cache/Cache_Data","Code Cache/js","GPUCache"):
            yield Rule(name,local/relative/sub,"extended",14,busy)
    for name,relative,exe in (
        ("VS Code Insiders","Code - Insiders","code - insiders.exe"),
        ("VSCodium","VSCodium","vscodium.exe"), ("Windsurf","Windsurf","windsurf.exe"),
        ("Postman","Postman","postman.exe"), ("Notion","Notion","notion.exe"),
        ("GitHub Desktop","GitHub Desktop","githubdesktop.exe"),
        ("Typora","Typora","typora.exe"), ("Figma","Figma","figma.exe"),
    ):
        for sub in ("Cache/Cache_Data","Code Cache/js","GPUCache"):
            yield Rule(name,Path(os.environ["APPDATA"])/relative/sub,"extended",14,(exe,))
    servicing = ("tiworker.exe","trustedinstaller.exe","mousocoreworker.exe","dism.exe",
                 "dismhost.exe","setuphost.exe","wuauclt.exe","usoclient.exe")
    yield from cleanup_rules.applications(Rule,local)
    yield from cleanup_rules.system(Rule,win,servicing)
    for drive in cache.fixed_drives():
        yield Rule("Volume temp",drive,"extended",14,report="temp")
    yield Rule("CBS archives",win/"Logs/CBS","extended",30,servicing,services=("TrustedInstaller",))
    services = ("wuauserv","BITS","DoSvc","TrustedInstaller")
    yield Rule("Update cache",win/"SoftwareDistribution/Download","extended",30,servicing,services=services)
    for delivery in ("SoftwareDistribution/DeliveryOptimization/Cache",
                     "ServiceProfiles/NetworkService/AppData/Local/Microsoft/Windows/DeliveryOptimization/Cache"):
        yield Rule("Delivery cache",win/delivery,"extended",30,servicing,services=services)


def services_busy(services):
    if not services:
        return False
    # Fail closed on missing services, insufficient privileges or pending installs.
    import winreg
    try:
        for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,key):
                    return True
            except FileNotFoundError:
                pass
        return any(psutil.win_service_get(s).status()!="stopped" for s in services)
    except (psutil.Error,OSError):
        return True


def catalog():
    local = Path(os.environ["LOCALAPPDATA"])
    home = Path(os.environ["USERPROFILE"])
    win = Path(os.environ["SystemRoot"])
    yield Rule("Temp", local/"Temp")
    yield Rule("Temp", win/"Temp")
    yield from extended_rules(local,win)
    yield Rule("WER system", Path(os.environ["ProgramData"])/"Microsoft/Windows/WER/ReportArchive", "optional", 30, ("werfault.exe",))
    yield Rule("Thumbnails", local/"Microsoft/Windows/Explorer", busy=("explorer.exe",))
    yield Rule("Crash dumps", local/"CrashDumps", "optional", 30, ("werfault.exe",))
    yield Rule("WER queue", local/"Microsoft/Windows/WER/ReportQueue", "info", 0)
    for name, folder, busy in (
        ("VS Code", "Code", "code.exe"), ("Cursor", "Cursor", "cursor.exe"),
        ("Teams", "Microsoft/Teams", "teams.exe"), ("Discord", "discord", "discord.exe"),
        ("Slack", "Slack", "slack.exe"), ("Obsidian", "obsidian", "obsidian.exe"),
    ):
        for sub in ("Cache/Cache_Data", "Code Cache/js", "GPUCache"):
            yield Rule(name, Path(os.environ["APPDATA"])/folder/sub, "safe", 14, (busy,))
    for brand, relative in (("Brave", "BraveSoftware/Brave-Browser/User Data"),
                            ("Vivaldi", "Vivaldi/User Data")):
        base = local/relative
        try:
            if cache.plain_path(base):
                for profile in base.iterdir():
                    if profile.name == "Default" or re.fullmatch("Profile [0-9]+", profile.name):
                        for sub in ("Cache/Cache_Data","Code Cache/js","GPUCache"):
                            yield Rule(brand, profile/sub, "safe", 14, (brand.lower()+".exe",))
        except OSError:
            continue
    yield Rule("npm downloads", local/"npm-cache/_cacache/content-v2", "dev", 30, ("node.exe","npm.exe"))
    yield Rule("pip wheels", local/"pip/Cache/wheels", "dev", 30, ("pip.exe","python.exe","pythonw.exe"))
    yield Rule("NuGet HTTP", local/"NuGet/v3-cache", "dev", 30, ("dotnet.exe","nuget.exe","devenv.exe"))
    yield Rule("Gradle build", home/".gradle/caches/build-cache-1", "dev", 30, ("java.exe","javaw.exe"))
    yield Rule("Gradle logs", home/".gradle/daemon", "optional", 30, ("java.exe","javaw.exe"))
    yield Rule("Yarn downloads", local/"Yarn/Cache/v6/.tmp", "dev", 30, ("node.exe","yarn.exe"))
    yield Rule("Dawn shaders", local/"Google/Chrome/User Data/ShaderCache", "safe", 14, ("chrome.exe",))
    yield Rule("Edge shaders", local/"Microsoft/Edge/User Data/ShaderCache", "safe", 14, BROWSERS["Edge"])
    yield Rule("NVIDIA shaders", local/"NVIDIA/ComputeCache", "safe", 14, ("nvcc.exe","python.exe"))

    for name, path in cache.cache_roots():
        if local in path.parents:
            yield Rule(name, path, busy=BROWSERS.get(name, ()))
    yield from cleanup_rules.winapp2_rules(Rule)
    yield Rule("WER", local/"Microsoft/Windows/WER/ReportArchive", "optional", 30, ("werfault.exe",))
    yield Rule("pip", local/"pip/Cache/http-v2", "dev", 14, ("pip.exe", "python.exe", "pythonw.exe"))
    yield Rule("pip", local/"pip/Cache/http", "dev", 14, ("pip.exe", "python.exe", "pythonw.exe"))
    yield Rule("npm logs", local/"npm-cache/_logs", "optional", 30, ("node.exe",))
    yield Rule("Go build", local/"go-build", "dev", 30, ("go.exe","compile.exe","gopls.exe"))
    for name, path in (
        ("Temp incl. _MEI", local/"Temp"), ("Windows Temp", win/"Temp"),
        ("CrashDumps", local/"CrashDumps"), ("Windows Update", win/"SoftwareDistribution/Download"),
        ("Windows.old", win.parent/"Windows.old"), ("Minidump", win/"Minidump"),
        ("Prefetch", win/"Prefetch"), ("Playwright", local/"ms-playwright"),
        ("npm (total)", local/"npm-cache/_cacache"), ("uv", local/"uv/cache"),
        ("pnpm", local/"pnpm/store"), ("Yarn", local/"Yarn/Cache"),
        ("Maven", home/".m2/repository"), ("Gradle", home/".gradle/caches"),
        ("NuGet", home/".nuget/packages"), ("Cargo", home/".cargo/registry"),
         ("Docker / WSL", local/"Docker/wsl"),
        ("Hugging Face", home/".cache/huggingface"), ("Ollama", home/".ollama/models"),
        ("Downloads", home/"Downloads"), ("Recycle Bin", win.parent/"$Recycle.Bin"),
        ("Delivery Optimization", win/"ServiceProfiles/NetworkService/AppData/Local/Microsoft/Windows/DeliveryOptimization/Cache"),
        ("Windows installer", win/"Installer"), ("Windows logs", win/"Logs"),
        ("Android SDK", local/"Android/Sdk"), ("pip cache", local/"pip/Cache"),
        ("VS Code extensions", home/".vscode/extensions")
    ):
        yield Rule(name, path, "info", 0)


def extra_rules(core):
    if not hasattr(core, "load_history"):
        return
    logs = {}
    for runs in core.load_history().values():
        for run in runs:
            name = run.get("log_file")
            if (run.get("status") in ("success", "failed") and run.get("stop_time")
                    and isinstance(name,str) and re.fullmatch(r"[\w.-]+_\d{16,20}\.log", name)):
                logs[name] = True
    if logs:
        yield Rule("WBSM logs", core.CONFIG_PATH.parent/"logs", "optional", 30, (), logs)
    for path, files in runtime_guard.stale(core.CONFIG_PATH.parent, 7):
        yield Rule("WBSM runtime", path, "optional", 7, (), files)


def protected(core):
    root = core.CONFIG_PATH.parent
    paths = {root, Path(getattr(__import__("sys"), "_MEIPASS", root))}
    for item in core.load_cli_task_items():
        if not core.is_builtin_task(item) and not core._is_http_task_item(item):
            script = core.resolve_script_file_path(item)
            if script:
                paths.add(Path(script).parent)
            work = core.effective_work_dir(item)
            if work:
                paths.add(root / work)
    # Shells often start at %USERPROFILE%. That alone should not exclude every
    # known cache below AppData. Explicit task work directories remain protected.
    common = {Path(os.environ[k]) for k in ("USERPROFILE","SystemRoot","ProgramData","LOCALAPPDATA","APPDATA")}
    common.update(p.parent for p in tuple(common))
    # A helper launched from a shared Temp root must not mask all other
    # programs' stale files. Explicit task roots above still take precedence.
    shared_temp = {Path(os.environ[k])/"Temp" for k in ("LOCALAPPDATA","SystemRoot")}
    common.update(shared_temp)
    for proc in psutil.process_iter(["exe", "cwd"]):
        cwd = proc.info.get("cwd")
        if cwd and len(Path(cwd).parts) > 1 and Path(cwd) not in common:
            paths.add(Path(cwd))
        exe = proc.info["exe"]
        if exe and Path(exe).is_absolute() and len(Path(exe).parts)>2 and Path(exe).parent not in shared_temp and Path(exe).parent != Path(os.environ["SystemRoot"]):
            paths.add(Path(exe).parent)

    return tuple(Path(os.path.abspath(p)) for p in paths)


def fingerprint(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            getattr(info, "st_file_attributes", 0) & 0x1444):
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def delete_verified(path, expected):
    """Lock the original object, verify file index, write time and final name before disposition."""
    import ctypes as c
    from ctypes import wintypes as w
    api = c.WinDLL("kernel32", use_last_error=True)
    create = api.CreateFileW
    create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    create.restype = w.HANDLE
    handle = create(str(path), 0x10080, 0, None, 3, 0x200000, None)
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    h = w.HANDLE(handle)
    try:
        data = (w.DWORD * 13)()
        buf = c.create_unicode_buffer(32768)
        if not api.GetFileInformationByHandle(h, data) or not api.GetFinalPathNameByHandleW(h, buf, len(buf), 0):
            raise c.WinError(c.get_last_error())
        stamp = ((data[6] << 32 | data[5]) - 116444736000000000) * 100
        if (data[0] & 0x1454 or data[10] != 1 or
                [data[11] << 32 | data[12], data[8] << 32 | data[9], stamp] != expected[1:] or
                Path(buf.value.removeprefix("\\\\?\\")) != path):
            raise ValueError("Changed")
        if not api.SetFileInformationByHandle(h, 4, c.byref(w.BOOL(True)), 4):
            raise c.WinError(c.get_last_error())
    finally:
        api.CloseHandle(h)


UPDATE_BACKUPS = "WBSM update backups"


def obsolete_update_backups(stop):
    """Only the packaged GUI's own rollback files, never a general .bak rule."""
    try:
        exe = program_update.installed_executable()
        if not exe or exe.name.lower() != program_update.EXE_NAME or not cache.plain_path(exe.parent):
            return {}
        backups = {}
        for path in exe.parent.glob(".wbsm-update-*.exe.bak"):
            if stop():
                return {}
            if not program_update.BACKUP_NAME.fullmatch(path.name):
                continue
            staged = path.with_suffix("")
            if staged.exists() or program_update.task_snapshot_path(staged).exists():
                continue
            identity = fingerprint(path.lstat())
            if not identity:
                continue
            with path.open("rb") as stream:
                if stream.read(2) != b"MZ":
                    continue
            backups[path] = identity
        if backups:
            keep = max(backups, key=lambda p: (
                p == program_update.rollback_backup, backups[p][3], p.name))
            del backups[keep]
        return backups
    except OSError:
        # An incomplete inventory cannot establish which backup to keep.
        return {}


def prune_update_backups():
    """Best-effort startup housekeeping, independent of disk cleanup schedules."""
    for path, identity in obsolete_update_backups(lambda: False).items():
        try:
            delete_verified(path, identity)
        except (OSError, ValueError):
            continue  # Locked or replaced since enumeration. Retry on a later run.


def running():
    return {(p.info["name"] or "").lower() for p in psutil.process_iter(["name"])}


def inventory():
    out = []
    for path in cache.fixed_drives():
        try:
            total, _, free = shutil.disk_usage(path)
            out.append(dict(drive=path.drive, total=total, free=free, low=free < total * .15))
        except OSError:
            continue
    return out


class Walk:
    def __init__(self, cancel=None, progress=None, budget=25):
        self.cancel = cancel
        self.progress = progress
        self.deadline = time.monotonic() + budget
        self.count = self.skipped = 0
        self.partial = False

    def stop(self):
        self.partial |= bool(self.cancel and self.cancel.is_set()) or time.monotonic() >= self.deadline
        return self.partial

    def files(self, root, exclude=(), cleanup=False, *, volume=False):
        pending = [root]
        try:
            if not cache.plain_path(root):
                self.skipped += 1
                return
        except OSError:
            self.skipped += 1
            return
        blocked = {p for p in exclude if p == root or root in p.parents}
        if any(p in root.parents for p in exclude):
            self.skipped += 1
            return
        while pending and not self.stop():
            folder = pending.pop()
            if folder in blocked:
                self.skipped += 1
                continue
            try:
                if getattr(folder.lstat(),'st_file_attributes',0) & 0x1400:
                    self.skipped += 1
                    continue
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if self.stop():
                            return
                        self.count += 1
                        if self.progress and self.count % 500 == 0:
                            self.progress(self.count)
                        if cleanup and entry.name.lower().startswith(("_mei", ".wbsm-update-", "wbsm-")):
                            self.skipped += 1
                            continue
                        try:
                            if volume:
                                if entry.is_dir(follow_symlinks=False):
                                    if (entry.name.lower() in cleanup_rules.OMIT
                                            or entry.name.lower().startswith((".", "$", "onedrive", "found."))):
                                        continue
                                elif not cleanup_rules.volume_name(folder,entry.name):
                                    continue
                            info = entry.stat(follow_symlinks=False)
                            if volume and getattr(info, "st_file_attributes", 0) & 0x06:
                                continue
                            if getattr(info, "st_file_attributes", 0) & 0x1400 or entry.is_symlink():
                                self.skipped += 1
                            elif stat.S_ISDIR(info.st_mode):
                                pending.append(Path(entry.path))
                            elif stat.S_ISREG(info.st_mode):
                                yield Path(entry.path), info
                        except OSError:
                            self.skipped += 1
            except OSError:
                self.skipped += 1


TEMP_SUFFIXES = (".tmp", ".temp", ".cache")


def accepts(rule, path, info, now):
    if not fingerprint(info) or max(info.st_mtime, info.st_ctime if os.name == "nt" else 0) > now-rule.days*86400:
        return False
    name = path.name.casefold()
    if rule.patterns and not any(fnmatchcase(name,pattern) for pattern in rule.patterns):
        return False
    if any(fnmatchcase(name,pattern) for pattern in rule.exclude):
        return False
    if rule.name == "Volume temp":
        return cleanup_rules.volume_candidate(path)
    if rule.name == "Winapp2 cache":
        # Accept only generated entries from supported browser and shader stores.
        return bool(re.fullmatch(r"(?:[0-9a-f]{8,128}(?:_[0-9a-f]+)?|f_[0-9a-f]{6,}|"
                                 r"data_[0-9]+|index|the-real-index|[0-9a-f]{8,128}\.(?:qmlc|jsc|cache|bin))",name))
    if rule.members is not None:
        key = str(path.relative_to(rule.path))
        if key not in rule.members:
            return False
        if rule.name == "WBSM runtime":
            return runtime_guard.identity(info) == rule.members[key]
        return True
    if rule.name == "Crash dumps":
        return path.suffix.lower() == ".dmp" and path.parent == rule.path
    if rule.name == "Gradle build":
        return path.parent == rule.path and bool(re.fullmatch("[0-9a-f]{32,64}",path.name))
    if rule.name == "Gradle logs":
        return bool(re.fullmatch(r"daemon-[0-9]+\.out\.log", path.name))
    if rule.name == "npm downloads":
        return bool(re.fullmatch("[a-f0-9]{60,128}",path.name))
    if rule.name == "Temp":
        return (path.suffix.lower() in TEMP_SUFFIXES + (".tmpold",) or name.endswith(".tmp.log")
                or bool(re.fullmatch(r"(?:~(?:df|rf|rt)[0-9a-f]{4,}|tmp[0-9a-f]{4,}\.tmp\.[0-9]+)",name)))
    if rule.name == "WPS backups":
        relative = path.relative_to(rule.path)
        return (path.suffix.lower() in (".bak",".wbk") or
                any(folder.casefold()=="backup" for folder in relative.parts[:-1]))
    if rule.name == "Old prefetch":
        return path.parent == rule.path and bool(re.fullmatch(r".+\.EXE-[A-F0-9]{8}\.pf", path.name, re.I))
    if rule.name == "CBS archives":
        return path.parent == rule.path and bool(re.fullmatch(r"CbsPersist_\d{14}\.(?:cab|log)", path.name, re.I))
    if rule.name == "NVIDIA debug":
        return path.name.lower()=="debug.log"
    if rule.name == "Update cache":
        return path.suffix.lower() in (".cab",".msu",".esd",".psf",".tmp",".cache")
    if rule.name == "Delivery cache":
        return path.suffix.lower() in (".cache",".tmp",".bin") or bool(re.fullmatch("[a-fA-F0-9]{32,64}",path.name))
    if rule.name == "Thumbnails":
        return path.parent == rule.path and path.match("thumbcache_*.db")
    return True


def rules_for(core, policy=None):
    from itertools import chain
    for rule in chain(catalog(), extra_rules(core)):
        if rule.name == "Volume temp" and policy is None:
            continue
        if policy is not None:
            from disk_automation import category
            if rule.group == "info" or category(rule) not in policy["categories"]:
                continue
            floor = rule.days
            if "extended" in policy["categories"]:
                if rule.name == "Temp":
                    floor = 2
                elif rule.busy and (category(rule) in ("apps","browser") or rule.name=="Winapp2 cache"
                                    or rule.report=="apps" or rule.name in ("Opera","Opera GX","WPS web")
                                    or rule.path.name.lower() in ("cache_data","gpucache","js","wasm")):
                    # Rebuildable caches only. System, temp, recovery and backup floors still apply.
                    floor = 0
                    if rule.name != "Thumbnails" and not rule.exclude:
                        rule = replace(rule,exclude=cleanup_rules.KEEP)
            rule = replace(rule, days=max(floor, policy["days"]))
        yield rule


def scan(core, drive, walk, groups=("safe", "dev", "optional", "extended", "info"), *, policy=None,
         manifest=None):
    busy = running()
    excluded = protected(core)
    now = time.time()
    extended = "extended" in groups and policy is not None and "extended" in policy["categories"]
    roots = {}
    for rule in rules_for(core,policy):
        if walk.stop():
            break
        if rule.group not in groups or rule.path.drive != drive or not rule.path.is_absolute():
            continue
        try:
            if rule.path.is_dir():
                roots.setdefault((rule.path,rule.group=="info"),rule)
        except OSError:
            walk.skipped += 1
    # More specific roots own their subtree even if their application is busy.
    targets = {p for p,report in roots if not report}
    # Supplemental cache rules must never shadow the busy check or filename
    # constraints on an existing cache (e.g. Chrome Cache/Cache_Data).
    for key,entry in list(roots.items()):
        if entry.name=="Winapp2 cache" and any(
                p in targets and roots[p,False].name not in ("Volume temp","Winapp2 cache")
                for p in entry.path.parents):
            targets.discard(entry.path)
            del roots[key]
    lock = threading.Lock()
    files = {}

    def inspect(rule):
        local = Walk(walk.cancel)
        local.deadline = walk.deadline
        report = rule.group == "info"
        row = dict(name=rule.name,path=str(rule.path),group=rule.group,days=rule.days,
                   busy=bool(busy.intersection(rule.busy)),size=0,count=0)
        if walk.partial or local.stop():
            return row,local
        if not report and (row["busy"] or services_busy(rule.services)):
            row["busy"] = True
            return row,local
        blocked = set(excluded)
        if rule.name == "WBSM logs":
            blocked.discard(core.CONFIG_PATH.parent)
        if not report and (rule.path in blocked or not blocked.isdisjoint(rule.path.parents)):
            row["protected"] = True
            local.skipped += 1
            return row,local
        if not report:
            blocked.update(p for p in targets if rule.path in p.parents)
        volume = rule.name == "Volume temp"
        if volume and manifest is not None:
            # Only revisit signed candidates. Never repeat the whole volume crawl.
            def candidates():
                for name,record in manifest.items():
                    if local.stop():
                        return
                    if record[0] != row["path"]:
                        continue
                    path = Path(name)
                    if (rule.path not in path.parents or not blocked.isdisjoint(path.parents)
                            or not cleanup_rules.volume_candidate(path)):
                        continue
                    try:
                        if cache.plain_path(path.parent):
                            yield path,path.lstat()
                    except OSError:
                        local.skipped += 1
            entries = candidates()
        else:
            entries = local.files(rule.path,() if report else blocked,not report,volume=volume)
        for path,info in entries:
            if walk.partial:
                break
            if not report:
                if rule.name=="Temp" and extended and path.suffix.lower() not in (".tmp",".temp"):
                    if max(info.st_ctime,info.st_mtime)>now-7*86400:
                        continue
                if rule.name=="Temp" and not extended:
                    suffixes = TEMP_SUFFIXES if "extended" in groups and policy is None else (".tmp",".temp")
                    if path.suffix.lower() not in suffixes:
                        continue
                if rule.name=="Old prefetch" and path.name.rsplit("-",1)[0].lower() in busy:
                    continue
                if info.st_mtime > now-rule.days*86400:
                    continue
                try:
                    info = path.lstat()  # Windows scandir omits identity and link count.
                except OSError:
                    local.skipped += 1
                    continue
                if not accepts(rule,path,info,now):
                    continue
                with lock:
                    if str(path) in files:
                        continue
                    if len(files)>=(200000 if policy is not None else 50000):
                        walk.partial = True
                        break
                    files[str(path)] = [row["path"],fingerprint(info)]
            row["count"] += 1
            row["size"] += info.st_size
        return row,local

    rows = []
    with ThreadPoolExecutor(max_workers=4,thread_name_prefix="cache-scan") as pool:
        for row,local in pool.map(inspect,roots.values()):
            rows.append(row)
            walk.count += local.count
            walk.skipped += local.skipped
            walk.partial |= local.partial
            if walk.progress:
                walk.progress(walk.count)
    if policy and "runtime" in policy["categories"] and not walk.stop():
        # This is instance maintenance even when the cache drive is C: and
        # wbsm.exe is elsewhere. Never walk the protected application folder.
        backups = obsolete_update_backups(walk.stop)
        if backups:
            rows.append(dict(name=UPDATE_BACKUPS, path=str(next(iter(backups)).parent),
                             group="safe", days=0, busy=False, count=len(backups),
                             size=sum(info[2] for info in backups.values())))
            for path, identity in backups.items():
                files[str(path)] = [UPDATE_BACKUPS, identity]
    walk.stop()
    return dict(drive=drive,rows=rows,partial=walk.partial,skipped=walk.skipped,scanned=walk.count,
                eligible=sum(v[1][2] for v in files.values())),files


def database(core):
    return core.CONFIG_PATH.parent / "disk-space.sqlite3"


def connect(core):
    db = sqlite3.connect(database(core), timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS plans(
        id TEXT PRIMARY KEY, actor TEXT, stamp REAL, state TEXT, summary TEXT, manifest TEXT, seal TEXT)""")
    db.execute("CREATE TABLE IF NOT EXISTS sizes(drive TEXT PRIMARY KEY, stamp REAL, snapshot TEXT)")
    with db:
        db.execute("""UPDATE plans SET state='expired',manifest='' WHERE state IN ('preview','pending_approval')
                      AND stamp<?""", (time.time()-900,))
        db.execute("DELETE FROM plans WHERE stamp<? AND state!='executing'", (time.time()-90*86400,))
    return db


def usage(core, drive, walk, minimum=100, days=0):
    if type(minimum) is not int or type(days) is not int or not 0 <= minimum <= 10000000 or not 0 <= days <= 36500:
        raise ValueError("Invalid filters")
    root = Path(drive + "\\")
    dirs, files = {}, []
    now = time.time()
    for path, info in walk.files(root):
        if info.st_size >= minimum*1048576 and info.st_mtime <= now-days*86400:
            heapq.heappush(files, (info.st_size, str(path), info.st_mtime))
            if len(files) > 100:
                heapq.heappop(files)
        parent = str(path.parent)
        dirs[parent] = dirs.get(parent, 0) + info.st_size
    for name in sorted(list(dirs), reverse=True):
        parent = Path(name).parent
        # Accumulate up to the root, including empty intermediate directories.
        while parent != root and parent != parent.parent and str(parent) not in dirs:
            dirs[str(parent)] = 0
            parent = parent.parent
    for name in sorted(dirs, reverse=True):
        parent = str(Path(name).parent)
        if parent in dirs and name != parent:
            dirs[parent] += dirs[name]
    dirs.pop(str(root),None)
    top = heapq.nlargest(100, dirs, key=dirs.get)
    with closing(connect(core)) as db, db:
        prev = db.execute("SELECT * FROM sizes WHERE drive=?", (drive,)).fetchone()
        old = json.loads(prev["snapshot"]) if prev else {}
        if not walk.partial:
            db.execute("INSERT OR REPLACE INTO sizes VALUES(?,?,?)", (drive, now, json.dumps({p:dirs[p] for p in top})))
    return dict(drive=drive,files=[dict(size=s,path=p,modified=t) for s,p,t in sorted(files,reverse=True)],
                directories=[dict(path=p,size=dirs[p],growth=dirs[p]-old[p] if p in old and not walk.partial else None)
                             for p in top], partial=walk.partial, skipped=walk.skipped, scanned=walk.count,
                baseline=prev["stamp"] if prev else None)


def preview(core, actor, drive, files, rows, *, automation=None):
    if not files and not (actor=="automatic" and automation and automation.get("powerCleanup")):
        raise ValueError("没有可清理的文件 / No eligible files")
    ident = uuid.uuid4().hex
    stamp = int(time.time())
    summary = dict(id=ident, actor=actor, drive=drive, stamp=stamp, expires=stamp+900,
                   count=len(files), size=sum(v[1][2] for v in files.values()), rows=rows)
    if automation:
        summary.update(automation)
    manifest = json.dumps([summary, files], ensure_ascii=False)
    seal = hmac.digest(_audit_key(database(core), create=True), manifest.encode(), "sha256").hex()
    with closing(connect(core)) as db, db:
        if db.execute("SELECT count(*) FROM plans WHERE actor=? AND state IN ('preview','pending_approval')",
                      (actor,)).fetchone()[0] >= 12:
            raise ValueError("Too many pending plans")
        db.execute("INSERT INTO plans VALUES(?,?,?,?,?,?,?)",
                   (ident,actor,stamp,"preview",json.dumps(summary),manifest,seal))
    return summary


def history(core, actor=None, ident=None, pending=False):
    with closing(connect(core)) as db:
        rows = db.execute("""SELECT state,summary FROM plans WHERE (? IS NULL OR actor=?)
            AND (? IS NULL OR id=?) AND (state='pending_approval' OR ?=0)
            ORDER BY stamp DESC LIMIT 100""", (actor,actor,ident,ident,pending))
        return [dict(json.loads(r["summary"]), state=r["state"]) for r in rows]


def transition(core, ident, actor, before, after):
    with closing(connect(core)) as db, db:
        row = db.execute("SELECT * FROM plans WHERE id=? AND actor=?", (ident,actor)).fetchone()
        if not row or row["state"] != before:
            raise ValueError("计划状态已变化或过期 / Plan unavailable")
        seal = hmac.digest(_audit_key(database(core)), row["manifest"].encode(), "sha256").hex()
        if not hmac.compare_digest(seal, row["seal"]):
            raise ValueError("Invalid signature")
        summary, files = json.loads(row["manifest"])
        if (summary != json.loads(row["summary"]) or summary["actor"] != actor or summary["id"] != ident
                or time.time() >= summary["expires"]):
            raise ValueError("Plan changed or expired")
        if not db.execute("UPDATE plans SET state=?, manifest=? WHERE id=? AND state=?",
                          (after, "" if after=="rejected" else row["manifest"], ident,before)).rowcount:
            raise ValueError("Already processed")
    return dict(summary,state=after), files


class DriveBusy(BlockingIOError):
    pass


@contextmanager
def drive_guard(drive):
    """Machine-wide kernel object. Windows releases it even after an abnormal exit."""
    import ctypes as c
    from ctypes import wintypes as w
    if not re.fullmatch("[A-Z]:", drive):
        raise ValueError("Invalid drive")
    api = c.WinDLL("kernel32", use_last_error=True)
    create = api.CreateMutexW
    create.argtypes = [c.c_void_p,w.BOOL,w.LPCWSTR]
    create.restype = w.HANDLE
    h = create(None, False, "Global\\WBSM_Disk_" + drive[0])
    if not h:
        raise c.WinError(c.get_last_error())
    handle = w.HANDLE(h)
    try:
        rc = api.WaitForSingleObject(handle, 0)
        if rc not in (0, 128):
            raise DriveBusy("该磁盘正在清理 / Drive cleanup busy")
        try:
            yield
        finally:
            api.ReleaseMutex(handle)
    finally:
        api.CloseHandle(handle)


def execute(core, plan, walk):
    with drive_guard(plan["drive"]):
        return _execute(core, plan, walk)


def _execute(core, plan, walk, policy=None, still_allowed=None):
    actor = plan["actor"]
    before = "preview" if actor=="local" or policy else "pending_approval"
    result, files = transition(core, plan["id"], actor, before, "executing")
    result.update(deleted=0, logical=0, skipped=0, breakdown={}, byCategory={}, reasons={}, net=None, state="failed")
    try:
        if any(result[k]!=v for k,v in plan.items() if k!="state"):
            raise ValueError("Review changed")
        drive = result["drive"]
        if drive not in [d["drive"] for d in inventory()]:
            raise ValueError("Drive unavailable")
        groups = ("safe","dev","optional","extended") if actor=="local" or policy else ("safe",)
        check, valid = scan(core, drive, walk, groups, policy=policy, manifest=files)
        result["scanSkipped"] = check["skipped"]
        result["busyCategories"] = sum(1 for r in check["rows"] if r["busy"])
        result["protectedCategories"] = sum(1 for r in check["rows"] if r.get("protected"))
        free = shutil.disk_usage(drive+"\\").free
        busy = running()
        result["freeBefore"] = free
        from disk_automation import report_category
        rules = {}
        for rule in rules_for(core,policy):
            if rule.group in groups:
                rules.setdefault(str(rule.path),rule)
        def skip(reason):
            result["reasons"][reason] = result["reasons"].get(reason, 0) + 1

        last_check = last_protection = 0
        blocked = set()
        last_rule = None
        # Group interleaved parallel scan results so a process recheck happens
        # at a cache boundary, not once per file in alternating roots.
        ordered = sorted(files.items(),key=lambda pair:pair[1][0])
        for i,(name, record) in enumerate(ordered):
            if walk.stop():
                break
            if i % 100 == 0 or time.monotonic()-last_check>=1:
                last_check = time.monotonic()
                if still_allowed and not still_allowed():
                    walk.partial = True
                    break
                busy = running()
                if walk.progress:
                    walk.progress(i)
            if not i or time.monotonic()-last_protection >= 2:
                blocked = set(protected(core))
                last_protection = time.monotonic()
            path = Path(name)
            rule = rules.get(record[0])
            backup = actor=="automatic" and policy and record[0]==UPDATE_BACKUPS
            if backup:
                # The signed manifest and fresh inventory must agree below.
                rule = Rule(UPDATE_BACKUPS, path.parent, report="updateBackups")
            if rule and rule.busy and rule != last_rule:
                busy = running()
            last_rule = rule
            if rule and not backup and any(p in blocked and not (rule.name=="WBSM logs" and p==core.CONFIG_PATH.parent)
                            for p in path.parents):
                skip("changed_or_protected")
                continue
            try:
                if rule and (busy.intersection(rule.busy) or services_busy(rule.services)
                             or rule.name=="Old prefetch" and path.name.rsplit("-",1)[0].lower() in busy):
                    skip("app_running")
                    continue
                if (valid.get(name) != record or not rule
                        or not cache.plain_path(path.parent) or fingerprint(path.lstat()) != record[1]):
                    skip("changed_or_protected")
                    continue
                delete_verified(path, record[1])
            except (OSError, ValueError) as exc:
                code = getattr(exc,"winerror",None)
                skip({32:"file_in_use",33:"file_in_use",5:"access_denied"}.get(code,
                     "Windows "+str(code) if code else "identity_or_path_changed"))
                continue
            result["deleted"] += 1
            result["logical"] += record[1][2]
            result["breakdown"][rule.name] = result["breakdown"].get(rule.name,0) + record[1][2]
            total = result["byCategory"].setdefault(report_category(rule),{"files":0,"bytes":0})
            total["files"] += 1
            total["bytes"] += record[1][2]
        power_error = False
        if (actor=="automatic" and result.get("powerCleanup") and policy
                and "hibernate" in policy["categories"] and not walk.stop()):
            if still_allowed and still_allowed():
                result["hibernation"] = hibernation_status(drive,apply=True)
                power_error = result["hibernation"]["state"] in ("failed","admin_required")
            else:
                walk.partial = True
        result["freeAfter"] = shutil.disk_usage(drive+"\\").free
        result["net"] = result["freeAfter"] - free
        if walk.partial:
            result["state"] = "cancelled"
        elif power_error or result["deleted"]!=len(files):
            result["state"] = "partial"
        elif not files and result.get("hibernation",{}).get("state")!="disabled":
            result["state"] = "empty"
        else:
            result["state"] = "completed"
    finally:
        result["skipped"] = len(files)-result["deleted"]
        remaining = result["skipped"] - sum(result["reasons"].values())
        if remaining:
            result["reasons"]["not_processed"] = remaining
        result["finished"] = time.time()
        with closing(connect(core)) as db, db:
            db.execute("UPDATE plans SET state=?,summary=?,manifest='' WHERE id=?",
                       (result["state"],json.dumps(result),result["id"]))
    return result


def query(core, actor, action, args):
    allowed = {"get_disk_status": (), "scan_disk_cache": ("drive",), "get_disk_usage": ("drive","minimum","days"),
               "preview_disk_cleanup": ("drive",), "request_disk_cleanup": ("id",), "get_disk_cleanup_history": ("id",)}
    if not isinstance(args,dict) or set(args)-set(allowed[action]):
        raise ValueError("Unknown parameters")
    if action == "get_disk_status":
        from disk_automation import status
        return {"drives":inventory(), "automation":status(core)}
    if action == "get_disk_cleanup_history":
        fields = ("id","stamp","finished","taskId","trigger","drive","state","count","size",
                  "deleted","logical","net","skipped","scanSkipped","busyCategories","protectedCategories","breakdown","byCategory","reasons","freeBefore","freeAfter","hibernation")
        auto = history(core, "automatic", args.get("id"))[:20]
        return {"plans":history(core, actor, args.get("id"))[:20],
                "automatic":[{k:r[k] for k in fields if k in r} for r in auto]}
    if action == "request_disk_cleanup":
        return transition(core,args["id"],actor,"preview","pending_approval")[0]
    drive = args.get("drive","C:").upper()
    if drive not in [d["drive"] for d in inventory()]:
        raise ValueError("Unknown drive")
    if action == "get_disk_usage":
        return usage(core,drive,Walk(),args.get("minimum",100),args.get("days",0))
    if action not in ("scan_disk_cache","preview_disk_cleanup"):
        raise ValueError("Invalid action")
    result, files = scan(core,drive,Walk(),("safe",) if action=="preview_disk_cleanup" else ("safe","dev","optional","extended","info"))
    if action == "scan_disk_cache" or not files or result["partial"]:
        return result
    return preview(core,actor,drive,files,[r for r in result["rows"] if r["count"]])
