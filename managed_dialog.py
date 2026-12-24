"""Tie Tk polling and UI variables to the dialog that owns them."""
import tkinter as tk
from weakref import proxy


class ManagedDialog(tk.Toplevel):
    """Cancel pending Tk timers before Tk deletes their Python commands."""

    def __init__(self, parent):
        self._pending = set()
        self._variables = []
        self._closing = False
        super().__init__(parent)

    def variable(self, kind=tk.StringVar, value=None):
        # Tcl variables must be finalized on the UI thread. Callback cycles can
        # otherwise keep them alive until a management worker triggers Python GC.
        variable = kind(master=self, value=value)
        self._variables.append(variable)
        return proxy(variable)

    def after(self, ms, func=None, *args):
        if self._closing:
            return None
        if func is None:
            return super().after(ms)

        def run():
            self._pending.discard(timer)
            if not self._closing:
                func(*args)

        timer = super().after(ms, run)
        self._pending.add(timer)
        return timer

    def after_cancel(self, timer):
        self._pending.discard(timer)
        return super().after_cancel(timer)

    def destroy(self):
        if self._closing:
            return
        self._closing = True
        for timer in tuple(self._pending):
            self.after_cancel(timer)
        super().destroy()
        self._variables.clear()
