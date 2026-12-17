# WBSM · 把 Windows 机器安全、省事地接入 AI

[安装 Codex / Claude Code 插件](docs/WBSM_AI_PLUGIN.md) · [申请审批与查询运行回执](docs/WBSM_AI_OPERATIONS.md)

在 Windows 上打开 WBSM，选择 **远程运维 → 启用 → 复制 AI 接入信息**，交给开发机上的 Codex、Claude Code 或支持 SSH/SFTP 的 Cursor 工作流。AI 可以通过 SSH 执行 PowerShell、通过 SFTP 上传部署包或下载日志。远程会话使用专用 Windows 普通账号，文件访问受该账号的目录权限约束。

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

通过顶部「检查程序更新」检查新版本。确认后，Windows 单文件版会下载并校验发行包，替换 EXE 后重启。更新重启会跳过配置为随 WBSM 启动的任务。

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
- 执行 HTTP 请求，在下方详情区查看状态码和响应正文。
- 在 Windows 上启用 SSH/SFTP，复制 AI 接入信息，支持密码登录和导入开发机 SSH 公钥。
- 切换十种界面语言，菜单第一项为「跟随系统」。

定时、队列和后续任务由运行中的桌面程序管理。[任务管理指南](docs/TASK_MANAGEMENT.md)

## 磁盘空间管理

**一键清理 C 盘** 先扫描推荐项，显示估算大小和路径，确认后才永久删除。**磁盘空间管理** 可切换本地固定盘，查看余量（低于 15% 提醒），按 Ctrl 多选当前页，右键打开文件夹或复制路径。扫描和逐文件清理可以取消，已删除的文件无法恢复。

| 页面 | 适用范围 |
| --- | --- |
| 安全清理 | 当前用户和系统 Temp 中的 .tmp / .temp、缩略图、着色器和未运行的浏览器缓存。创建、修改均满 7 天才入选。 |
| 开发与其他缓存 | pip HTTP 缓存满 14 天、Go 构建缓存满 30 天可选。npm 日志和用户 WER 归档满 30 天需手动选择。清理后可能重新下载或编译。 |
| 空间分析 | 按 MiB 和未修改天数筛选最大的 100 个文件，另列最大的 100 个目录。对照同盘上次扫描的上榜目录显示增量。目录含子目录，不能累加。 |
| 系统高级 | 单独打开 Windows 磁盘清理和存储设置，或确认后调用 DISM 分析与清理、管理还原点、关闭休眠、刷新 DNS。仅本机，部分操作需要管理员及对应系统组件。关闭休眠也会关闭快速启动。复制命令在管理员 PowerShell 中运行，只调用 powercfg 并检查文件。 |
| 清理历史 / 待审批 | 本实例保留 90 天的清理记录，查看估算、实际删除文件大小、跳过数、磁盘可用空间净变化，或复制 AI 报告。并发写入可能让净变化为负。系统工具独立运行，不计入缓存清理结果。 |

一键清理保留任务日志、崩溃转储、回收站、运行环境和近期临时文件。清理时复核文件身份，跳过受保护任务目录、链接、占用和变化的文件。依赖库、Docker 数据、模型、下载目录及大文件排行仅供分析。只读项可能重叠。报告含本机路径，分享前请检查。扫描范围以当前账号能访问的位置为准，超时、取消或达到 5 万候选上限会标记部分结果。

### 远程查询和申请清理

启用 API 鉴权并设置自定义主密钥，或签发独立的 **disk** 密钥（整机范围，任务 ID 留空）。多机管理支持按组选中节点巡检、申请 C 盘清理、跟踪批次。可用节点凭据环境变量名加 `_DISK` 单独配置。远程只可申请安全项，不接受任意路径。目标机在 **磁盘空间管理 → 待审批** 刷新并逐单批准或拒绝。计划从预览起 15 分钟内有效，一次使用。

| HTTP | MCP |
| --- | --- |
| GET /disk/status | get_disk_status |
| GET /disk/scan?drive=C: | scan_disk_cache |
| GET /disk/usage?drive=C:&minimum=100&days=7 | get_disk_usage |
| POST /disk/preview `{"drive":"C:"}` | preview_disk_cleanup |
| POST /disk/cleanup `{"id":"<preview-id>"}` | request_disk_cleanup |
| GET /disk/history?id=<preview-id> | get_disk_cleanup_history |

## AI 远程运维

### 首次接入

1. 在 Windows 目标机打开「远程运维 → 启用」，确认开发机可访问的地址和端口。
2. 点击「复制 AI 接入信息」，把剪贴板中的 JSON 发给 Codex 或 Claude Code，让它核对服务器指纹并匹配本机密钥。
3. 如果没有可用的已授权密钥，在「远程运维 → 管理公钥 → 导入公钥」粘贴开发机的 `.pub` 公钥。使用同一把密钥重试，用 SSH 的 `hostname` 和 SFTP 的 `pwd` 验证登录，再单独验证实际项目目录权限。

| 目标系统 | 接入方式 |
| --- | --- |
| **Windows** | 在 WBSM 中打开 **远程运维 → 启用**，确认管理员授权，一键配置 OpenSSH Server 和专用普通账号。离线版可使用随附安装包。启用后点击 **复制 AI 接入信息**，交给开发机上的 Codex 或 Claude Code。 |
| **Linux / macOS** | 直接使用目标机已启用的 SSH/SFTP，默认端口为 **22**。无需安装 WBSM 或额外适配。目标机使用自定义端口时，按实际端口连接。 |

### 日常使用

把复制的接入信息和本次任务一起发给 AI。Codex 和 Claude Code 都能访问开发机上的同一把已授权密钥时，可以复用它。复制成功读取公钥列表后，`authorizedKeys` 会附上指纹和备注。窗口下方预览只显示基础信息。公钥列表读取失败时，也可选择复制基础信息，此时会省略该字段。

