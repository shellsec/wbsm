# User guide

[Project overview](../README.md)

## Use Cases

| Scenario | Description |
|----------|-------------|
| Personal script hub | Centralize backup/sync/local services; optional launch-on-app-start and keep-alive |
| Local dev | Start/stop many services at once; groups, work dir, and launch args |
| Scheduled maintenance | Daily/hourly start, restart, stop without Windows Task Scheduler |
| LAN remote control | Optional `WindowsBatchScriptManager_api_server.py` over HTTP/MCP (Python + auth); open `http://<LAN-IP>:8765/` for connect docs |
| Adopt running processes | Scan running scripts or match by path on refresh |
| HTTP task to own API | `/start` and `/stop` are POST; HTTP tasks can use GET/POST plus `X-API-Key` (GET-only cannot fire those endpoints) |
| Avoid retyping IP/key | **Load API Calls** or **Fill Local API** writes the LAN URL and header |
| Find API script / exe | **Open tool folder** opens the exe / `main.py` directory |
| Remote `/list` WinError 740 | GUI exe set to "Run as administrator" can break LAN `/list`; run the API with Python and turn off the EXE compatibility flag |
| API killed by Restart All | Putting the API script in the task list lets Restart All stop the API first; use standalone **Start API** instead |

## Platform Notes

| Feature | Windows | macOS / Linux |
|---------|---------|----------------|
| Run | `python main.py` or **exe** | `python3 main.py` at **repo root** |
| Script types | bat/cmd, PowerShell, py, node, … | Shell, Python, Node primarily |
| Config file | `WindowsBatchScriptManager_scripts.json` (default: next to exe/script) | Same filename; path may use XDG/App Support when frozen |
| Login auto-start | Registry Run | launchd (Mac) / systemd user (Linux) |
| Shutdown/reboot tasks & toolbar | Yes | No |
| Stop all batch outside manager | Yes | No |
| HTTP API | Yes (needs Python) | Yes |
| Relative paths (empty work dir) | Resolved against config directory | Same |

Subfolders `linuxBatchScriptManager/` / `macBatchScriptManager/` ship **platform_impl** (and optional standalone copies). Day-to-day cross-platform use: root `main.py` only.

## Features

- **Unified Management**: Add, edit, delete scripts; supports multiple script types:
  - **Batch**: `.bat`, `.cmd`
  - **Python**: `.py`
  - **Node.js**: `.js`, `.mjs`, `.cjs`, `.ts`, `.jsx`, `.tsx`
  - **PowerShell**: `.ps1`
  - **VBScript**: `.vbs`
  - **JScript**: `.js`, `.jse` (preferentially identified as Node.js)
  - **WSF**: `.wsf`
  - **Shell**: `.sh` (Git Bash/WSL)
  - **HTTP Request**: `http://` or `https://` URL (GET by default; POST and custom headers such as `X-API-Key` are supported; older tasks with no method/headers stay GET with no headers)
  - **Process Management**: Process name (e.g., `notepad.exe`), directly start/stop programs
  - **Direct Command**: Enter command line directly (e.g., `ping 8.8.8.8`, `ipconfig`, `python -c "print('hello')"`), supports pipes, redirection, etc.; supports scheduled tasks and log output
  - **System Shutdown / Reboot**: Task types with no script path; manual Start or scheduled Start runs graceful Windows shutdown/reboot
- **Start / Stop / Restart Task**: One-click operations on selected items; stopping will terminate the process tree (including child processes)
- **System shutdown/reboot**: GUI buttons or task types; remote API `GET/POST /shutdown`, `/reboot`
- **Standalone API panel**: Toolbar `API: Start/Stop/Restart API`, optional **Launch API when app starts**, and **Load API Calls** beside those buttons; default `WindowsBatchScriptManager_api_server.py`; whitelist keeps API alive during `/shutdown`, `/reboot`, `/restart-all`. Starting API writes call settings to `api_config.json` and does **not** auto-insert tasks; **Load API Calls** writes the Local API group (`GET /list`, `POST /start?id=1`, …; `id=1` is only an example). Starting API does **not** open a browser; visit `http://<LAN-IP>:8765/` for API/MCP docs.
- **Path & Working Directory**: Each record can set script path and working directory (relative paths resolve against config file directory if work dir is empty); saved to `WindowsBatchScriptManager_scripts.json`, automatically loaded on next launch
- **Status & PID**: Table displays running status and main process PID; refresh interval can be set via menu "Settings" → "Refresh interval" (2/4/8 sec), can "Pause Refresh" / "Resume Refresh"; items with invalid path show "Path invalid" in status column
- **Running Process Adoption**: Scripts already in the list but started externally (e.g., CMD, File Explorer), including .exe, will be automatically matched by path on refresh and shown as "Running", no need to click "Start" again; requires `psutil`
- **Port Detection**: Automatically displays listening ports of the process tree (depends on `psutil`, falls back to `netstat -ano`)
- **Page Title**: The "Title" column automatically fetches webpage titles of web services (asynchronous background fetching, non-blocking UI)
- **Click to Visit**: Toolbar "Visit" button or right-click "Visit :port", or ":port" buttons in popup, opens `http://localhost:port` in browser
- **Process View & Resource Monitoring**: Select a running item, click "Ports/Processes" to view main process and child processes' PID, name, path, CPU%, memory MB (requires `psutil`)
- **Scan Running**: Identifies **currently running** script processes in the system (parses script paths from command line), can "Add to Manager" or "Add All" to manage, or "End Selected"
- **Start All / Stop All**: One-click start or stop all items in the list
- **Stop All Batch Scripts Outside Manager**: Stops all running batch scripts in the system (including those in the list and outside); **Open tool folder** to its right opens the exe / `main.py` directory
- **Duplicate**: Clone selected items (name appended with "(副本)"), can be edited for variants; right-click "Copy" submenu to copy name/path/PID
- **Specify Interpreter**:
  - **Python**: Can fill `py -3.11`, interpreter path, etc., leave empty to use current Python
  - **Node.js**: Can fill `node`, `node.exe` or path, leave empty to use `node`
  - **Shell**: Can fill `bash`, `sh` or path, leave empty to use `bash`
