"""Rebuildable cache targets. Only bundled path data, no registry actions."""
from pathlib import Path
import os
from fnmatch import fnmatchcase
import stat
import re

import cache_cleanup as cache
from winapp2_cache_data import PATHS

WEB_CACHES = ("Cache/Cache_Data", "Code Cache/js", "Code Cache/wasm", "GPUCache",
              "DawnGraphiteCache", "DawnWebGPUCache")
KEEP = ("*.db*", "*.sqlite*", "*.json", "*.lock", "lock", "preferences", "cookies*",
        "*.bak", "*.key", "*.pem", "*.doc*", "*.xls*", "*.ppt*", "*.pdf", "*.zip",
        "*.ps1", "*.py", "*.exe", "*.dll", "*.bat", "*.cmd", "*.crdownload", "*.part")


def applications(rule, local):
    roaming = Path(os.environ["APPDATA"])
    for name, folder, exe in (
        ("Signal", "Signal", "signal.exe"), ("Discord PTB", "discordptb", "discordptb.exe"),
        ("Discord Canary", "discordcanary", "discordcanary.exe"),
        ("GitKraken", ".gitkraken", "gitkraken.exe"), ("Insomnia", "Insomnia", "insomnia.exe"),
        ("Bitwarden", "Bitwarden", "bitwarden.exe"), ("draw.io", "draw.io", "draw.io.exe"),
        ("Zettlr", "Zettlr", "zettlr.exe"), ("WhatsApp", "WhatsApp", "whatsapp.exe"),
        ("Joplin", "@joplin/app-desktop", "joplin.exe"), ("Element", "Element", "element.exe"),
        ("Mattermost", "Mattermost", "mattermost.exe"),
        ("Logseq", "Logseq", "logseq.exe"), ("Mark Text", "marktext", "marktext.exe"),
        ("Trae", "Trae", "trae.exe"),
        ("Claude", "Claude", "claude.exe"), ("Docker Desktop", "Docker Desktop", "docker desktop.exe"),
        ("Unity Hub", "UnityHub", "unity hub.exe"), ("1Password", "1Password", "1password.exe"),
        ("QQ", "QQ", "qq.exe"), ("Lark", "Lark", "lark.exe"),
    ):
        for sub in WEB_CACHES:
            yield rule(name,roaming/folder/sub,"extended",7,(exe,),exclude=KEEP,report="apps")
    for name, folder, exe in (
        ("Teams", "Packages/MSTeams_8wekyb3d8bbwe/LocalCache/Microsoft/MSTeams/EBWebView/Default","ms-teams.exe"),
        ("Spotify", "Spotify/Browser","spotify.exe"),
        ("Plex", "Plex/QtWebEngine/Default","plex.exe"),
        ("Jellyfin", "JellyfinMediaPlayer/QtWebEngine/Default","jellyfinmediaplayer.exe"),
        ("Qt Creator", "QtProject/QtCreator/QtWebEngine/Default","qtcreator.exe"),
    ):
        for sub in WEB_CACHES:
            yield rule(name,local/folder/sub,"extended",7,(exe,"msedgewebview2.exe"),
                       exclude=KEEP,report="apps")
    for name, folder in (("Intel shaders", "Intel/ShaderCache"), ("Intel D3D", "Intel/D3DSCache"),
                         ("NVIDIA DX", "NVIDIA/PerDriverVersion/DXCache"),
                         ("AMD shaders", "AMD/DxCache")):
        yield rule(name,local.parent/"LocalLow"/folder,"extended",14,
                   exclude=KEEP,report="graphics")
    for sub in ("DxcCache", "VkCache"):
        yield rule("AMD shaders",local/"AMD"/sub,"extended",14,exclude=KEEP,report="graphics")


def system(rule, win, servicing):
    for key in ("TEMP", "TMP"):
        folder = Path(os.environ.get(key,""))
        if (folder.is_absolute() and folder.name.lower() in ("temp", "tmp")
                and ".." not in folder.parts and folder.drive and len(folder.drive)==2):
            yield rule("Temp",folder,"extended",2,report="temp")
    for account in ("LocalService","NetworkService"):
        yield rule("Service temp",win/"ServiceProfiles"/account/"AppData/Local/Temp",
                   "extended",30,servicing,services=("TrustedInstaller","BITS","wuauserv"),
                   patterns=("*.tmp","*.temp"),report="system")
    yield rule("DISM archives",win/"Logs/DISM","extended",30,servicing,
               services=("TrustedInstaller",),patterns=("dism.log.bak",),report="system")
    for base in ("ProgramData","LOCALAPPDATA"):
        yield rule("WER temp",Path(os.environ[base])/"Microsoft/Windows/WER/Temp",
                   "extended",14,("werfault.exe","wermgr.exe"),services=("WerSvc",),
                   patterns=("*.tmp",),report="reports")


