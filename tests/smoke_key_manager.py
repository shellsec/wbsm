"""Check key manager recovery in Tk without reading or writing Windows keys."""
import sys
from pathlib import Path
from unittest.mock import patch
import tkinter as tk
from tkinter import ttk
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import remote_access as ra


def widgets(w):
    for child in w.winfo_children():
        yield child
        yield from widgets(child)


def wait():
    for _ in range(30):
        root.update()
        time.sleep(.015)
    assert not errors, errors


def click(name):
    next(w for w in widgets(root) if isinstance(w,ttk.Button) and w.cget("text").startswith(name)).invoke()
    wait()


def entry():
    return next(w for w in widgets(root) if isinstance(w,tk.Text) and w.winfo_toplevel().title().startswith("导入公钥"))


if __name__=="__main__":
    root=tk.Tk()
    root.withdraw()
    errors=[]
    root.report_callback_exception=lambda *args:errors.append(args)
    info=dict(enabled=True,host="test",account="wbsm-test",ports=[22],addresses=["127.0.0.1"])
    with patch.object(ra,"_load_connection_info",return_value=info),patch.object(ra,"_service_status",return_value="Running"), \
         patch.object(ra,"_detect_tailscale",return_value={"status":"missing"}), \
         patch.object(ra,"_configure",side_effect=[{"error":"test load failure"},{"error":"test cancellation"},
                  dict(info,importedKeyFingerprint="test"),
                  {"keys":[{"fingerprint":"test","publicKey":"ssh-ed25519 AAAA smoke"},
                           {"fingerprint":"no-public-value"}]}]) as run:
        ra.show_remote_access(root)
        wait()
        click("管理公钥")
        assert not run.called
        click("读取公钥")
        assert run.call_args.args[0]["action"]=="key-list"
        click("导入公钥")
        draft="ssh-ed25519 AAAA smoke"
        entry().insert("1.0",draft)
        click("导入 / Import")
        assert entry().get("1.0","end-1c")==draft
        click("导入 / Import")
        assert run.call_count==3 and run.call_args.args[0]["publicKey"]==draft
        click("管理公钥")
        click("读取公钥")
        editor=root.grab_current()
        table=next(w for w in widgets(editor) if isinstance(w,ttk.Treeview))
        table.selection_set(table.get_children()[0])
        wait()
        click("查看公钥")
        preview=next(w for w in widgets(editor) if isinstance(w,tk.Text))
        assert preview.get("1.0","end-1c")==draft and preview.winfo_manager()
        table.selection_set(table.get_children()[1])
        wait()
        assert not preview.winfo_manager()
        assert next(w for w in widgets(editor) if isinstance(w,ttk.Button)
                    and w.cget("text")=="查看公钥").instate(["disabled"])
        print("Tk key manager: open, failed read, import, cancel and retry OK")
    root.destroy()
