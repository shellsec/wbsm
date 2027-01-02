# 使用手册

[返回项目首页](../README.zh-CN.md)

## 使用场景

| 场景 | 说明 |
|------|------|
| 个人电脑脚本收纳 | 备份、同步、本地服务等 bat/py 统一列表启停，可选「启动本工具时自动启动」、保活 |
| 开发联调 | 多服务一键全部启动/停止，分组筛选，工作目录 + 启动参数区分环境 |
| 定时运维 | 每天/每小时等定时启动、重启、停止，无需单独配 Windows 计划任务 |
| 内网远程控制 | 可选 `WindowsBatchScriptManager_api_server.py`，HTTP / MCP 启停任务（需 Python + 鉴权）；浏览器打开 `http://当前IP:8765/` 查看接入说明 |
| 接管已在跑的进程 | 扫描运行中脚本或按路径自动匹配为「运行中」 |
| HTTP 任务调本机 API | 本工具 `/start`、`/stop` 等是 POST；HTTP 任务可选 GET/POST 并填 `X-API-Key`，避免只会 GET 时点不了自己的接口 |
| 少抄 IP 和密钥 | 局域网换机器不必每次手填地址和 Key：点「一键加载API调用」，或添加 HTTP 时点「填入本机API」 |
| 找 API 脚本 / exe | 「打开工具目录」打开 exe / `main.py` 所在文件夹，可找到 `WindowsBatchScriptManager_api_server.py` |
| 远程 `/list` 失败（WinError 740） | GUI exe 勾了「以管理员身份运行」时，另一台机器调 `/list` 可能失败；用 Python 运行 API，取消 EXE 的管理员兼容性设置 |
| API 被全部重启杀掉 | 把 API 脚本混进任务列表后，「全部重启」会先停接口，远程全断；应走独立「启动API」，不必加入列表 |

## 平台差异（简要）

| 能力 | Windows | macOS / Linux |
|------|---------|----------------|
| 运行方式 | `python main.py` 或打包 **exe** | 项目根目录 `python3 main.py` |
| 脚本类型 | bat/cmd、PowerShell、py、node 等 | 以 **Shell / py / node** 为主，无原生 bat |
| 配置目录 | 默认 exe/脚本**同目录** | 默认同目录；打包后见各平台 `platform_impl`（如 `~/.config/ScriptManager`） |
| 登录自启 | 注册表 Run | launchd（Mac）/ systemd user（Linux） |
| 系统关机/重启任务、工具栏关机按钮 | ✅ | ❌（仅 Windows） |
| 停止「软件外所有批处理」 | ✅ | ❌ |
| HTTP API | ✅（需 Python） | ✅ |
| 相对路径（未填工作目录） | 以配置文件目录为基准 | 同左（根目录 `main.py` 已统一） |

> 仓库内 `linuxBatchScriptManager/`、`macBatchScriptManager/` 主要为 **platform_impl** 与可单独发布的副本；日常跨平台使用请以**项目根目录** `main.py` 为准。

## 功能

- **统一管理**：添加、编辑、删除脚本；支持多种脚本类型：
  - **批处理**：`.bat`、`.cmd`
  - **Python**：`.py`
  - **Node.js**：`.js`、`.mjs`、`.cjs`、`.ts`、`.jsx`、`.tsx`
  - **PowerShell**：`.ps1`
  - **VBScript**：`.vbs`
  - **JScript**：`.js`、`.jse`（优先识别为 Node.js）
  - **WSF**：`.wsf`
  - **Shell**：`.sh`（Git Bash/WSL）
  - **HTTP 请求**：`http://` 或 `https://` URL（默认 GET；可改 POST，并可填自定义请求头如 `X-API-Key`；旧任务未填方法/请求头时仍按 GET、无请求头）
  - **进程管理**：进程名（如 `notepad.exe`），可直接启停程序
  - **直接命令**：直接输入命令行执行（如 `ping 8.8.8.8`、`ipconfig`、`python -c "print('hello')"`），支持管道、重定向等；支持定时任务与日志输出
  - **系统关机 / 系统重启**：任务类型可选，无需脚本路径；手动「启动」或定时「启动」时执行（先停托管脚本，再正常关机/重启 Windows）
- **启动 / 停止 / 重启任务**：对选中项一键操作；停止时会结束进程树（含子进程）
- **系统关机 / 重启**：GUI 按钮或任务类型；远程 API `GET/POST /shutdown`、`/reboot`
- **API 服务独立管理**：工具栏 `API: 启动API / 停止API / 重启API`，可勾选「启动本工具时自动启动API」，旁有「一键加载API调用」；默认 `WindowsBatchScriptManager_api_server.py`，**不必加入任务列表**（白名单保护，批量停/重启不会先挂 API）。启动 API 只把调用配置写入 `api_config.json`，**不会自动插入任务**；点「一键加载API调用」才会写入「本机API」分组（`GET /list`、`POST /start?id=1` 等，`id=1` 仅为示例）。启动后**不会自动打开浏览器**；局域网访问 `http://当前IP:8765/` 即可看到 API / MCP 接入说明、调用示例和一键复制。
- **路径与工作目录**：每条记录可设置脚本路径和工作目录（支持相对路径，未填工作目录时以配置文件目录为基准）；配置保存到 `WindowsBatchScriptManager_scripts.json`，下次打开自动加载
- **状态与 PID**：表格显示运行状态、主进程 PID；定时刷新间隔可在菜单「设置」→「刷新间隔」选择 2/4/8 秒，可「暂停刷新」/「恢复刷新」；路径不存在的项状态列显示「路径无效」
- **运行中接管**：列表中已有、但从外部（如 CMD、资源管理器）启动的脚本（含 .exe），会在刷新时按路径自动匹配并显示为「运行中」，无需再点「启动」；需 `psutil`
- **端口识别**：自动显示该进程树正在监听的端口（依赖 `psutil`，无则用 `netstat -ano` 降级）
- **页面标题**：表格「标题」列自动获取 Web 服务的页面标题（后台异步获取，不阻塞 UI）
- **点击访问**：工具栏「访问」或右键「访问 :端口」、弹窗内「:端口」按钮，在浏览器打开 `http://localhost:端口`
- **进程查看与资源监控**：选中运行中的项，点「端口/进程」可查看主进程及子进程的 PID、名称、路径、CPU%、内存 MB（需 `psutil`）
- **扫描运行中**：识别**系统当前正在运行**的脚本进程（从命令行解析脚本路径），可「加入管理器」或「全部加入」纳入管理，也可「结束选中」
- **全部启动 / 全部停止**：一键启动或停止列表中所有项
- **停止软件外所有批处理**：停止系统中所有正在运行的批处理脚本（包括列表中的和列表外的）；其右侧「打开工具目录」打开 exe / `main.py` 所在文件夹
- **复制**：克隆选中项（名称加「(副本)」），可再编辑后用作变体；右键菜单「复制」子菜单可复制名称/路径/PID
- **指定解释器**：
  - **Python**：可填 `py -3.11`、解释器路径等，留空即用当前 Python
  - **Node.js**：可填 `node`、`node.exe` 或路径，留空即用 `node`
  - **Shell**：可填 `bash`、`sh` 或路径，留空即用 `bash`