# The volume pass never treats an arbitrary *.tmp as disposable.
OMIT = frozenset(("windows","windows.old","program files","program files (x86)","programdata",
    "users","system volume information","recovery","boot","efi","config.msi","backup","backups",
    "documents","downloads","desktop","pictures","music","videos","node_modules","vendor",
    "appdata","venv","lost+found","sources","packages","programs","data","onedrive"))
TRANSIENT = re.compile(r"(?:[a-f0-9]{8,64}|~(?:df|rf|rt|tmp)[a-f0-9]{4,32}|"
                       r"\{?[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\}?)\.(?:tmp|temp|cache)",re.I)


def volume_name(folder, name):
    return (folder.name.lower() in ("tmp","temp","cache","caches","cache_data")
            and bool(TRANSIENT.fullmatch(name)))


def volume_candidate(path):
    return volume_name(path.parent,path.name)


# A wildcard like *cache* may also match offline storage and application state.
# Expand one directory level at a time and restrict every final match to a
# disposable data layout. Never traverse a link to discover more directories.
WEB_LEAVES = {
    "cache": ("Cache_Data",), "code cache": ("js","wasm"), "gpucache": ("",),
    "browsercache": ("Cache_Data","Cache/Cache_Data","GPUCache"),
    "webcache": ("Cache_Data","Cache/Cache_Data","GPUCache"),
    "cef_cache": ("Cache/Cache_Data","GPUCache"),
    "cefcache": ("Cache/Cache_Data","GPUCache"),
    "shadercache": ("",), "shader-cache": ("",), "grshadercache": ("",),
    "dxcache": ("",), "glcache": ("",), "d3dscache": ("",), "qmlcache": ("",),
    "dawncache": ("",), "dawnwebgpucache": ("",), "dawngraphitecache": ("",),
    "cache2": ("entries",), "cache_data": ("",),
}
ALIASES = {
    "google": ("chrome.exe","google drive.exe","googledrivefs.exe"),
    "microsoft": ("msedge.exe","olk.exe","teams.exe","ms-teams.exe","msedgewebview2.exe"),
    "mozilla": ("firefox.exe","seamonkey.exe"), "chromium": ("chrome.exe","chromium.exe"),
    "bravesoftware": ("brave.exe",), "opera software": ("opera.exe",),
    "calibre-ebook.com": ("calibre.exe","ebook-viewer.exe","ebook-edit.exe"),
    "adobe": ("acrobat.exe","acrord32.exe","photoshop.exe","acrocef.exe"),
    "tencent": ("qq.exe","qqbrowser.exe","wechat.exe","weixin.exe"),
    "packages": ("msedgewebview2.exe","firefox.exe","arc.exe","duckduckgo.exe"),
    "360se6": ("360se.exe",), "telegram desktop": ("telegram.exe",),
    "jellyfin media player": ("jellyfinmediaplayer.exe",),
    "nvidia corporation": ("nvcontainer.exe","nvidia app.exe","nvidia overlay.exe"),
}


def _children(parent):
    children = {}
    try:
        with os.scandir(parent) as entries:
            for e in entries:
                if not e.is_dir(follow_symlinks=False):
                    continue
                attr = getattr(e.stat(follow_symlinks=False),"st_file_attributes",0)
                if not attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE):
                    children[e.name.lower()] = Path(e.path)
    except OSError:
        pass
    return children


def winapp2_rules(rule):
    folders = {}
    seen = set()
    bases = {}
    for key in ("LOCALAPPDATA","APPDATA"):
        root = Path(os.environ[key])
        try:
            if root.is_absolute() and len(root.drive)==2 and cache.plain_path(root):
                bases[key] = root
        except OSError:
            continue
    for spec in PATHS:
        base, *parts = spec.split("/")
        if base not in bases:
            continue
        branches = [bases[base]]
        for part in parts:
            matches = []
            for parent in branches:
                if parent not in folders:
                    folders[parent] = _children(parent)
                children = folders[parent]
                pattern = part.lower()
                if "*" in pattern:
                    matches.extend(path for name,path in children.items()
                                   if fnmatchcase(name,pattern) and not name.startswith("."))
                elif pattern in children:
                    matches.append(children[pattern])
            branches = matches
            if not branches:
                break
        for leaf in branches:
            layout = leaf.name.lower()
            owner = leaf.relative_to(bases[base]).parts[0].lower()
            busy = (owner+".exe",owner.replace(" ","")+".exe",*ALIASES.get(owner,()))
            for suffix in WEB_LEAVES.get(layout,()):
                root = leaf/suffix
                if root in seen:
                    continue
                seen.add(root)
                group = "graphics" if layout in ("shadercache","shader-cache","dxcache","glcache","d3dscache") else "apps"
                yield rule("Winapp2 cache",root,"extended",7,busy,exclude=KEEP,report=group)
