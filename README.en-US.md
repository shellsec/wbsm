# WBSM · A simple, secure way to connect Windows to AI agents

[Install the Codex / Claude Code plugin](docs/WBSM_AI_PLUGIN.md) · [Request approval and track a task run](docs/WBSM_AI_OPERATIONS.md)

On the Windows target, open WBSM and select **Remote Access → Enable SSH → Copy AI Connection**. Share the connection details with Codex, Claude Code, or an SSH/SFTP-capable Cursor workflow on your development machine. The agent can run PowerShell over SSH, upload release files, and retrieve logs over SFTP. Remote sessions use a dedicated standard Windows account, and its directory permissions govern file access.

Enable browser automation on demand to inspect internal sites and retrieve screenshots over SFTP. For persistent script workloads, WBSM provides scheduling, queues, and process supervision. Use HTTP API or MCP to inspect, start, or stop configured tasks.

WBSM stands for **Windows Batch Script Manager** and supports batch, Python, Node.js, PowerShell, and EXE tasks.

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/shellsec/wbsm)](https://github.com/shellsec/wbsm/releases/latest)

[简体中文](README.md) · [English](README.en-US.md) · [繁體中文](README.zh-TW.md) · [日本語](README.ja-JP.md) · [한국어](README.ko-KR.md) · [Deutsch](README.de-DE.md) · [Français](README.fr-FR.md) · [Español](README.es-ES.md) · [Português (Brasil)](README.pt-BR.md) · [Русский](README.ru-RU.md)

[Download for Windows](https://github.com/shellsec/wbsm/releases) · [User guide](docs/USER_GUIDE.en-US.md) · [AI remote access](#ai-remote-access) · [API and MCP](docs/USER_GUIDE.en-US.md#remote-api-and-mcp)

## Support the project

[TOKEN2ROI (AI Top-Ups)](https://token2roi.com/) · [aiv123.com](https://aiv123.com/) · [Sponsor on Afdian](https://ifdian.net/a/shellsec) · [ofox.ai](https://ofox.io/x/aiv123)

![WBSM in English showing the task list, schedule settings, and API/MCP toolbar](docs/screenshots/en-US.jpg)

## Quick start

1. Open [GitHub Releases](https://github.com/shellsec/wbsm/releases) and extract the Windows ZIP.
2. Run `wbsm.exe`. The desktop EXE includes its Python runtime.
3. Select **Add**, choose a script, then select **Start**. Python, Node.js, and other tasks use their configured interpreters.

When upgrading, keep your existing `WindowsBatchScriptManager_scripts.json` and other configuration files.

Select **Check for Updates**. If the GitHub API times out or rate-limits requests, WBSM checks the official release page and logs the source. After confirmation, the Windows single-file app verifies the ZIP against its SHA-256 digest and waits for queued tasks, workflows and API script synchronization before replacing the EXE. It resumes managing running tasks and skips startup tasks. If saving fails or WBSM detects external task changes it has not loaded, the update stops. Refresh the task list and try again.

- **Local scripts**: add a script and configure its schedule, queue, or keep-alive rules. [Task management](docs/TASK_MANAGEMENT.md)
- **AI remote access**: enable SSH/SFTP on the target and copy the AI connection details. [First-time setup](#first-time-setup)
- **API/MCP**: start API / MCP from the main window so local AI can call configured tasks. [Setup](#remote-api-and-mcp)

### Three ways to use WBSM in an AI workflow

1. **Operate Windows remotely.** Run Codex or Claude Code on your development machine. Enable SSH/SFTP in WBSM so the AI can run PowerShell commands, transfer files, and deploy code on Windows. The Windows account and directory permissions determine its access.
2. **Run the AI on Windows.** Run Codex or Claude Code alongside WBSM on the same Windows machine. Enable API/MCP and point the AI to the local MCP endpoint to manage WBSM tasks directly.
3. **Connect a custom agent to WBSM.** An external agent can use MCP to check task status, read logs, and start or stop configured tasks. WBSM provides the task tools. The agent framework handles decisions, approvals, and execution flow.

## When WBSM helps

Two main uses: manage ongoing script tasks on Windows, and give an AI agent SSH/SFTP access for deployment and maintenance. Use either independently.

| Your situation | How WBSM helps |
| --- | --- |
| An existing Windows machine already runs scanners, collectors, builds or other business workloads, and migrating its environment is impractical. | Manage scripts and configure remote access on the existing Windows installation. |
| Scripts are scattered across folders, with different startup commands, arguments and interpreters. | Keep task definitions together; use templates, folder import and per-task runtime settings. |
| Jobs need schedules, concurrency limits, automatic restart or a follow-up step after success/failure. | The running manager provides scheduling, queues, keep-alive and completion rules without configuring Windows Task Scheduler for each job. |
| Routine deployment and troubleshooting repeatedly require Remote Desktop sessions. | Enable OpenSSH and a dedicated account, then let Codex or Claude Code use SSH for commands and SFTP for files within that account's permissions. |
| Failures are hard to investigate across separate consoles. | Inspect recorded output, execution history and HTTP responses in the panel. File logging must be enabled for supported script types. |
| An AI client needs to operate tasks already registered in the panel. | The optional HTTP/MCP service lists tasks, checks process status and starts, stops or restarts them. |
| Restarting the manager during an update could launch startup tasks again. | The update restart skips launch-on-app-start tasks and checks saved process identities when restoring running tasks. This does not promise recovery after every system or process failure. |
| Several Windows machines each run their own workloads. | Keep task managers on each host and maintain hosts individually over SSH, using aliases to identify targets. No central multi-host dashboard is provided. |

**Runtime boundaries.** Scheduling, queue processing and keep-alive require the manager process to remain running; they do not continue merely because a script process survives. OpenSSH runs as a separate service, and disconnecting the maintenance client does not itself stop manager-owned tasks. Commands started directly over SSH have their own session and process behavior. GUI-only applications may still require an interactive desktop. A running process is not proof that its business work is healthy; application health checks and full SSH command auditing are not implied.

The standalone API Python script is optional for local task management and SSH/SFTP access. It is required for the HTTP API and task MCP service, with its own Python dependencies. See [task management](docs/TASK_MANAGEMENT.md) and [remote access](docs/WINDOWS_REMOTE_ACCESS.md).

## Enterprise use cases

For small operations and development teams maintaining existing Windows business machines: scanners, collectors, build hosts, scheduled data processing and backup scripts. Keep the existing OS and runtime environment, manage tasks locally, and use AI-assisted SSH maintenance when needed.

Task management, SSH maintenance and the optional task MCP are separate entry points. This is not a central fleet-management platform or a promise of unattended recovery. Validate permissions, update/recovery behavior and sustained operation in your own environment before production deployment.

## What you can do

- Right-click selected tasks to move to the top (Alt+Home), bottom (Alt+End), or a specific position. Alt+↑/↓ moves each selection one row. Positions start at 1 in the visible list. Hidden tasks keep their slots and the order is saved automatically.
- Start, stop, and restart tasks in groups. View ports, logs, and execution history.
- When multiple WBSM installations run side by side, API controls match the service process to the current installation.
- API status checks also cache empty results. OpenSSH status is read directly from the Windows service manager.
- In Edit Script → Basic, enable **Restart when app starts** to restart an owned local task when WBSM opens or start it if stopped.
- Select a run in execution history and choose **Copy AI diagnostics** to copy its status, exit code, and linked log tail. Common credential patterns are masked. Review the output before sharing.
- Create tasks from templates, import a folder, or choose a Python virtual environment, Conda environment, or Node.js version.
- Set schedules, limit concurrent runs, and trigger follow-up tasks based on success or failure.
- To restart only WBSM, select **Add (Manual) → Basic → Task Type → Restart WBSM**, then enable **Schedule** and choose a time. WBSM waits for the queue and workflows, reconnects to running processes, and skips startup actions for those tasks.
- Run HTTP tasks and inspect the status code and response body in the details pane.
- Enable SSH and SFTP on Windows, copy AI connection details, and sign in with a password or an imported SSH public key.
- Switch among ten interface languages. The first option follows the system language.

Schedules, queues, and follow-up tasks run while the desktop app is open. [Task management guide](docs/TASK_MANAGEMENT.md)

## Scheduling

Open **Add or edit task → Schedule**. To run every seven days, select **Every N (interval)**, enter `7`, select **days**, and set the first run. The editor previews up to five scheduled times. Restart WBSM and Automatic disk cleanup use the same controls. Built-in tasks require a fixed interval of at least 60 seconds.

- **Interval** uses local calendar time anchored to the first run. Choose seconds, minutes, hours, days, weeks or months. A monthly run starting January 31 falls on the last day of February and returns to March 31. Manual runs do not shift the schedule.
- **Cron (advanced)** accepts five numeric fields for minute, hour, day of month, month and weekday. Use `*`, lists, ranges and steps. Sunday is 0 or 7. When both day fields specify particular values, either can match. For weekdays at 9 AM use `0 9 * * 1-5`.
- **Catch up once** is off by default. Coalesce missed slots into one run on resume without shifting future slots. A past interval anchor also triggers a catch-up on first activation.
- **Skip if busy** is on by default. Clear it to defer one run until idle. Explicit stop and restart actions still target running tasks.
- **Retries** default to zero. Set 0–100 retries and a delay of 1–86400 seconds. Manual stops do not trigger retries. Attempts share one scheduled run count. Pending retries live in the current manager process. Scheduled retries precede keep-alive.

Existing schedules need no migration. New schedules store their cursor in `*.schedules.sqlite3` beside the task configuration to prevent duplicate dispatch after a manager restart. Keep WBSM running. Maintenance and schedule pause suspend dispatch. Preview excludes queueing, pre-run delays and retries.

### Schedule API and MCP

Preview with `POST /schedule/preview` or `preview_schedule`. Update an existing task with `POST /schedule/set` or `set_task_schedule` and the JSON below. Omit `task_id` for preview. Read the saved fields via `/list`.

```json
{
  "task_id": 12,
  "schedule_enabled": true,
  "schedule_type": "interval",
  "schedule_interval": 7,
  "schedule_options": {
    "unit": "days",
    "anchor": "2027-01-01 09:00:00",
    "catch_up": false,
    "skip_running": true,
    "retries": 2,
    "retry_delay": 60
  }
}
```

For Cron, set the type to `cron` and replace the entire `schedule_options` object with `{"cron":"0 9 * * 1-5"}`. Existing `/add` and `/update` accept `schedule_options` as a JSON query string.

The dedicated write endpoint requires authentication and a primary key permitted to change tasks directly. Task approval policy applies. For cleanup, first save the local task with **Allow API/MCP to reschedule this cleanup** enabled. Rescheduling cannot change cleanup scope or bypass cleanup approval.

## One-click cleanup

On Windows, click **One-click cleanup (C:)** to run in the background. There is no mode selector, confirmation or completion dialog. The status bar and log show free space, the net change, skipped items and the number and size of files removed per category. Concurrent writes affect the net change. Click again to stop further processing. Deleted files cannot be recovered.

**Update backups**  After startup and task handoff, WBSM silently keeps the previous executable for recovery and removes older `.wbsm-update-xxxxxxxx.exe.bak` files next to the running `wbsm.exe`. Without an update handoff, it keeps the most recently modified backup. One-click cleanup and schedules that include old WBSM runtime files retry this step even when the app is on another drive. Active updates, locked or unrecognized files, task snapshots, configuration backups and script backups are left alone.

**One-click cleanup and newly saved schedules permanently delete WPS backups aged at least 30 days.** This includes .bak and .wbk files and files in backup subfolders under the current user's Kingsoft application data. Running WPS processes block this step. On the system drive an elevated run disables hibernation if its image exists, also affecting Fast Startup and hybrid sleep.

- Parallel scans cover known temporary folders, browser, application, graphics and developer caches, and archived error reports. Nested roots are deduplicated. Elsewhere on the selected fixed drive, only specific machine-generated temporary names inside Temp, Tmp, Cache, Caches or Cache_Data folders qualify. The volume scan skips user profiles, system folders and project dependencies.
- One-click cleanup and new schedules default to zero days for rebuildable caches of closed browsers and applications. Minimums include 2 days for standard temporary files, 14 days for volume temp matches and 30 days for update downloads, Delivery Optimization and CBS/DISM archives. Longer configured retention wins. Busy or unavailable services and pending updates block related cleanup.
- WBSM protects configured task and working directories, skips detected running applications, locked files, links, changed files and unknown _MEI folders. It preserves task logs, the Recycle Bin, restore points and Defender protection history. It does not force applications or services to stop.

The EXE includes 361 offline cache path patterns filtered from [Winapp2 v251109](https://github.com/MoscaDotTo/Winapp2). Matches depend on installed applications and file layouts. Only selected cache files qualify. Registry actions are excluded. See the [18-item comparison](docs/cleanup-coverage.md) with [WindowsCleaner](https://github.com/darkmatter2048/WindowsCleaner/blob/v6.6.4/src-tauri/src/clean.rs).

### Schedule cleanup

1. Select **Add (Manual) → Task type → Automatic disk cleanup** and enable the schedule on the Schedule tab. The default drive is C:. Other local fixed drives are supported.
2. Scheduled runs silently use the same rules. Existing plans retain their drive, triggers, retention and custom scopes. Plans without WPS backup removal and hibernation changes only include those actions after editing and saving locally.
3. Use **Schedule** for calendar runs. Optionally require low space at the scheduled time. Independent monitoring is off by default. When enabled it checks every minute, including outside scheduled times. Defaults are cleanup below 15 GiB, an alert below 5 GiB and a 24-hour cooldown per Windows user and drive for low-space runs. Alerts appear in history and use the configured webhook if enabled.
4. Saving the schedule locally authorizes permanent deletion without another prompt. WBSM must stay open. Maintenance mode and paused schedules suspend automatic runs. Use **Stop** to cancel a run. To disable both triggers clear Schedule and independent monitoring. Imported or modified policies that fail local validation must be reviewed and saved again.

WBSM rechecks identity and use before deletion, protects configured work directories, and serializes cleanup per drive. Scans that hit the time or file limit do not start an automatic cleanup. A running single-file GUI holds read handles on accessible runtime files. Only recorded files from this installation, unchanged and left from a previous boot, qualify for runtime cleanup. Unknown PyInstaller folders are skipped. The bundled API can briefly reuse a local child for consecutive list, status and disk status/history reads. No new port is opened.

### Remote inspection and cleanup requests

Enable API authentication with a custom primary key. An independent **disk** key grants host-wide inspection and requests (leave task IDs blank). Fleet supports group selection, inspection, C: requests and batch tracking. Append `_DISK` to the credential variable name to use a dedicated key. Remote plans cover safe categories only and cannot supply paths. Open **Settings → Remote cleanup approvals** on the target to approve or reject each request. Plans expire 15 minutes after preview and are single-use.

| HTTP | MCP |
| --- | --- |
| GET /disk/status | get_disk_status |
| GET /disk/scan?drive=C: | scan_disk_cache |
| GET /disk/usage?drive=C:&minimum=100&days=7 | get_disk_usage |
| POST /disk/preview `{"drive":"C:"}` | preview_disk_cleanup |
| POST /disk/cleanup `{"id":"<preview-id>"}` | request_disk_cleanup |
| GET /disk/history?id=<preview-id> | get_disk_cleanup_history |

`/disk/status` and `get_disk_status` include local cleanup policies and threshold flags in `automation`. History includes your own plans and a separate `automatic` list with trigger, task ID, deleted bytes, skipped files, reasons and net free-space change. System tools run separately. Remote requests still require local approval.

## AI remote access

### First-time setup

1. Open **Remote Access → Enable SSH** on the Windows target and confirm the address and port your development machine can reach.
2. Click **Copy AI Connection** and paste the clipboard JSON into Codex or Claude Code. Invite it to verify the server fingerprint and match its local SSH key.
3. If no authorized key is usable, paste the development machine’s `.pub` into **Remote Access → Manage Keys → Import Key**. Retry with the same key. Verify SSH with `hostname`, SFTP with `pwd`, and access to the actual project directory separately.

| Target OS | How to connect |
| --- | --- |
| **Windows** | Open **Remote Access → Enable SSH** in WBSM and approve the administrator prompt. WBSM configures OpenSSH Server and a dedicated standard account. The offline build includes the installer. Select **Copy AI Connection** and share the details with Codex or Claude Code on your development machine. |
| **Linux / macOS** | Use the SSH/SFTP service already enabled on the target. The default port is **22**. No WBSM installation or platform-specific setup is needed. If the service uses a custom port, connect on that port. |

### Day-to-day use

For **commands, transfers and browser screenshots**, choose **Copy AI Connection** and share the details and task with a trusted AI client. For **app snapshots**, check **Enable Computer Use** and [save the approved windows](#computer-use) once. For clicks and typing, open **More → Computer Use · Advanced** and click **Temporary control**.

The main view shows the account, endpoint and SSH/SFTP status. Click **Start SSH** if the service is stopped. Open **More** to change the password or port, view logs or stop SSH. **Stop control** and closing the window end only desktop control. SSH/SFTP keep running.

The **More → Connection preview** omits the password. **Copy AI Connection** includes a password generated or changed in the current window. Share it only with trusted clients. A successful key lookup includes fingerprints and comments in `authorizedKeys`. If lookup fails, you can copy basic details without that field. Codex and Claude Code can reuse a key available to both clients on the controller.

For an internet connection, include the verified external endpoint when the generated commands use a private address. Example: “Use only the verified public SSH/SFTP endpoint `203.0.113.10:5020`; skip the private address.” Confirm the inbound endpoint separately from the detected egress address `outboundPublicIp`.

For production work, use **Remote Access → More → Copy Production Approval**, next to **Remove Remote Access**, and paste the instructions separately into the AI session. Read-only checks can proceed directly. Production changes require an operation plan and explicit approval. High-risk actions require an additional confirmation. The clipboard contains only the approval instructions; enforcement depends on the AI client and Windows permissions.

### Set up once and manage from your controller

On the target, open **Remote Access → Management**. Under **Forwarding & ports**, enter allowed destinations such as `linux.example.com:22`. Under **Folders**, choose exact directories and their maximum permissions. Click **Enable management** and store the management key separately on the controller. SSH key changes and WBSM updates have independent permissions.

Unpack the [wbsm-operations plugin](https://github.com/shellsec/wbsm/releases/latest) on the controller. Use the authorized SSH key and **Copy AI Connection** to enroll an alias. For example, ask your AI to check the browser on office, restart its local API and verify task status. Management works over SSH even when the API is down and SSH forwarding is disabled. It adds no public port.

```powershell
# Enroll from the trusted AI connection JSON on your clipboard
Get-Clipboard -Raw | python .\remote_cli.py office --enroll -
# Set WBSM_MANAGEMENT_KEY_OFFICE securely on the controller first
python .\remote_cli.py office --verify
python .\remote_cli.py office --manage status
```

Closing Remote Access leaves management available. Exiting WBSM pauses it until the app reopens. The AI handoff omits the management key. Windows privileges and approval policies still apply. Desktop control requires separate consent. [Setup, actions and recovery](docs/USER_GUIDE.en-US.md#remote-management)

### SSH forwarding

1. In **Remote Access → More**, check **Enable SSH forwarding**. If no destinations are saved, enter the target IPv4 address or DNS name and TCP port (default 22). Select **Apply** and confirm the SSH restart and Windows administrator prompt.
2. Use **Forwarding targets** to add, edit or remove up to 32 destinations. Saving a nonempty list enables forwarding. Saving an empty list removes all destinations and disables forwarding. Unchecking the switch alone preserves the list.
3. Reconnect existing sessions. The destinations apply to all keys of this managed account. AI handoff includes the list unless previously opted out. Existing global OpenSSH restrictions still apply. Wildcards and unspecified addresses are rejected. Use the same host spelling as the saved entry.

Changes are logged in SSH/SFTP Logs. A star indicates saved settings only. SSH forwarding does not grant Linux login credentials or change shell networking and API authentication.

### Keys and directory access

Open **Manage Keys → Import Key** to paste a public key or choose a .pub file. Opening the window does not request elevation. Use **Load Keys** to view fingerprints or revoke keys for future logins. Reading and changing keys require administrator rights. If you cancel elevation or the import fails, the window keeps the public key for a retry. Private keys stay on the development machine.

In **Remote Access → Directory Access**, select a folder or drive root and grant the current remote account read-only or modify access. Modify includes deletion. Children can inherit the grant, while existing items with inheritance disabled may need separate permissions. **Copy AI Connection** includes the configured paths and permissions in `directories`.

[Advanced remote access](docs/USER_GUIDE.en-US.md#advanced-remote-access)

![Windows Remote Access window showing OpenSSH running and the Copy AI Connection button, with an example address.](docs/screenshots/remote-access-windows-en.png)

### Browser automation

With a session-capable runtime, **Copy AI Connection** includes the built-in WBSM browser Skill and a PowerShell session command. The AI can inspect pages, click or fill controls, switch tabs, and check screenshots over one SSH session, then retrieve artifacts over SFTP. Use **More → Repair or update browser** to enable session mode on an existing installation. If sign-in expires, the AI can retrieve a visible QR code over SFTP and verify sign-in in the same browser session after the operator scans it.

| Check | Requirement |
| --- | --- |
| Installation preflight | Online and offline installers check the Windows edition, version, and architecture before downloading or extracting. The runtime requires x64 Windows 10 / Server 2016 or later. |
| Official Playwright support | Native Windows 11 / Server 2019 or later. Windows 10 and Server 2016 may pass preflight, but availability depends on the browser launch check. |
| Runtime and browser | Node.js 24.15.0 and Playwright 1.65.2. WBSM verifies installed Edge or Chrome first. The fallback is Chrome for Testing 159.0.8154.6 x64. |

1. In **Remote Access**, choose **Enable browser automation**. If the browser is ready, skip setup. For an offline package use **More → Browser ZIP**.
2. WBSM verifies a headless launch over local SSH as the remote account without asking for its password. **Ready** appears after verification.
3. Select **Copy AI Connection**, share the screenshot example with the AI client, and retrieve the PNG via SFTP from the remote account's `WBSM-Screenshots` folder.

### Manage Cua, the browser and OpenSSH over HTTP

Enable **Management** on the target once. Send the primary `X-API-Key` and a separate `X-WBSM-Management-Key` in request headers. Use loopback, an approved SSH tunnel or a trusted HTTPS endpoint. Management with a confirmed default primary key requires the target's loopback interface. Keep both keys out of URLs and prompts.

Start with `GET /remote-access/status`. Its `postPaths` map shows which POST routes the current desktop, enrollment and Windows privileges allow.

| Operation | Endpoint | What to check |
|---|---|---|
| Start Cua on demand | `/remote-access/desktop/start` | An armed grant allows automatic installation if needed. Connect through enrolled SSH when the state is `waiting`. Reuse a connected client. |
| Install, verify, inspect or stop Cua | Append `install`, `verify`, `info` or `stop` to `/remote-access/desktop/` | Installation starts an armed session. It cannot create a grant. Stop revokes the current grant. |
| Browser runtime | Append `install`, `verify`, `info`, `start` or `stop` to `/remote-access/browser/` | Verify under the SSH account. Stop pauses new captures. |
| Start or restart SSH | `/remote-access/ssh/start`, `/remote-access/ssh/restart` | WBSM needs administrator privileges. It checks the service process and its listeners. A restart can interrupt SSH, SFTP and tunnels. |

Send a unique `id` of 32 lowercase hexadecimal characters for each new operation. On HTTP 202, follow `Location` to `GET /remote-access/operations/{id}`. After a disconnect, check the original ID before retrying. Verify SSH login and SFTP from the controller after a restart. [Example and limitations](docs/USER_GUIDE.en-US.md#http-and-mcp-access)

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
3. Use the enrolled alias and `WBSM_API_KEY` on the controller. Run `python remote_cli.py office --app-screenshot sublime_text.exe sublime.png` with the target executable name and a new output filename. The controller checks for a single matching grant in the `ready` state. For multiple matches, check `--app-snapshots` and use `--app-screenshot <grant> app.png` for the intended window. A four-second notice lets the operator cancel without requiring confirmation for each image. Only the controller saves the image. Audit receipts omit images.
4. The saved list also supports **Select all**. Save after pausing, resuming or revoking grants. Use `--pause-app-screenshot <grant>` and `--resume-app-screenshot <grant>` for API pauses. Only the local operator can lift a local pause or add a revoked app again.

An active or waiting desktop share no longer occupies the app snapshot slot. In **App snapshots**, click **Refresh status** to check each saved grant. After an app update or SSH key change, review the matching window, click **Renew grant**, then save the scope. This does not resume pauses. A blank frame, driver disconnect or blocked window returns an error instead of saving a PNG.

**Optional local approval for one administrator window**

Use the packaged x64 edition on Windows with support for verifying the selected window. The app and WBSM must run under the same Windows account and desktop session.

1. On the target, the desktop owner selects **one** administrator window in **Add apps**. Starting in v1.3.112, this reveals **Keep sharing this window when WBSM exits**, unchecked by default.
2. To reconnect after a normal exit, check the box. Click **Windows picker** and confirm. In the sharing dialog, click **Select in Windows**, manually choose **the same window** in the Windows dialog, then click **Save scope**.

Keep the original window visible with its title unchanged and the `WBSM.WindowShare.exe` indicator visible on the same unlocked desktop. Reconnection requires the same Windows user, SSH account and key enrollment, app, sharing component and active, unpaused grant. Sharing is read-only, with no input control or unattended capture. The companion never installs a service, selects a window automatically, captures the entire screen or elevates privileges. No snapshots are available while WBSM is closed.

- **Checked.** The same WBSM instance can reconnect to the original live window after a normal exit and relaunch, a built-in restart or an update. Reopening the app creates a new window that requires a fresh selection.
- **Unchecked or existing grant.** Normal exit ends sharing. Only a built-in restart or update allows reconnection within 120 seconds. Upgrading leaves the box unchecked for existing grants. After upgrading from v1.3.109, select and save again locally.
- **End sharing.** Click **Stop sharing**, revoke the grant, disable app snapshots or remote management, select another window, or close the original window or indicator. Locking or disconnecting the Windows desktop, signing out, shutting down or rebooting the PC also ends sharing. After sharing ends or reconnection times out, the owner must select and save again locally.
- **Request another image.** Wait for the GUI and authenticated local API to return. Use a **custom primary API key** (`WBSM_API_KEY`). Each capture still checks the enrolled SSH account, key revision and exact window. A four-second notice on the target lets the owner cancel. The public default key cannot capture a picker window. Ordinary app key requirements are unchanged.

Use `GET /remote-access/desktop/picker/readiness` through the authenticated local API to check the component and graphics support. An `available` result does not verify a specific window or grant access. The check never captures an image.

For `picker-ended`, the desktop owner must select the window again locally and save. `picker-unavailable` means the system picker is unavailable. `picker-no-frame` means Windows returned no usable image. A locked desktop, a protected window or local cancellation yields no image. Capture never switches to the entire desktop.

Each instance supports up to 32 grants. New apps are never selected automatically. All keys for the enrolled SSH account share these permissions. Content can change without a title change. Select only stable, non-sensitive windows. Browsers, terminals and login prompts are excluded. This read-only scope is separate from WBSM main-window access and temporary control.

Both options use the same CLI commands and enrolled SSH account. The CLI obtains a single-use SSH proof bound to the action and grant for the target's loopback API. It uses `POST /remote-access/desktop/apps` and `POST /remote-access/desktop/apps/{grant}/{screenshot|pause|resume}`. Only saved grants are listed. The API cannot grant itself access or select a new window.

**Request and review an ordinary app on the controller**

Enable remote management, SSH and authenticated local API access. Use the current `wbsm-operations` package on both controllers. The operator alias `office` and owner alias `owner` must pin the same verified host and WBSM instance. The owner must already have a separate SSH login as the Windows user running the WBSM desktop. Without that login, use local approval. Updating WBSM never provisions an account or changes SSH login rights.

1. Run `python remote_cli.py office --request-app-snapshot sublime_text.exe`. The CLI sends the executable name and a single-use SSH proof to the loopback endpoint `POST /remote-access/desktop/apps/requests`. A `202 pending` receipt gives no access to titles or images. It expires after ten minutes or when the management listener restarts.
2. The desktop owner runs `python approve_app.py owner <requestId> --instance <verified-instance> --via-api` from a separate interactive terminal with an independent enrolled SSH login and a custom primary `WBSM_API_KEY`. Review the host, account, unique window title and SHA-256 before confirming. The controller submits the decision to the target's loopback `POST /remote-access/desktop/apps/requests/{id}/approve` endpoint. The proof binds one review, expires after 30 seconds and works once. Use `--api-port` for a custom port. Omit `--via-api` for direct owner SSH approval or use `--deny` to decline. Neither the operator nor an API or management key alone can approve.
3. After approval, run `python remote_cli.py office --app-screenshot sublime_text.exe sublime.png`. Ordinary app grants persist across restarts. Each capture retains the local cancellation notice. For `elevated`, save work and reopen the app as a standard user. To keep it elevated, the desktop owner must use **Windows picker** locally.
4. Use `python approve_app.py owner --revoke <grant> --instance <verified-instance>` to revoke a controller-approved grant. Local grants remain under local control. Audit receipts omit titles, challenges and images.

Verify the instance independently. For a legacy alias, `--instance` on the request applies only to that request. Enroll the current handoff with the instance ID for subsequent snapshots.

**If no app is selectable**, check **Status / Next step**. You can add minimized windows and restore them before capture. **Add all** skips gray rows. A window closing during review does not cancel the other valid grants. Security clients such as iOA and sign-in windows remain unavailable even when WBSM runs as administrator. Gray rows stay local. Use **Scope** for WBSM itself.

**View one app temporarily.** Open a titled, standard-user window on the target desktop and restore it if minimized. Close sensitive windows. In **More → Computer Use · Advanced**, choose **View only**, then click **Temporary view**. The agent searches within this grant with `find_app`, requests `view` through `request_app` and captures the selected app with `computer({})`. You can reconnect to the same app while the grant is active.

**Not shared · No eligible window** means WBSM created no connection and opened no test window. Check for a tray-only, hidden or elevated app. With management access, `desktop.info` reports counts in `applicationCounts`. Temporary session candidates stay local. The connection details for saved snapshots include executable names and grant IDs, but omit window titles.

**Capture WBSM's main window.** On the target, open **Remote Access → Remote management → Scope**, select **Allow SSH account + local API to view this WBSM window**, then click **Enable management** or **Save scope**. Save once to allow all logins to that SSH account to view only this instance's main window. Uncheck and save to revoke. After revocation or a public key change, the owner must grant access again on the target. Neither an update nor a remote resume can grant access.

**After saving**, click **Close window** or **×**, then close **Remote Access** and keep the WBSM main window visible. Closing the dialogs keeps the saved permissions and keys. Use **Disable and revoke key** only to remove this instance’s management and main-window grants and invalidate its management key. SSH/SFTP continues running.

**Diagnose and capture from the controller.** Enroll the SSH alias (`office` below) from the current instance's handoff. Set `WBSM_API_KEY` or `WBSM_API_KEY_OFFICE` on the controller and start the authenticated API on the target. A confirmed default primary key works over SSH through loopback without a separate management key.

1. `python remote_cli.py office --desktop-health` uses SSH to call `GET /remote-access/desktop/readiness` on the target's loopback interface. It works even when the management listener is down, grants no access and takes no image. A handoff with only `desktopHealth.instance` supports diagnostics.
2. `python remote_cli.py office --cua-status` checks window conditions through the authorized SSH account without testing the API. For capture, enroll the alias with `remoteManagement.instance`, install Cua, keep the desktop unlocked and the main window visible, and close WBSM dialogs.
3. Once `mainWindow: ready` appears, run `python remote_cli.py office --wbsm-screenshot main.png` with a new filename. For a custom API port add `--api-port PORT` in steps 1 and 3. Verify the returned PNG before reporting success.

**Pause or resume SSH screenshots (v1.3.97).** Update the controller with both `remote_cli.py` and `management_client.py` from the matching `wbsm-operations` release ZIP. The pause persists across WBSM restarts. Both commands affect only the existing SSH main-window grant. Other app sharing, keyboard and mouse access, and management-key permissions stay unchanged. For a custom API port add `--api-port PORT`.

| Controller command | Target loopback endpoint |
|---|---|
| `python remote_cli.py office --pause-wbsm-screenshot` | `POST /remote-access/desktop/wbsm/pause` |
| `python remote_cli.py office --resume-wbsm-screenshot` | `POST /remote-access/desktop/wbsm/resume` |

Both endpoints require a direct loopback connection on the target. The client automatically supplies the primary API key and a single-use proof from the authorized SSH account. Each proof is valid only for the requested operation. A management key cannot replace it.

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

The client obtains a single-use credential over SSH and calls `POST /remote-access/desktop/wbsm/screenshot`. On 64-bit Windows builds 18362–19040, WBSM verifies the installed Cua runtime and renders its own main window directly. Check `lastCapture` in `--desktop-health` for `self-render`. Newer supported systems use Cua first and try Windows Graphics Capture only after driver communication failure. All methods stop on a locked desktop, an open WBSM dialog or denied access. The target keeps no image. The PNG may show tasks, addresses and logs. Existing management-key access has a separate opt-in.

**Run a capture diagnostic.** Install Cua, enable SSH access and run the API on a signed-in, unlocked desktop. Use the primary API key and an empty `POST /remote-access/desktop/test` or the MCP tool `test_cua_capture`. WBSM opens its test window, returns a PNG showing the host, version and time, then closes it. No local click is needed. The test accepts no process or window arguments and grants no access to other applications.

One diagnostic can run alongside an active Cua share. The original connection and permissions stay in place. If you receive `409` with `cua-runtime-busy`, wait for the other test or driver maintenance to finish, then retry. You can leave the share and SSH running.

**For clicks and typing**, enable control for this session.

1. **Target PC**. Open the application as a standard user and leave the desktop unlocked. In **Remote Access**, select a reachable SSH address and port. Open **More → Computer Use · Advanced**, clear **View only**, then click **Temporary control**. WBSM copies the Codex command when the session is ready. Keep **Remote Access** open while the status shows **Waiting** and throughout the session.
2. **Controller**. Paste the command into PowerShell and press Enter. Ask the new Codex CLI session to find the application and perform the task. If the machines do not share a clipboard, transfer the command privately. Do not publish or persist it.

**Multiple network adapters.** Copy SSH, the Codex command and the remote MCP configuration use the selected address and port. That endpoint also comes first in the SSH and SFTP commands in the AI handoff. If you change it while waiting, copy the command again. Selecting Tailscale limits these commands to Tailscale endpoints.

**For temporary snapshots only**, select **More → Computer Use · Advanced → View only** and click **Temporary view**. Click **Stop control** and start a new grant to change modes. The setting covers the remote desktop share only. SSH, SFTP and standalone Local MCP have separate permissions.

**Session scope**. All keys for the same SSH account share the grant. The AI can bind one standard-user application open at activation. Other windows of that process may be visible, so close sensitive windows first. WBSM checks the Windows user, desktop session and application privileges. Adding or revoking a key through WBSM ends existing desktop grants for that account in updated WBSM instances. Manage existing SSH logins separately. Cua uses SSH and a local pipe without another listening port.

**One active client at a time**. Waiting, connected and reconnecting sessions have no fixed time limit. If the client exits or the network drops, rerun the original command to reconnect to the same app with the same permissions. Observe the window again before retrying an action. **Stop control**, closing Remote Access, locking or disconnecting the Windows desktop, and exiting the bound app revoke the grant. New, restarted or elevated processes cannot inherit it. The separate per-request approval mode ends on client disconnect.

**Per-app approval**. Select **More → Computer Use · Advanced → Ask per app**, then copy the Codex command. Review the application and window title on the target PC. You can deny the request, allow viewing or allow interaction. Unanswered requests expire after 45 seconds. Elevated apps cannot be controlled directly.

**Start from the API.** With management enabled, open the standard-user app and click **More → Computer Use · Advanced → Allow API to start control** once. For a temporary view, first select **View only**. Leave the desktop unlocked and Remote Access open. The controller can call `desktop.start` when the state is `armed`. Only applications already open are eligible. Closing the window, locking, revoking management or rotating its key invalidates the grant.

**Running WBSM as administrator.** Open the target app normally, keep the desktop unlocked and click **Temporary control** under **More → Computer Use · Advanced**. The status changes to **Waiting** when the connection is ready. When the linked UAC token cannot launch a standard process (`non-primary-token`), the single-file edition asks the same user's Explorer to start the bundled `WBSM.CuaHost.exe`. It runs with standard privileges and connects only to the approved app. It does not start another full WBSM instance, install a service or open a port. Existing Cua installations work without reinstalling.

WBSM checks the companion and driver files, user, session and permissions. The companion uses Windows .NET Framework 4.x, exits with the desktop worker and is removed on normal shutdown. If local application policies block startup, use **Copy diagnostics** and review the result with your administrator.

On slower PCs, the UI shows **Starting** and elapsed seconds. WBSM accepts the helper while Explorer is still launching it. Each helper launch and handshake shares a 60-second budget. If initial verification times out, WBSM checks the desktop and authorization again before retrying once. Lock the screen or click **Stop control** to cancel. Connected sessions have no fixed time limit. WBSM never replays clicks or input.

Connect with the copied command when the status shows **Waiting**. If startup fails, click **Copy diagnostics** to see the attempt count, elapsed time and `results.desktop`. The codes `shell-launch-timeout`, `desktop-helper-timeout`, `desktop-output-timeout` and `desktop-mcp-timeout` identify a delayed Explorer launch, a missing helper connection, a missing return channel and a stalled driver handshake respectively.

For a verified Cua installation that inherited the private administrator staging permissions, WBSM grants only the signed-in user read access to the installation and version markers and read/execute access to the managed driver directory and its two executables. It does not grant the SSH account additional rights or change business folders. Existing custom permissions are preserved.

**If startup fails**, click **Copy diagnostics**. The report includes versions, stage and launch results without accounts, addresses or connection commands. `0xC0000142` indicates DLL initialization failed. `no-split-token` means the logon has no paired standard token. If the desktop helper is unavailable, try the same unlocked standard-user session for WBSM and the app. Leave UAC enabled. SSH/SFTP can keep running. SSH login alone does not authorize a desktop session.

**First use** requires a verified SSH host key and noninteractive key login. WBSM prepares and verifies the [Cua Driver 0.86.0 prerelease](https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.86.0) on demand. Verified 0.85.0 installations still work offline. To update, stop sharing and use **More → Update only** or choose **Install ZIP only** and supply the official 0.86.0 ZIP for your architecture. Installation and updates grant no control. If verification fails, WBSM attempts to restore the previous installation. Preflight requires Windows 10 / Server 2016 or later on x64 or ARM64. No new listening port, task API/MCP, SSH forwarding or controller-side Cua installation is needed. Use Playwright for unattended web checks.

**If an action stalls**, the 45-second timeout applies to one `computer` call. The grant has no fixed time limit. After a timeout or driver exit, use `computer({})` to inspect the same app and verify the outcome. WBSM never replays clicks or typing. After binding, only `computer` remains and the view-only schema excludes input. Check `permission` and `controlAllowed` in `desktop.info` or a fresh AI connection handoff.

Other clients can use **More → Copy SSH MCP** or `desktopEnvironment.mcpConfig` from **Copy AI Connection**. The AI searches by name with `find_app`, binds a unique match with `request_app`, then inspects it with `computer({})`. Use one client only. Open conversations do not load new tools automatically.

**More** also contains account, port, log, forwarding, Tailscale, offline ZIP and uninstall options. Keep the broader **Local MCP** configuration on the target PC. Uninstall removes only managed components. Remove any client configuration separately. Legacy Windows-MCP shows an uninstall option only if installed.

## Remote API and MCP

Copy AI Connection includes the task API process status, access scope, port, and authentication requirement when available. The API key is provided separately. For a local-only API, run requests from the Windows target over SSH. When the API is stopped, start it from the main window or add the task manually.

1. Click **Start API / MCP** in the main window. WBSM extracts its bundled script on first use. The service requires Python, FastAPI, and Uvicorn.
2. **Access scope** defaults to **Local only** at `http://127.0.0.1:8765/mcp`. Use **Copy MCP URL** or **Open API Page**.
3. For network access, enable authentication, save a key, change the scope and restart API/MCP. Send the key in `X-API-Key`. A unique, randomly generated key is recommended. The public default `change-me-in-production` requires explicit confirmation in Authentication settings. Anyone who can reach the service knows this key and may control tasks. Keep the API local when using it. Disk permissions are unchanged.

**Saving API authentication settings** automatically restarts the running API / MCP for this WBSM installation. A stopped API stays stopped. The status bar confirms the restart after the health and port checks pass. Clients may briefly disconnect. Update any clients or HTTP tasks that still send the old key. Multiple matching processes or custom launch arguments require a manual restart.

**Check a key locally.** In **Settings → API / MCP Authentication**, click **Show key** beside the primary key. In **Remote Access → Management**, use **View key** for the active management key. Use the same toggle on the API page’s host check and in a task’s HTTP headers containing `X-API-Key`. Viewing a value does not save it or copy it to the clipboard.

Under **Remote Access → More**, you can view the SSH password only if it was set or generated in the current window. In **Manage Keys**, select an entry to view the public key. WBSM does not read your SSH private key.

### Update WBSM from the controller

Run the Windows single-file app and authenticated API on the target. Send a custom primary key or a separate `upgrade` key in the `X-API-Key` header. Existing approval policies apply.

**Already confirmed the default key?** From v1.3.91, use the saved setting over verified SSH. Call `http://127.0.0.1:8765` on the target, adjusting the port as needed. This works without changing the access scope or enabling forwarding. An approved SSH tunnel to loopback also works. Direct network requests with the public key return 403 when submitting an update. If the old API rejects the request, use **Check for updates** once on the target and verify that the app and bundled API have both updated.

1. For a preflight check, use `GET /program/update` to read the installed version, available version and `can_request_install`.
2. Send an empty `POST /program/update` for the latest official release. WBSM verifies the download, waits for queued tasks and workflows, replaces the EXE and restarts while preserving running tasks. No desktop confirmation is needed.
3. HTTP `202` means queued. Save the `operation_id` and poll the relative `status_url` on the same instance. Reconnect after a brief restart interruption. `GET /program/update/status` returns the latest request. Add `?id=<operation_id>` for a specific receipt. Each installation keeps the last 32 receipts.
4. `current` means up to date. `succeeded` means the requested version started. For `failed` or `unconfirmed`, check `error` and verify the version. On `409`, check for a pending update or a stopped desktop app before submitting again.

Verify the EXE via `wbsmVersion` from `GET /capabilities`. This also works with older or custom API scripts that lack receipts. The `version` reported by `/health` belongs to the API script. WBSM preserves custom scripts and launch options, so these versions can differ.

### Remote diagnostics and API examples

**Host Diagnostics**, beside **Ports/Processes**, collects CPU, available memory, disk space, boot time, RDP and OpenSSH service status, local TCP listeners, and task process status. Use the desktop report, authenticated `GET /host/diagnostics`, or MCP `get_host_diagnostics` with API authentication enabled. The report reflects the target host. Check client reachability and login from the development machine.

Open the API page, enter your API key in **Host Diagnostics**, and select **Refresh**. You can copy the report from the card.

**Load API Call Examples** adds an API health check and a **System Actions** group with Windows restart and shutdown entries. Loading creates templates. Select either system action individually and confirm its target before running it. These entries are skipped by batch starts, schedules, and task chains.

Use **Open API Page** after starting the local API. **Restart Running Tasks Only** confirms once in the desktop app and reports failures in the status bar. The same operation is available via HTTP `POST /restart-running` and the MCP `restart_running` tool.

Confirm **Settings → Restore bundled MCP/API script** to back up the existing script and restore the bundled copy. WBSM restarts a running API / MCP for this instance and checks its health and port ownership. Connections briefly drop while tasks keep running. A stopped API stays stopped. If the process is ambiguous or the arguments, port or authentication settings differ, WBSM leaves the process running and displays a warning.

After installing the dependencies, select **Start API / MCP** in the **API / MCP** area of the main window. Once running, the status shows the MCP URL and **Copy MCP URL** copies it. If startup fails, check the script location and use **Check Runtime** to diagnose dependencies. You can also start it from PowerShell.

```powershell
python -m pip install fastapi "uvicorn[standard]"
python WindowsBatchScriptManager_api_server.py --host 127.0.0.1 --port 8765 --api-key "<your-key>"
```

MCP provides read-only tools `get_task_logs` and `get_task_result`. [Task diagnostics and limitations](docs/MCP_TASK_DIAGNOSTICS.md)

### Batch status and asynchronous queries

Use `GET /status?id=3` or MCP `script_status` for one task. The legacy `id_or_name` parameter still works. Values must agree when both are present. Omit both to query all tasks. For polling multiple tasks, submit the IDs together.

| Purpose | HTTP | MCP | Example |
|---|---|---|---|
| Batch status | `POST /status/batch` | `batch_status` | `{"ids":[3,5,8]}` |
| Submit a background read | `POST /jobs` | `submit_job` | `{"tool":"get_host_diagnostics","arguments":{}}` |
| Check progress and result | `GET /jobs/{job_id}` | `get_job` | MCP takes `{"job_id":"returned ID"}` |

- Send 1–100 positive integer task IDs. The response contains `items` and `missing`, deduplicated in first-seen order. Existing task status permissions apply. Independent keys cannot gain access through the batch endpoint.
- Jobs require authentication with a custom primary key configured. HTTP 202 returns a `job_id`. Poll every 1–2 seconds with the same key. States are `queued`, `running`, `completed` and `failed`. Check the queue position for your key, elapsed time and final `result` or `error`. Results are limited to 1 MiB and available for 10 minutes after completion in the current API process only.
- Supported queries are `get_host_diagnostics`, `scan_disk_cache`, `get_disk_usage`, `list_task_runs`, `diagnose_run` and `get_capabilities`. Each tool's original permissions apply. Two jobs can run concurrently. Queued plus running jobs are limited to four per key and eight per instance. Full queues or result storage return 429. Existing synchronous endpoints still work. Use the approval and receipt workflow below for task changes. Timeouts never trigger automatic replay of writes.

Within an instance and authorization scope, list and status requests share a snapshot for up to 400 ms. Concurrent reads share a scan. The API invalidates the snapshot before and after task changes. External process changes may briefly lag. The reader exits after 8 seconds idle and is reused for up to 60 seconds. If busy, retry **reads** later.

HTTP headers report server time via `X-WBSM-Duration-Ms` and read mode via `X-WBSM-Read` (`fresh`, `hit`, `joined`, `busy`). Local `logs/api-performance.log` records route templates, tool names, timings, statuses and exception types. It excludes keys, query strings and message bodies. Files rotate at 2 MiB with three backups.

Local 20-task test with packaged EXEs. Median repeated list reads fell from 187.8 ms to 1.9 ms on cache hits. Five concurrent reads with an expired snapshot finished in 170.4 ms, down from 3,074.6 ms. [Method and cold-start results](docs/api-performance.md).

### From preflight to run results

1. **Host Diagnostics** shows the execution account, tool file versions, free space, browsers and SSH service. A PATH match only indicates discovery. Verify SSH login, SFTP and effective permissions in the remote session.
2. **Check environment** compares the API/MCP script with the bundle. Normal startup backs up and replaces recognized older scripts. A running standard API briefly restarts. Failed health checks trigger an attempt to restore the prior script and service. Custom and unknown copies are preserved. Starting the API installs a missing script. Maintenance mode (`-m`) skips startup sync.
3. **Settings → AI operation approvals** shows the entry file SHA-256 and accepts review notes. Changed entry files or task configuration require a fresh request. Stop an approved file task before editing its locked entry file. Dependencies, remote HTTP contents and direct SSH commands are outside this check.
4. **Run history** filters by task, source, status and date. Select a row to inspect the log excerpt, approval events and artifact hashes. Request a fresh approval to retry a failed task using current settings. Existing statistics, export and cleanup remain under **Task stats and export**. Legacy rows without IDs retain available details only.

Enable authentication and set a custom API key. Clients sharing a key share one requester identity. Keep keys out of chats and review notes.

| Purpose | HTTP | MCP |
|---|---|---|
| Preflight | `GET /capabilities` | `get_capabilities` |
| Find runs | `GET /task-runs?task_id=1&status=failed&limit=20` | `list_task_runs` |
| Run details | `GET /task-runs/{run_id}` | `get_task_run` |
| Review timeline | `GET /task-operations/{operation_id}` | `get_task_operation` |

Filter by `task_id`, `trigger`, `status`, `since`, `until` (Unix seconds), `limit` (1–200) and `offset`. Results include desktop history and operations owned by the current key. See [approvals and receipts](docs/WBSM_AI_OPERATIONS.md).

### Team and fleet operations

| Entry | Workflow |
|---|---|
| Settings → Independent API keys | Create expiring keys by role and task, review usage, revoke separately. View or copy the key before closing the creation window. Only its digest is retained. |
| Settings → Task versions | Compare changed field names and restore an entire task list. Up to 100 previous revisions are retained. |
| Run history → Diagnose | Compare a run against the last visible success and inspect log hints. Missing snapshots remain unknown. |
| Run history → Artifacts | Preview by age or size. Archive selected logs, screenshots and reports with a SHA-256 manifest. Removal requires confirmation and ZIP verification. |
| Run history → Hand off | Share a summary and next step with a named key. Claim, finish or cancel pending work without transferring log or file permissions. |
| Fleet | Group nodes, inspect, submit existing deployment tasks, check and request WBSM updates, track batches and retry transport errors. |
| Batch actions | Start, stop or restart by state. F6 and F7 remain available. |

Enable API authentication and configure a custom primary key on each target. Create independent keys for clients using the `X-API-Key` header. Choose `read` for queries, `request` for approvals and handoffs (requires task IDs), or `upgrade` for WBSM updates. All roles include queries. Task restrictions apply to desktop history and task requests. Revocation blocks new requests and leaves existing operations intact.

**Example** Create deployment task #7 on the target. Establish an SSH tunnel to its API, then set `WBSM_NODE_A` in the controller environment before starting WBSM. In Fleet add `http://127.0.0.1:18765`, variable name `WBSM_NODE_A` and deployment task ID `7`. Verified HTTPS origins also work. Set `WBSM_NODE_A_UPGRADE` for a separate upgrade credential. Inspect before deployment and track the batch after local approval. Use distinct endpoints and variables per node.

[Operations guide](docs/OPERATIONS_GUIDE.md)

## Documentation

- [Maintenance mode and manual replacement](docs/USER_GUIDE.en-US.md#maintenance-mode-and-manual-replacement)

- [CLI and automation](docs/USER_GUIDE.en-US.md#command-line-cli)
- [Run from source on Windows, macOS, or Linux](docs/USER_GUIDE.en-US.md#how-to-run)
- [Build the Windows EXE](PYINSTALLER.md)
- [Contributing](CONTRIBUTING.md) · [Apache-2.0 license](LICENSE) · [Notices](NOTICE)

[License and dependency notices](THIRD_PARTY_NOTICES.md)
