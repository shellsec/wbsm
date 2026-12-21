# 一键垃圾清理范围 / One-click cleanup coverage

对照 [WindowsCleaner v6.6.4 的 QUICK_CLEAN_OPTIONS](https://github.com/darkmatter2048/WindowsCleaner/blob/v6.6.4/src-tauri/src/clean.rs)。下表说明 WBSM 手动和新定时任务的默认行为。已有计划可能设置了更长的保留期。清理是永久性的，磁盘可用空间变化受其他程序同时读写影响。

| 原版项目 / Reference | WBSM 默认处理 / Default behavior |
| --- | --- |
| Prefetch | 仅匹配 30 天以上、有程序名和哈希的预读取文件，跳过运行中的程序 |
| UserTemp | 用户 Temp、TEMP 和 TMP 下的已识别临时文件，通常至少保留 2 天，其他匹配项至少 7 天 |
| WindowsTemp | Windows 临时目录按临时文件规则处理，服务临时目录仅处理 30 天以上的匹配文件 |
| SystemLogs | 限定 30 天以上的 CBS、DISM 旧归档，保留当前系统日志和事件记录 |
| SoftwareDistribution | 更新下载目录中 30 天以上的指定缓存类型，服务运行、状态未知或更新待重启时跳过 |
| BrowserCache | 关闭的 Chrome、Edge 等浏览器可重建缓存，含多配置目录，保留账号和配置 |
| TempFilesC | 固定盘中识别临时目录和自动生成的文件名，额外识别的文件至少 14 天，不按扩展名删除全盘任意文件 |
| RestorePoints | 保留系统还原点 / Preserved |
| Hibernation | 有管理员权限且存在休眠文件时关闭系统盘休眠，影响混合睡眠和快速启动 |
| DeliveryOptimization | 至少 30 天，仅符合文件和服务状态要求的缓存 |
| Thumbnails | 已关闭资源管理器时匹配 thumbcache_*.db，跳过占用文件 |
| Defender | 保留保护历史 / Preserved |
| InetCache | 已识别的 IE 和低完整性缓存目录，至少 14 天 |
| WerReports | 已归档报告至少 30 天，临时报告文件至少 14 天，保留待提交队列 |
| ShaderCache | DirectX、AMD、NVIDIA、Intel 等已知缓存，依据具体位置应用保留期 |
| NvidiaDebugLogs | 用户、本机程序数据和安装目录下的 NVIDIA debug.log，至少 30 天 |
| WpsBackups | Kingsoft 数据目录内的 .bak、.wbk 及 backup 子目录文件，永久删除满 30 天的备份，WPS 运行时跳过 |
| Winapp2 | 从 v251109 提取 361 条目录模式，仅处理可识别的缓存文件，不执行注册表或命令规则 |

同盘互斥，受保护的任务目录、检测到的相关运行程序、文件占用、链接或文件身份变化都会限制清理。初次扫描超时或超过候选文件上限时不启动删除。手动及定时上限为 20 万，远程预览上限为 5 万。运行中取消只停止后续操作。API/MCP 的远程清理需在本机审批。

Manual and scheduled runs share the same rules. WBSM preserves restore points and Defender history, restricts system logs and volume-wide matches, applies retention periods and uses only a subset of Winapp2. Cleanup permanently removes qualifying WPS backups. Elevated system-drive runs can disable hibernation, Fast Startup and hybrid sleep. Cancelling stops further work and cannot restore deleted files.