从外网连接时，如果生成的命令指向内网，请在接入信息前注明已验证的外网入口。例如「只用已验证的公网 SSH/SFTP 入口 `203.0.113.10:5020`，跳过内网地址」。`outboundPublicIp` 是检测到的公网出口地址，入站地址和端口需要单独确认。

操作生产机时，可点「一键移除远程运维」右边的「复制生产审批约定」，单独发给 AI。只读检查可直接执行，变更先提交操作单并等批准，高风险操作需再次确认。复制内容仅包含审批约定，实际执行仍由 AI 工具和 Windows 权限控制。

### SSH 转发

1. 在 **远程运维** 勾选「启用 SSH 转发」。没有已保存目标时会自动打开授权窗口。填写目标 IPv4 地址或主机名，端口默认 22。点击「保存并生效」，确认重启 SSH 并完成 Windows 管理员授权。
2. 通过 **管理授权** 添加、修改或删除目标，最多 32 个。保存非空列表会启用转发。清空后保存会移除全部目标并关闭转发。单独取消勾选只关闭转发，保留目标供下次使用。
3. 已有会话请断开重连。同一运维账号的所有公钥共用授权范围。复制 AI 接入信息会附带目标列表，旧版已关闭同步的设置继续保留。系统全局 PermitOpen 限制仍然有效。不能填写通配符或 0.0.0.0，连接时请使用与授权记录一致的主机名或地址。

「SSH/SFTP 日志」可查看变更。星号表示仅能读取保存值。转发不提供 Linux 登录凭据，也不改变命令行网络访问或 API 鉴权。

### 公钥与目录权限

在「管理公钥」查看指纹、导入或撤销公钥。撤销影响后续登录。私钥保存在开发机。

在「远程运维 → 授权目录」选择文件夹或磁盘根目录，为当前远程账号授予只读或可修改权限。可修改包含删除权限。子项可继承授权，已关闭继承的项目可能需要单独授权。「复制 AI 接入信息」会在 `directories` 中列出已配置的路径和权限。

[远程运维进阶](docs/USER_GUIDE.zh-CN.md#远程运维进阶)

![Windows 远程运维窗口，OpenSSH 正在运行，可复制 AI 接入信息。截图使用示例地址。](docs/screenshots/remote-access-windows.png)

### 浏览器自动化

支持浏览器会话的运行环境会在「复制 AI 接入信息」中附上内置的 WBSM 浏览器 Skill 和 PowerShell 会话命令。AI 可通过同一个 SSH 会话读取页面、点击或填写控件、切换标签页并验证截图，最后通过 SFTP 取图。已有浏览器环境可用「修复或更新」启用会话命令。登录过期时，AI 可通过 SFTP 取回页面上的登录二维码，操作者扫码后再在同一浏览器会话里确认登录并继续。

| 检查项 | 要求 |
| --- | --- |
| 安装预检 | 在线和离线安装都会先检测系统类型、版本和架构。当前运行包要求 x64 Windows 10 / Server 2016 或更新版本。低于门槛会在下载或解包前提示。 |
| Playwright 官方支持 | 原生 Windows 11 / Server 2019 或更新版本。Windows 10 和 Server 2016 可能通过预检，实际可用性以启动验收为准。 |
| 运行组件及浏览器 | Node.js 24.15.0、Playwright 1.65.2。优先验收系统 Edge 或 Chrome。备用浏览器为 Chrome for Testing 159.0.8154.6 x64。 |

1. 在「远程运维」选择「启用浏览器自动化」或「离线安装」。
2. WBSM 通过本机 SSH 以远程账号启动无头浏览器验收，无需输入账号密码。通过后显示「已就绪」。
3. 点击「复制 AI 接入信息」，将截图示例交给 AI，通过 SFTP 从远程账号的 `WBSM-Screenshots` 取回 PNG。

### Windows-MCP 桌面操作

在「远程运维」按需安装本机 Windows-MCP，再点「复制配置」交给同机 AI 客户端。它使用 stdio，需要可访问的交互桌面。「卸载 Windows-MCP」清理 WBSM 安装的组件。若已在 AI 客户端添加配置，请在客户端删除对应条目。

## 远程 API 与 MCP

「复制 AI 接入信息」会附上任务 API 进程状态，以及可读取的访问范围、端口和鉴权要求。API Key 需另行提供。仅本机监听时，通过 SSH 在 Windows 目标机发起请求。API 已停止时，可以在主界面启动 API 或手动添加任务。

1. 在主界面 **API / MCP** 区域点击 **启动 API / MCP**。首次启动会释放内置脚本。服务需要系统 Python、FastAPI 和 Uvicorn。
2. 「访问范围」默认是「仅本机」，MCP 地址为 `http://127.0.0.1:8765/mcp`。可点「复制 MCP 地址」或「打开 API 页面」。
3. 其他机器直连时，启用鉴权并保存密钥，再切换访问范围、重启 API/MCP。请求携带 `X-API-Key`。推荐随机生成专用密钥。默认值 `change-me-in-production` 可在「API / MCP 鉴权设置」中确认风险后保存。该值公开，任何能访问接口的人都可能控制任务，仅建议在隔离测试环境使用。磁盘管理和程序升级等接口仍要求配置自定义主密钥。

通过鉴权的 `GET /program/update` 检查更新。直接调用 `POST /program/update` 即可排队升级到最新正式版，提交自定义 API Key 即可，请求体可省略。正在运行的 Windows 单文件桌面版会检查官方发布，发现新版后等待队列和任务串联完成，再安装并重启。HTTP 202 表示请求已排队。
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