- **Auto Restart (Keep-Alive)**: Check "Auto Restart on Crash" when editing, automatically restarts every few seconds when process exits abnormally (set in edit dialog, not shown in table); **Crash Loop Detection**: auto-disables keep-alive after 5+ restarts per minute
- **Runtime & Exit Code**: Captures exit code and runtime (about X seconds) when process exits, displayed in status bar; same prompt about 1.5 seconds after **quick exit after start**
- **Log Output to logs/**: Python, Node.js, PowerShell can check "Log output to logs/ on start", stdout/stderr written to `logs/`; if saved, path is shown on exit, **quick exit after start** can popup to show recent output
- **Grouping/Tags**: Can set "Group/Tag" when editing (e.g., Project A, Monitor, API, etc.), table displays group column; can "Filter by Group" above table for quick filtering
- **Keyword Search & Locate**: Enter a keyword in the filter row, click "Locate" (or press Enter) to jump to the first matching row (ID/name/group/path/work dir); "Next" finds the next match
- **IP Address Display**: Filter row shows local IP (click to copy); third row shows public IP to the right of "Stop All Batch Scripts Outside Manager" (click to copy); local and public IP are both loaded asynchronously after main loop starts (non-blocking startup); public IP checks network reachability first and shows "Unable to get IP" when offline; filter row supports horizontal scrolling when content is too wide
- **Home**: Menu "Home" opens the project GitHub page (https://github.com/shellsec/wbsm) in browser
- **Export/Import Config**: Toolbar "Export Config" / "Import Config" (merge or replace); saves auto-write `.bak`; Settings → "Restore config from last backup"
- **Scheduled Tasks**: Daily/hourly/minutely/weekly/monthly/every-N-hours/quarterly/yearly/once/weekday; toolbar **Schedules** overview shows next run times
- **Execution History**: Records start/stop, runtime, exit code; date filter + CSV export; statistics via "Execution History"
- **Start Failure Diagnosis**: Status bar shows concrete reasons; right-click "Diagnose start" / "Copy diagnosis"
- **System Tray (Windows)**: Optional "Minimize to tray on close" (ctypes, no Pillow); tray right-click: Show / Stop All / Quit
- **Exception Notifications**: Popup on abnormal exit; Webhook GET/POST with automatic retries; configure via "Notification Config"
- **Batch Edit**: Select multiple scripts, use "Batch Edit" button to modify group, interpreter, launch arguments, scheduled tasks, keep-alive, log output in bulk
- **HTTP Request Tasks**: Support adding `http://` or `https://` URL; GET by default, optional POST and custom headers (e.g. `X-API-Key`) for calling this tool's API; older tasks with no method/headers stay GET with no headers; automatically sends request on start and shows response status code; auto-disable keep-alive for HTTP request type; add/edit dialog has **Fill Local API**
- **Drag & Drop**: Drag script files into the window to add as new tasks; supports batch dropping; always adds new tasks without replacing existing ones
- **Process Management Tasks**: Support adding process name (e.g., `notepad.exe`) as process management task; can directly start/stop specified programs; process not existing does not affect adding
- **Direct Command Tasks**: Support entering command line directly (e.g., `ping 8.8.8.8`, `ipconfig /all`, `python -c "print('hello')"`), executed via `cmd.exe /c`, supports pipes, redirection and other Windows command-line features; supports keep-alive, scheduled tasks, and log output; auto-detection: commands with spaces and no file extension on the first word are automatically identified as command type
- **Add/Edit Dialog**: Unified form for name, path, working directory, group, interpreter (Python/Node.js/Shell), keep-alive, log output (Python/Node.js/PowerShell/Command), scheduled tasks; path and working directory can be browsed; automatically shows/hides relevant options based on script type; type dropdown supports Script / HTTP Request / Process Management / Direct Command; HTTP tasks can use **Fill Local API**
- **Main Panel Add (Manual) Button**: Toolbar "Add (Manual)" button opens add dialog for manual URL, process name, or command input without file picker
- **Right-Click Menu**: Open file/dir, visit port, copy info, group start/stop, view log, diagnose start, etc.
- **Row Reordering**: Alt+drag to reorder rows; Alt+↑/↓ keyboard shortcuts to move rows up/down; right-click "Move Up/Move Down"
- **Template System**: Save script config as template, add new scripts from template, manage existing templates
- **Auto Start on Boot**: Right-click menu to set the manager as Windows startup item
- **View Log**: Right-click "View Log" to view script log file (whether running or not), auto-displays last 100KB
- **Button Shortcut Tooltips**: Hover toolbar buttons to see keyboard shortcuts (e.g., Ctrl+N, F5, etc.)

## How to Run

1. Install dependencies (recommended, for port and process details):
   ```bash
   pip install -r requirements.txt
   ```
   Can run without it, port detection will use `netstat`, process details will be simplified.

2. Start the program:
   ```bash
   python main.py
   ```
   To stay out of the way on boot: **Settings → Minimize to taskbar on start**, or `python main.py --minimized`.
   Windows stay-resident: **Settings → Minimize to tray on close** (tray right-click: Show / Stop All / Quit).
   **macOS / Linux**: `python3 main.py` at the repository root; add-dialog soft-filters Windows-only extensions (`.bat/.cmd/.vbs/.exe`).

## macOS / Linux quick check

```bash
pip install -r requirements.txt
python3 main.py --config-path
cat > test.sh <<'EOF'
#!/bin/bash
echo hello; sleep 60
EOF
chmod +x test.sh
python3 main.py --add --path "./test.sh" --name "test" --script-type shell
python3 main.py --start 1 && python3 main.py --status 1 --json && python3 main.py --stop 1
```

Optional API: `pip install fastapi uvicorn` then `python3 WindowsBatchScriptManager_api_server.py --host 127.0.0.1 --port 8765` and `curl -H "X-API-Key: change-me-in-production" "http://127.0.0.1:8765/list"`.

## Command Line (CLI)

Running without arguments starts the GUI; with arguments it runs in CLI mode and exits after the command (for scripts and automation). **When built as exe on Windows**, same support: `wbsm.exe --list --json`.

| Argument | Description |
|----------|-------------|
| `--config-path` | Print script list config path (`WindowsBatchScriptManager_scripts.json`) |
| `--list` / `-l` [--json] | List all scripts (id, name, path, running, pid) |
| `--status` [ID or name] [--json] | Status of one or all |
| `--start` ID or name | Start |
| `--stop` ID or name | Stop |
| `--restart` ID or name | Restart |
| `--start-all` | Start all |
| `--stop-all` | Stop all |
| `--restart-all` | Restart all (stop then start) |
| `--shutdown` | Stop managed scripts then shut down Windows (optional `--force`) |
| `--reboot` | Stop managed scripts then reboot Windows (optional `--force`) |
| `--add` | Add script (requires `--path`; optional `--name`, `--work-dir`, `--group`, `--script-type`, `--interpreter`, `--args`, `--env-vars`, `--auto-restart`, `--log-output`, schedule params, etc.) |
| `--update` ID or name | Update one (same fields as add; `--no-auto-restart`, `--no-log-output`) |
| `--delete` ID or name | Delete one |
| `--export` [file path] | Export config (omit path for stdout) |
| `--import` file path [--replace] | Import config (merge by default; --replace to overwrite) |

ID can be numeric (e.g. `2`); name supports substring match (e.g. `trae` matches "trae-changelog"). Use `--json` for machine-readable output.

Example:
```bash
python main.py --list --json
python main.py --start 1
python main.py --add --path "/path/to/script.py" --name "My Script" --script-type python
```

## Remote API and MCP

`WindowsBatchScriptManager_api_server.py` exposes HTTP endpoints and MCP (same process, same port) that call the main CLI via subprocess, for remote start/stop, add, delete, export/import.

**Note:** Use the GUI **API: Start/Stop/Restart API** panel (optional **Launch API when app starts**). If listed as a task, `/shutdown`, `/reboot`, and `/restart-all` skip the API via whitelist; still prefer running API standalone. Starting the API does **not** open a browser and does **not** auto-insert tasks; it only writes call settings to `api_config.json`. Use **Load API Calls** beside the API buttons to write Local API HTTP tasks (with `X-API-Key`; `id=1` is only an example). The add/edit dialog also has **Fill Local API**. **Open tool folder** (next to "Stop All Batch Scripts Outside Manager") finds the API script / exe.

1. Install API dependencies:
   ```bash
   pip install fastapi "uvicorn[standard]"
   ```
2. Start the API server:
   ```bash
   python WindowsBatchScriptManager_api_server.py --port 8765
   ```
   - **Auth is enabled by default**; use `--no-auth` only for local debugging (never on public networks)
   - The default is `127.0.0.1`. To allow remote access, select **Other machines** under **Access scope** and restart the API, or pass `--host 0.0.0.0` to the script. Use a custom API key for remote access.
   - Custom API key: `--api-key your-secret` or env `API_KEY`
   - `/` is the connect-docs page by default (`--no-docs` restores JSON)
3. Requests must include header: `X-API-Key: <key>` (default `change-me-in-production`; change in production).
4. On the LAN, open `http://<current-IP>:8765/` for API tables, curl/Python/fetch samples, and one-click MCP JSON. After an IP change, open the new address — the page updates. Saved Cursor config does not auto-rewrite; copy the hostname variant or recopy from the page.

Optional **GET `/exec?cmd=...`** (disabled by default): uncomment `# ENABLE_GET_CMD_EXEC = True` in the API script. High risk — blocked with `--no-auth` or default key on `0.0.0.0`.

Optional **Web Dashboard** (`web_dashboard.py`): binds `127.0.0.1` by default; requires `X-API-Key` (or `/?key=`); not bundled into the GUI exe.

MCP (Cursor / Claude Desktop):

```json
{
  "mcpServers": {
    "script-manager": {
      "url": "http://192.168.1.10:8765/mcp",
      "headers": { "X-API-Key": "change-me-in-production" }
    }
  }
}
```

Tools: `list_scripts`, `script_status`, `start_script`, `stop_script`, `restart_script`, `start_all`, `stop_all` (no shutdown/reboot/exec).

| Method | Path | Description |
|--------|------|-------------|
| GET | / | API/MCP connect docs (default) |
| GET | /health | Health JSON |
| GET | /list | List scripts |
| GET | /status?id=2 | Status |
| POST/GET | /start?id=2 | Start |
| POST/GET | /stop?id=2 | Stop |
| POST/GET | /restart?id=2 | Restart |
| POST/GET | /update?id=2 | Update (optional name, path, work_dir, group, script_type, interpreter, **args**, **env_vars**, auto_restart, log_output, schedule_*, depends_on, …) |
| POST | /add?path=... | Add (path required; optional args, env_vars, schedule_*, …) |
| POST/GET | /start-all, /stop-all, /restart-all | Bulk control (GET supported) |
| POST/GET | /shutdown, /reboot | Windows only: stop managed scripts then power action (`?force=true`) |
| GET | /config-path | Config file path |
| DELETE | /delete?id=2 | Delete |
| GET | /export | Export JSON |
| POST | /import | Import body `{"items": [...]}` |
| POST | /mcp | MCP Streamable HTTP |
| GET | /exec?cmd=... | Run cmd via `cmd.exe /c` (Windows; **off by default**) |

Example (from another machine):
```bash
curl -H "X-API-Key: change-me-in-production" "http://192.168.1.10:8765/list"
curl -X POST -H "X-API-Key: change-me-in-production" "http://192.168.1.10:8765/start?id=1"
```

Examples:

- **LAN `/list`**: another machine calls `GET /list` with `X-API-Key` (above). Auth is on by default; missing header → 401.
- **HTTP task POST start**: add HTTP, method POST, URL `http://<LAN-IP>:8765/start?id=1`, header `X-API-Key: ...`; or **Fill Local API** (empty path becomes `/list`; an existing `/start` becomes POST plus header).
- **Load then change id**: **Load API Calls** writes Local API tasks (`GET /list`, `GET /status?id=1`, `POST /start?id=1`, `POST /stop?id=1`, `POST /restart?id=1`, `POST /start-all`, `POST /stop-all`). Change `id=1` in the URL to a real task ID.
- **Find API script / exe**: **Open tool folder** — same directory as `WindowsBatchScriptManager_api_server.py` (and the packaged exe).
- **Header vs no header**: default `DISABLE_AUTH = False` requires `X-API-Key`. `--no-auth` skips the check for that process. Set `DISABLE_AUTH = True` in the script if you want **Load API Calls / Fill Local API** to omit the header. Do not disable auth on public networks.

CLI and API work on **Windows / macOS / Linux**. Pain point: GUI exe set to "Run as administrator" can make LAN `/list` fail with WinError 740 — run the API with Python and turn off that compatibility flag. The two-file deployment uses the EXE beside the API script. A source deployment uses `main.py` when it is present.

## Usage

1. **Add**: Select "Add" → Choose script file (supports batch, Python, Node.js, PowerShell, VBScript, WSF, Shell, etc.) → Fill in name, working directory, group/tag, interpreter (Python/Node.js/Shell need to fill), keep-alive, scheduled tasks in dialog, can click "Browse" to select path and directory; or use toolbar "Add (Manual)" button to open dialog for manual URL (`http://` or `https://`), process name (e.g., `notepad.exe`), or direct command (e.g., `ping 8.8.8.8`) input
2. **Edit**: Select a row then click "Edit" or double-click, modify in dialog
3. **Duplicate**: Select one or more items → "Duplicate", get new items with "(副本)" in name, can edit again
4. **Start / Start All**: Selected items → "Start"; or "Start All" button in second row to start all non-running items in list
5. **Stop / Stop All**: Selected items → "Stop"; or "Stop All" button in second row to stop all running items in list
6. **Stop All Batch Scripts Outside Manager**: Stops all running batch scripts in the system (including those in the list and outside); **Open tool folder** to its right opens the exe / `main.py` directory (API script / packaged exe)
7. **Restart**: Stop then start
8. **Ports/Processes**: Select a **running** item → "Ports/Processes", popup shows listening ports, process tree and resources (CPU%, memory MB); ":port" buttons below, click to open `http://localhost:port` in browser
9. **Visit**: Select a running item with ports → "Visit" opens the first port; or right-click "Visit :port" to open specified port
10. **Group Filter**: "Filter by Group" dropdown above table selects group, only shows items in that group; "Clear Filter" restores showing all
11. **Keyword Search & Locate**: Enter text in "Keyword" box, click "Locate" or press Enter to select and scroll to the first matching row (ID/name/group/path/work dir); "Next" jumps to the next match
12. **IP Address Display**: Filter row shows local IP (click to copy); third row shows public IP to the right of "Stop All Batch Scripts Outside Manager" (click to copy); public IP is automatically fetched on startup; when filter row content is too wide, a horizontal scrollbar appears for scrolling
13. **Export/Import Config**: Export/import JSON; Settings → restore from `.bak`
14. **Execution History**: View stats; date filter + CSV export
15. **Schedule Overview**: Toolbar "Schedules" lists enabled jobs and next run times
16. **Exception Notifications**: Notification rules + Webhook (with retries)
17. **Batch Edit**: Bulk change group, interpreter, schedule/keep-alive/log flags
18. **Pause Refresh / Resume Refresh**: Pause auto-refresh; Settings → refresh interval 2/4/8s
19. **Scan Running**: List running script processes (psutil); add or end selected
20. **Scheduled Tasks**: Enable in edit dialog (daily/hourly/… start/restart/stop)
21. **Right-Click Menu**: Open file/dir, ports, copy, group ops, logs, diagnose start
22. **Row Reordering**: Alt+drag / Alt+↑↓ / Move Up-Down
23. **Template System**: Save / apply / manage templates
24. **Auto Start / Tray**: Boot startup; Windows tray minimize on close
25. **View Log**: Last 100KB of script log
26. **Home**: Opens GitHub project page
27. **Start API**: Toolbar **Start API** (optional **Launch API when app starts**). Writes `api_config.json` only — does **not** insert tasks or open a browser; open `http://<LAN-IP>:8765/` for docs
28. **Load API Calls**: Writes the Local API group (`GET /list`, `POST /start?id=1`, …). `id=1` is an example — edit the URL to a real task ID
29. **Fill Local API**: In the add/edit HTTP dialog, fills LAN URL, method (`/start` `/stop` `/restart` `/start-all` `/stop-all` → POST), and `X-API-Key`; omits the header only when the script has `DISABLE_AUTH = True`

## Files

| File/Directory      | Description                              |
|---------------------|------------------------------------------|
| `version.py`        | App version (**1.3.0**, shared by GUI & API) |
| `main.py`           | Main program (GUI + CLI)                 |
| `WindowsBatchScriptManager_api_server.py` | HTTP API + MCP server (GUI panel can start/stop; avoid restart-all on API task; open `/` for connect docs) |
| `api_config.json`   | API auto-start and call settings (written on API start; does not auto-insert tasks; optional) |
| `app_config.json`   | GUI app settings (e.g. minimize on start, optional) |
| `WindowsBatchScriptManager_scripts.json` | Script task list (auto-generated and saved) |
| `requirements.txt`  | Optional dependency `psutil`; API also needs fastapi, uvicorn |
| `logs/`             | Script output log directory (auto-created) |
| `linuxBatchScriptManager/` | Linux platform impl (in this repo; standalone Linux project in **LinuxBatchScriptManager** directory) |
| `macBatchScriptManager/`   | macOS platform impl (in this repo; standalone Mac project in **MacBatchScriptManager** directory) |

## Building EXE (Windows)

Recommended: use `build_exe.spec` (automatically filters win32com runtime hooks to prevent startup crashes on Windows Server etc.):

```bash
python -m pip install -r requirements-build.txt
python -m PyInstaller build_exe.spec
```

Run `build_exe.bat onefile` to build the standalone EXE used in the two-file release. Running `build_exe.bat` by itself builds the folder edition. Each build goes into a new `dist/release-<timestamp>/` directory.

When using SmartPacker or similar GUI tools, add exclude module arguments:
```
--exclude-module win32com --exclude-module pythoncom --exclude-module pywintypes --exclude-module win32api --exclude-module win32gui --exclude-module win32con
```

> **Note**: `psutil` installation pulls in `pywin32`, and PyInstaller auto-detects and adds win32com runtime hooks, which may crash on some Windows Server due to DLL load failure. Excluding these modules doesn't affect functionality (the program doesn't use win32com).

## Tips

- **Script Startup**:
  - **Batch**: Runs in independent CMD window
  - **Python**: By default runs in **independent console window**, `print` and errors displayed in that window
  - **Node.js**: Runs in independent console window
  - **PowerShell**: Runs via `powershell.exe -ExecutionPolicy Bypass -File`
  - **VBScript/JScript/WSF**: Runs via `cscript.exe //NoLogo`
  - **Shell**: Runs via `bash` (requires Git Bash or WSL installation)
  - **HTTP Request**: Sends GET (default) or POST to the specified URL on start, with optional custom headers; older tasks with no method/headers stay GET with no headers; status bar shows response status code and response time; auto-disable keep-alive for HTTP request type (curl exits normally, no need to restart)
  - **Process Management**: Finds and starts program by process name on start (e.g., `notepad.exe`), stops corresponding process on stop; process not existing does not affect adding task
  - **Direct Command**: Executes entered command via `cmd.exe /c` (e.g., `ping 8.8.8.8`, `ipconfig /all`), supports pipes (`|`) and redirection (`>`); supports log output and scheduled tasks
  - If exits quickly after start, status bar will show **runtime and exit code** after about 1.5 seconds for troubleshooting
- **Runtime & Exit Code**: When process exits (including "quick exit after start", auto-refresh detects stopped), captures exit code and runtime (about X seconds), displayed in status bar; exit code 0 is usually normal, non-zero is usually error
- **Log Output to logs/**: When editing scripts, can check "Log output to logs/ on start", stdout/stderr written to `logs/name_timestamp.log`, **quick exit after start** automatically pops up to show recent output, or prompts "Output saved to logs/xxx"
- **Interpreter Settings**:
  - **Python**: Empty = current `sys.executable`; can fill `py -3.11`, `py -3.10`, `D:\conda\envs\xx\python.exe`, etc.
  - **Node.js**: Empty = `node`; can fill `node`, `node.exe` or full path
  - **Shell**: Empty = `bash`; can fill `bash`, `sh` or full path (e.g., `C:\Program Files\Git\bin\bash.exe`)
- **Keep-Alive**: After checking, checks every about 4 seconds; if process exits, automatically restarts (cannot distinguish normal exit from crash); **Pause Refresh** also pauses keep-alive; **Crash Loop Detection**: auto-disables keep-alive after 5+ restarts per minute
- **Scan Running · Add All**: Skips items with "script path already in manager" to avoid duplicates; prompt shows added count and skipped count; supports identifying all script types (batch, Python, Node.js, PowerShell, etc.)
- **Running Process Adoption**: If script is already in list, and started outside manager (double-click script, run in CMD, etc.), manager will automatically adopt by path on auto-refresh or click "Refresh Status", status becomes "Running" and shows PID; depends on `psutil`; supports all script types
- **Grouping/Tags**: Fill "Group/Tag" field when editing, can be used for categorization by project, type, etc.; select group when filtering to only show items in that group
- **Keyword Search & Locate**: Enter keyword in filter row, click "Locate" or press Enter to match by ID, name, group, path, work dir and select/scroll to that row; "Next" continues from the current selection
- **IP Address Display**:
  - Filter row shows local IP (click to copy); third row shows public IP to the right of "Stop All Batch Scripts Outside Manager" (click to copy)
  - Local and public IP are both loaded asynchronously after main loop starts (non-blocking startup); public IP checks network reachability first and shows "Unable to get IP" when offline
  - Shows "Unable to get IP address" if public IP fetch fails
  - When filter row content is too wide, a horizontal scrollbar automatically appears on the right for scrolling
- **Config Save**: Atomic write + automatic `.bak`; restore from Settings if needed
- **Minimize / Tray**: Settings → minimize to taskbar and/or tray on close (`app_config.json`); tray via ctypes (no Pillow); CLI/API for headless use
- **Stop & Status**: Already-stopped items show a status hint; invalid paths show "Path invalid"; start failures show a concrete reason + diagnose dialog
- **Export/Import Config**: Export omits runtime PID; merge skips existing paths; replace clears then imports
- **Scheduled Tasks**:
  - Ten schedule types; start/restart/stop actions; 10s check interval
  - "Once" auto-disables after run; toolbar **Schedules** overview for next runs
  - Full schedule params via CLI/API
- **Execution History**:
  - Up to 100 records per script in `execution_history.json`
  - Statistics, date filter, CSV export
- **Exception Notifications**:
  - Conditions: non-zero exit / quick exit; Webhook GET/POST with up to 2 retries
  - Config in `notification_config.json`
- **Batch Edit**:
  - Supports batch modification of group, interpreter
  - Supports batch enable/disable scheduled tasks, keep-alive, log output
  - Only modifies selected options, empty fields are not modified
- Port and process details, resource monitoring require `psutil`; in some environments `psutil.net_connections()` may require administrator privileges to see all connections
- **Performance Optimization**: Port query results cached for 30 seconds to avoid repeated `psutil.net_connections()` calls every 4 seconds; table uses incremental updates, only updating changed rows; group filter options only rebuild when row count changes
- **Config Hot Reload**: After modifying config via CLI or API, GUI automatically detects `WindowsBatchScriptManager_scripts.json` changes and reloads without restarting the manager
- **Drag & Drop**: Drag script files into window to add as new tasks; supports batch drop; always adds new tasks without replacing existing ones
- **HTTP / Local API**:
  - Method GET or POST; one header per line (e.g. `X-API-Key: change-me-in-production`); older tasks stay GET with no headers
  - **Fill Local API** picks the method from the URL: `/list` and `/status` → GET; `/start`, `/stop`, `/restart`, `/start-all`, `/stop-all` → POST
  - **Load API Calls** writes the seven Local API tasks above (same URL+method updates in place). **Start API** itself does not insert those tasks
  - Requests need the header by default. `--no-auth` only skips the check for that process. Set `DISABLE_AUTH = True` in the script if **Load / Fill** should omit the header. **Open tool folder** finds the API script / exe
- **Pain points**:
  - GET-only HTTP tasks cannot fire this tool's POST `/start` endpoints
  - Retyping LAN IP and `X-API-Key` on every machine
  - GUI exe set to "Run as administrator" can make LAN `/list` fail with WinError 740
  - Putting the API script in the task list lets Restart All kill the API first

## Maintenance mode and manual replacement

Before replacing the EXE manually, choose **Settings → Start only WBSM next time**. Maintenance mode skips task and service auto-start, startup restarts, schedules, keep-alive and task chains. Existing processes keep running. Select **Resume automation** to resume future scheduling with the saved settings.

Run `wbsm.exe -m` from CMD to enter maintenance mode for the current launch.

<details>
<summary>View maintenance mode</summary>

![WBSM shows Maintenance mode in its window title while keeping the task list visible](screenshots/maintenance-en-US.png)

</details>

## Remote management

### Authorize once

1. Enable SSH on the Windows target and import the controller's public SSH key. **More → Start with WBSM** starts SSH when WBSM opens. It does not register WBSM for Windows startup.
2. Open **Remote Access → Management**. Access is off by default. Under **Forwarding & ports**, enter one approved destination per line, such as `linux.example.com:22`. Enter allowed SSH listener ports separately, for example `22, 5020`. An empty list disables that delegation. Under **Folders**, choose exact folders and maximum access. Saving these limits changes neither SSH configuration nor file permissions.
3. To manage the local API, generate a local API key here or keep your existing custom key. Existing custom credentials are preserved. Configure a running API or a network listener through API authentication settings. Key changes and program updates are separate permissions. Click **Enable management** and copy the management key separately into the controller's secret store.
4. Use Python 3 and the OpenSSH tools including `ssh-keyscan` on the controller. Unpack the matching [wbsm-operations plugin](https://github.com/shellsec/wbsm/releases/latest) and run these examples from the directory containing `remote_cli.py`. Place the trusted **Copy AI Connection** JSON on the clipboard. It may contain an account password. Keep it out of logs, tickets and source control.

```powershell
# Preserve Unicode paths in Windows PowerShell 5.1
$OutputEncoding = New-Object System.Text.UTF8Encoding
Get-Clipboard -Raw | python .\remote_cli.py office --enroll -
# For multiple endpoints or an explicit private key, enroll with this command instead
Get-Clipboard -Raw | python .\remote_cli.py office --enroll - --endpoint 192.0.2.10:22 --identity "$HOME\.ssh\id_ed25519"
python .\remote_cli.py office --verify
```

Use the verified endpoint for your target. Enrollment pins only matching host keys and checks SSH hostname and SFTP `pwd` before saving the alias under `~/.wbsm/hosts`. Give each machine its own alias. Saved profiles contain the address, port, account, server public keys, instance ID and optional identity file path. They omit passwords, private key material and management secrets. Existing OpenSSH aliases work with preverified host keys.

### Routine operation

Configure `WBSM_MANAGEMENT_KEY_OFFICE` using your controller's secret store. The suffix is the uppercased alias with non-alphanumeric characters replaced by underscores. For a single target use `WBSM_MANAGEMENT_KEY`. Management, API and SSH keys are independent. Keep them out of chat. Pipe JSON via stdin to avoid quoting issues with Windows PowerShell.

```powershell
python .\remote_cli.py office --manage status
python .\remote_cli.py office --manage api.start
python .\remote_cli.py office --manage api.verify
python .\remote_cli.py office --manage browser.info
'{"enabled":true,"targets":["linux.example.com:22"]}' | python .\remote_cli.py office --manage ssh.forwarding --data -
python .\remote_cli.py office --manage history
```

Check `status.actions` first. Use only operations requested by the user.

| Purpose | Actions | Parameters and scope |
|---|---|---|
| State and audit | `status`, `history`, `operation` | Use `--manage operation --request-id <id>` for one receipt |
| API | `api.verify`, `api.start`, `api.restart`, `api.stop`, `api.sync` | One instance. Launch on loopback with a custom API key and working Python dependencies. Sync recognized bundled versions only. Preserve custom scripts |
| SSH | `ssh.start`, `ssh.restart`, `ssh.startup`, `ssh.port` | Startup accepts `{"enabled":true}`. Change ports using `{"previousPort":22,"port":5020}`. There is no remote SSH stop |
| Forwarding | `ssh.forwarding` | `{"enabled":true}` applies all delegated targets. Add `targets` to select a subset. Disable with `{"enabled":false}`. Exact destinations and system restrictions apply |
| Logs and public keys | `ssh.logs`, `ssh.audit`, `ssh.keys`, `ssh.key.add`, `ssh.key.revoke` | Audit uses boolean `enabled`. Add one `publicKey` line or revoke by `fingerprint`. Test the replacement first. The last public key cannot be removed remotely |
| Directory permissions | `directories.list`, `directory.grant`, `directory.revoke` | Use `{"path":"D:\\Apps","permission":"modify"}` or `read`. Revoke by `path`. Only the original registered directory qualifies. Drive roots, arbitrary descendants and external ACLs are excluded |
| Browser | `browser.info`, `browser.install`, `browser.verify`, `browser.stop`, `browser.start` | Installation and repair reuse verified components and test under the SSH account. Stop pauses new captures |
| Cua | `desktop.info`, `desktop.install`, `desktop.start`, `desktop.verify`, `desktop.stop` | For an authorized, waiting app use `python remote_cli.py office --desktop` as the stdio MCP command. This cannot grant new desktop access |
| WBSM | `program.check`, `program.update` | Request the latest official build. Verify the new version after restart. A queued update is pending |

For keys, folders and logs, pass the returned `nextOffset` as `{"offset":32}` to read the next page. Pass `--no-wait` to get an immediate operation ID. If disconnected, look up the receipt before retrying. Repeating the same ID and parameters returns its receipt. New operations prune receipts completed more than 90 days ago, with 50 recent entries in the UI and `history`. The last 64 detailed results live only in the current process. Verify the actual state if a receipt says `interrupted`.

### Computer Use

In v1.3.111, use **Remote Access → Computer Use → Enable Computer Use** to turn read-only app snapshots on or off. WBSM remembers this setting and keeps existing grants for ordinary apps. Once you save the scope, you can close the settings windows. Even after restarting WBSM, you can request new snapshots without checking the box again or starting **Temporary control**.

| Goal | Steps |
| --- | --- |
| First setup | Enable SSH and authenticated local API access, then check **Enable Computer Use**. If no grants are saved, WBSM installs and verifies the Cua driver as needed and opens **Remote management → App snapshots**. |
| Select windows | Check **Enable app snapshots**, add at least one window and save. The switch takes effect only with a saved grant. Cancel to discard the changes. Use **Permissions** to edit the scope later. |
| Request a snapshot | Click **Copy AI Connection** in the main **Remote Access** window. Share the details only with a trusted controller. Driver installation and permissions are shown separately. Use `--app-snapshots` on the controller to check that the target window is `ready`. |
| Turn snapshots off or back on | Clear **Enable Computer Use** to stop app snapshots. WBSM keeps the list and each app’s pause state. Turning it back on reuses ordinary app grants. Elevated sharing ends and requires a fresh local window selection. |

The switch leaves SSH and the separate WBSM main-window grant unchanged. It grants no mouse or keyboard access. For clicks and typing, open **More → Computer Use · Advanced** and click **Temporary control**. This section also contains **View only**, **Ask per app** and driver maintenance.

**Approve ordinary apps once and request individual screenshots**

1. On the target, check **Enable Computer Use**. First setup opens **App snapshots**. Use **Permissions** to return to this page later. Make sure **Enable app snapshots** is checked. In **Add apps**, select ordinary apps and click **Add selected**. **Add all** includes all currently eligible standard-user windows. Review the list, then click **Save scope** or **Enable management** on first use.
2. Close both dialogs. Keep WBSM, the API and the application running on a signed-in, unlocked desktop with the target visible and restored. Grants survive restarts. The executable path and contents, window class and title, and SSH key enrollment must still match. New grants distinguish windows of the same app by title, such as two Notepad windows with different filenames. Duplicate titles block capture of those windows. Older grants still require a single window.
3. Use the enrolled alias and `WBSM_API_KEY` on the controller. Run `python remote_cli.py office --app-snapshots`, identify the requested app with state `ready`, then run `python remote_cli.py office --app-screenshot <grant> app.png` with a new filename. A four-second notice on the target lets the operator cancel. No per-request click is needed. Only the controller saves the image. Audit receipts omit images.
4. The saved list also supports **Select all**. Save after pausing, resuming or revoking grants. Use `--pause-app-screenshot <grant>` and `--resume-app-screenshot <grant>` for API pauses. Only the local operator can lift a local pause. A revoked app requires fresh approval.

**First approval for an ordinary app from the controller**. With remote management already enabled, run `python remote_cli.py office --request-app-snapshot sublime_text.exe`. The request expires after ten minutes. The Windows desktop owner uses a separate, enrolled SSH login for the same host and instance. In an interactive terminal, run `python approve_app.py owner <requestId> --instance <verified-instance> --via-api` with a custom primary `WBSM_API_KEY`. Check the host, account, window title and binary hash before confirming. The controller submits a single-use proof to the loopback API within 30 seconds. Run `python remote_cli.py office --app-screenshot sublime_text.exe sublime.png` when the saved grant is ready.

For `elevated`, save work and reopen the app as a standard user. To keep it elevated, the desktop owner must use **Windows picker** locally.

**Optional local approval for one administrator window**

Use the packaged x64 edition on Windows with support for verifying the selected window. The app and WBSM must run under the same Windows account and desktop session.

1. On the target, the desktop owner selects **one** administrator window in **Add apps**. Starting in v1.3.112, this reveals **Keep sharing this window when WBSM exits**, unchecked by default.
2. To reconnect after a normal exit, check the box. Click **Windows picker** and confirm. In the sharing dialog, click **Select in Windows**, manually choose **the same window** in the Windows dialog, then click **Save scope**.

Keep the original window visible with its title unchanged and the `WBSM.WindowShare.exe` indicator visible on the same unlocked desktop. Reconnection requires the same Windows user, SSH account and key enrollment, app, sharing component and active, unpaused grant. Sharing is read-only, with no input control or unattended capture. The companion never installs a service, selects a window automatically, captures the entire screen or elevates privileges. No snapshots are available while WBSM is closed.

- **Checked.** The same WBSM instance can reconnect to the original live window after a normal exit and relaunch, a built-in restart or an update. Reopening the app creates a new window that requires a fresh selection.
- **Unchecked or existing grant.** Normal exit ends sharing. Only a built-in restart or update allows reconnection within 120 seconds. Upgrading leaves the box unchecked for existing grants. After upgrading from v1.3.109, select and save again locally.
- **End sharing.** Click **Stop sharing**, revoke the grant, disable app snapshots or remote management, select another window, or close the original window or indicator. Locking or disconnecting the Windows desktop, signing out, shutting down or rebooting the PC also ends sharing. After sharing ends or reconnection times out, the owner must select and save again locally.
- **Request another image.** Wait for the GUI and authenticated local API to return. Use a **custom primary API key** (`WBSM_API_KEY`). Each capture still checks the enrolled SSH account, key revision and exact window. A four-second notice on the target lets the owner cancel. The public default key cannot capture a picker window. Ordinary app key requirements are unchanged.

For `picker-ended`, the desktop owner must select the window again locally and save. `picker-unavailable` means the system picker is unavailable. `picker-no-frame` means Windows returned no usable image. A locked desktop, a protected window or local cancellation yields no image. Capture never switches to the entire desktop.

Each instance supports up to 32 grants. New apps are never selected automatically. All keys for the enrolled SSH account share these permissions. Content can change without a title change. Select only stable, non-sensitive windows. Browsers, terminals and login prompts are excluded. This read-only scope is separate from WBSM main-window access and temporary control.

Both options use the same CLI commands and enrolled SSH account. The CLI obtains a single-use SSH proof bound to the action and grant for the target's loopback API. It uses `POST /remote-access/desktop/apps` and `POST /remote-access/desktop/apps/{grant}/{screenshot|pause|resume}`. Only saved grants are listed. The API cannot grant itself access or select a new window.

**If no app is selectable**, check **Status / Next step**. You can add minimized windows and restore them before capture. **Add all** skips gray rows. A window closing during review does not cancel the other valid grants. Security clients such as iOA and sign-in windows remain unavailable even when WBSM runs as administrator. Gray rows stay local. Use **Scope** for WBSM itself.

**View one app temporarily.** Open a titled, standard-user window on the target desktop and restore it if minimized. Close sensitive windows. In **More → Computer Use · Advanced**, choose **View only**, then click **Temporary view**. The agent searches within this grant with `find_app`, requests `view` through `request_app` and captures the selected app with `computer({})`. You can reconnect to the same app while the grant is active.

**Not shared · No eligible window** means WBSM created no connection and opened no test window. Check for a tray-only, hidden or elevated app. With management access, `desktop.info` reports counts in `applicationCounts`. Temporary session candidates stay local. The connection details for saved snapshots include executable names and grant IDs, but omit window titles.

**Capture WBSM's main window.** On the target, open **Remote Access → Remote management → Scope**, select **Allow SSH account + local API to view this WBSM window**, then click **Enable management** or **Save scope**. Save once to allow all logins to that SSH account to view only this instance's main window. Uncheck and save to revoke. After revocation or a public key change, the owner must grant access again on the target. Neither an update nor a remote resume can grant access.

**After saving**, click **Close window** or **×**, then close **Remote Access** and keep the WBSM main window visible. Closing the dialogs keeps the saved permissions and keys. Use **Disable and revoke key** only to remove this instance’s management and main-window grants and invalidate its management key. SSH/SFTP continues running.

**Diagnose and capture from the controller.** Enroll the SSH alias (`office` below) from the current instance's handoff. Set `WBSM_API_KEY` or `WBSM_API_KEY_OFFICE` on the controller and start the authenticated API on the target. A confirmed default primary key works over SSH through loopback without a separate management key.

1. `python remote_cli.py office --desktop-health` uses SSH to call `GET /remote-access/desktop/readiness` on the target's loopback interface. It works even when the management listener is down, grants no access and takes no image. A handoff with only `desktopHealth.instance` supports diagnostics.
2. `python remote_cli.py office --cua-status` checks window conditions through the authorized SSH account without testing the API. For capture, enroll the alias with `remoteManagement.instance`, install Cua, keep the desktop unlocked and the main window visible, and close WBSM dialogs.
3. Once `mainWindow: ready` appears, run `python remote_cli.py office --wbsm-screenshot main.png` with a new filename. For a custom API port add `--api-port PORT` in steps 1 and 3. Verify the returned PNG before reporting success.

**Pause or resume SSH screenshots (v1.3.97).** The pause persists across WBSM restarts. Both commands affect only the existing SSH main-window grant. Other app sharing, keyboard and mouse access, and management-key permissions stay unchanged. For a custom API port add `--api-port PORT`.

| Controller command | Target loopback endpoint |
|---|---|
| `python remote_cli.py office --pause-wbsm-screenshot` | `POST /remote-access/desktop/wbsm/pause` |
| `python remote_cli.py office --resume-wbsm-screenshot` | `POST /remote-access/desktop/wbsm/resume` |

Both endpoints require a direct loopback connection on the target. The client automatically supplies the primary API key and a single-use proof from the authorized SSH account. Each proof is valid only for the requested operation. A management key cannot replace it.

**Pause and resume responses.** Send no parameters or request body. The response contains `operationId`, `state` (`paused` or `enabled`) and `changed`. If the connection drops, check `--desktop-health` before retrying. On 409, wait for the active operation to finish.

**Read the diagnostics.** Check the listener and grant with `--desktop-health`, then check the window with `--cua-status`.

| State | Next step |
|---|---|
| `gui: not-reporting` | Verify that WBSM and the API run from the same installation under the same Windows user and login session. |
| `listenerState: off` or `windowGrant: not-configured` | Remote management is off or unconfigured. Check the settings and save the grant on the target. |
| `windowGrant: paused` or `mainWindow: paused` | SSH screenshots are paused. Resume only when requested, then check the window again. |
| `listenerState: retrying` or `failed` | Wait during recovery without replaying requests. On failure, check `listenerReason` and the target's Remote management panel. |
| `windowGrant: not-granted` or `keys-changed` | Have the owner verify the SSH account and keys before granting access and saving. |
| `windowGrant: saved` | The grant is saved. Continue with the window check. |
| `applicationShare: off` | Temporary sharing is off. Saved app grants are independent. The main window grant still works independently. |

The client obtains a single-use credential over SSH and calls `POST /remote-access/desktop/wbsm/screenshot`. WBSM uses Cua first. Only a driver communication failure can trigger native Windows Graphics Capture on supported 64-bit systems running Windows 10 build 18362 or later. Both methods stop on a locked desktop, an open WBSM dialog or denied access. The target keeps no image. The PNG may show tasks, addresses and logs. Existing management-key access has a separate opt-in.

**Screenshot API and troubleshooting.** For all three SSH operations, the client sends `X-API-Key` and a fresh `X-WBSM-SSH-Window` proof within 30 seconds. For screenshots only, a separate management-key grant allows `X-API-Key` and `X-WBSM-Management-Key`. The two grants correspond to `desktop.sshWindowGranted` and `desktop.wbsmWindowGranted`. Success headers include `X-WBSM-Capture-Target: wbsm-main-window` and `X-WBSM-Operation-Id`. This endpoint accepts no PID, application name or window handle. For 403 check credentials, consent, approval policy and instance. For 409 check the desktop, minimization, open dialogs and Cua availability. Management history records operation metadata only. `desktop.info` can report `eligible`, `minimized`, `untitled`, `hidden`, `excluded`, `restricted` and `availableInGrant`. Counts may represent windows or processes, so do not sum them. For diagnostics only, use `POST /remote-access/desktop/test`. Its temporary window closes after capture.


**Connect to a temporary session from the controller**

1. Open a standard-user app on the unlocked target desktop. In **Remote Access**, select the SSH address and port. Open **More → Computer Use · Advanced**. For clicks or typing, click **Temporary control**. For inspection, choose **View only** and click **Temporary view**. To review each application request, use **Ask per app** instead. Keep **Remote Access** open.
2. Run the copied command on the controller or check the enrolled alias with `python remote_cli.py office --manage desktop.info`. Use `--desktop` only when `remote=waiting`. For `connected`, use the existing client.
3. With `permission=discover`, search by name with `find_app` and bind one app with `request_app`. Ask for `view` to inspect it. Request `interact` only for authorized changes when `controlAllowed=true`. Respect the returned permission. Only `computer` remains after binding.
4. Start with `computer({})`. After a timeout, dialog or reconnect, inspect the window again and verify the result before continuing. Never replay clicks or typing automatically. For `permission-denied`, run WBSM and the target app as the same standard user. For `keys-changed`, review the SSH keys and start a new share.

Click **Stop control** on the target or use `python remote_cli.py office --manage desktop.stop` on the controller to end the temporary grant. Closing **Remote Access**, locking the desktop or quitting the bound app also ends the grant. Stopping control leaves ordinary app grants and SSH in place. Stop sharing before updating the driver with `desktop.install` and checking it with `desktop.verify`.

### HTTP and MCP access

Management needs both `X-API-Key` and `X-WBSM-Management-Key`. Use a custom primary key over loopback or a trusted HTTPS endpoint. An explicitly confirmed default key works only on the target's loopback interface. Run the request on the target over verified SSH without enabling forwarding. Anonymous access and independent role keys cannot manage this channel.

For updates and screenshot tests, the primary key alone can submit `POST /program/update` and poll the returned `status_url`. With Cua installed, Remote Access enabled and the desktop unlocked, `POST /remote-access/desktop/test` or MCP `test_cua_capture` returns a PNG of the WBSM test window. Confirmed default keys still require loopback. User applications require separate authorization.

| Request | Purpose |
|---|---|
| `GET /remote-access/status` | Scope, components and available POST shortcuts in `postPaths` |
| `POST /remote-access/operations` | Example body `{"action":"browser.info","args":{}}`. Optional `id` takes 32 lowercase hex characters. HTTP 202 means pending |
| `GET /remote-access/operations/{id}` | Operation result |
| MCP `manage_remote_access` | Use the POST arguments. Query with `{"action":"operation","args":{"id":"operation-id"}}`. Set secrets in client headers |

#### HTTP example

The example uses an established loopback tunnel. You can set `$base` to the trusted HTTPS URL instead. Supply credentials through the controller's protected environment. Check the instance, host and account before continuing.

```powershell
$base = 'http://127.0.0.1:8765'
$headers = @{
    'X-API-Key' = $env:WBSM_API_KEY
    'X-WBSM-Management-Key' = $env:WBSM_MANAGEMENT_KEY
}
$state = Invoke-RestMethod "$base/remote-access/status" -Headers $headers
$state | Select-Object instance,host,account,desktop,sshService,ports,postPaths
```

With the target unlocked and the app open, choose **More → Computer Use · Advanced → Allow API to start control**. For a temporary view, select **View only** first. When `desktop.state` is `armed`, use the example below. WBSM installs and verifies missing components. Connecting through an enrolled `python remote_cli.py office --desktop` client can also activate this grant.

```powershell
$action = 'desktop.start'
$path = $state.postPaths.$action
if (!$path) { throw "Unavailable on this instance: $action" }
$id = [guid]::NewGuid().ToString('N')
$url = "$base/remote-access/operations/$id"
Write-Output $url
$job = Invoke-RestMethod "$base$path" -Method Post -Headers $headers -ContentType 'application/json' -Body (@{ id = $id } | ConvertTo-Json)
$limit = (Get-Date).AddMinutes(5)
while ($job.state -eq 'running' -and (Get-Date) -lt $limit) {
    Start-Sleep -Seconds 2
    $job = Invoke-RestMethod $url -Headers $headers
}
$job | ConvertTo-Json -Depth 8
```

- Use `desktop.install` for setup. An armed grant starts automatically. Installation alone cannot authorize a share. Use `desktop.verify` for checks and `desktop.info` for connection status. Connect through SSH at `waiting`. Poll at `starting` and read `startupDiagnostics` at `startup-failed`. Desktop images travel through SSH.
- Use `desktop.stop` to revoke the grant, including during installation or startup. A download may finish after cancellation. Closing Remote Access, locking or revoking or rotating the management key ends this delegated grant.
- Use `browser.install`, `browser.verify`, `browser.info`, `browser.start` and `browser.stop` for the browser. Run Playwright through the enrolled SSH account.
- For a requested OpenSSH restart set `$action` to `ssh.restart`. For a stopped service use `ssh.start` from an independent management endpoint. Confirm a recovery path first. A `verified` receipt checks local sshd listener ownership. Verify SSH login and SFTP from the controller too.
- Save the printed receipt URL. After a disconnect or timeout, run `Invoke-RestMethod $url -Headers $headers` when the connection returns. Reuse the same ID for the same restart. Check for `succeeded` and verify the actual service.

Use management over SSH to stop, restart or sync the API. Check access to the new SSH port, external NAT and a fallback route before changing ports. Wait for completion when changing a port on a built-in alias. The controller updates the alias only after verifying the pinned key, SSH and SFTP on the new port. If you used `--no-wait` or verification failed, confirm the active port and repeat `--enroll` with a trusted, current handoff. If both SSH and the API are unreachable, recover through an independent access path.

**Privileges and lifetime**. Management runs with WBSM's current privileges. Remote calls never prompt for elevation. SSH administration, ACLs and browser verification as the remote account require an administrator session. SSH login alone grants no management rights. Maintenance and mandatory approval policies restrict changes. Windows user DPAPI protects the management key separately for each WBSM folder. In Management, use Reset key to rotate the key or Disable and revoke key to turn off management. In-flight operations may finish. Exiting WBSM pauses access until the same Windows user reopens it from the same installation directory. SSH runs independently.

**Desktop sessions**. A direct grant accepts one active client at a time with no fixed time limit. After a client disconnect, reuse the same command to reach the original app. Observe the window again. Locking or disconnecting the Windows session, closing Remote Access, exiting the bound app or selecting Stop ends the grant. Per-request approval mode ends on client disconnect.

## Advanced remote access

SSH and SFTP share TCP port 22 by default. In **Remote Access → More → Change Port**, change the port while OpenSSH is running. WBSM restarts OpenSSH, verifies the new listener, and rolls back on failure. **Copy AI Connection** includes the verified port and, when available, the password generated or changed in the current window. Treat that clipboard content as a credential. **More → Copy Password** prompts you to set or generate a password if none is available. The window shows the bundled OpenSSH installer version and offers official and faster download links.

Enabling Remote Access and changing the port use the same **Copy AI Connection** format. The copied JSON retains the full `aiInstructions` prompt, and changing the port updates the port and both connection commands.

Public IPv4 addresses configured on Windows network adapters appear in `publicAddresses` and the generated commands. Internet reachability depends on network configuration.

The copied JSON also includes the public egress address shown by WBSM as `outboundPublicIp` when available. Confirm the external SSH/SFTP endpoint and port separately. The AI prompt explains how to share the development machine’s `.pub` key for import into WBSM.

The **Directory Access** window lists granted paths and permissions. Select an entry and click **Revoke Selected** to remove the permission granted by WBSM. The copied `directories` list updates after the operation.

Under **Remote Access → Manage Keys**, view key comments and fingerprints, import a public key, or revoke a selected key for future logins. Existing sessions continue.

Directory Access can supplement an existing compatible Windows permission rule. Revoking restores the original rights when the rule still matches the one applied by WBSM.

Directory grants remain readable from older records. A JSON parsing error now identifies the affected record or request.

Directory Access lists saved WBSM grants and direct grants for the remote account at fixed-drive roots. External rules are labeled and can be managed in Windows Security.

Manage Keys can copy a public key alone or with AI instructions. Directory Access still shows readable drive-root rules if saved grant history is unavailable.

Use **Revoke All WBSM Grants** to remove directory grants managed by WBSM. **Revoke All Keys** removes the listed keys for new logins. Both operations require confirmation.

Copy AI Connection can include current authorized public-key fingerprints and comments for local key matching. Windows may prompt for administrator approval. Directory Access displays the account and can remove a selected external drive-root rule after confirmation.

### Changing development machines or keys

If SSH reports `Server accepts key` but the client cannot sign, unlock the private key locally or load it into an SSH agent the client can use. If the new environment cannot use an authorized key, import its `.pub` once. Verify the replacement before revoking a retired key.

In **Directory Access → Add Grant**, add multiple folders or drive roots to the list, select one permission level, and apply the batch once. Results are reported for each path.

In the folder picker, Ctrl-select individual folders or use Shift or drag to select a range. Canceling preserves the draft in the current Remote Access window.

### Browser data and verification

Components use pinned SHA-256 checks. Verification opens a local blank page and Windows may prompt for elevation. Uninstalling the browser runtime preserves the remote account's WBSM-Browser-Profiles and WBSM-Screenshots folders. **More → Stop new captures** pauses new requests and lets active captures finish. Click **Resume** in the main view to allow new captures.
