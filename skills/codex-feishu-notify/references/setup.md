# 首次安装参考

## 目录与依赖

- Skill：`${CODEX_HOME:-$HOME/.codex}/skills/codex-feishu-notify`。
- Windows 默认运行数据：`%LOCALAPPDATA%/codex-feishu-notify`，在当前用户权限下使用任务计划程序和 `pythonw.exe`。需 Python 3.9+，不依赖 WSL。
- macOS/Linux 默认运行数据：`${XDG_DATA_HOME:-$HOME/.local/share}/codex-feishu-notify`；可用 `CODEX_FEISHU_NOTIFY_HOME` 或 `--runtime-dir` 指定。
- Python 3.9+，只用标准库。官方 CLI 固定为 `1.0.100`；Windows 从官方 GitHub Release 下载对应 x64/ARM64 ZIP 并与代码内固定 SHA-256 比对，macOS/Linux 通过 npm 安装 `@larksuite/cli@1.0.100`，不把二进制、Node 或凭证打进包。
- Windows 任务名为 `codex-feishu-notify-<当前用户 SID>`；仅在该用户登录时运行，不使用 SYSTEM 身份或保存 Windows 密码。macOS 服务名为 `com.codex.feishu-task-notify`，Linux 为 `codex-feishu-notify.service`。每个系统账号默认一个通知实例；换运行目录前先卸载旧服务，脚本拒绝覆盖其他目录的同名服务。

Windows 下把示例中的 `python3 -B` 换成 `python -X utf8 -B`。下面命令在解压后的 Skill 目录运行；由 Codex 执行时将脚本路径替换为绝对路径。

```sh
python3 -B scripts/manage.py bootstrap --install-cli
```

Windows 下载需要能访问 github.com 及其 Release 资源域名；失败后保留错误，不绕过哈希校验。返回 `lark_cli` 原生文件路径，后文 `LARK_CLI` 代表该路径。已有 CLI 优先复用，可用 `bootstrap --lark-cli /path/to/lark-cli` 指定。升级版本后先跑图文附件测试，再替换运行版本。

## 配置自己的飞书应用

先运行 `LARK_CLI auth status --json`。已有可用应用则复用，不为安装通知重置配置或执行 `config remove`。

没有应用时运行：

```sh
LARK_CLI config init --new --name codex-feishu-notify
```

必须由用户本人扫码。Agent 后台运行命令，原样传递授权 URL，并在临时目录生成图片二维码：

```sh
LARK_CLI auth qrcode '命令输出的完整URL' --output setup-qr.png
```

等原配置进程成功退出，再运行 `LARK_CLI --profile codex-feishu-notify auth status --json` 检查。通知安装也带同名 `--profile`，不影响原默认应用。

已有自建应用可用 `LARK_CLI config init --app-id <APP_ID> --app-secret-stdin --name <PROFILE> --brand feishu`；Secret 只通过安全标准输入或用户终端提供，不写进命令行、聊天、截图或包。不从其他工具配置中擅自复制凭证。

通知使用 **bot 身份**。应用需启用机器人、对接收人可见、已发布适用版本。发送需要 `im:message:send_as_bot`（或等效消息权限），图片和文件上传需要 `im:resource`（或等效上传权限）。缺权限时按 CLI 精确缺项处理，不申请文档、日历等无关权限；已配置的不用重复操作。

## 接收人

私聊使用当前应用下本人的 `open_id`（`ou_…`），不同应用的 ID 不能混用。

- 已授权用户：从同一 profile 的 `auth status --json` → `identities.user.openId` 获取；核对姓名和接收对象。
- 本人私聊但未登录用户身份：可运行 `LARK_CLI --profile <PROFILE> auth login --scope contact:user.base:readonly --no-wait --json`，原样展示返回的授权链接并生成二维码。用户完成授权后，用同一 profile 执行 `auth login --device-code <本次返回值>`，再从 `auth status --json` 获取 `identities.user.openId` 和姓名。机器人创建与本人身份授权是两个步骤；通知始终以 bot 身份发送，用户登录仅用于确认收件人。不要运行不带 scope 的 `auth login` 或 `--recommend`。
- 如果用户直接提供当前应用下本人的 `open_id`，无需额外用户授权；也可在该应用的飞书开放平台 API 调试台，使用“发送消息”接口的用户 ID 获取入口选择自己并复制，不需要在调试台实际发送消息。
- 群通知：用户先把机器人加入目标群，用 `LARK_CLI im +chat-list --as bot` 查询群名和 `chat_id`（`oc_…`）。如果使用 profile，所有查询也带 `--profile <名称>`。已知 chat_id 时直接使用；仅为查群才按需处理 CLI 提示的群读取权限。

请先打开机器人私聊发一句话，确认机器人可见、接收关系有效。ID 无法确认时向用户索取，不为了拿 ID 默认运行裸 `auth login` 或 `--recommend`，两者请求广泛权限。

## 安装后台服务

```sh
python3 -B scripts/manage.py install --lark-cli /absolute/path/to/lark-cli --recipient-id ou_REPLACE
```

