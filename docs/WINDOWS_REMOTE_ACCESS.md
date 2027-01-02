# Windows 远程运维接入

已配置 SSH 后可选择开启[远程管理](USER_GUIDE.zh-CN.md#远程管理)，用控制端别名恢复 API、管理浏览器、调整已授权的中转目标并查询操作记录。

## 构建离线发行版

从 [Win32-OpenSSH 官方发行页](https://github.com/PowerShell/Win32-OpenSSH/releases) 选择适用于目标系统的 x64 MSI，核对发布状态和许可证，再设置 `WBSM_OPENSSH_MSI` 为本地完整路径，`WBSM_OPENSSH_SHA256` 为该发行页列出的 SHA-256，然后运行 `build_exe.bat`。随发行包提供所选 OpenSSH 版本的许可证和第三方声明。普通构建也包含向导，可以接入已经安装好 OpenSSH 的电脑。

## 在目标机启用

打开主菜单「远程运维」，点击启用并确认 Windows 管理员提示。首次启用自动创建类似 `wbsm-k7m2` 的专用普通账号，并显示 16 位随机密码。已配置的账号继续沿用。点击「修改账号」或「修改密码」可手动输入或随机生成。改名后用新账号名连接，原 Windows 账号的 SID 和权限保留。如需随程序启动服务，可勾选「随 WBSM 启动」。既有 OpenSSH 配置经过检查后复用，更新 SSH 账号设置可能需要重启 sshd。新安装默认开放本机子网的 SSH 入站连接。

向导自动显示主机名、检测到的 IPv4 地址、SSH 端口和主机密钥指纹。当前窗口生成或修改过密码时，「复制 AI 接入信息」会包含密码，请仅交给可信控制端。管理密钥需单独保存。首次连接先核对指纹，再使用已授权的公钥或在本地终端输入密码。无人值守执行可另行给部署账号配置 SSH 公钥。新的接入保留普通账号默认权限，额外目录写入或服务启停由管理员授权。既有授权保留。禁用接入会阻止专用账号的新登录，已有连接需另外关闭。

「OpenSSH」一行显示 `sshd` 的服务状态。刷新无需提权，启动、停止和重启需要管理员确认。停止或重启可能中断使用该 OpenSSH 服务的连接。勾选「随 WBSM 启动」后，打开 WBSM 时会在接入账号已启用、服务已停止的情况下请求管理员授权启动服务。服务配置为 Windows 手动启动。关闭窗口后服务继续运行。

要让 Codex 或 Claude Code 免密连接，在开发机准备 SSH 密钥，然后在目标机点击「导入公钥」，选择该开发机的 `.pub` 文件并确认管理员授权。私钥留在开发机。导入时保留已登记的公钥。「复制 AI 接入信息」会附上 SSH 和 SFTP 命令以及指纹验证提示。

「一键移除远程运维」会先确认，再移除专用账号和公钥、卸载已识别的 OpenSSH Server。业务文件保留。SSH/SFTP 会断开，请在目标机本地操作。无法识别的 OpenSSH 安装会提示错误。

## 用 Computer Use 查看或操作应用

启用 SSH 和本机 API 鉴权后，在「远程运维 → Computer Use · AI 桌面操作」勾选「启用 Computer Use」。这个开关只管理应用的只读截图。保存后可以关闭设置窗口，重启 WBSM 后也无需再次勾选或启动临时控制。

- **首次配置**　尚无授权时，WBSM 按需安装并校验驱动，打开「远程管理 → 应用截图」。勾选「启用应用截图」，添加至少一个窗口并保存后才生效。取消不会保存本次配置。以后点「权限设置」可修改名单。
- **按需截图**　按原方式复制 AI 接入信息给可信控制端。保持桌面解锁、目标窗口可见。
- **关闭应用截图**　取消勾选「启用 Computer Use」会保留应用名单及各自的暂停状态，不影响 SSH 或 WBSM 主窗口授权。重新勾选后沿用普通应用原授权，管理员窗口须在本机重新选窗。
- **临时操作**　打开普通权限应用，选好 SSH 地址和端口，在「更多设置 → Computer Use · 高级设置」点「临时控制」。若只需临时查看，先勾选「仅查看」，再点「临时查看」。在开发机运行复制的 Codex 命令，保持目标机「远程运维」窗口打开。用完点「停止控制」。

### 退出 WBSM 后保留管理员窗口共享

从 v1.3.112 起，桌面所有者在目标机的「添加应用」中只选一个管理员窗口，就会看到「**WBSM 退出后保留此窗口共享**」。按需勾选，点「系统选窗」并确认，再点共享提示窗里的「系统选窗」，在 Windows 选择器中选中同一个窗口，最后点「保存范围」。

- **勾选后**　正常退出再打开同一 WBSM 实例、内置重启或升级后都可重连。原窗口和共享提示窗须保持可见，原窗口标题须保持不变，桌面须保持解锁，账号、SSH 公钥登记和应用须匹配。退出期间不能取图。共享仅限原窗口，只读且不授予键鼠控制权。
- **默认或旧授权**　正常退出即结束共享，只有内置重启或升级可在 120 秒内重连。升级不会自动勾选。
- **共享结束后**　停止共享、撤销授权、关闭应用截图或远程管理、关闭原窗口或提示窗、锁屏、断开 Windows 桌面会话、注销或重启电脑后，须在本机重新选窗并保存。

[查看截图命令、授权范围和重启后的处理方式](USER_GUIDE.zh-CN.md#computer-use)

## 通过 Tailscale 跨网接入

在目标 Windows 和实际运行 SSH 的控制端安装 Tailscale，并加入同一个 tailnet。在 WBSM「远程运维」点击「刷新」，检测到地址后勾选「使用 Tailscale」，再复制 AI 接入信息或 SSH 命令。接入信息同时提供可用的名称、Tailscale IPv4、实际 SSH 端口和 OpenSSH 主机指纹。

窗口会区分 Tailscale 已加入、目标机 OpenSSH 服务状态和控制端验证。复制的 JSON 中，`accessStatus.clientVerification` 为 `pending`，需要从实际控制端验证。 `taskApi` 单独显示当前 WBSM 实例的 API/MCP 状态。托管 SSH 账号禁用端口转发。

从控制端验证 SSH 登录和 SFTP。端口超时时，检查 tailnet 访问策略、Windows 防火墙和 OpenSSH 监听。WBSM 的局域网入站规则使用 LocalSubnet。若该规则未覆盖控制端，可在 Windows 防火墙为指定来源和实际 SSH 端口配置单独的入站规则。需要无人登录时仍能访问的机器，也要分别验证 Tailscale 和 OpenSSH 的重启恢复。

Tailscale 提供个人免费计划，团队和设备配额以[官方定价](https://tailscale.com/pricing)为准。[安装](https://tailscale.com/docs/install) · [Windows 无人值守](https://tailscale.com/docs/how-to/run-unattended)

## 从开发机验收

```powershell
ssh ACCOUNT@HOST "powershell.exe -NoProfile -Command Get-Process"
ssh ACCOUNT@HOST "powershell.exe -NoProfile -Command Get-Service -Name MyApp"
sftp ACCOUNT@HOST
```

通过 SFTP 在已授权的测试目录上传和下载同一个文件，核对内容。使用专门的测试服务验证启停，并确认未授权目录的写入及未授权服务的启停被拒绝。已有计划任务的配置、启用状态及触发行为也列入验收。

## 命令、部署和调试

假设已将 SSH 别名保存为 `win-prod`，在开发机仓库目录执行以下命令。脚本以实际 SSH 部署账号运行。

```powershell
python remote_cli.py win-prod --probe --password-prompt
python remote_cli.py win-prod --directory 'D:\Apps\MyApp' --script .\verify.ps1 --password-prompt
python remote_cli.py win-prod --interactive
sftp -o BatchMode=yes -o StrictHostKeyChecking=yes -b .\transfer.txt win-prod
```

SFTP 批处理示例需要公钥认证。初次使用密码时，可在本地终端运行 `sftp win-prod`。

- **脚本和文件。** 用 UTF-8 保存本地 PowerShell 脚本。较大的脚本先通过 SFTP 上传，再用短命令在指定工作目录运行。批处理传输文件中逐行写 SFTP 的 `put` 或 `get` 操作，含空格的路径加双引号。上传发布包后比较本地和远端的 SHA-256，再替换文件。
- **服务。** 用 `Get-Service -Name MyApp` 查询状态，部署脚本按应用需要备份、停止、替换、启动和验证。服务进入 Running 后，再执行应用健康检查。断线或命令超时后先查版本和服务状态，再决定是否重试。需要断线后也能自动回滚的发布应在目标机本地执行，由应用部署流程管理。
- **Docker。** `--probe` 分别报告 Docker CLI 路径、引擎是否可达、Compose 是否可用。检查输出确认 SSH 账号连到正确的引擎，再执行对应项目的 Compose 操作。向导不会自动授予 Docker 引擎访问权限。
- **依赖。** `--probe` 在 SSH 登录环境中查找 Python、PowerShell 7、WinGet 和 Docker。目标机离线时在开发机获取并校验安装包，再用 SFTP 上传。系统级安装在目标机按已有管理员授权流程处理。
- **交互。** 默认脚本运行禁止终端提示，保留远端输出和退出码。确实需要文本输入时，从有终端的开发端运行 `--interactive`。GUI 弹窗需要对应的 Windows 桌面会话。

SSH 会话可以执行普通部署账号有权执行的命令，SFTP 也继承该账号按 Windows ACL 已有的权限。为服务授权前核对其运行身份，写入高权限服务会加载的程序或脚本等同于授予对该运行环境的控制。

## 浏览器运行环境验收

在线安装优先使用官方组件源和备用镜像。如果两者均不可用，WBSM 会查询当前版本的官方 GitHub Releases。只有存在带 SHA-256 的匹配浏览器 ZIP 时才尝试备用下载，并逐个校验 ZIP 内的组件。发布时可运行 `python build_browser_zip.py dist/WBSM-Browser-Runtime-Playwright-1.65.2-win-x64.zip` 生成该文件。

After the browser runtime reports **Ready**, save the connection JSON from
**Copy AI Connection**. Use an existing authorized SSH identity and an IPv4
address reachable from the development machine.

```console
python tests/browser_ssh_smoke.py connection.json 192.0.2.10 path/to/identity
```

The test checks the ED25519 host fingerprint in the connection information,
then runs a headless browser in a noninteractive SSH session. It exercises
navigation, locating elements, input, clicking and screenshots on a fixture
served on the Windows host's loopback interface. It downloads the generated
PNG with SFTP and verifies its SHA-256. The test leaves the PNG in the remote
account's `WBSM-Screenshots` directory.

## API / MCP 公钥接入

API 服务启用鉴权并配置自定义 API 密钥后，可以通过独立环境变量 `WBSM_SSH_ENROLLMENT_KEY` 开启自助接入。值至少 24 个字符，且须与 API 密钥不同。只有已有 Windows 权限的 WBSM 进程可以完成导入，API 调用不会弹出 UAC 或自动提权。凭据应通过受信任的 HTTPS 或本机连接传递。

向 `POST /remote-access/ssh-keys` 提交 `account` 和单行 `publicKey`，同时在请求头提供 `X-API-Key`、`X-WBSM-SSH-Enrollment-Key`。MCP 客户端使用相同请求头，可调用 `import_ssh_public_key`。API 页面可复制接入说明，密钥由管理员单独发放。新公钥共享当前远程账号已有的目录权限。
