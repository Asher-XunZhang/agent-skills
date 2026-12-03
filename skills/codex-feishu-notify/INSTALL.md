# 安装 Codex 飞书完成通知

本工具在电脑上安装一个后台脚本：Codex 每轮结束后，将最终答复发到自己的飞书，图片和附件合成一个 ZIP；大包上传自己的飞书云盘并发送下载卡片。通知不额外调用模型，也不要求安装 cc-connect。

## 推荐：让 Codex 帮你安装

解压 ZIP，在 Codex 中发送下面这句话，并附上解压目录的实际路径：

> 请读取解压目录中的 codex-feishu-notify/SKILL.md，帮我安装并配置通用完成通知，把详细结果、图片和附件发到我自己的飞书。需要扫码或提供接收人信息时告诉我。

Codex 会检查依赖、引导你配置自己的飞书应用，并测试消息。包里没有分发者的账号、机器人凭证和接收人；首次使用需要本人扫码或提供已有应用配置。之后所有本机 Codex 对话自动生效，不必每个任务指定。启用大包云盘上传还需自己的用户身份授权和目录，详见 [setup.md](references/setup.md)。

安装后，新建一次 Codex 对话即可通过 `$codex-feishu-notify` 管理通知；后台通知本身在安装完成后立即生效。

## 也可在终端安装

Windows 安装 Python 3.9+ 后，在解压目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

`Bypass` 仅作用于这一进程，不修改系统执行策略。Windows 自动下载并校验官方 `lark-cli.exe`，不需要 npm；后台任务以当前登录用户运行。


macOS 可双击 `install.command`；或在解压后的 Skill 目录执行：

```sh
bash install.command
```

需要 Python 3.9+。macOS/Linux 首次通过 npm 下载飞书 CLI 还需 Node.js（含 npm）；已有可用 `lark-cli` 时不需要重新下载。向导会提示飞书配置和接收人信息，最后可选发送图文附件测试。

Windows 使用任务计划程序；macOS 使用 launchd；Linux 使用用户级 systemd，SSH 退出后持续运行可能需要管理员配置 linger。支持范围与实际验证结果见 [references/validation.md](references/validation.md)。每位使用者都需要配置自己的飞书机器人与接收人，包内不含任何账号凭证、接收人、通知队列或历史会话。

接收人获取、代理配置见 [references/setup.md](references/setup.md)，暂停、卸载和排错见 [references/operations.md](references/operations.md)。安装不会修改模型或 Codex 原有完成通知设置。

## v1.2.0 的桥接兼容

本包基于 v1.1.2 更新，仍可独立安装完成通知。配合支持登记协议的 cc-connect 时，自动按每轮来源去重，桌面旧会话在飞书续接也不会因创建来源判断错误而重复通知。普通 cc-connect 未提供登记协议时，保持原版来源过滤。

会话路由属于 cc-connect 扩展，不随通知 Skill 一起安装；详见 [桥接集成](references/bridge-integration.md)。

## v1.2.1 附件修复

支持最终答复中的文件链接、行内路径、纯文本路径及显式目录 ZIP；新增遗漏原因诊断。macOS 使用 Framework Python 时直接启动 Python.app 内的可执行文件，使系统文件授权与后台身份一致。若文稿、桌面或下载目录仍被拒绝，按 [安装参考](references/setup.md) 完成本人的系统授权，再验证真实文件。

## v1.3.0 大附件与队列修复

本机文件超过 20 MiB 时自动分卷，并发送 SHA-256 清单和还原脚本。下载到同一目录，macOS/Linux 执行 `python3 restore_attachments.py`，Windows 执行 `python -X utf8 restore_attachments.py`。每个附件独立重试，失败不会卡住后面的文件；升级保留旧队列和已送达回执。正文中的已知 Token 用量折叠块不再透传到飞书。

仍基于 v1.1.2 兼容基础，保留现有应用、接收人、平台服务及每轮桥接去重。升级后用 `doctor` 检查；历史阻塞项可执行 `retry`，不会重发已确认送达部分。

## v1.3.1 发布整理

修复新会话文件修改时间较早时可能漏掉首条完成结果的问题，改为首次从头读取并按事件时间过滤历史，保留已知偏移。另修复 Windows 测试比较 Python 字典转义显示的问题，改为直接检查消息正文；补充兼容说明和许可证。三平台 CI 只运行离线测试，不把旧版实机记录算作当前版实机验收。详见 [COMPATIBILITY.md](COMPATIBILITY.md)。

## v1.4.0 单一结果包

默认将本轮附件合成一个 ZIP，图片也收入包内。小包直接发一个聊天附件，超过 29,000,000 字节则以用户身份上传一份云盘 ZIP，再由机器人发送一张下载卡片，不在聊天里发分卷。卡片失败后复用已上传文件；上传结果不明时保留现场，不自动重传。

可用 `test --with-media` 验证单 ZIP，用 `test --cloud` 生成合成大包验证云盘路径。旧分卷队列保留原回执续完。配置、权限和验收边界见 [operations.md](references/operations.md)。
