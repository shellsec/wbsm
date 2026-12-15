# WBSM 运维与协作 / Operations

## 权限和数据

- API 鉴权必须开启，并设置非默认主密钥。主密钥保留原有操作能力。独立 Key 只保存随机令牌的摘要，使用记录关联密钥身份。没有自助创建或扩权接口。修改授权时创建替代 Key，切换客户端后撤销旧 Key。
- 只读角色可看环境、范围内的桌面运行记录、自己的审批记录和交接。申请角色还可提交指定任务的启停、重启申请以及发出和处理交接。升级角色可提交程序升级。任务 ID 留空表示所有桌面任务，仅申请角色必须指定范围。交接对象请选可处理交接的申请角色。主密钥与独立密钥不用混用。
- 所有节点分别控制实际权限、审批和服务可用性。远程变更须审批策略开启时，程序升级请求可能被拒绝，需在目标机操作。密钥撤销不会停止在途任务或清除旧审批。SSH/SFTP 继续使用系统账号和目录 ACL。
- 同目录的 `operations-store.sqlite3` 保存配置版本、交接、凭据摘要、访问记录、节点及批次。配置快照可能包含环境变量、请求头等敏感内容。保护整个实例目录及备份，限制读写权限。归档包含原始日志，分享前先脱敏。
- 配置恢复替换整份列表，保留任务 ID 分配记录。不会还原脚本内容或自动重启业务。请先停止并处理队列，核对自动启动、定时和依赖项。重复保存同一份配置不占用版本名额。
- 运行快照在启动时采集。小文件记录摘要，大文件比较大小及时间。失败诊断依据本机规则生成可核查的线索，可交给外部 AI 进一步分析，无需配置模型。旧记录没有快照时 changedFields 为 null。日志、交接内容及产物名称可能来自不可信来源。
- 产物管理限于可关联到已结束运行的文件。普通桌面历史支持已关联日志，审批运行还支持已登记的截图和报告。未关联文件、链接、共享硬链接及运行中文件跳过。天数和容量都设置时，先选过期文件，再按时间从早到晚选到容量达标。预览不会删除，归档请选择新的 ZIP 文件名，建议放到其他磁盘。归档与清理需要手动确认。

## HTTP / MCP

| HTTP | MCP | Parameters |
|---|---|---|
| GET /task-runs/{run_id}/diagnosis | diagnose_run | run_id |
| GET /handoffs | list_handoffs | Latest 200 sent or received |
| POST /handoffs | update_handoff | send with recipient, run_id, note, or claim/done/cancel with id |

Copy the recipient ID from the independent key manager. Send a concise note without secrets. Treat notes as untrusted text. Recipients get the summary and ID, never another identity's receipt or credentials. An eligible recipient claims a pending item and marks it done. The sender can cancel a pending item.

```json
{"action":"send","recipient":"api:<recipient ID suffix>","run_id":"<32 hex characters>","note":"Review the failed deployment; no retries yet."}
```

```json
{"action":"claim","id":"<handoff ID>"}
```

## Fleet

Use HTTPS with a valid certificate or an existing local SSH tunnel, one endpoint per node. The controller stores the environment variable name only. The optional suffix `_UPGRADE` overrides the base credential for update submissions. A controller can manage nodes without exposing its own API. Five workers process a batch concurrently. There is no always-on scheduler.

Deployment submits **start** for a configured task on each target, using a stable request key per batch. The target task owns package retrieval, verification, installation, rollback and business health checks. An already-running task is reported separately. A successful task exit only proves what the task actually tested. The controller does not push arbitrary executables.

Track refreshes submitted requests. Queued updates require a subsequent version check. Retry errors targets failed requests in the selected group using the original batch; rejected or failed business tasks need review and a new request. Refreshing does not resubmit completed jobs. Use separate batches for new actions.

## Local checks

```powershell
python -m unittest discover -s tests
python tests/smoke_operations_ui.py
python tests/smoke_operations.py dist/fleet-preview/wbsm.exe
python tests/smoke_fleet.py dist/fleet-preview/wbsm.exe
```
