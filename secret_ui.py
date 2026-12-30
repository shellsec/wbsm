"""Local Tk controls for revealing a credential without copying or saving it."""
import re
import tkinter as tk
from tkinter import ttk


class SecretField(ttk.Frame):
    def __init__(self, parent, tr, *, password=False, **entry_options):
        super().__init__(parent)
        self._show = tr("查看密码", "Show password") if password else tr("查看密钥", "Show key")
        self._hide = tr("隐藏密码", "Hide password") if password else tr("隐藏密钥", "Hide key")
        self.entry = ttk.Entry(self, show="*", **entry_options)
        self.toggle = ttk.Button(self, text=self._show, command=self._toggle)
        self.toggle.pack(side="right", padx=(6, 0))
        self.entry.pack(side="left", fill="x", expand=True)
        top = self.winfo_toplevel()
        # Child-to-child focus changes (including clicking the button) stay local.
        top.bind("<FocusOut>", lambda event: self.hide() if event.widget is top else None, add="+")
        self.bind("<Unmap>", lambda event: self.hide())

    def _toggle(self):
        if self.entry.cget("show"):
            self.entry.configure(show="")
            self.toggle.configure(text=self._hide)
        else:
            self.hide()

    def hide(self):
        if self.toggle.winfo_exists() and self.entry.winfo_exists():
            self.entry.configure(show="*")
            self.toggle.configure(text=self._show)


class HeaderField(SecretField):
    """Keep ordinary HTTP headers readable, including when a secret is removed."""
    _credential = re.compile(
        r"(?im)^\s*(?:x-api-key|x-wbsm-management-key|authorization|proxy-authorization|cookie)\s*:"
    )

    def __init__(self, parent, tr, variable):
        super().__init__(parent, tr, textvariable=variable, width=36)
        self.sensitive = None

        def update(*_):
            sensitive = bool(self._credential.search(variable.get()))
            if sensitive == self.sensitive:
                return
            self.sensitive = sensitive
            if sensitive:
                self.toggle.pack(side="right", padx=(6, 0), before=self.entry)
                self.hide()
            else:
                self.toggle.pack_forget()
                self.entry.configure(show="")

        update()
        trace = variable.trace_add("write", update)
        self.bind("<Destroy>", lambda event: variable.trace_remove("write", trace))

    def hide(self):
        if self.sensitive:
            super().hide()


def show_secret(parent, tr, title, value, copy, *, password=False, revealed=False):
    """A read-only local view. An explicit View click can open it already revealed."""
    win = tk.Toplevel(parent)
    win.title(title)
    win.transient(parent)
    field = SecretField(win, tr, width=min(80, max(36, len(value) + 2)), password=password)
    field.entry.insert(0, value)
    field.entry.configure(state="readonly")
    field.pack(fill="x", padx=12, pady=12)
    if revealed:
        field.toggle.invoke()
    buttons = ttk.Frame(win)
    buttons.pack(fill="x", padx=12, pady=(0, 12))
    ttk.Button(buttons, text=tr("复制密码", "Copy password") if password else tr("复制密钥", "Copy key"),
               command=copy).pack(side="left")
    previous = parent.grab_current()

    def close():
        win.destroy()
        if previous and previous.winfo_exists():
            previous.grab_set()

    ttk.Button(buttons, text=tr("关闭", "Close"), command=close).pack(side="right")
    win.protocol("WM_DELETE_WINDOW", close)
    win.bind("<Escape>", lambda event: close())
    win.grab_set()
    return win
