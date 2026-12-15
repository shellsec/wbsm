# WBSM 接入插件

在源码目录运行 `python build_ai_plugin.py dist/wbsm-operations`。插件默认连接同机 `http://127.0.0.1:8765/mcp`。如使用私网 HTTPS 入口，可用 `--mcp-url` 指定地址。先在目标 WBSM 实例启用 API/MCP，确认控制端能访问所选入口。

## Codex CLI

```powershell
codex plugin marketplace add ./dist/wbsm-operations
codex plugin add wbsm-operations@wbsm-local
codex plugin list --marketplace wbsm-local
```

新建会话以加载 Skill。便携插件清单只提供服务器地址。使用带 API Key 的实例时，在客户端配置该 MCP 服务器的 `X-API-Key`，密钥应来自客户端环境变量或凭据存储。[Codex 插件打包与本地目录](https://developers.openai.com/plugins/build/plugins)

Codex CLI 可在客户端 `config.toml` 加入以下配置。启动 Codex 的进程需要能读取 `WBSM_API_KEY`。按实际地址修改 `url`。

```toml
[mcp_servers.wbsm]
url = "http://127.0.0.1:8765/mcp"
env_http_headers = { "X-API-Key" = "WBSM_API_KEY" }
```

## Claude Code

使用 `claude --plugin-dir ./dist/wbsm-operations` 加载本地插件。Claude 专用配置从进程环境变量 `WBSM_API_KEY` 读取 `X-API-Key`。保持密钥在客户端，避免写入分发包或聊天。

## 验证

先调用 `get_host_diagnostics` 核对实例，再读取 `script_status` 或已知执行编号的 `get_task_run`。浏览器操作使用同包的 `wbsm-browser`，并使用目标 WBSM 导出的浏览器连接信息。走 SSH/Tailscale 时，仍须核对目标主机指纹。

由审批启动的任务可从 `WBSM_RUN_ID` 读取运行编号，并向 `WBSM_ARTIFACT_DIR` 写入该次运行的报告。浏览器脚本收到这两个变量时，会把截图写入同一运行目录。任务结束后，`get_task_run` 返回产物名称和大小。产物文件需在目标机读取，或使用具有该目录访问权限的 SFTP 账号取回。普通 SSH 浏览器会话仍使用账号下的 `WBSM-Screenshots`。