- **崩溃自动重启（保活）**：编辑时勾选「崩溃后自动重启(保活)」，进程异常退出时每隔几秒自动重新启动（在编辑弹窗中设置，表格不显示）；**崩溃循环检测**：1分钟内重启超过5次自动停止保活，避免无限崩溃
- **运行时长与退出码**：进程退出时捕获取消码和运行约 X 秒，状态栏显示；**启动后很快退出**时约 1.5 秒后同样提示
- **记录输出到 logs/**：Python、Node.js、PowerShell 可勾选「启动时记录输出到 logs/」，stdout/stderr 写入 `logs/`；退出时若有保存则提示路径，**启动后很快退出**时可弹窗展示最近输出
- **分组/标签**：编辑时可设置「分组/标签」（如：项目A、监控、API等），表格显示分组列；表格上方可「筛选分组」快速过滤
- **关键词搜索与定位**：筛选行可输入「关键词」，点「定位」跳转到第一个匹配项（ID/名称/分组/路径/工作目录），点「下一个」继续查找下一项；支持回车触发定位
- **IP地址显示**：筛选行显示本地IP（点击复制）；第三行「停止软件外所有批处理」右侧显示外网IP，点击可复制；本地 IP 与外网 IP 均在主循环启动后异步加载，不阻塞启动；外网 IP 会先判断是否联网，未联网则直接显示「无法获取」；筛选行支持横向滚动，内容较多时可拖动查看
- **首页**：菜单栏「首页」在浏览器打开项目 GitHub 页面（https://github.com/shellsec/wbsm）
- **导出/导入配置**：工具栏「导出配置」备份到文件，「导入配置」支持合并或替换；保存配置时自动写 `.bak`，菜单「设置」→「从上次备份恢复配置」可一键回滚
- **定时任务**：支持每天、每小时、每分钟、每周、每月、每N小时、每季度、每年、单次执行、工作日的定时启动/重启/停止；工具栏「定时总览」查看已启用任务与下次执行时间
- **执行历史记录**：自动记录每个脚本的启动/停止时间、运行时长、退出码；支持按日期筛选与导出 CSV；工具栏「执行历史」查看统计（成功率、平均运行时长）
- **启动失败诊断**：状态栏显示具体失败原因（路径不存在、未找到 Python 等）；右键「诊断启动问题 / 复制诊断信息」
- **系统托盘（Windows）**：设置可勾选「关闭窗口时最小化到托盘」（ctypes，无 Pillow）；托盘右键：显示主窗口 / 全部停止 / 退出
- **异常通知**：脚本异常退出时自动弹窗提醒；支持 Webhook 通知（GET/POST，失败自动重试）；可配置通知条件（退出码非0、快速退出等）；工具栏「通知配置」设置
- **批量编辑**：选中多个脚本，工具栏「批量编辑」可批量修改分组、解释器、启动参数、定时任务、保活、日志输出等
- **拖放添加**：将脚本文件拖入窗口即可添加为新任务；支持批量拖入
- **HTTP 请求任务**：支持添加 `http://` 或 `https://` URL；默认为 GET，可在添加/编辑时选择 POST 并填写请求头（如 `X-API-Key: ...`，便于调用本工具 API）；旧任务未填方法/请求头时仍按 GET、无请求头执行；启动时发送请求并获取响应状态码；HTTP 类型自动禁用保活（curl 正常退出后无需重启）；添加/编辑弹窗可点「填入本机API」
- **进程管理任务**：支持添加进程名（如 `notepad.exe`）作为进程管理任务，可直接启停指定程序，进程不存在也不影响添加
- **直接命令任务**：支持直接输入命令行（如 `ping 8.8.8.8`、`ipconfig /all`、`python -c "print('hello')"`），通过 `cmd.exe /c` 执行，支持管道、重定向等 Windows 命令行特性；支持保活、定时任务、日志输出；自动识别：输入含空格且第一个词无文件扩展名的命令时自动切换为命令类型
- **添加/编辑弹窗**：统一表单填名称、路径、工作目录、分组、解释器（Python/Node.js/Shell）、保活、记录输出（Python/Node.js/PowerShell/命令）、定时任务；路径与工作目录可「浏览」选择；根据脚本类型自动显示/隐藏相应选项；类型下拉框可选择脚本/HTTP请求/进程管理/直接命令/系统关机/系统重启；HTTP 时可点「填入本机API」
- **主面板添加(手动)按钮**：工具栏「添加(手动)」按钮可快速打开添加弹窗（手动输入 URL、进程名或命令），无需选择本地文件
- **右键菜单**：支持打开文件、打开目录、访问端口、复制信息、分组启停、查看日志、启动诊断等快捷操作
- **行排序**：Alt+拖拽行可调整顺序；Alt+↑/↓键盘快捷键上下移动行；右键菜单「上移/下移」
- **模板系统**：保存脚本配置为模板，从模板快速添加新脚本，管理已有模板
- **开机自启**：右键菜单可将管理器设为 Windows 开机自启动
- **查看日志**：右键菜单查看脚本日志（无论是否运行中），自动显示最后100KB内容
- **按钮快捷键提示**：鼠标悬停工具栏按钮时显示对应快捷键（如 Ctrl+N、F5 等）

## 运行方式

1. 安装依赖（推荐，用于端口与进程详情）：
   ```bash
   pip install -r requirements.txt
   ```
   不装也可运行，端口识别会改用 `netstat`，进程详情会简化。

2. 启动程序：
   ```bash
   python main.py
   ```
   开机自启且不想挡桌面：**设置 → 启动后最小化到任务栏**；或 `python main.py --minimized`（也可写入开机自启命令）。
   Windows 常驻：**设置 → 关闭窗口时最小化到托盘**（也可菜单「最小化到托盘」）；托盘右键可显示窗口 / 全部停止 / 退出。
   **macOS / Linux**：在项目根目录执行 `python3 main.py`（不要进子目录里的独立副本，除非维护单独仓库）；添加脚本时默认弱化 `.bat/.cmd/.vbs/.exe` 等 Windows 专用类型。

## macOS / Linux 快速验证

在仓库根目录执行（将 `test.sh` 换成你的脚本路径）：

```bash
pip install -r requirements.txt
python3 main.py --config-path
# 记下输出的 WindowsBatchScriptManager_scripts.json 所在目录

cat > test.sh <<'EOF'
#!/bin/bash
echo "hello from test.sh"
sleep 60
EOF
chmod +x test.sh

python3 main.py --add --path "./test.sh" --name "mac-linux-test" --script-type shell
python3 main.py --list --json
python3 main.py --start 1
python3 main.py --status 1 --json
python3 main.py --stop 1
```

可选：测试启动参数与环境变量（需任务支持对应解释器）：

```bash
python3 main.py --update 1 --args "--version" --env-vars "MY_TEST=1"
```

可选 API（另开终端）：

```bash
pip install fastapi uvicorn
python3 WindowsBatchScriptManager_api_server.py --host 127.0.0.1 --port 8765
# 默认开启鉴权；请改 API_KEY 或传 --api-key
curl -H "X-API-Key: change-me-in-production" "http://127.0.0.1:8765/list"
```

## 命令行（CLI）

不带参数运行为 GUI；带参数则为 CLI，执行后退出，便于脚本与自动化调用。**Windows 打包为 exe 后**同样支持：`wbsm.exe --list --json`。

| 参数 | 说明 |
|------|------|
| `--config-path` | 打印脚本列表配置路径（`WindowsBatchScriptManager_scripts.json`） |
| `--list` / `-l` [--json] | 列出所有脚本（id、name、path、running、pid） |
| `--status` [ID 或名称] [--json] | 查询一条或全部状态 |
| `--start` ID或名称 | 启动 |
| `--stop` ID或名称 | 停止 |
| `--restart` ID或名称 | 重启 |
| `--start-all` | 全部启动 |
| `--stop-all` | 全部停止 |
| `--restart-all` | 全部重启（先停后启） |
| `--shutdown` | 停止托管脚本后关机 Windows（可选 `--force`） |
| `--reboot` | 停止托管脚本后重启 Windows（可选 `--force`） |
| `--add` | 添加脚本（需 `--path`；可选 `--name`、`--work-dir`、`--group`、`--script-type`、`--interpreter`、`--args`、`--env-vars`、`--auto-restart`、`--log-output`、定时相关参数等） |
| `--update` ID或名称 | 更新一条（字段同 add；支持 `--no-auto-restart`、`--no-log-output`） |
| `--delete` ID或名称 | 删除一条 |
| `--export` [文件路径] | 导出配置（不写路径则输出到 stdout） |
| `--import` 文件路径 [--replace] | 导入配置（默认合并，--replace 为覆盖） |

ID 可为数字（如 `2`），名称支持子串匹配（如 `trae` 匹配「trae-changelog」）。输出机器可读时加 `--json`。

示例：
```bash
python main.py --list --json
python main.py --start 1
python main.py --add --path "C:\path\to\script.py" --name "我的脚本" --script-type python
```

## 远程 API 与 MCP

通过 `WindowsBatchScriptManager_api_server.py` 提供 HTTP 接口和 MCP（同一进程、同一端口）。内部通过 subprocess 调用 main 的 CLI，实现远程启停、添加、删除、导出/导入等。

**注意**：API 服务可在 GUI **「API: 启动API / 停止API / 重启API」** 独立管理，并可勾选「启动本工具时自动启动API」，**不必加入任务列表**。若已加入，`/shutdown`、`/reboot`、`/restart-all` 会自动跳过 API（白名单），避免接口先挂；仍建议单独运行，不要用 `/restart-all` 管理 API 任务。GUI 启动 API **不会自动打开页面**，也**不会自动插入任务**，只把调用配置写入 `api_config.json`。需要任务列表时，在 API 按钮旁点 **「一键加载API调用」**（写入「本机API」分组，带 `X-API-Key`；`id=1` 只是示例，请按实际任务改 URL）。添加/编辑 HTTP 任务时可点 **「填入本机API」**。第三行「停止软件外所有批处理」右侧 **「打开工具目录」** 可找到 API 脚本 / exe。

1. 安装 API 依赖：
   ```bash
   pip install fastapi "uvicorn[standard]"
   ```
2. 启动 API 服务：
   ```bash
   python WindowsBatchScriptManager_api_server.py --port 8765
   ```
   - **默认开启鉴权**；仅本机调试可加 `--no-auth`（勿对公网开放）
   - 默认监听 `127.0.0.1`。在 WBSM 的「访问范围」选择「允许其他机器访问」并重启 API，或手工传入 `--host 0.0.0.0`。远程访问时请使用自定义 API Key。
   - 自定义 API Key：`--api-key your-secret` 或环境变量 `API_KEY`
   - 根路径 `/` 默认是接入说明页（`--no-docs` 可改回 JSON）
3. 请求时请求头需带：`X-API-Key: <密钥>`（默认 `change-me-in-production`，生产环境务必修改）。
4. 局域网浏览器打开 `http://<当前IP>:8765/`：页面展示当前 IP、计算机名、API 表、curl/Python/fetch 示例，以及 MCP 一键复制。IP 变了之后打开新地址，页面上的示例会跟着变；Cursor 里已保存的配置不会自己改，可复制「计算机名」配置，或回到页面重新复制。

可选 **GET /exec?cmd=...**（默认关闭）：在 API 脚本内去掉 `# ENABLE_GET_CMD_EXEC = True` 行首注释后启用；高危，禁止与 `--no-auth` 或默认 Key + `0.0.0.0` 组合使用。

可选 **Web Dashboard**（`web_dashboard.py`）：默认绑定 `127.0.0.1`，需 `X-API-Key`（或 `/?key=`）；与 GUI exe 分离，不打进 exe。

**MCP 一键接入**（Cursor / Claude Desktop，默认用当前局域网 IP）：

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

工具：`list_scripts`、`script_status`、`start_script`、`stop_script`、`restart_script`、`start_all`、`stop_all`（不含关机 / 重启 / exec）。

MCP 探测示例：
```bash
curl -X POST -H "Content-Type: application/json" -H "X-API-Key: change-me-in-production" ^
  "http://192.168.1.10:8765/mcp" ^
  -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}"
```

接口示例：

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | / | API / MCP 接入说明页（默认） |
| GET | /health | 健康检查 JSON |
| GET | /list | 列表（同 CLI --list --json） |
| GET | /status?id=2 | 状态 |
| POST | /start?id=2 | 启动 |
| GET | /start?id=2 | 启动（支持 GET） |
| POST | /stop?id=2 | 停止 |
| GET | /stop?id=2 | 停止（支持 GET） |
| POST | /restart?id=2 | 重启 |
| GET | /restart?id=2 | 重启（支持 GET） |
| POST/GET | /update?id=2 | 更新（可选 name, path, work_dir, group, script_type, interpreter, **args**, **env_vars**, auto_restart, log_output, schedule_*、depends_on 等） |
| POST | /add?path=... | 添加（path 必填；可选 name, work_dir, group, script_type, interpreter, **args**, **env_vars**, schedule_* 等） |
| POST | /start-all | 全部启动 |
| GET | /start-all | 全部启动（支持 GET） |
| POST | /stop-all | 全部停止 |
| GET | /stop-all | 全部停止（支持 GET） |
| POST | /restart-all | 全部重启 |
| GET | /restart-all | 全部重启（支持 GET） |
| POST/GET | /shutdown | 停止托管脚本后关机（可选 `?force=true`） |
| POST/GET | /reboot | 停止托管脚本后重启系统（可选 `?force=true`） |
| GET | /config-path | 配置路径 |
| DELETE | /delete?id=2 | 删除 |
| GET | /export | 导出配置 |
| POST | /import?replace=false | 导入，body: `{"items": [...]}` |
| POST | /mcp | MCP Streamable HTTP |

示例（另一台机器）：
```bash
curl -H "X-API-Key: change-me-in-production" "http://192.168.1.10:8765/list"
curl -X POST -H "X-API-Key: change-me-in-production" "http://192.168.1.10:8765/start?id=1"
```

案例：

- **局域网拉列表**：另一台机器带 `X-API-Key` 访问 `GET /list`（见上）。默认鉴权开启，不带头会 401。
- **HTTP 任务 POST 启动**：添加 HTTP，方法选 POST，URL 填 `http://本机IP:8765/start?id=1`，请求头一行 `X-API-Key: change-me-in-production`；或点「填入本机API」（空路径会填 `/list`，已有 `/start` 会改成 POST 并补请求头）。
- **一键加载后再改 id**：点「一键加载API调用」，「本机API」分组会写入 `GET /list`、`GET /status?id=1`、`POST /start?id=1`、`POST /stop?id=1`、`POST /restart?id=1`、`POST /start-all`、`POST /stop-all`。把 URL 里的 `id=1` 改成实际任务 ID 再点「启动」。
- **找 API 脚本 / exe**：点「打开工具目录」，同目录有 `WindowsBatchScriptManager_api_server.py`（以及打包后的 exe）。
- **要带头还是不要头**：脚本默认 `DISABLE_AUTH = False`，请求必须带 `X-API-Key`。本机调试可加 `--no-auth`（本次进程不校验请求头）。把脚本里 `DISABLE_AUTH` 改成 `True` 后，「一键加载API调用 / 填入本机API」才不写请求头。勿对公网关鉴权。

CLI 与 API 在 **Windows / macOS / Linux** 下均可使用。常见痛点：GUI exe 勾了「以管理员身份运行」时，局域网调 `/list` 可能 WinError 740；请用 Python 运行 API 脚本，并取消 EXE 的管理员兼容性设置。双文件部署时 API 调用同目录的 EXE。源码部署时，如同目录存在 `main.py`，API 会优先使用源码。

## 使用说明

1. **添加**：选「添加」→ 选择脚本文件（支持批处理、Python、Node.js、PowerShell、VBScript、WSF、Shell 等）→ 在弹窗中填名称、工作目录、分组/标签、解释器（Python/Node.js/Shell 需填写）、是否保活、定时任务，可点「浏览」选路径与目录；也可通过工具栏「添加(手动)」按钮直接打开弹窗手动输入 URL（`http://` 或 `https://`）、进程名（如 `notepad.exe`）或直接命令（如 `ping 8.8.8.8`）
2. **编辑**：选中一行后点「编辑」或双击，在弹窗中修改
3. **复制**：选中一项或多项 → 「复制」，得到名称带「(副本)」的新项，可再编辑
4. **启动 / 全部启动**：选中项 → 「启动」；或第二行「全部启动」启动列表中所有未运行项
5. **停止 / 全部停止**：选中项 → 「停止」；或第二行「全部停止」结束列表中所有运行中项
6. **停止软件外所有批处理**：停止系统中所有正在运行的批处理脚本（包括列表中的和列表外的）；其右侧「打开工具目录」打开 exe / `main.py` 所在文件夹，可找到 `WindowsBatchScriptManager_api_server.py` 与打包后的 exe
7. **重启**：先停止再启动
8. **端口/进程**：选中**正在运行**的项 → 「端口/进程」，弹窗显示监听端口、进程树及资源（CPU%、内存 MB）；下方有「:端口」按钮，点击在浏览器打开 `http://localhost:端口`
9. **访问**：选中运行中且含端口的项 → 「访问」打开首位端口；或右键选「访问 :端口」打开指定端口
10. **分组筛选**：表格上方「筛选分组」下拉框选择分组，只显示该分组的项；「清除筛选」恢复显示全部
11. **关键词搜索与定位**：在「关键词」输入框输入文字，点「定位」或按回车，列表中第一个匹配项（ID/名称/分组/路径/工作目录）会被选中并滚动到可见；点「下一个」可跳到下一个匹配项
12. **IP地址显示**：筛选行右侧显示本地IP，点击可复制；第三行「停止软件外所有批处理」右侧显示外网IP，点击可复制；外网IP启动时自动获取；当筛选行内容较多时，右侧会出现横向滚动条，可拖动查看所有内容
13. **导出/导入配置**：工具栏「导出配置」保存当前配置到 JSON 文件；「导入配置」可选择合并（保留现有+添加新）或替换（清空后全部导入）；菜单「设置」→「从上次备份恢复配置」可从 `.bak` 回滚
14. **执行历史**：工具栏「执行历史」查看记录与统计；可按日期筛选并导出 CSV
15. **定时总览**：工具栏「定时总览」查看已启用定时任务及下次执行时间
16. **异常通知**：工具栏「通知配置」设置异常通知规则（退出码非0、快速退出阈值），可配置 Webhook URL（GET/POST，失败重试）
17. **批量编辑**：选中多个脚本，工具栏「批量编辑」可批量修改分组、解释器、定时任务启用/禁用、保活启用/禁用、日志输出启用/禁用
18. **暂停刷新 / 恢复刷新**：第二行「暂停刷新」停止定时刷新（保活、运行中接管一并暂停）；「刷新状态」仍可手动刷；再点「恢复刷新」恢复；菜单「设置」→「刷新间隔」可改为 2 秒 / 4 秒 / 8 秒
19. **扫描运行中**：点「扫描运行中」→ 弹窗列出**系统当前正在运行**的脚本进程（需 psutil）；可「加入管理器」（选中项）、「全部加入」（本页全部）、或「结束选中」
20. **定时任务**：编辑时启用定时任务，可选择每天、每小时、每分钟、每周、每月等，支持启动/重启/停止三种行为
21. **右键菜单**：右键点击表格项，可快速打开文件、打开目录、访问端口、复制信息、分组启停、查看日志、诊断启动问题等
22. **行排序**：Alt+拖拽行调整顺序；Alt+↑/↓键盘上下移动行；右键菜单「上移/下移」
23. **模板系统**：右键菜单「保存为模板」保存当前配置，「从模板添加」快速创建新脚本，「管理模板」查看删除模板
24. **开机自启 / 托盘**：右键可将管理器设为开机自启动；Windows 下可勾选关闭到托盘
25. **查看日志**：右键菜单「查看日志」查看脚本日志文件，自动显示最后100KB内容
26. **首页**：菜单栏「首页」在浏览器打开项目 GitHub 页面
27. **启动 API**：工具栏「启动API」（可勾选「启动本工具时自动启动API」）。只把调用配置写入 `api_config.json`，**不会**往任务列表插入项，也**不会**自动打开浏览器；局域网打开 `http://当前IP:8765/` 看接入说明
28. **一键加载API调用**：API 按钮旁点「一键加载API调用」，写入「本机API」分组（`GET /list`、`GET /status?id=1`、`POST /start?id=1`、`POST /stop?id=1`、`POST /restart?id=1`、`POST /start-all`、`POST /stop-all`）。`id=1` 只是示例，编辑对应任务把 URL 改成实际 ID
29. **填入本机API**：添加/编辑 HTTP 任务时点「填入本机API」，按当前路径补本机地址、方法（`/start` `/stop` `/restart` `/start-all` `/stop-all` 为 POST，其余多为 GET）和 `X-API-Key`；仅当脚本里 `DISABLE_AUTH = True` 时不写请求头（`--no-auth` 只影响本次 API 进程，不改按钮是否填头）

## 文件说明

| 文件/目录            | 说明                                   |
|----------------------|----------------------------------------|
| `version.py`         | 应用版本号（当前 **1.3.0**，GUI 与 API 共用） |
| `main.py`            | 主程序（GUI + CLI）                    |
| `WindowsBatchScriptManager_api_server.py` | HTTP API + MCP 服务（GUI 可独立启停；勿用 restart-all 管 API 任务；浏览器访问 `/` 看接入说明） |
| `api_config.json`    | API 自动启动与调用配置（启动 API 时写入 call，不自动插入任务；可选） |
| `app_config.json`    | GUI 应用设置（如「启动后最小化到任务栏」，可选） |
| `WindowsBatchScriptManager_scripts.json` | 脚本任务列表（自动生成与保存） |
| `requirements.txt`   | 可选依赖 `psutil`；API 需另装 fastapi、uvicorn |
| `logs/`              | 脚本输出日志目录（自动创建）           |
| `linuxBatchScriptManager/` | Linux 平台实现（本仓库内；独立 Linux 项目见 **LinuxBatchScriptManager** 目录） |
| `macBatchScriptManager/`   | macOS 平台实现（本仓库内；独立 Mac 项目见 **MacBatchScriptManager** 目录） |

## 打包为 EXE（Windows）

推荐使用 `build_exe.spec` 打包（自动过滤 win32com runtime hook，避免在 Windows Server 等环境启动崩溃）：

```bash
python -m pip install -r requirements-build.txt
python -m PyInstaller build_exe.spec
```

运行 `build_exe.bat onefile` 可生成双文件发布包所用的单文件 EXE。直接运行 `build_exe.bat` 则生成目录版。构建输出位于 `dist/release-时间戳/`。

如使用 SmartPacker 等图形化打包工具，需添加排除模块参数：
```
--exclude-module win32com --exclude-module pythoncom --exclude-module pywintypes --exclude-module win32api --exclude-module win32gui --exclude-module win32con
```

> **注意**：`psutil` 安装时会拉入 `pywin32`，PyInstaller 会自动检测并添加 win32com runtime hook，在部分 Windows Server 上会因 DLL 加载失败而崩溃。排除这些模块不影响功能（程序本身不使用 win32com）。

## 提示

- **脚本启动**：
  - **批处理**：在独立 CMD 窗口运行
  - **Python**：默认在**独立控制台窗口**运行，`print` 与报错会显示在该窗口
  - **Node.js**：在独立控制台窗口运行
  - **PowerShell**：通过 `powershell.exe -ExecutionPolicy Bypass -File` 运行
  - **VBScript/JScript/WSF**：通过 `cscript.exe //NoLogo` 运行
  - **Shell**：通过 `bash` 运行（需安装 Git Bash 或 WSL）
  - **HTTP 请求**：启动时按所选方法（默认 GET，可选 POST）发送请求到指定 URL，可带自定义请求头；旧任务未填方法/请求头时仍按 GET、无请求头；状态栏显示响应状态码和响应时间；HTTP 类型自动禁用保活（curl 正常退出后无需重启）
  - **进程管理**：启动时通过进程名查找并启动程序（如 `notepad.exe`），停止时结束对应进程；进程不存在不影响添加任务
  - **直接命令**：通过 `cmd.exe /c` 执行输入的命令（如 `ping 8.8.8.8`、`ipconfig /all`），支持管道（`|`）和重定向（`>`）等；支持日志输出与定时任务
  - 若启动后很快退出，约 1.5 秒后状态栏会提示**运行时长、退出码**，便于排查
- **运行时长与退出码**：进程退出时（含「启动后很快退出」、定时刷新发现已停止）会捕获取消码和运行约 X 秒，并在状态栏显示；退出码 0 多为正常，非 0 多为报错
- **记录输出到 logs/**：编辑脚本时可勾选「启动时记录输出到 logs/」，stdout/stderr 会写入 `logs/名称_时间戳.log`，**启动后很快退出**时自动弹窗展示最近输出，或提示「输出已保存到 logs/xxx」
- **解释器设置**：
  - **Python**：留空=当前 `sys.executable`；可填 `py -3.11`、`py -3.10`、`D:\conda\envs\xx\python.exe` 等
  - **Node.js**：留空=`node`；可填 `node`、`node.exe` 或完整路径
  - **Shell**：留空=`bash`；可填 `bash`、`sh` 或完整路径（如 `C:\Program Files\Git\bin\bash.exe`）
- **保活**：勾选后，每约 4 秒检查一次；若进程已退出则自动重新启动（无法区分正常退出与崩溃）；**暂停刷新**时保活也会暂停；**崩溃循环检测**：1分钟内重启超过5次自动停止保活，避免无限崩溃
- **扫描运行中 · 全部加入**：会跳过「脚本路径已在管理器中」的项，避免重复；提示中会显示加入数、跳过数；支持识别所有脚本类型（批处理、Python、Node.js、PowerShell 等）
- **运行中接管**：若脚本已在列表中，且从管理器外启动（双击脚本、在 CMD 运行等），管理器在定时刷新或点「刷新状态」时会自动按路径接管，状态变为「运行中」并显示 PID；依赖 `psutil`；支持所有脚本类型
- **分组/标签**：编辑时填写「分组/标签」字段，可用于按项目、类型等分类；筛选时选择分组即可只显示该分组项
- **关键词搜索与定位**：在筛选行输入关键词后点「定位」或按回车，会在当前可见列表中按 ID、名称、分组、路径、工作目录匹配并选中、滚动到该项；「下一个」从当前选中项之后继续查找
- **IP地址显示**：
  - 筛选行右侧显示本地IP，点击可复制；第三行「停止软件外所有批处理」右侧显示外网IP，点击可复制
  - 本地 IP 与外网 IP 均在主循环启动后异步加载，不阻塞启动；外网 IP 会先判断是否联网，未联网则直接显示「无法获取」
  - 外网IP获取失败时显示「无法获取IP地址」
  - 筛选行内容较多时，右侧自动显示横向滚动条，可拖动查看所有内容
- **配置保存**：保存时先写临时文件再替换原文件，并自动备份上一版为 `.bak`；保存失败时状态栏会提示；可用「从上次备份恢复配置」回滚
- **启动后最小化 / 托盘**：菜单「设置」可勾选「启动后最小化到任务栏」或「关闭窗口时最小化到托盘」（写入 `app_config.json`）；命令行 `python main.py --minimized` 仅当次生效。托盘为 ctypes 实现（不引入 Pillow）；纯后台可改用 CLI/API
- **停止与状态**：对已停止的项点「停止」时，状态栏会提示「所选项已处于停止状态」；路径不存在的项在状态列显示「路径无效」；启动失败时状态栏给出具体原因，右键可查看完整诊断
- **导出/导入配置**：导出会保存所有配置（不含运行时状态如 PID）；导入时「合并」会跳过已存在的路径，「替换」会清空现有后全部导入
- **定时任务**：
  - 支持每天、每小时、每分钟、每周、每月、每N小时、每季度、每年、单次执行、工作日共十种类型
  - 支持启动、重启、停止三种行为
  - 定时检查频率为每 10 秒一次
  - 对于停止行为，时间到达后持续有效直到执行完成
  - 单次执行类型执行后自动禁用
  - 工具栏「定时总览」可查看下次执行时间
  - CLI 和 API 均支持完整的定时任务参数配置
- **执行历史记录**：
  - 自动记录每个脚本的每次执行（启动时间、停止时间、运行时长、退出码、状态）
  - 每个脚本最多保留最近 100 条历史记录
  - 历史记录保存在 `execution_history.json`
  - 支持查看统计信息、按日期筛选、导出 CSV
- **异常通知**：
  - 可配置通知条件：退出码非0、快速退出（默认<5秒，可配置阈值）
  - 支持 Webhook 通知：GET 或 POST 请求，失败时最多重试 2 次并退避
  - 通知配置保存在 `notification_config.json`
- **批量编辑**：
  - 支持批量修改分组、解释器
  - 支持批量启用/禁用定时任务、保活、日志输出
  - 只修改勾选的选项，留空字段不修改
- 端口与进程详情、资源监控需要 `psutil`；在部分环境下 `psutil.net_connections()` 可能需管理员权限才能看到全部连接
- **性能优化**：端口查询结果缓存30秒，避免每4秒刷新时重复调用 `psutil.net_connections()`；表格采用增量更新，只更新值变化的行；分组筛选选项仅在行数变化时重建
- **配置热更新**：通过 CLI 或 API 修改配置后，GUI 自动检测 `WindowsBatchScriptManager_scripts.json` 变化并重新加载，无需重启管理器
- **拖放添加**：将脚本文件拖入窗口即可添加为新任务；支持批量拖入；拖放始终新增任务，不会替换已有任务
- **HTTP / 本机 API**：
  - 方法可选 GET / POST，请求头每行一个（如 `X-API-Key: change-me-in-production`）；旧任务未填则仍按 GET、无请求头
  - 「填入本机API」按 URL 选方法：`/list`、`/status` 为 GET，`/start`、`/stop`、`/restart`、`/start-all`、`/stop-all` 为 POST
  - 「一键加载API调用」写入「本机API」分组上述 7 条，相同 URL+方法会更新而不会重复添加；**启动 API 本身不会插入这些任务**
  - 默认请求要带头；`--no-auth` 只让本次进程不校验头。脚本里 `DISABLE_AUTH = True` 时，「一键加载 / 填入本机API」才不写请求头。「打开工具目录」可找到 API 脚本 / exe
- **常见痛点**：
  - HTTP 任务只会 GET 时，本工具 `/start` 等 POST 接口没法当任务一键点
  - 局域网换机器每次手抄 IP 和 `X-API-Key`
  - GUI exe 勾了「以管理员身份运行」时，另一台机器调 `/list` 可能 WinError 740
  - 把 API 脚本混进任务列表后，「全部重启」会先杀掉接口，远程全断

## 维护模式与手工换包

手工替换 EXE 前，可在「设置 → 下次仅启动 WBSM」启用维护模式。下次打开时会跳过任务自启、启动时重启、定时、保活、任务串联，以及 API/MCP 和 SSH/SFTP 自启。现有进程继续运行。点「恢复自动化」后按原配置继续后续调度。

在 CMD 中运行 `wbsm.exe -m`，可让本次启动直接进入维护模式。

<details>
<summary>查看维护模式界面</summary>

![WBSM 标题显示维护模式，任务保留在列表中](screenshots/maintenance-zh-CN.png)

</details>

## 远程管理

### 首次授权

1. 目标机先启用 SSH，导入控制端的 SSH 公钥。若要在每次打开 WBSM 时启动 SSH，请勾选「更多设置 → 随 WBSM 启动」。这项设置不负责在 Windows 登录时启动 WBSM。
2. 在「远程运维 → 远程管理」确定范围。新装默认关闭。「中转与端口」中每行填一个目标，例如 `linux.example.com:22`。可切换的 SSH 入口端口另填，例如 `22, 5020`。两个列表留空时分别禁止远程调整。工作目录按路径和最高权限单独委托。保存范围不会修改 SSH 配置或文件权限。
3. 如需管理任务 API，可在该窗口生成本机 API Key，或沿用已配置的自定义 API Key。不会覆盖已配置的自定义密钥。运行中的 API 或已配置的网络监听需按原有 API 设置处理。公钥变更和请求升级可分别勾选。点「启用远程管理」，再单独复制管理密钥到控制端的密钥管理工具。
4. 在控制端准备 Python 3 和带 `ssh-keyscan` 的 OpenSSH 客户端，解压同一版本的 [wbsm-operations 插件](https://github.com/shellsec/wbsm/releases/latest)。下例在包含 `remote_cli.py` 的目录执行。将「复制 AI 接入信息」中的 JSON 放到剪贴板。内容可能带 Windows 账号密码，避免保存在项目、工单或日志中。

```powershell
# Windows PowerShell 5.1 传递中文路径时需要 UTF-8
$OutputEncoding = New-Object System.Text.UTF8Encoding
Get-Clipboard -Raw | python .\remote_cli.py office --enroll -
# 多地址或指定私钥时，改用这条登记命令
Get-Clipboard -Raw | python .\remote_cli.py office --enroll - --endpoint 192.0.2.10:22 --identity "$HOME\.ssh\id_ed25519"
python .\remote_cli.py office --verify
```

替换示例地址。登记时仅接受与可信接入信息吻合的主机公钥，执行 SSH 主机名检查和 SFTP `pwd`。成功后保存在控制端 `~/.wbsm/hosts`。每台机器使用不同别名。记录包含主机、端口、账号、主机公钥、实例标识及可选的私钥路径，不保存密码、私钥内容或管理密钥。已有的 OpenSSH 配置别名也可直接使用，需事先核对主机指纹。

### 日常管理

通过控制端的密钥管理工具设置 `WBSM_MANAGEMENT_KEY_OFFICE`。变量名后缀为大写别名，非字母数字替换为下划线。单机也可用 `WBSM_MANAGEMENT_KEY`。管理密钥与 API Key、SSH 密钥各自独立。切勿发到聊天里。PowerShell 示例中的 JSON 经标准输入传递，避免旧版 PowerShell 破坏引号。

```powershell
python .\remote_cli.py office --manage status
python .\remote_cli.py office --manage api.start
python .\remote_cli.py office --manage api.verify
python .\remote_cli.py office --manage browser.info
'{"enabled":true,"targets":["linux.example.com:22"]}' | python .\remote_cli.py office --manage ssh.forwarding --data -
python .\remote_cli.py office --manage history
```

以 `status.actions` 为准。按用户要求选择操作，不要把下面各项顺序执行。

| 需求 | 操作 | 参数与限制 |
|---|---|---|
| 状态和历史 | `status`、`history`、`operation` | 查询指定操作用 `--manage operation --request-id <32位编号>` |
| API | `api.verify`、`api.start`、`api.restart`、`api.stop`、`api.sync` | 仅管理本实例。启动仅监听本机，需要可用的 Python、API 依赖和自定义 API Key。同步只更新识别出的内置版本，自定义脚本保留 |
| SSH 服务 | `ssh.start`、`ssh.restart`、`ssh.startup`、`ssh.port` | 启动偏好传 `{"enabled":true}`，改端口传 `{"previousPort":22,"port":5020}`。没有远程停止 SSH 的操作 |
| 中转 | `ssh.forwarding` | `{"enabled":true}` 使用管理范围中的全部目标，附 `targets` 可只启用子集。关闭用 `{"enabled":false}`。只允许具体目标，仍受系统规则限制 |
| 日志和公钥 | `ssh.logs`、`ssh.audit`、`ssh.keys`、`ssh.key.add`、`ssh.key.revoke` | 审计传 `enabled` 布尔值。添加传 `publicKey` 一行公钥，撤销传 `fingerprint`。先测试替代密钥，禁止远程撤销最后一把公钥 |
| 目录 | `directories.list`、`directory.grant`、`directory.revoke` | 例如 `{"path":"D:\\Apps","permission":"modify"}`。只读用 `read`，撤销仅传 `path`。只接受已登记的原目录，不能扩大范围、改整盘或移除外部规则 |
| 浏览器 | `browser.info`、`browser.install`、`browser.verify`、`browser.stop`、`browser.start` | 安装或修复时复用合格组件，用运维账号验收。停止只暂停新截图 |
| Cua | `desktop.info`、`desktop.install`、`desktop.start`、`desktop.verify`、`desktop.stop` | 对已授权且等待接入的应用，可把 `python remote_cli.py office --desktop` 用作 MCP stdio 命令。它不能自行授予桌面权限 |
| WBSM 升级 | `program.check`、`program.update` | 提交官方最新版请求，升级后重新检查版本。排队成功不代表升级完成 |

公钥、目录、日志列表返回 `nextOffset` 时，用 `{"offset":32}` 这样的参数读取后续内容。可加 `--no-wait` 先返回操作编号。网络中断时查询原编号，避免重复变更。同一编号与相同参数会复用回执。接受新操作时清理已结束 90 天以上的记录，界面和 `history` 读取最近 50 项，详细结果仅在当前进程中保留最近 64 项。重启后若显示 `interrupted`，先检查实际状态。

### Computer Use

从 v1.3.111 起，「远程运维 → Computer Use · AI 桌面操作」中的「启用 Computer Use」是应用只读截图的总开关。WBSM 会记住开关状态，已有普通应用授权继续有效。保存后可以关闭设置窗口。下次取图或重启 WBSM 后，无需重新勾选或启动「临时控制」。

| 需要做什么 | 操作步骤 |
| --- | --- |
| 首次配置 | 启用 SSH 和本机 API 鉴权，勾选「启用 Computer Use」。尚无已保存授权时，WBSM 按需安装并校验 Cua 驱动，打开「远程管理 → 应用截图」。 |
| 选择窗口 | 勾选「启用应用截图」，至少添加一个目标窗口并保存后，开关才生效。取消则不保存本次配置。以后点「权限设置」即可修改。 |
| 按需取图 | 在「远程运维」主界面点「复制 AI 接入信息」，只交给可信控制端。驱动安装状态与授权状态分开显示。取图前在控制端用 `--app-snapshots` 确认目标窗口为 `ready`。 |
| 关闭或重新开启 | 取消勾选「启用 Computer Use」即可停用应用截图。应用名单和各自的暂停状态会保留，重新勾选后沿用普通应用的原授权。管理员窗口共享会结束，须在本机重新选窗。 |

总开关不影响 SSH 或 WBSM 主窗口的独立截图授权，也不授予键鼠权限。需要点击或输入时，打开「更多设置 → Computer Use · 高级设置」，点「临时控制」。这里也可选择「仅查看」、逐次确认或维护驱动。

**普通应用授权一次，按需截图**

1. 在目标机勾选「启用 Computer Use」。首次配置会打开「应用截图」，后续可点「权限设置」进入。确认已勾选「启用应用截图」。在「添加应用」中选好普通应用，点「添加选中」，也可用「添加全部」加入当前可用的普通窗口。核对名单后点「保存范围」，首次启用管理时点「启用远程管理」。
2. 关闭「远程管理」和「远程运维」后，保持 WBSM、API 和应用运行，桌面已登录、解锁，目标窗口可见且未最小化。授权在重启后保留。程序路径、文件内容、窗口类、标题和 SSH 公钥授权必须与保存时一致。新增授权可按不同标题区分同一应用的多个窗口，例如两个不同文件名的记事本窗口。标题相同、无法区分时不取图。已有的单窗口授权范围保持不变。
3. 在控制端使用已登记的 SSH 别名和 `WBSM_API_KEY`，运行 `python remote_cli.py office --app-snapshots`。找到状态为 `ready` 的授权编号，再运行 `python remote_cli.py office --app-screenshot <授权编号> app.png`，使用新文件名。本机显示 4 秒取消提示，无需逐次点击确认。图片只写入控制端，操作记录不保存图片。
4. 已授权列表也可全选，批量暂停、恢复或撤销后保存。远程可用 `--pause-app-screenshot <授权编号>` 和 `--resume-app-screenshot <授权编号>` 管理 API 暂停。本机暂停只能在本机恢复。撤销后需重新添加。

**可选的管理员窗口截图**

此功能需要 x64 打包版和支持核验所选窗口的 Windows。应用和 WBSM 须使用同一 Windows 账号和桌面会话。

1. 桌面所有者在目标机的「添加应用」中只选一个管理员窗口。从 v1.3.112 起，此时会显示「**WBSM 退出后保留此窗口共享**」，默认不勾选。
2. 如需正常退出后重连，先勾选该项。点「系统选窗」并确认，再点共享提示窗里的「系统选窗」。在 Windows 选择器中手动选中**同一个窗口**，然后点「保存范围」。

请保持同一桌面解锁、原窗口可见且标题不变、`WBSM.WindowShare.exe` 的共享提示窗可见。重连时会核对 Windows 用户、SSH 账号及公钥登记、应用、共享组件和未暂停的授权。共享仅限只读截图，不支持键鼠控制或无人值守取图。共享进程不会注册服务、自动选窗、截取整屏或提升权限。WBSM 退出期间不能取图。

- **已勾选**　正常退出后重新打开同一 WBSM 实例，或使用内置重启、升级功能，都可重连仍在共享的原窗口。重新打开应用产生的新窗口须重新选择。
- **未勾选或沿用旧授权**　正常退出即结束共享。只有内置重启或升级可在 120 秒内重连。升级不会自动开启保留选项。从 v1.3.109 升级后须重新选窗并保存。
- **结束共享**　点「停止共享」、撤销授权、关闭应用截图或远程管理、重新选窗、关闭原窗口或提示窗、锁屏、断开 Windows 桌面会话、注销、关机或重启电脑都会结束共享。共享结束或重连超时后，须在本机重新选窗并保存。
- **再次取图**　等 WBSM 图形界面和已鉴权的本机 API 恢复后，使用**自定义 API 主密钥**（`WBSM_API_KEY`）取图。每次仍核验已登记的 SSH 账号、公钥授权版本和原窗口，并在目标机显示 4 秒取消提示。公开默认密钥不可用于系统选窗。普通应用的密钥要求不变。

看到 `picker-ended` 时，请桌面所有者在本机重新选窗并保存。`picker-unavailable` 表示系统选窗不可用，`picker-no-frame` 表示 Windows 未返回可用画面。锁屏、窗口受保护或本机取消时不返回图片，也不会改截整个桌面。

每个实例最多保存 32 条授权。该 SSH 账号下的已授权公钥共享权限。即使标题不变，窗口内容也可能变化，请仅选择不含敏感信息的固定窗口。浏览器、终端和登录窗口等不适用。此功能只读，与 WBSM 主窗口及临时控制授权独立。

两种截图都使用上述命令和已登记的 SSH 账号。控制端通过 SSH 取得绑定操作和授权编号的一次性凭证，调用目标机回环 API 的 `POST /remote-access/desktop/apps` 和 `POST /remote-access/desktop/apps/{grant}/{screenshot|pause|resume}`。列表只返回已授权条目。API 不能自行授权或选择新窗口。

**在控制端申请和审批普通应用**

以 Sublime Text 为例。目标机先启用远程管理、SSH 和已鉴权的本机 API。两端均使用本版 `wbsm-operations` 包。申请人使用已登记的运维账号别名 `office`，审批人使用运行 WBSM 的 Windows 桌面所有者的独立 SSH 别名 `owner`。两者须指向同一台已核验的主机和实例。审批人的 Windows 账号必须已有独立的 SSH 登录权限，不能和运维账号共用 Windows 身份。没有该登录时只能使用原有本机授权。升级不创建账号、不导入公钥、不放宽 SSH 访问策略。

1. 申请人在控制端运行 `python remote_cli.py office --request-app-snapshot sublime_text.exe`。客户端对本机回环接口 `POST /remote-access/desktop/apps/requests` 提交程序文件名和一次性 SSH 凭证。`202 pending` 表示已受理，尚无截图权限。申请不返回窗口标题或画面，10 分钟后或管理通道重启时过期。
2. 桌面所有者可在控制端运行 `python approve_app.py owner <申请编号> --instance <已核验的实例号> --via-api`。使用独立的所有者 SSH 登录和自定义主密钥 `WBSM_API_KEY`。核对主机、申请账号、窗口标题及程序 SHA-256 后，在自己的终端确认。工具通过目标机回环接口 `POST /remote-access/desktop/apps/requests/{id}/approve` 提交。所有者凭证限该次审阅，30 秒内有效，仅可使用一次。自定义端口可加 `--api-port`。省略 `--via-api` 可沿用所有者 SSH 审批，拒绝申请时使用 `--deny`。运维账号、API 密钥或管理密钥均不能单独批准。
3. 批准后运行 `python remote_cli.py office --app-screenshot sublime_text.exe sublime.png`。普通应用授权重启后仍有效，每次取图仍有本机取消提示。若提示 `elevated`，请先保存工作，再以普通权限打开应用。若需保留管理员权限，只能由桌面所有者在目标机使用「系统选窗」。
4. 所有者可用 `python approve_app.py owner --revoke <授权编号> --instance <已核验的实例号>` 撤销控制端批准的授权。本机授权仍在原界面管理。操作记录不保存窗口标题、审批挑战值或图片。

仅使用可信来源核对实例号。若旧别名未登记实例，申请时可显式传入 `--instance`，不会改写别名。日常截图请使用包含实例号的最新接入信息登记别名。

**没有可选应用时**，看「状态 / 处理建议」。最小化的普通窗口可以先添加，还原后再截图。批量添加会跳过灰色项，某个窗口临时关闭不影响其余有效项。iOA 等安全客户端和登录窗口不支持远程截图，提升 WBSM 权限也无法添加。灰色项只在本机显示。WBSM 主窗口在「管理范围」中授权。

**临时查看一个应用**。在目标机打开有标题的普通权限窗口，取消最小化。先关闭敏感窗口，在「更多设置 → Computer Use · 高级设置」中勾选「仅查看」，再点「临时查看」。AI 在本次授权的应用中用 `find_app` 查找目标，调用 `request_app` 选择 `view`，再用 `computer({})` 取图。共享期间可以重新连接同一个应用。

如果提示「未共享 · 无可用窗口」，本次没有创建连接，也不会打开测试窗口。仅有托盘图标、窗口被隐藏或已经提权时，先检查应用状态和运行账号。通过远程管理的 `desktop.info` 可查看 `applicationCounts` 中的数量。临时共享的候选程序名只在本机显示。已授权截图的接入信息包含程序名和授权编号，不包含标题。

**截 WBSM 自己的主窗口**。首次在目标机「远程运维 → 远程管理 → 管理范围」勾选「允许 SSH 账号通过 API 截取本实例主窗口（仅查看）」，点「启用远程管理」或「保存范围」。只需授权一次，该账号的所有 SSH 登录均可查看本实例主窗口。取消勾选并保存即撤销。撤销或公钥变更后，须在目标机重新授权，升级或远程恢复命令都不会重新授权。

**保存后怎么关窗口？** 点「关闭窗口」或右上角 ×，再关闭「远程运维」，保留 WBSM 主窗口可见。已保存的授权和密钥继续有效。只有要停用本实例的远程管理、撤销主窗口截图授权并作废管理密钥时，才点「停用管理并作废密钥」。SSH/SFTP 继续运行。

**开发机诊断与取图**。用当前实例的接入信息登记 SSH 别名（示例为 `office`），在开发机设置 `WBSM_API_KEY` 或 `WBSM_API_KEY_OFFICE`。目标机需启动已鉴权的 API。已确认的默认主密钥可用于 SSH 回环调用，无需独立管理密钥。

1. `python remote_cli.py office --desktop-health` 经 SSH 调用目标机回环接口 `GET /remote-access/desktop/readiness`。即使管理通道未启动也能诊断，不授权、不截图。仅有 `desktopHealth.instance` 的接入信息可用于诊断。
2. `python remote_cli.py office --cua-status` 用已授权的 SSH 账号检查窗口条件，不验证 API。取图前请确认别名已登记 `remoteManagement.instance`，Cua 已安装，桌面解锁，主窗口可见，WBSM 弹窗已关闭。
3. `mainWindow: ready` 后运行 `python remote_cli.py office --wbsm-screenshot main.png`，使用新文件名。自定义 API 端口时，第 1、3 步加 `--api-port 端口号`。收到并核对 PNG 后再确认成功。

**暂停或恢复 SSH 截图（v1.3.97）**。暂停状态在 WBSM 重启后仍保留。两项操作只影响已有的 SSH 主窗口截图授权，其他应用共享、键鼠操作和管理密钥权限均不变。自定义 API 端口时也要加 `--api-port 端口号`。

| 开发机命令 | 目标机回环接口 |
|---|---|
| `python remote_cli.py office --pause-wbsm-screenshot` | `POST /remote-access/desktop/wbsm/pause` |
| `python remote_cli.py office --resume-wbsm-screenshot` | `POST /remote-access/desktop/wbsm/resume` |

两个接口只接受目标机上的回环直连请求。控制端自动提交 API 主密钥和已授权 SSH 账号为本次操作取得的一次性凭证。暂停、恢复和截图的凭证不能互用，管理密钥也不能代替凭证。

**暂停和恢复的返回值**。请求无需参数或请求体。响应包含 `operationId`、`state`（`paused` 或 `enabled`）和 `changed`。断线后先用 `--desktop-health` 核对状态。收到 409 时等待当前操作完成。

**查看诊断结果**。先用 `--desktop-health` 检查管理通道和授权，再用 `--cua-status` 确认窗口状态。

| 返回状态 | 下一步 |
|---|---|
| `gui: not-reporting` | 核对 WBSM 和 API 是否在同一安装目录、同一 Windows 用户及登录会话运行。 |
| `listenerState: off` 或 `windowGrant: not-configured` | 远程管理未启用或未配置。请在目标机核对并保存授权。 |
| `windowGrant: paused` 或 `mainWindow: paused` | SSH 截图已暂停。仅在需要恢复时执行恢复命令，再检查窗口状态。 |
| `listenerState: retrying` 或 `failed` | 恢复中请等待，勿重复提交。失败时查看 `listenerReason` 和目标机「远程管理」提示。 |
| `windowGrant: not-granted` 或 `keys-changed` | 由管理员核对 SSH 账号和公钥，再明确授权并保存。 |
| `windowGrant: saved` | 已保存授权，继续检查窗口状态。 |
| `applicationShare: off` | 临时共享已关闭。主窗口授权和已保存的应用授权仍独立有效。 |

控制端通过 SSH 获取一次性凭证，调用 `POST /remote-access/desktop/wbsm/screenshot`。64 位 Windows Build 18362–19040 使用主窗口自身绘制，较新系统优先使用 Cua，仅在驱动通信故障时尝试 Windows Graphics Capture。锁屏、弹窗或拒绝授权时停止。目标机不保存图片。PNG 可能包含任务、地址和日志。原有管理密钥授权仍可单独使用。

**截图接口与排障**。SSH 方式的三项操作均由控制端自动提交 `X-API-Key` 和一次性 `X-WBSM-SSH-Window`，凭证须在 30 秒内提交。只有截图接口另支持已授权的管理密钥方式，使用 `X-API-Key` 和 `X-WBSM-Management-Key`。两种方式分别对应 `desktop.sshWindowGranted` 和 `desktop.wbsmWindowGranted`。成功响应包含 `X-WBSM-Capture-Target: wbsm-main-window` 和 `X-WBSM-Operation-Id`。接口不接受 PID、应用名或窗口编号。403 时核对账号、授权、审批策略和实例。409 时检查桌面、最小化状态、其他对话框及 Cua 是否可用。管理历史只记操作元数据。调用 `desktop.info` 可了解 `eligible`、`minimized`、`untitled`、`hidden`、`excluded`、`restricted` 和当前会话的 `availableInGrant`。各字段可能分别按窗口或进程统计，不宜相加。自检请单独使用 `POST /remote-access/desktop/test`，测试窗口取图后自动关闭。


**在开发机接入临时会话**

1. 在已解锁的目标桌面上打开普通权限应用。在「远程运维」选好 SSH 地址和端口。打开「更多设置 → Computer Use · 高级设置」。要点击或输入，点「临时控制」。只做巡检，先勾选「仅查看」，再点「临时查看」。如需逐个核对应用，可改用「启用桌面操作（逐次确认）」。保持「远程运维」窗口打开。
2. 在开发机运行复制的命令，或在已登记的别名下调用 `python remote_cli.py office --manage desktop.info`。只有 `remote=waiting` 时才能用 `--desktop` 接入。看到 `connected` 时继续使用已有客户端。
3. `permission=discover` 时用 `find_app` 按名称查找并用 `request_app` 绑定一个应用。查看用 `view`。确需操作且 `controlAllowed=true` 时才申请 `interact`。以批准结果为准，绑定后仅剩 `computer` 工具。
4. 先发 `computer({})` 获取当前窗口。操作超时、弹窗或客户端重连后，用同一命令重新观察并确认结果。切勿自动重放点击或输入。若返回 `permission-denied`，请用同一用户以普通权限打开 WBSM 和目标应用。若返回 `keys-changed`，请核对公钥后重新授权。

结束时在目标机点「停止控制」，或在开发机用 `python remote_cli.py office --manage desktop.stop` 撤销本次共享。关闭「远程运维」、锁屏或退出已绑定的应用也会结束临时授权。停止控制不会撤销普通应用的截图授权或关闭 SSH。更新驱动前先停止共享，再用 `desktop.install` 和 `desktop.verify`。

### 接入 API 和 MCP

管理接口需要同时发送 `X-API-Key` 和 `X-WBSM-Management-Key`。自定义主密钥支持本机回环地址或受信任的 HTTPS 入口。已确认的公开默认密钥仅限目标机回环地址，可通过已授权的 SSH 登录后在目标机调用。无需另外开启转发。API 无鉴权或使用其他角色的独立 Key 时不能使用管理接口。

**仅检查升级与截图**。主密钥可单独提交 `POST /program/update`，用返回的 `status_url` 确认完成。安装 Cua 并启用远程接入后，登录的桌面保持解锁时，可调用 `POST /remote-access/desktop/test` 或 MCP `test_cua_capture`，验证测试窗口的 PNG。默认密钥仍需在本机确认过，且仅限回环访问。操作业务应用需另行授权。

| 调用方式 | 作用 |
|---|---|
| `GET /remote-access/status` | 管理范围、可用操作、组件状态和快捷 POST 路径 `postPaths` |
| `POST /remote-access/operations` | 例如 `{"action":"browser.info","args":{}}`，可附小写 32 位十六进制 `id`。HTTP 202 表示处理中 |
| `GET /remote-access/operations/{id}` | 查询结果，HTTP 202 时按 `Location` 继续查询 |
| MCP `manage_remote_access` | 参数与 POST 相同。查询用 `{"action":"operation","args":{"id":"操作编号"}}`。密钥放在客户端请求头 |

#### 接口调用示例

以下示例使用控制端已建立的回环隧道。也可以把 `$base` 设为管理员提供的 HTTPS 地址。使用受保护的凭据配置注入环境变量，先核对实例、主机和账号。

```powershell
$base = 'http://127.0.0.1:8765'
$headers = @{
    'X-API-Key' = $env:WBSM_API_KEY
    'X-WBSM-Management-Key' = $env:WBSM_MANAGEMENT_KEY
}
$state = Invoke-RestMethod "$base/remote-access/status" -Headers $headers
$state | Select-Object instance,host,account,desktop,sshService,ports,postPaths
```

在目标桌面保持解锁、普通应用已打开时，选「更多设置 → Computer Use · 高级设置 → 允许 API 启动本次控制」。如果只需临时查看，先勾选「仅查看」。`desktop.state` 显示 `armed` 后，可以从控制端执行以下命令。驱动缺失时自动安装并验收。主动连接已登记的 `python remote_cli.py office --desktop` 也能启动本次授权。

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

- 驱动准备可用 `desktop.install`。无桌面授权时只安装和验收，已有待启动授权时自动启用。仅检查用 `desktop.verify`。通过 `desktop.info` 查看就绪状态，`waiting` 表示可以使用 SSH 接入。状态为 `starting` 时继续查询，`startup-failed` 时查看 `startupDiagnostics`。管理接口不直接传输桌面图像。
- 停止本次共享用 `desktop.stop`。安装或预检期间也可以撤销。已经开始的组件下载可能继续，但不会再启动已撤销的桌面。关闭远程运维窗口、锁屏和撤销或重置管理密钥均会结束本次 API 桌面授权。
- 浏览器对应 `browser.install`、`browser.verify`、`browser.info`、`browser.start` 和 `browser.stop`。开启截图后由 SSH 账号运行已有的 Playwright 脚本。
- 确认需要重启 OpenSSH 后，把 `$action` 设为 `ssh.restart`。如服务停止，且有可用的独立管理入口，使用 `ssh.start`。重启前确认有恢复通道。返回的 `verified` 只证明本机 sshd 进程监听了已登记端口，外部登录仍需从控制端验证。
- 保存命令输出的查询地址。中断或超时后，在恢复连接时执行 `Invoke-RestMethod $url -Headers $headers`。不要为同一次重启生成新编号。状态为 `succeeded` 且业务验收通过后才算完成。

使用 SSH 管理通道停止、重启或同步 API。切换 SSH 端口前先确认新入口的网络路径和公网映射，保留备用连接方式。使用内置别名改端口时请等待完成，避免使用 `--no-wait`。控制端在新端口重新核对主机指纹、SSH 和 SFTP，成功才更新别名。若只收到操作编号或新入口验证失败，原别名保持不变。确认实际端口后，使用可信的最新接入信息重新执行 `--enroll`。SSH 已停止且 API 也不可达时，需要独立恢复入口。

**权限和生命周期**。操作在当前 WBSM 权限内执行，不触发远程 UAC。管理 SSH、ACL、浏览器账号验收等需要管理员模式。仅获 SSH 登录不会得到管理权限。维护模式和强制审批策略会限制直接变更。管理密钥由当前 Windows 用户通过 DPAPI 保护，按 WBSM 目录隔离。可在「远程管理」重置密钥或选择「停用管理并作废密钥」，已开始的操作可能继续完成。退出 WBSM 后管理暂停，使用同一账号从原目录重新启动后恢复。SSH 服务与管理通道各自独立。

**桌面控制**。直接授权模式可在客户端掉线后用原命令重连同一应用，一次一个客户端，无固定时限。重连后先重新观察窗口。锁屏、断开 Windows 桌面会话、关闭远程运维、退出应用或点停止都结束本次授权。逐次确认模式在客户端断开时结束。

## 远程运维进阶

SSH 和 SFTP 默认共用 TCP 22 端口。OpenSSH 运行时，可在「远程运维 → 更多设置 → 修改端口」修改。WBSM 会重启服务并验证新端口监听，失败时回滚。「复制 AI 接入信息」会带上生效的端口。当前窗口生成或修改过密码时，也会一并复制密码，请按凭据处理剪贴板内容。没有可复制的密码时，「更多设置 → 复制密码」会提示先设置或随机生成。窗口同时显示内置 OpenSSH 离线包版本，并提供「加速下载」和「官方下载」入口。

首次启用和修改端口后，「复制 AI 接入信息」使用同一套字段和顺序，并保留完整的 `aiInstructions` 提示词。修改端口会同步更新 SSH 和 SFTP 命令。

Windows 网卡上的公网 IPv4 会列在 `publicAddresses`，并用于生成 SSH/SFTP 命令。能否从外网连接取决于网络配置。

WBSM 主界面检测到外网 IP 时，复制信息会带上 `outboundPublicIp`。它是公网出口地址，外网接入地址和端口仍需确认。提示词也说明了如何输出开发机的 `.pub` 公钥并导入 WBSM。

「授权目录」窗口会列出已授权的路径和权限。选中一条并点击「撤销选中」，即可取消 WBSM 授予的这项权限。复制 AI 接入信息时，`directories` 会同步更新。

在「远程运维 → 管理公钥」可查看公钥备注和指纹、导入公钥，或单独撤销选中公钥的新登录权限。已建立的连接继续运行。

「授权目录」可以补足兼容的现有 Windows 权限规则，包括磁盘根目录。撤销时，如规则仍与 WBSM 应用后的状态相符，会恢复原有权限。

授权目录兼容旧版记录格式。JSON 解析出错时，提示会标明具体记录或请求。

「授权目录」显示 WBSM 历史授权以及固定磁盘根目录上直接授予当前远程账号的规则。外部规则会单独标明，可在 Windows 安全属性管理。

「管理公钥」支持复制公钥，或连同 AI 使用提示一起复制。历史授权记录读取失败时，「授权目录」仍会列出可读取的盘根权限规则。

「授权目录」支持确认后撤销全部 WBSM 授权，外部权限规则保留。「管理公钥」支持确认后撤销列表里所有公钥的新登录权限。

「复制 AI 接入信息」可附上当前授权公钥的指纹和备注，供开发机匹配密钥。Windows 可能提示管理员授权。「授权目录」显示当前账号，支持确认后移除选中的外部盘根规则。

### 换开发机或密钥失效

如果日志显示 `Server accepts key`，但客户端未完成签名，先在开发机本地解锁私钥，或加载到当前 SSH 客户端可用的代理。如果新环境无法使用已有授权密钥，就导入它的 `.pub` 公钥一次。新密钥验证通过后，再撤销停用的旧公钥。

在「授权目录 → 新增授权」可把多个文件夹或盘符加入列表，统一选择权限后一次应用，结果按路径显示。

在目录选择窗口可用 Ctrl 多选同层文件夹，或用 Shift、鼠标拖选连续项。取消后保留草稿，直到关闭整个远程运维窗口。

### 浏览器数据与验收

组件使用固定 SHA-256 校验。安装验收只启动本机空白页，Windows 可能提示提升权限。卸载浏览器环境会保留远程账号的 WBSM-Browser-Profiles 和 WBSM-Screenshots。「更多设置 → 停止新截图」会暂停新请求，已运行的截图可以完成。要恢复截图，回到首页点「继续接入」。
