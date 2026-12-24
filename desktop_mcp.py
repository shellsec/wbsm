"""Detection and removal of the private Windows-MCP 0.9.1 shipped by earlier releases."""
import os
from pathlib import Path
import shutil
import stat

from browser_runtime import _regular, _runtime_lock


def executable(root):
    return Path(root) / "windows-mcp-0.9.1" / "bin" / "windows-mcp.exe"


def is_ready(root):
    installed = executable(root)
    return installed.is_file() and installed.with_suffix(".verified").is_file()


def _install_paths(root):
    return executable(root).parent.parent, Path(root) / "python"


def has_installation(root):
    # A Python directory alone does not identify a WBSM installation.
    exe = executable(root)
    return exe.is_file() or exe.with_suffix(".verified").is_file()


def uninstall(root):
    root = Path(root).absolute()
    if not has_installation(root):
        return
    with _runtime_lock(root):
        paths = [path for path in _install_paths(root) if os.path.lexists(path)]
        for path in paths:
            if not _regular(path, stat.S_ISDIR) or path.resolve().parent != root.resolve():
                raise OSError(f"Invalid Windows-MCP directory: {path}")
        for path in paths:
            shutil.rmtree(path)
