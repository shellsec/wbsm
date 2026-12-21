"""Windows-only, disposable app profile. Only synthetic app and WPS directories are enabled."""
import ctypes
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
import psutil

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import disk_automation as auto
import disk_space as ds
import main
import WindowsBatchScriptManager_api_server as api


def age(path):
    import msvcrt
    value=ctypes.c_ulonglong(int((time.time()-60*86400+11644473600)*10000000))
    with path.open("rb+") as f:
        h=w.HANDLE(msvcrt.get_osfhandle(f.fileno()))
        if not ctypes.windll.kernel32.SetFileTime(h,ctypes.byref(value),None,ctypes.byref(value)):
            raise ctypes.WinError()


def run(folder,binary):
    exe=folder/"wbsm.exe"
    shutil.copyfile(binary,exe)
    cfg=folder/main.SCRIPT_LIST_CONFIG_FILENAME
    temp=folder/"temporary"
    temp.mkdir()
    env=dict(os.environ,LOCALAPPDATA=str(folder.parent/"local"),APPDATA=str(folder.parent/"roaming"),
             TMP=str(temp),TEMP=str(temp),PYINSTALLER_RESET_ENVIRONMENT="1")
    (folder.parent/"local").mkdir()
    cache=folder.parent/"roaming"/"Slack"/"GPUCache"
    cache.mkdir(parents=True)
    old=cache/"old"
    locked=cache/"locked"
    recent=cache/"recent"
    for f in (old,locked,recent):
        f.write_bytes(b"t"*131072)
    for f in (old,locked):
        age(f)
    wps=folder.parent/"roaming"/"Kingsoft"/"office"/"backup"
    wps.mkdir(parents=True)
    backup=wps/"test.bak"
    backup.write_bytes(b"b"*4096)
    age(backup)
    doc=wps.parent/"keep.docx"
    doc.touch()
    age(doc)
    wps_busy = bool(set(ds.WPS_PROCESSES) & ds.running())
    expected = 131072 if wps_busy else 135168
    policy=auto.defaults(folder.drive)
    policy.update(categories=["apps","wps"],monitor=True,low=999999,alert=999999)
    task=dict(id=1,script_type="disk_cleanup",path="(wbsm:disk-cleanup)",name="test",cleanup_policy=policy)
    task["cleanup_seal"]=auto.seal(main,task,True)
    cfg.write_text(json.dumps([main.config_item_to_save(task)]),encoding="utf8")
    (folder/"app_config.json").write_text('{"start_minimized":true}',encoding="utf8")
    with locked.open("rb"), patch.dict(os.environ,env):
        preview=ds.scan(main,folder.drive,ds.Walk(),policy=policy)[0]
        assert preview["eligible"]==expected+131072, preview
        manager=subprocess.Popen([str(exe)],cwd=folder,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            for i in range(110):
                time.sleep(.25)
                if not old.exists() and (wps_busy or not backup.exists()):
                    break
            print("result",[(r["state"],r.get("reasons"),r.get("logical")) for r in ds.history(main)],flush=True)
            assert not old.exists(),str(ds.history(main))[-600:]
            assert locked.exists() and recent.exists()
            assert doc.exists() and backup.exists()==wps_busy
            print("WPS original protected, old backup", "skipped (WPS busy)" if wps_busy else "removed",flush=True)
            markers=list(temp.glob("_MEI*/.wbsm-runtime.json"))
            assert len(markers)==1,markers
            active=markers[0].parent
            # Only request DELETE access. No disposition or deletion.
            api32=ctypes.WinDLL("kernel32",use_last_error=True)
            create=api32.CreateFileW
            create.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,ctypes.c_void_p,w.DWORD,w.DWORD,w.HANDLE]
            create.restype=w.HANDLE
            for f in ["LICENSE","base_library.zip","remote_access.ps1"]:
                assert (active/f).is_file()
                h=create(str(active/f),0x10000,7,None,3,0,None)
                assert h==w.HANDLE(-1).value and ctypes.get_last_error()==32,(f,h,ctypes.get_last_error())
            print("GUI worker protected, only stale unoccupied cache removed",flush=True)
            with patch.multiple(api,ROOT=folder,MAIN_EXE=exe,MAIN_SCRIPT=folder/"main.py"):
                actions=["get_disk_status","get_disk_cleanup_history"]
                processes=[]
                for action in actions:
                    out,err,rc=api.run_cli("--operations-query", json.dumps([action,{}]),
                                           "--task-operation-actor","api:"+"a"*64,timeout=15)
                    assert rc==0,(rc,err)
                    data=json.loads(out)
                    if action==actions[0]:
                        assert data["automation"][0]["critical"],data
                    else:
                        runs=data["automatic"]
                        assert any(r["state"]=="alert" for r in runs),runs
                        assert any(r["logical"]==expected and r["skipped"]==1 and r["reasons"]=={"file_in_use":1} for r in runs),runs
                    assert api._reader is not None
                    processes.append(api._reader.pid)
                assert len(set(processes))==1
                old_reader=api._reader
                print("Read worker reused",processes,flush=True)
                assert old_reader.wait(timeout=12)==0
                assert manager.poll() is None and locked.exists()
        finally:
            if manager.poll() is None:
                parent = psutil.Process(manager.pid)
                for p in reversed(parent.children(recursive=True)):
                    try:
                        if Path(p.exe()).samefile(exe):
                            p.terminate()
                            p.wait(timeout=8)
                    except psutil.NoSuchProcess:
                        pass
                if manager.poll() is None:
                    manager.terminate()
            manager.wait(timeout=8)


if __name__=="__main__":
    binary=Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="test-clean-",dir=sys.argv[2] if len(sys.argv)>2 else Path.home()) as tmp:
        folder=Path(tmp)/"instance"
        folder.mkdir()
        with patch.object(main,"CONFIG_PATH",folder/main.SCRIPT_LIST_CONFIG_FILENAME):
            run(folder,binary)
