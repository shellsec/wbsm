# API / MCP 本地性能对比 · Local benchmark

在同一台 Windows 开发机上，分别从两版发布 EXE 提取内置 API 脚本。每次使用独立临时目录、一个实例、相同的 20 个未运行的模拟任务和同样的请求顺序。用 ASGI 调用真实路由及对应版本的 EXE，无外部网络耗时。每个版本各跑一轮，数值单位为毫秒。结果仅反映此次环境。

| 场景 / Measurement (ms) | v1.3.69 | v1.3.70 |
|---|---:|---:|
| 健康检查 / Warm health, median of 6 | 1.75 | 0.75 |
| 首次查询 / Cold list | 1766.3 | 1626.8 |
| 紧接着的 7 次查询 / Repeated list, median | 187.8 | 1.9 |
| 单任务 / `GET /status?id=3`, median of 3 | 2290.6 (20 tasks) | 2.0 (ID 3) |
| 5 个并发列表查询全部完成 / Slowest of 5 concurrent reads | 3074.6 | 170.4 |
| MCP 冷启动时事件循环额外等待 / Event loop lag during cold MCP | 1546.1 | 1.7 |
| MCP 冷启动本身 / Cold MCP list | 1597.1 | 1698.2 |

连续列表和单项查询命中新版 400 毫秒缓存。并发测试在预热后等待 600 毫秒，使缓存过期但保留只读进程。旧版 `id` 参数被忽略，所以单任务一行也体现了返回范围修复。MCP 测试先关闭读取进程，再同时调用 `list_scripts` 并安排一个 50 毫秒的定时回调，记录回调额外延迟。冷启动仍包含 EXE 解包和进程扫描。

The repeated reads hit the new 400 ms snapshot. The concurrent burst started after 600 ms with a warm process but no valid snapshot. The old status endpoint ignored `id` and returned all 20 tasks. Loop lag measures the lateness of a 50 ms callback during a cold MCP request. The request itself still pays the cold-start cost. These are local observations from one run per version, excluding network time.

## 复测 / Reproduce

在 Windows 上使用已安装项目构建依赖、FastAPI 和 Uvicorn 的 Python 环境。从仓库根目录运行以下命令，仅使用可信的官方 EXE。脚本在临时实例中导入并执行相应的内置 API。

```powershell
python tests/benchmark_api.py dist/release-1.3.69/wbsm.exe
python tests/benchmark_api.py dist/release-1.3.70/wbsm.exe
python tests/smoke_packaged_api.py dist/release-1.3.70/wbsm.exe
```

最后一条另用 127.0.0.1 临时端口验证真实 HTTP、MCP、鉴权、添加未启动任务后查询、异步查询与性能日志。测试不操作生产实例。
