"""Real Tk ordering with a private task list and no spawned tasks."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import tkinter as tk
from tkinter import ttk
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main


def check():
    root = tk.Tk()
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)
    app = main.BatchManagerApp.__new__(main.BatchManagerApp)
    app.root = root
    app._current_language = "zh-CN"
    app._lang = main.LANGUAGES["zh-CN"]
    app.status_var = tk.StringVar(root)
    app.search_keyword_var = tk.StringVar(root)
    app.filter_group_var = tk.StringVar(root)
    app._collapsed_groups = {"hidden"}
    app.tree = tree = ttk.Treeview(root, columns=("id",), show="headings", height=2)
    tree.pack()
    app._compute_row_values = lambda item: ((item["id"],), "")
    app._update_visit_button_state = lambda: None
    app._update_search_match_label = lambda **kwargs: None
    app._update_group_filter_options = lambda: None
    app._is_auto_start_enabled = lambda: False
    app._get_ports_for_selected = lambda: (None, [])
    app._bind_move_keys()
    assert main.save_config([dict(id=i,name=str(i),path=f"test{i}.bat",group="hidden" if i==2 else "")
                             for i in range(1,9)])
    app._load_config()
    running = app.items[3]
    running["pid"] = 12345
    tree.focus_force()
    root.update()
    tree.selection_set(tree.get_children()[2], tree.get_children()[4])
    def ids():
        return [item["id"] for item in app.items]
    for key,expected in [("Home",[4,2,6,1,3,5,7,8]),("End",[1,2,3,5,7,8,4,6])]:
        tree.event_generate("<Alt-"+key+">")
        root.update()
        assert ids()==expected,(ids(),errors)
        assert [app._item_id_from_tree_iid(i) for i in tree.selection()]==[4,6]
        assert tree.bbox(tree.focus())
    with patch.object(tk.Menu,"tk_popup",autospec=True) as popup:
        app._on_tree_right_click(SimpleNamespace(y=tree.bbox(tree.focus())[1]+3,x_root=0,y_root=0))
        menu=popup.call_args.args[0]
        assert str(menu.entrycget(app._lang["menu_move_bottom"],"state"))=="disabled"
        assert str(menu.entrycget(app._lang["menu_move_top"],"state"))=="normal"
        with patch("tkinter.simpledialog.askinteger",return_value=2):
            menu.invoke(app._lang["menu_move_position"])
    assert ids()==[1,2,4,6,3,5,7,8],(ids(),errors)
    assert app.items[2] is running and running["pid"]==12345
    with patch.object(main,"save_config",return_value=False):
        app._on_move_row("top")
    assert ids()==[1,2,4,6,3,5,7,8]
    app._load_config()
    assert ids()==[1,2,4,6,3,5,7,8] and not errors,errors
    root.destroy()
    print("Tk shortcuts, menu, selection, hidden row, scroll, PID, save failure and reload OK")


if __name__=="__main__":
    with TemporaryDirectory() as tmp,patch.object(main,"CONFIG_PATH",Path(tmp)/"tasks.json"):
        check()
