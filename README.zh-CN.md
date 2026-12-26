# WBSM · 把 Windows 机器安全、省事地接入 AI

[安装 Codex / Claude Code 插件](docs/WBSM_AI_PLUGIN.md) · [申请审批与查询运行回执](docs/WBSM_AI_OPERATIONS.md)

在 Windows 上打开 WBSM，选择 **远程运维 → 启用 SSH → 复制 AI 接入信息**，交给开发机上的 Codex、Claude Code 或支持 SSH/SFTP 的 Cursor 工作流。AI 可以通过 SSH 执行 PowerShell、通过 SFTP 上传部署包或下载日志。远程会话使用专用 Windows 普通账号，文件访问受该账号的目录权限约束。

需要巡检内网页面时，可按需启用浏览器自动化并通过 SFTP 取回截图。需要长期运行的脚本任务，则由 WBSM 提供定时、队列和进程守护，也可通过 HTTP API / MCP 查询或启停。

WBSM 源自 **Windows Batch Script Manager**，支持批处理、Python、Node.js、PowerShell 和 EXE 任务。

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/shellsec/wbsm)](https://github.com/shellsec/wbsm/releases/latest)

[简体中文](README.md) · [English](README.en-US.md) · [繁體中文](README.zh-TW.md) · [日本語](README.ja-JP.md) · [한국어](README.ko-KR.md) · [Deutsch](README.de-DE.md) · [Français](README.fr-FR.md) · [Español](README.es-ES.md) · [Português (Brasil)](README.pt-BR.md) · [Русский](README.ru-RU.md)

[下载 Windows 版](https://github.com/shellsec/wbsm/releases) · [使用手册](docs/USER_GUIDE.zh-CN.md) · [AI 远程运维](#ai-远程运维) · [API 与 MCP](docs/USER_GUIDE.zh-CN.md#远程-api-与-mcp)

## 支持项目

[TOKEN2ROI（AI 代充）](https://token2roi.com/) · [aiv123.com](https://aiv123.com/) · [爱发电](https://ifdian.net/a/shellsec) · [ofox.ai](https://ofox.io/x/aiv123)

![WBSM 简体中文主界面，展示任务列表、定时配置和 API/MCP 工具栏](docs/screenshots/zh-CN.jpg)

## 快速开始

1. 打开 [GitHub Releases](https://github.com/shellsec/wbsm/releases)，下载并解压 Windows ZIP。
2. 运行 `wbsm.exe`。桌面 EXE 自带 Python 运行库。
3. 点击「添加」选择脚本，再点击「启动」。Python、Node.js 等任务使用各自配置的解释器。

升级时请保留原有的 `WindowsBatchScriptManager_scripts.json` 和其他配置文件。

点击「检查程序更新」。GitHub API 限流或连接超时时，WBSM 会切到官方发布页，日志会显示实际使用的来源。确认更新后，Windows 单文件版校验下载包的 SHA-256，等待任务队列、串联和 API 脚本同步完成，再替换 EXE。重启后继续管理运行中的任务，跳过随工具启动的任务。若配置保存失败或检测到尚未载入的外部修改，本次更新会停止。请刷新任务列表再试。

- **本地脚本管理**：添加脚本后，可配置定时、队列和保活。[任务管理](docs/TASK_MANAGEMENT.md)
- **AI 远程运维**：在目标机开启 SSH/SFTP，复制 AI 接入信息。[首次接入](#首次接入)
- **API/MCP**：在主界面启动 API / MCP，让本机 AI 调用已登记的任务。[启动方式](#远程-api-与-mcp)

### WBSM 在 AI 工作流里的三种用法

1. **让 AI 远程操作 Windows。** Codex 或 Claude Code 运行在开发机，通过 WBSM 启用的 SSH/SFTP 连接 Windows，执行 PowerShell 命令、传文件和部署代码。可访问范围由 Windows 登录账号和目录权限决定。
2. **在 Windows 上运行 AI。** Codex 或 Claude Code 与 WBSM 在同一台 Windows 机器上运行。启用 API/MCP 后，AI 可连接本机 MCP 地址管理 WBSM 任务，无需经过 SSH。
3. **把 WBSM 接到自建 Agent。** 外部 Agent 通过 MCP 查询任务状态、查看日志、启动或停止已配置的任务。WBSM 提供任务工具，Agent 框架负责决策、审批和执行流程。

## 适合哪些场景

两大用途：在 Windows 上管理持续运行的脚本任务，以及让 AI 通过 SSH/SFTP 部署和维护机器。两者可以独立使用。

| 你遇到的问题 | WBSM 如何帮助 |
| --- | --- |
| Windows 已经承担扫描、采集、构建等业务，现有环境不方便迁移或重装。 | 在现有 Windows 上集中管理脚本、配置远程接入。 |
| 脚本分散在不同目录，启动命令、参数和解释器容易忘记。 | 集中保存任务配置，支持模板、文件夹导入和每项任务的运行环境选择。 |
| 任务需要定时、限制并发、异常后拉起，或根据结果执行下一步。 | 由运行中的管理器提供定时、队列、保活和后续任务规则，无需逐项配置 Windows 任务计划程序。 |
| 每次部署、查日志和排错，都要登录远程桌面。 | 配置 OpenSSH 和专用账号，让 Codex、Claude Code 在账号权限范围内通过 SSH 执行命令、SFTP 传输文件。 |
| 多个控制台分散，任务失败后难找线索。 | 在面板查看已记录的输出、执行历史和 HTTP 返回结果；支持的脚本类型需要先开启日志记录。 |
| 希望 AI 操作面板中已经登记的任务。 | 可选 HTTP/MCP 服务提供任务列表、进程状态查询以及启停、重启接口。 |
| 更新重启管理器时，担心启动任务重复运行。 | 更新重启跳过“启动本工具时自动启动”的任务，恢复运行任务时核对保存的进程身份；不承诺所有系统或进程故障都能自动恢复。 |
| 多台 Windows 各自承担业务，希望按需远程维护。 | 每台独立运行管理器，通过 SSH 别名区分目标并分别维护；目前不提供集中多机面板。 |

**运行边界：**定时、队列和保活依赖管理器进程持续运行，脚本进程仍在并不代表调度也在继续。OpenSSH 作为独立服务运行，维护端断开本身不会停止管理器管理的任务；直接通过 SSH 启动的命令，其存活取决于具体会话和启动方式。必须操作图形界面的程序仍可能需要交互桌面。进程存在不等于业务健康，当前能力不代表已具备应用健康检查或完整 SSH 命令审计。

本地任务管理和 SSH/SFTP 接入不要求独立 API 脚本存在；首次启动 HTTP API 和任务 MCP 服务时，EXE 自动释放内置脚本，服务仍需要系统中的 Python 及其依赖。[任务管理说明](docs/TASK_MANAGEMENT.md) · [远程接入说明](docs/WINDOWS_REMOTE_ACCESS.md)

## 企业使用场景

适合已有多台 Windows 业务机、维护人员有限的运维和研发团队，例如扫描机、采集机、构建机、定时数据处理和备份任务。保留现有系统与运行环境，本地集中管理每台机器的任务，需要部署、查日志和排错时再让 AI 通过 SSH 接入。

任务管理、SSH 维护与可选任务 MCP 是独立入口。目前不是集中多机运维平台，也不承诺无人值守下所有故障自动恢复。正式使用前，请在本单位环境验证权限、升级恢复和持续运行行为。

## 核心功能

- 右键单选或多选任务，可移到顶部（Alt+Home）、底部（Alt+End）或指定位置。Alt+↑/↓ 逐行移动。指定位置按当前可见列表从 1 计数，多选时以第一条为准。隐藏任务保持原位，排序自动保存。
- 批量启停和重启脚本，查看端口、日志和执行历史。
- 多套 WBSM 同时运行时，API 启停按当前安装目录识别服务进程。
- API 未运行时也缓存状态检查。Windows OpenSSH 状态通过系统服务接口直接读取。
- 在「编辑脚本 → 基本」勾选「启动本工具时自动重启」，打开 WBSM 时会重启可确认归属的本地任务，任务未运行时直接启动。
- 在执行历史选中一条记录，点击 **复制 AI 排障信息**，复制该次执行的退出码、状态和已关联的日志尾部。常见凭据格式会被遮盖，分享前可先核对。
- 从模板创建任务、按文件夹批量导入，选择 Python 虚拟环境、Conda 或 Node.js 版本。
- 设置定时和并发上限，根据执行结果触发后续任务。
- **定时重启 WBSM** 选「添加(手动) → 基本 → 任务类型 → 重启 WBSM」，在「定时」页启用并设置时间。到点后等待队列和串联任务完成，只重启管理器。新实例接管运行中的脚本，跳过任务的启动时自动启动和自动重启。
- 执行 HTTP 请求，在下方详情区查看状态码和响应正文。
- 在 Windows 上启用 SSH/SFTP，复制 AI 接入信息，支持密码登录和导入开发机 SSH 公钥。
- 切换十种界面语言，菜单第一项为「跟随系统」。

定时、队列和后续任务由运行中的桌面程序管理。[任务管理指南](docs/TASK_MANAGEMENT.md)

## 一键垃圾清理

在 Windows 主界面点 **一键垃圾清理**，立即在后台清理 C 盘。无需选模式、预览或确认，完成后不弹窗。状态栏和下方日志显示剩余空间、可用空间净变化、各类实际删除文件数和大小、跳过情况。再次点击可停止后续处理，已删除的文件无法恢复。并发写入可能使可用空间净变化小于删除量。

**升级备份自动清理**　新版启动并接管任务后，WBSM 会在后台清理当前 `wbsm.exe` 同目录的 `.wbsm-update-xxxxxxxx.exe.bak`，保留上一版供回退。首次处理历史积压时，如无升级交接记录，按最后修改时间保留最新一份。一键清理和包含 WBSM 旧运行文件的定时清理也会重试，即使程序装在其他盘。清理会跳过正在升级、占用中或无法安全识别的文件，不删除任务快照、配置和脚本备份。

**注意**　手动清理和新保存的计划会永久删除当前用户 Kingsoft 目录内满 30 天的 WPS 备份（.bak、.wbk 及 backup 子目录内的文件），WPS 运行时跳过。清理系统盘时，若存在休眠文件且具备管理员权限，会关闭休眠，同时影响快速启动和混合睡眠。

- 并行扫描已知临时目录、浏览器、应用、显卡、开发缓存和错误报告归档。按路径去重，固定盘其他位置仅匹配 Temp、Tmp、Cache、Caches 和 Cache_Data 目录中具有特定自动生成文件名的 .tmp、.temp 和 .cache 文件，跳过用户资料、系统目录和项目依赖等位置。
- 手动和新计划默认保留 0 天，已关闭浏览器和应用的可重建缓存可立即清理。常规临时文件至少保留 2 天，额外识别的盘内临时文件至少 14 天，系统更新、传递优化和 CBS、DISM 旧归档至少 30 天。设置更长时间时以较长者为准。对应服务忙、状态不明或有待重启的更新时跳过相关系统缓存。
- 保护已配置的任务路径和工作目录。跳过检测到运行中的相关应用、占用文件、链接、身份变化的文件及未知来源的 _MEI 目录。保留任务日志、回收站、系统还原点和 Defender 保护历史。没有强制结束程序或停止服务的步骤。

内置从 [Winapp2 v251109](https://github.com/MoscaDotTo/Winapp2) 筛选的 361 条缓存路径模式，离线可用。实际命中取决于已安装应用和文件布局。与 [WindowsCleaner 一键清理](https://github.com/darkmatter2048/WindowsCleaner/blob/v6.6.4/src-tauri/src/clean.rs) 的[逐项对照](docs/cleanup-coverage.md)列出了保留期、范围和跳过条件。仅匹配选定的缓存文件，不执行注册表规则。

### 定时清理和低空间告警

1. 选 **添加（手动）→ 任务类型 → 磁盘自动清理**，在「定时」页启用并设置时间。默认清理 C 盘，也可指定其他本地固定盘。
2. 到点静默运行同一套内置规则。旧计划保留磁盘、时间和保留天数，自定义清单保持原范围。原先未授权 WPS 备份和休眠变更的计划需在本机编辑保存后才包含这两项。
3. 在「定时」页设置时间，也可勾选「定时到点时，仅在低空间下清理」。**独立监测默认关闭**，开启后每分钟检查一次，即使未到定时时间也能触发。默认剩余低于 15 GiB 清理，低于 5 GiB 告警。同一 Windows 用户、同一盘的低空间触发默认冷却 24 小时。告警记入清理历史，有启用的 Webhook 时同步通知。
4. **本机保存后，自动执行时永久删除，不再弹窗。** WBSM 需保持运行。维护模式、暂停定时会暂停自动执行。选中任务点「停止」可取消本次清理。要完全停用，请同时关闭定时和独立监测。导入或修改配置后如本机校验不通过，须重新编辑确认。

同一固定盘一次只运行一个清理任务。删除前复核文件身份和占用状态，保护已配置的工作目录。自动预览超时或达到文件数量上限时不开始删除。单文件版运行期间会对可访问的运行文件保持只读句柄。旧运行文件只有在本实例有记录、身份未变、来自上一次系统启动之前且已过保留期时才可清理。未知来源的 _MEI 目录一律跳过。内置 API 连续查询任务列表、状态及磁盘状态和历史时可短暂复用本地子进程，无需新增端口。

### 远程查询和申请清理

启用 API 鉴权并设置自定义主密钥，或签发独立的 **disk** 密钥（整机范围，任务 ID 留空）。多机管理支持按组选中节点巡检、申请 C 盘清理、跟踪批次。可用节点凭据环境变量名加 `_DISK` 单独配置。远程只可申请安全项，不接受任意路径。目标机在 **设置 → 远程清理审批** 逐单批准或拒绝。计划从预览起 15 分钟内有效，一次使用。

| HTTP | MCP |
| --- | --- |
| GET /disk/status | get_disk_status |
| GET /disk/scan?drive=C: | scan_disk_cache |
| GET /disk/usage?drive=C:&minimum=100&days=7 | get_disk_usage |
| POST /disk/preview `{"drive":"C:"}` | preview_disk_cleanup |
| POST /disk/cleanup `{"id":"<preview-id>"}` | request_disk_cleanup |
| GET /disk/history?id=<preview-id> | get_disk_cleanup_history |

`/disk/status` 和 `get_disk_status` 的 `automation` 返回本机策略与阈值状态。历史接口保留当前调用者的 `plans`，另以 `automatic` 返回本机自动清理任务的触发来源、任务 ID、删除字节数、跳过原因和磁盘可用空间净变化。系统工具单独运行。远程申请仍需逐单本机审批。

## AI 远程运维

### 首次接入

1. 在 Windows 目标机打开「远程运维 → 启用 SSH」，确认开发机可访问的地址和端口。
2. 点击「复制 AI 接入信息」，把剪贴板中的 JSON 发给 Codex 或 Claude Code，让它核对服务器指纹并匹配本机密钥。
3. 如果没有可用的已授权密钥，在「远程运维 → 管理公钥 → 导入公钥」粘贴开发机的 `.pub` 公钥。使用同一把密钥重试，用 SSH 的 `hostname` 和 SFTP 的 `pwd` 验证登录，再单独验证实际项目目录权限。

| 目标系统 | 接入方式 |
| --- | --- |
| **Windows** | 在 WBSM 中打开 **远程运维 → 启用 SSH**，确认管理员授权，一键配置 OpenSSH Server 和专用普通账号。离线版可使用随附安装包。启用后点击 **复制 AI 接入信息**，交给开发机上的 Codex 或 Claude Code。 |
| **Linux / macOS** | 直接使用目标机已启用的 SSH/SFTP，默认端口为 **22**。无需安装 WBSM 或额外适配。目标机使用自定义端口时，按实际端口连接。 |

### 日常使用

**运行命令、传文件或网页截图**，点「复制 AI 接入信息」，把内容和任务一起发给 AI。**操作桌面应用**，先打开应用，点「允许本次控制并复制 Codex 命令」，再到开发机的 PowerShell 粘贴并回车。

首页显示账号、地址和 SSH/SFTP 状态。服务已停止时，点「启动服务」即可恢复。改密码、改端口、查看日志或停止 SSH 请打开「更多设置」。点「停止控制」或关闭窗口只会结束本次桌面控制，SSH/SFTP 继续运行。

「更多设置 → 接入信息预览」不显示密码。当前窗口生成或修改过密码时，复制给 AI 的内容会包含密码，请只发给可信客户端。读取公钥列表成功时，`authorizedKeys` 会附上指纹和备注。读取失败时可选择只复制基础信息。Codex 和 Claude Code 都能使用开发机上同一把已授权密钥时，可以复用它。

从外网连接时，如果生成的命令指向内网，请在接入信息前注明已验证的外网入口。例如「只用已验证的公网 SSH/SFTP 入口 `203.0.113.10:5020`，跳过内网地址」。`outboundPublicIp` 是检测到的公网出口地址，入站地址和端口需要单独确认。

操作生产机时，可点「更多设置 → 复制生产审批约定」，单独发给 AI。只读检查可直接执行，变更先提交操作单并等批准，高风险操作需再次确认。复制内容仅包含审批约定，实际执行仍由 AI 工具和 Windows 权限控制。

### 配置一次，日常从开发机管理

在目标机打开 **远程运维 → 远程管理**。需要中转时，先在「中转与端口」填允许连接的目标，例如 `linux.example.com:22`。需要委托目录授权时，在「工作目录」选文件夹和最高权限。点 **启用远程管理**，将管理密钥单独保存到控制端。SSH 公钥变更和请求升级可分别授权。

在开发机解压 [wbsm-operations 插件包](https://github.com/shellsec/wbsm/releases/latest)，用已授权的 SSH 密钥和「复制 AI 接入信息」登记别名。此后可直接对 AI 说「检查 office 的浏览器，重启本机 API，确认任务状态」。API 停止、SSH 转发关闭时，仍能通过已连通的 SSH 管理。无需新增公网端口。

```powershell
# 首次登记，剪贴板中是可信的 AI 接入 JSON
Get-Clipboard -Raw | python .\remote_cli.py office --enroll -
# 日常使用，提前在控制端配置 WBSM_MANAGEMENT_KEY_OFFICE
python .\remote_cli.py office --verify
python .\remote_cli.py office --manage status
```

关闭远程运维窗口后管理仍可用，退出 WBSM 后暂停，重新打开时恢复。管理密钥不会放入 AI 提示词。操作受当前 Windows 权限和审批策略约束。桌面控制需单独授权。[配置、操作清单与断线恢复](docs/USER_GUIDE.zh-CN.md#远程管理)

### SSH 转发

1. 在 **远程运维 → 更多设置** 勾选「启用 SSH 转发」。没有已保存目标时会自动打开授权窗口。填写目标 IPv4 地址或主机名，端口默认 22。点击「保存并生效」，确认重启 SSH 并完成 Windows 管理员授权。
2. 通过 **管理授权目标** 添加、修改或删除目标，最多 32 个。保存非空列表会启用转发。清空后保存会移除全部目标并关闭转发。单独取消勾选只关闭转发，保留目标供下次使用。
3. 已有会话请断开重连。同一运维账号的所有公钥共用授权范围。复制 AI 接入信息会附带目标列表，旧版已关闭同步的设置继续保留。系统全局 PermitOpen 限制仍然有效。不能填写通配符或 0.0.0.0，连接时请使用与授权记录一致的主机名或地址。

「SSH/SFTP 日志」可查看变更。星号表示仅能读取保存值。转发不提供 Linux 登录凭据，也不改变命令行网络访问或 API 鉴权。

### 公钥与目录权限

打开「管理公钥」时无需提权。点「导入公钥」直接粘贴公钥或选择 .pub 文件。要查看指纹或撤销公钥，先点「读取公钥」。读取和修改仍需管理员权限，取消授权或导入失败后可在窗口内保留公钥重试。撤销影响后续登录，私钥始终留在开发机。

在「远程运维 → 授权目录」选择文件夹或磁盘根目录，为当前远程账号授予只读或可修改权限。可修改包含删除权限。子项可继承授权，已关闭继承的项目可能需要单独授权。「复制 AI 接入信息」会在 `directories` 中列出已配置的路径和权限。

[远程运维进阶](docs/USER_GUIDE.zh-CN.md#远程运维进阶)

![Windows 远程运维窗口，OpenSSH 正在运行，可复制 AI 接入信息。截图使用示例地址。](docs/screenshots/remote-access-windows.png)

### 浏览器自动化

支持浏览器会话的运行环境会在「复制 AI 接入信息」中附上内置的 WBSM 浏览器 Skill 和 PowerShell 会话命令。AI 可通过同一个 SSH 会话读取页面、点击或填写控件、切换标签页并验证截图，最后通过 SFTP 取图。已有浏览器环境可用「更多设置 → 修复或更新浏览器」启用会话命令。登录过期时，AI 可通过 SFTP 取回页面上的登录二维码，操作者扫码后再在同一浏览器会话里确认登录并继续。

| 检查项 | 要求 |
| --- | --- |
| 安装预检 | 在线和离线安装都会先检测系统类型、版本和架构。当前运行包要求 x64 Windows 10 / Server 2016 或更新版本。低于门槛会在下载或解包前提示。 |
| Playwright 官方支持 | 原生 Windows 11 / Server 2019 或更新版本。Windows 10 和 Server 2016 可能通过预检，实际可用性以启动验收为准。 |
| 运行组件及浏览器 | Node.js 24.15.0、Playwright 1.65.2。优先验收系统 Edge 或 Chrome。备用浏览器为 Chrome for Testing 159.0.8154.6 x64。 |

1. 在「远程运维」点「启用浏览器自动化」。已就绪时可直接使用。离线包入口在「更多设置 → 浏览器离线安装」。
2. WBSM 通过本机 SSH 以远程账号启动无头浏览器验收，无需输入账号密码。通过后显示「已就绪」。
3. 点击「复制 AI 接入信息」，将截图示例交给 AI，通过 SFTP 从远程账号的 `WBSM-Screenshots` 取回 PNG。

### 通过 API 安装组件、启用 Cua 和重启 SSH

首次在目标机启用「远程管理」，控制端单独保存管理密钥。请求同时携带主密钥 `X-API-Key` 和管理密钥 `X-WBSM-Management-Key`。使用本机回环地址、已授权的 SSH 隧道或可信 HTTPS 入口。选择已确认的默认主密钥时，只能经目标机回环地址调用管理接口。不要把密钥放进 URL 或 AI 提示词。

先查 `GET /remote-access/status`。按返回的 `postPaths` 选择接口，列表会随登录桌面、管理授权和 WBSM 权限变化。下列每个操作都对应独立的 POST 路径。

| 操作 | 接口 | 验收 |
|---|---|---|
| Cua 按需启动 | `/remote-access/desktop/start` | 已有本次授权时，缺少驱动会自动安装。看到 `waiting` 后用已登记的 SSH 连接，已连接时复用客户端。 |
| Cua 安装、验收、状态、停止 | `/remote-access/desktop/` 后接 `install`、`verify`、`info`、`stop` | 仅安装不会新增授权。已授权待启动时，安装完成自动启用。停止会撤销本次授权。 |
| 浏览器环境 | `/remote-access/browser/` 后接 `install`、`verify`、`info`、`start`、`stop` | 用 SSH 账号验收。停止只暂停新截图。 |
| 启动或重启 SSH | `/remote-access/ssh/start`、`/remote-access/ssh/restart` | WBSM 需已具备管理员权限。核对服务进程和监听端口。重启可能中断 SSH、SFTP 和隧道。 |

提交时建议传入 `{"id":"<32 位小写十六进制编号>"}`，每个新操作使用唯一编号。HTTP 202 表示处理中，按 `Location` 查询 `GET /remote-access/operations/{id}`。如果断线，重连后先查原编号。重启 SSH 后还要从控制端验证登录和 SFTP。[完整示例和限制](docs/USER_GUIDE.zh-CN.md#接入-api-和-mcp)

### 内置 Cua 桌面工具

**截业务应用**。先在目标机上打开有标题的普通权限窗口，取消最小化。只需截图时，先在「更多设置」勾选「仅查看」。检查 WBSM 列出的可共享应用，再点「允许本次查看并复制 Codex 命令」。AI 在本次授权的应用中用 `find_app` 查找目标，调用 `request_app` 选择 `view`，再用 `computer({})` 取图。共享期间可以重新连接同一个应用。

如果提示「未共享 · 无可用窗口」，本次没有创建连接，也不会打开测试窗口。仅有托盘图标、窗口被隐藏或已经提权时，先检查应用状态和运行账号。通过远程管理的 `desktop.info` 可查看 `applicationCounts` 中的数量。程序名只显示在目标机，窗口标题不会写入接入信息。

**截 WBSM 自己的主窗口**。首次在目标机「远程运维 → 远程管理 → 管理范围」勾选「允许 SSH 账号通过 API 截取本实例主窗口（仅查看）」，点「启用远程管理」或「保存范围」。只需授权一次，该账号的所有 SSH 登录均可查看本实例主窗口。取消勾选并保存即撤销。撤销或公钥变更后，须在目标机重新授权，升级或远程恢复命令都不会重新授权。

**开发机诊断与取图**。用当前实例的接入信息登记 SSH 别名（示例为 `office`），在开发机设置 `WBSM_API_KEY` 或 `WBSM_API_KEY_OFFICE`。目标机需启动已鉴权的 API。已确认的默认主密钥可用于 SSH 回环调用，无需独立管理密钥。

1. `python remote_cli.py office --desktop-health` 经 SSH 调用目标机回环接口 `GET /remote-access/desktop/readiness`。即使管理通道未启动也能诊断，不授权、不截图。仅有 `desktopHealth.instance` 的接入信息可用于诊断。
2. `python remote_cli.py office --cua-status` 用已授权的 SSH 账号检查窗口条件，不验证 API。取图前请确认别名已登记 `remoteManagement.instance`，Cua 已安装，桌面解锁，主窗口可见，WBSM 弹窗已关闭。
3. `mainWindow: ready` 后运行 `python remote_cli.py office --wbsm-screenshot main.png`，使用新文件名。自定义 API 端口时，第 1、3 步加 `--api-port 端口号`。收到并核对 PNG 后再确认成功。

**暂停或恢复 SSH 截图（v1.3.97）**。控制端请从同版 `wbsm-operations` 发布包一起更新 `remote_cli.py` 和 `management_client.py`。暂停状态在 WBSM 重启后仍保留。两项操作只影响已有的 SSH 主窗口截图授权，其他应用共享、键鼠操作和管理密钥权限均不变。自定义 API 端口时也要加 `--api-port 端口号`。

| 开发机命令 | 目标机回环接口 |
|---|---|
| `python remote_cli.py office --pause-wbsm-screenshot` | `POST /remote-access/desktop/wbsm/pause` |
| `python remote_cli.py office --resume-wbsm-screenshot` | `POST /remote-access/desktop/wbsm/resume` |

两个接口只接受目标机上的回环直连请求。控制端自动提交 API 主密钥和已授权 SSH 账号为本次操作取得的一次性凭证。暂停、恢复和截图的凭证不能互用，管理密钥也不能代替凭证。

**查看诊断结果**。先用 `--desktop-health` 检查管理通道和授权，再用 `--cua-status` 确认窗口状态。

| 返回状态 | 下一步 |
|---|---|
| `gui: not-reporting` | 核对 WBSM 和 API 是否在同一安装目录、同一 Windows 用户及登录会话运行。 |
| `listenerState: off` 或 `windowGrant: not-configured` | 远程管理未启用或未配置。请在目标机核对并保存授权。 |
| `windowGrant: paused` 或 `mainWindow: paused` | SSH 截图已暂停。仅在需要恢复时执行恢复命令，再检查窗口状态。 |
| `listenerState: retrying` 或 `failed` | 恢复中请等待，勿重复提交。失败时查看 `listenerReason` 和目标机「远程管理」提示。 |
| `windowGrant: not-granted` 或 `keys-changed` | 由管理员核对 SSH 账号和公钥，再明确授权并保存。 |
| `windowGrant: saved` | 已保存授权，继续检查窗口状态。 |
| `applicationShare: off` | 未共享其他应用，不影响已授权的主窗口。 |

控制端通过 SSH 获取一次性凭证，调用 `POST /remote-access/desktop/wbsm/screenshot`。优先使用 Cua，仅在驱动通信故障时，64 位 Windows 10 Build 18362 及以上的兼容环境可尝试原生 Windows Graphics Capture。两种方式都不会绕过锁屏、弹窗或授权拒绝。目标机不保存图片。PNG 可能包含任务、地址和日志。原有管理密钥授权仍可单独使用。

**仅做截图自检**。安装 Cua、启用 SSH 接入，让 API 在已登录、已解锁的 Windows 桌面中运行。用主密钥调用 `POST /remote-access/desktop/test`（空请求体）或 MCP 工具 `test_cua_capture`。WBSM 会临时打开自己的测试窗口，返回包含主机名、版本和时间的 PNG，随后关闭窗口。无需在远程机器点确认。此接口不接受进程或窗口参数，不授予其他应用的查看或操作权限。

已有 Cua 共享时也能运行一次独立的截图自检。原连接和授权范围保持不变。如果返回 `409` 且错误为 `cua-runtime-busy`，请等另一项自检或驱动维护结束后重试，无需停止共享或重启 SSH。

**需要点击和输入时**，按以下步骤开启本次控制。

1. **目标机**先打开要操作的应用，保持桌面解锁。首次在「远程运维」点 **安装并允许本次控制**，校验通过后会自动启用并复制命令。已安装时点 **允许本次控制并复制 Codex 命令**。如有多个地址，先选开发机可达的 SSH 地址和端口。等到显示「待接入」，保持窗口打开。
2. **开发机**把这条命令粘贴到 PowerShell 并回车，在新启动的 Codex CLI 会话中说「找到腾讯 iOA，查看登录状态」。如果两台机器没有共享剪贴板，请通过可信渠道传递命令。请勿公开或永久保存。

**交给 API 按需启动**。启用远程管理后，先打开普通权限应用，点一次「允许 API 启动本次控制」。只需截图时，先在「更多设置」勾选「仅查看」。保持当前桌面解锁和远程运维窗口打开，状态为 `armed` 时控制端可以直接调用 `desktop.start`。本次授权仅对当时的应用有效，关闭、锁屏、撤销管理或轮换密钥后无法重用。

**有多张网卡时**，所选地址和端口会用于「复制 SSH 命令」、Codex 命令和远程 MCP，也会排在 AI 接入信息的 SSH、SFTP 命令首位。如果在待接入期间切换了地址，请重新复制命令。选用 Tailscale 时，只提供该网络的连接命令。

**只需截图时**，在「更多设置」勾选「仅查看」，再点「允许本次查看并复制 Codex 命令」。不勾选时保留原来的控制入口。授权生效后不能改成可操作，需要先停止控制再重新授权。这项设置只管本次远程桌面共享，不限制 SSH、SFTP 或独立的本机 MCP。

**本次授权范围**。同一 SSH 账号的密钥共享权限。AI 只能绑定启用时已打开的一个普通应用，进程的其他窗口也可能可见，请先关闭敏感窗口。WBSM 核对同一 Windows 用户、桌面会话和应用权限。通过 WBSM 增删公钥会结束该账号在新版 WBSM 中的桌面共享，其他已登录的 SSH 会话需要另行管理。Cua 不增加监听端口。

**同一时间只允许一个客户端**。待接入、已连接和待重连都不限时。客户端退出或网络中断后，在开发机重新运行原命令即可连接同一应用，权限保持不变。先重新查看窗口，核实上一次操作是否完成。点「停止控制」、关闭远程运维、锁屏、断开 Windows 桌面会话或退出已绑定应用都会结束授权。新开、重启或提权的程序不能沿用原授权。逐次确认模式在客户端断开时结束。

**逐次确认**。若想先核对应用再决定权限，点「更多设置 → 启用桌面操作（逐次确认）」，再复制 Codex 命令。目标机会显示应用和窗口标题，可拒绝、仅查看或允许操作。45 秒未确认自动拒绝。已提权的应用不支持直接控制。

**以管理员身份运行 WBSM 时**，先用普通权限打开目标应用，保持桌面解锁。点一次「允许本次控制并复制 Codex 命令」，等待「待接入」。若 Windows 的关联令牌不能启动普通进程（`non-primary-token`），单文件版会通过同一用户的资源管理器启动内置的 `WBSM.CuaHost.exe`。它用普通权限运行，只连接本次授权的应用，无需再次启动完整 WBSM、安装服务或开放端口。已有 Cua 无需重装。

WBSM 在启动前核对组件和 Cua 文件，验证用户、会话和权限。组件使用 Windows .NET Framework 4.x，随本次桌面进程结束而退出，正常退出时移除临时文件。如果机器限制本地应用执行，请将「复制诊断」结果交给管理员核查。

旧机器启动较慢时，界面会显示「准备中」和已用秒数。WBSM 同时等候资源管理器和普通桌面进程，单次启动与握手共预留最多 60 秒。首次验收超时会重新核对桌面和授权，条件仍满足时自动重试一次。锁屏或点「停止控制」即可取消。已连接的会话没有固定时限，WBSM 不会重复点击或输入。

看到「待接入」再使用本次复制的命令。若仍失败，点「复制诊断」查看 `results.desktop`、尝试次数和耗时。`shell-launch-timeout` 表示资源管理器启动未返回，`desktop-helper-timeout` 表示辅助进程未接入，`desktop-output-timeout` 表示返回通道未建立，`desktop-mcp-timeout` 表示驱动握手超时。

若已校验的 Cua 继承了管理员安装时临时目录的专用权限，WBSM 会为当前桌面用户补上安装标记和版本标记的读取权限，以及驱动目录和两个驱动程序的读取、执行权限。保留自定义权限，不给 SSH 账号额外授权，不改业务目录。

**若仍启动失败**，点「复制诊断」查看版本、失败阶段和启动结果。诊断不含账号、地址或连接命令。`0xC0000142` 表示 Windows 初始化 DLL 失败。`no-split-token` 表示当前登录没有配对的普通权限令牌。若普通桌面进程不可用，可在同一普通用户的已解锁桌面打开 WBSM 和目标应用后重试。无需关闭 UAC 或重启 SSH/SFTP。SSH 登录和桌面授权相互独立。

**首次使用**需核对主机指纹，确保开发机能用 SSH 密钥免交互登录。WBSM 按需安装并校验 [Cua Driver 0.86.0 预发布版](https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.86.0)。已验证的 0.85.0 可继续离线使用。需要更新时先停止控制，再点「更多设置 → 在线更新并允许本次控制」或选用对应架构的 0.86.0 官方离线 ZIP。验收失败会尝试恢复原版本。系统预检要求 Windows 10 / Server 2016 或更高版本及 x64 / ARM64。无需额外开放端口、启动任务 API/MCP、启用 SSH 转发或在开发机安装 Cua。无人值守网页巡检使用 Playwright。

**操作卡住时**，单次 `computer` 调用最多等待 45 秒，整次授权不限时。超时或驱动退出后，先调用 `computer({})` 重新观察原应用并核实上次操作结果。WBSM 不会重放点击或输入。绑定后只提供 `computer`，只读授权不提供输入参数。查看 `desktop.info` 或重新复制 AI 接入信息时，以 `permission` 和 `controlAllowed` 为准。

其他客户端可使用「更多设置 → 复制远程 MCP」或「复制 AI 接入信息」中的 `desktopEnvironment.mcpConfig`。AI 用 `find_app` 按名查找，用 `request_app` 绑定唯一匹配项，再用 `computer({})` 观察。只选一个客户端连接。已有对话不会自动加载新工具。

「更多设置」也保留账号、端口、日志、转发、Tailscale、离线 ZIP 和卸载入口。**本机配置**仅供同机客户端使用，权限范围更广。卸载只移除 WBSM 托管的组件，客户端配置需自行移除。旧版 Windows-MCP 仅在检测到安装时提供卸载。

## 远程 API 与 MCP

「复制 AI 接入信息」会附上任务 API 进程状态，以及可读取的访问范围、端口和鉴权要求。API Key 需另行提供。仅本机监听时，通过 SSH 在 Windows 目标机发起请求。API 已停止时，可以在主界面启动 API 或手动添加任务。

1. 在主界面 **API / MCP** 区域点击 **启动 API / MCP**。首次启动会释放内置脚本。服务需要系统 Python、FastAPI 和 Uvicorn。
2. 「访问范围」默认是「仅本机」，MCP 地址为 `http://127.0.0.1:8765/mcp`。可点「复制 MCP 地址」或「打开 API 页面」。
3. 其他机器直连时，启用鉴权并保存密钥，再切换访问范围、重启 API/MCP。请求携带 `X-API-Key`。推荐随机生成专用密钥。默认值 `change-me-in-production` 可在「API / MCP 鉴权设置」中确认风险后保存。该值公开，任何能访问接口的人都可能控制任务，建议保持「仅本机」。磁盘管理的鉴权要求不变。

### 从控制端升级 WBSM

目标机需运行 Windows 单文件版和 API，启用鉴权。请求头 `X-API-Key` 可使用自定义主密钥或独立的 `upgrade` 密钥。已启用的审批策略仍生效。

**已确认默认密钥的机器**从 v1.3.91 起可直接沿用原设置。通过已验证的 SSH 在目标机请求 `http://127.0.0.1:8765`（端口按实际设置），无需开启 SSH 转发或修改访问范围。也可以通过已授权的 SSH 隧道接入回环地址。从其他机器直接用默认密钥提交升级会返回 403。若旧版接口拒绝提交，请先在 WBSM 点一次「检查更新」，确认主程序和内置 API 均已升级。

1. 需要预检时，调用 `GET /program/update`，查看主程序版本、可用版本和 `can_request_install`。
2. 直接调用 `POST /program/update`，请求体留空即可升级到最新正式版。WBSM 校验下载包，等待队列和串联任务完成，替换主程序并重启，保留运行中的任务。目标机无需点击确认。
3. HTTP `202` 表示已排队。保存 `operation_id`，按返回的相对路径 `status_url` 回查，重启期间短暂断线时重连原地址。`GET /program/update/status` 返回最近一次请求，带 `?id=<operation_id>` 可查指定请求。每个安装目录保留最近 32 条回执。
4. `current` 表示已是最新版，`succeeded` 表示目标版本已启动。`failed` 或 `unconfirmed` 时先看 `error` 并核实版本。收到 `409` 时先检查是否已有进行中的请求或桌面主程序未运行，避免重复提交。

用 `GET /capabilities` 的 `wbsmVersion` 复核主程序版本。旧版或自定义 API 脚本可能没有回执接口，仍可这样核实。`/health` 的 `version` 是 API 脚本版本。WBSM 保留自定义启动参数和脚本，两者的版本可能不同。

### 远程体检和 API 调用示例

「端口／进程」旁的「远程体检」可查看 CPU、可用内存、磁盘空间、开机时间、RDP 和 OpenSSH 服务状态、本机 TCP 监听端口及任务进程状态。启用 API 鉴权后，可通过 `GET /host/diagnostics` 或 MCP `get_host_diagnostics` 读取同一份只读报告。客户端连通性和登录结果需从开发机验证。

打开 API 页面，在「主机体检」卡片输入 API 密钥后点「刷新体检」，即可在浏览器查看并复制报告。

「一键加载 API 调用示例」会添加 API 健康检查，并在「系统操作」分组添加重启和关闭本机 Windows 的条目。加载只创建模板。系统操作须单独选中，确认目标后手动运行，批量启动、定时和任务串联会跳过这两条。

启动本机 API 后，可点击「打开 API 页面」。桌面端「仅重启正在运行的任务」只确认一次，失败项显示在状态栏。HTTP 对应 `POST /restart-running`，MCP 对应 `restart_running`。已有旧版 API 脚本时，请在设置中恢复内置 MCP/API 脚本，再重启 API。

在「设置 → 恢复内置 MCP/API 脚本」可以先备份现有脚本，再恢复内置版本。下次启动 API/MCP 时使用恢复后的脚本。

安装依赖后，可在目标机主界面 **API / MCP** 区域点击 **启动 API / MCP**。运行状态会显示 MCP 地址，可点 **复制 MCP 地址**。找不到脚本或启动失败时，先检查文件位置和 **检测运行环境** 的结果。也可以从 PowerShell 手动启动。

```powershell
python -m pip install fastapi "uvicorn[standard]"
python WindowsBatchScriptManager_api_server.py --host 127.0.0.1 --port 8765 --api-key "<你的密钥>"
```

MCP 提供只读工具 `get_task_logs`（日志查询）和 `get_task_result`（执行记录查询）。[查询方式与限制](docs/MCP_TASK_DIAGNOSTICS.md)

### 批量状态和异步查询

查询单个任务用 `GET /status?id=3` 或 MCP `script_status`。旧参数 `id_or_name` 仍可用。两个参数同时传入时值必须一致。省略参数查询全部任务。需要轮询多个任务时，建议一次提交 ID 列表。

| 用途 | HTTP | MCP | 请求示例 |
|---|---|---|---|
| 批量状态 | `POST /status/batch` | `batch_status` | `{"ids":[3,5,8]}` |
| 提交异步只读查询 | `POST /jobs` | `submit_job` | `{"tool":"get_host_diagnostics","arguments":{}}` |
| 查询进度和结果 | `GET /jobs/{job_id}` | `get_job` | MCP 传 `{"job_id":"返回的编号"}` |

- 每批接受 1–100 个正整数任务 ID，按首次出现顺序去重。返回 `items` 和未找到的 `missing`。批量查询沿用原有任务状态权限。独立密钥无法通过批量查询扩大权限。
- 异步查询需开启鉴权并配置自定义主密钥。HTTP 返回 202 和 `job_id` 后，用同一密钥每隔 1–2 秒查询一次。状态从 `queued`、`running` 变为 `completed` 或 `failed`。可查看本密钥队列中的位置、已用时间和最终的 `result` 或 `error`。查询结果最多 1 MiB，完成后可读 10 分钟，仅在当前 API 进程内有效。
- 可异步调用 `get_host_diagnostics`、`scan_disk_cache`、`get_disk_usage`、`list_task_runs`、`diagnose_run` 和 `get_capabilities`，仍按原工具权限检查。最多同时执行 2 项，排队和运行合计上限为每个密钥 4 项、每个实例 8 项。队列或结果存储已满返回 429。原有同步接口不变。任务启停和重启可继续走下文的审批与回执流程，不会在超时后自动重放。

同一实例和权限范围内，列表、单任务状态和批量状态共享最长 400 毫秒的快照。重叠的读取合并为一次扫描。通过本 API 修改任务前后会让快照失效，外部进程变化可能有短暂延迟。只读子进程闲置 8 秒退出，连续复用最长 60 秒。队列繁忙时可稍后重试**只读**请求。

HTTP 响应头 `X-WBSM-Duration-Ms` 表示服务端处理时间。`X-WBSM-Read` 标记 `fresh`、`hit`、`joined` 或 `busy`。本机 `logs/api-performance.log` 记录接口模板、工具名、耗时、状态和异常类型，不写入密钥、查询参数或请求与响应正文。日志按 2 MiB 轮转，保留 3 个备份。

本机 20 个模拟任务实测，连续列表查询中位数从 187.8 毫秒降至 1.9 毫秒（命中快照），快照过期后的 5 个并发请求从 3,074.6 毫秒降至 170.4 毫秒。[测试方法与冷启动结果](docs/api-performance.md)

### 从环境预检到查看运行结果

1. **远程体检** 显示当前执行账号、工具文件版本、磁盘可用空间、浏览器和 SSH 服务。PATH 中找到程序只说明文件存在。远程账号的登录、SFTP 和授权目录仍须在实际会话中验证。
2. **检测运行环境** 对比 API/MCP 脚本与内置文件。正常启动时，WBSM 会备份并更新已知旧版。更新正在运行的标准实例会短暂重启 API，健康检查失败时尝试恢复原脚本和服务。自定义或无法识别的脚本会保留。缺失时首次启动 API 自动释放，维护模式 `-m` 跳过启动同步。
3. **设置 → AI 操作审批** 可查看入口文件 SHA-256，批准或拒绝时可填备注。审批后入口文件或配置发生变化需要重新申请。已批准的本地文件任务运行期间会锁定入口文件，修改前先停止任务。依赖、远端 HTTP 内容及通过 SSH 直接执行的命令不在此校验范围。
4. **运行记录** 按任务、来源、状态和日期筛选。选中记录查看日志摘要、审批事件、产物名称和 SHA-256。失败任务可按当前配置重新提交审批。原统计、导出和清理功能在「按任务统计与导出」。旧记录缺少运行编号时只显示已有信息。

启用 API 鉴权并配置自定义 Key 后，可通过以下只读入口恢复上下文。相同 Key 对应相同申请身份。请勿将 Key 写进聊天或审批备注。

| 用途 | HTTP | MCP |
|---|---|---|
| 环境预检 | `GET /capabilities` | `get_capabilities` |
| 筛选记录 | `GET /task-runs?task_id=1&status=failed&limit=20` | `list_task_runs` |
| 查看某次运行 | `GET /task-runs/{run_id}` | `get_task_run` |
| 查看审批过程 | `GET /task-operations/{operation_id}` | `get_task_operation` |

记录查询支持 `task_id`、`trigger`、`status`、`since`、`until`（Unix 秒）、`limit`（1–200）和 `offset`。返回桌面历史及当前 Key 的审批记录。详见[审批与运行回执](docs/WBSM_AI_OPERATIONS.md)。

### 多人协作与多机管理

| 入口 | 使用方式 |
|---|---|
| 设置 → 独立 API 密钥 | 为不同 AI 创建有效期和权限不同的 Key，查看最近使用和审计记录，单独撤销。新密钥只显示一次。 |
| 设置 → 任务配置版本 | 变更前保留最近 100 份不同的任务列表。对比字段后恢复整份配置，当前版本会先备份。 |
| 运行记录 → 失败诊断 | 对比同一任务上次成功时的快照，结合退出码、日志和空间给出排查建议。缺少历史快照时明确显示无法比较。 |
| 运行记录 → 产物管理 | 选择日志、截图或报告，按天数或容量预览清理。导出含 SHA-256 清单的 ZIP，验证后才删除确认过的原件。 |
| 运行记录 → AI 交接 | 选择接收密钥，填写摘要与下一步。接收方可领取并完成，未领取可由发起方撤销。交接不转授日志和文件权限。 |
| 主界面 → 多机管理 | 按组巡检、申请运行各节点的部署任务、检查并提交 WBSM 升级。跟踪批次，单独重试请求错误。 |
| 主界面 → 批量操作 | 集中管理全部启停、按运行状态启停和仅重启运行中任务。保留 F6、F7。 |

**首次接入**　在各目标机启用 API 鉴权并设置自定义主密钥。为客户端创建独立密钥，使用 `X-API-Key` 请求。只读选 `read`，申请执行及交接选 `request`（必填任务 ID），更新 WBSM 选 `upgrade`。角色均有查询权限，任务范围限制桌面历史和任务申请。密钥撤销阻止后续请求，已批准或运行中的任务不会自动取消。

**多机示例**　目标机已有部署任务 #7。控制端先建立到该机 API 的 SSH 隧道，在启动控制端 WBSM 前将客户端密钥放入环境变量 `WBSM_NODE_A`。在「多机管理」添加节点，地址填写 `http://127.0.0.1:18765`，密钥栏填写变量名 `WBSM_NODE_A`，部署任务 ID 填 `7`。也可使用经验证的 HTTPS 地址。需要分开管理升级权限时另设 `WBSM_NODE_A_UPGRADE`。选中节点后先巡检，再提交部署。目标机审批后执行，点击「跟踪批次」核对结果。每台机器使用独立地址和变量。

[权限、交接、故障诊断和批次说明](docs/OPERATIONS_GUIDE.md)

## 文档

- [维护模式与手工换包](docs/USER_GUIDE.zh-CN.md#维护模式与手工换包)

- [命令行与自动化](docs/USER_GUIDE.zh-CN.md#命令行cli)
- [Windows、macOS 和 Linux 源码运行](docs/USER_GUIDE.zh-CN.md#运行方式)
- [Windows 打包说明](PYINSTALLER.md)
- [贡献指南](CONTRIBUTING.md) · [Apache-2.0 许可证](LICENSE) · [版权声明](NOTICE)

[许可与依赖说明](THIRD_PARTY_NOTICES.md)