群接收人换成 `oc_REPLACE`。命名 profile 加 `--profile <名称>`；网络确需代理再加 `--proxy http://127.0.0.1:PORT`，只影响飞书 CLI 子进程。清除保存的代理可重装时传 `--proxy ''`，不复制分发者的代理端口。

自定义目录参数放在子命令前：

```sh
python3 -B scripts/manage.py --codex-home /path/to/codex-home --runtime-dir /path/to/notify-data install --lark-cli /path/to/lark-cli --recipient-id ou_REPLACE
```

管理命令保持相同 `--runtime-dir`。首次从此刻开始监听，不补发已完成历史；此时仍在运行的任务以后完成也会通知。重装保留去重和待发记录；旧队列未处理完时，不允许换接收人、profile 或 Codex 数据目录。

`install --no-start` 只安装文件，不操作系统服务，用于隔离验收，不能覆盖运行中的实例。

## 验收

```sh
python3 -B scripts/manage.py doctor
python3 -B scripts/manage.py test --with-media
```

测试向已配置接收人发送富文本、720×360 彩色 PNG 测试卡、CSV 附件三条消息。核对飞书收到结果，再确认 `doctor` 的 `watcher_running=true`、`pending=0`、`blocked=0`。若有真实任务结果排队，先核对队列，不能把测试排队成功当作送达。

这验证发送和转换。完整监听链路还需在本机 Codex 完成一轮普通对话，确认自动通知；不要为测试启动额外模型或代理。

## 官方资料

- [larksuite/cli 安装与授权](https://github.com/larksuite/cli)
- [发送消息](https://open.feishu.cn/document/server-docs/im-v1/message/create)
- [富文本格式](https://open.feishu.cn/document/server-docs/im-v1/message-content-description/create_json)
- [上传图片](https://open.feishu.cn/document/server-docs/im-v1/image/create)

## Windows 后台运行细节

任务登录触发、异常重启、禁止重复实例，运行时限为无限。Python 与 CLI 都无控制台窗口；`stop` 先禁用任务，再以停止文件请求监听器保存队列并退出，最后移除任务。最多等待 110 秒，不强杀正在发送的进程。`start` 清除停止文件并重新注册任务。Windows 运行目录使用 ACL 限制到当前用户和 SYSTEM；macOS/Linux 继续使用 700/600 权限。

电脑休眠、关机或用户注销期间不即时通知，恢复运行后按队列继续发送。跨系统拷贝 Skill 即可，不要复制 runtime、`.lark-cli` 或其他账号的 Codex sessions。

## macOS 文件读取权限

后台服务和 Codex 前台的文件权限可能不同。macOS 的 Python.framework 安装会直接用 Python.app 内的可执行文件启动后台服务，使启动身份与用户授权的应用一致；不再通过未捆绑的 bin/python 启动器。Python 进程由 launchd 启动时，可能无法读取“文稿”“桌面”“下载”等受保护目录，表现为只收到正文与权限提示，未收到附件。飞书上传权限正常并不能解决本机读取失败。

先运行 `doctor`，查看 `recent_attachment_issues` 是否有 `permission_denied`，以及 `macos_file_access_target` 指向的实际后台 Python.app 或解释器。需要访问受保护目录时，由用户在“系统设置 → 隐私与安全性 → 完全磁盘访问权限”中添加并开启这个程序；可在添加窗口按 ⌘⇧G 粘贴诊断输出的路径。脚本不能代替用户开启系统权限。

用户不希望授予此权限时，可把要交付的文件复制到后台可读的项目目录或通知媒体暂存目录，再在最终答复中引用副本；原目录内的未来新文件不会因此自动变得可读。不要修改 Codex 的 notify、Stop hook 或权限数据库来规避系统授权。

授权后用 `start` 重启通知服务，并向已配置的本人窗口发送一次引用真实受限目录文件的测试，再读回附件内容校验。`test --with-media` 的临时测试图片可验证上传通道，但不能证明“文稿”目录已经可读。队列记录为已发送但附有权限遗漏提示的旧通知不会自动重发，应在用户要求时针对具体文件补发。

## 单包与云盘大包（v1.4.0）

小包仍只需机器人发送和文件上传权限。超限包使用 CLI 用户身份上传云盘，需要用户授权 `drive:file:upload drive:drive.metadata:readonly`；验收下载还需 `drive:file:download`，创建专用文件夹还需 `space:folder:create`，后台续期包含 `offline_access`。仅为云盘交付无需申请日历、邮件或其他业务域。

按 `lark-shared` 的 split-flow 流程引导本人完成必要用户授权，并说明应用后台也需开放对应 scope。配置 `install --drive-folder-token <FOLDER_TOKEN>` 后复用该目录。本人私聊可使用自己的根目录；群或其他人需操作者先选择对接收人可读的目录，使用 `--drive-shared-folder` 记录该意图，不自动公开资源或转移 owner。

云盘身份检查、不可读接收人、结果不明和两类真实测试见 [operations.md](operations.md)。
