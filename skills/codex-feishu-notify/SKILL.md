---
name: codex-feishu-notify
description: 安装、配置、检查或停用本机 Codex 完成通知，自动把每轮最终答复转为飞书富文本，图片和文件合为一个 ZIP，超限上传云盘并发送下载卡片。适用于通用完成提醒与详细结果转发，不负责飞书内的 Codex 聊天桥接。
---

# Codex 飞书完成通知

后台脚本监听本机 `$CODEX_HOME/sessions` 的 `task_complete` 记录，以机器人身份调用官方 `lark-cli` 发送最终答复。格式转换与转发不调用模型，不依赖 cc-connect、Webhook 或其他 Skill。

## 安装与配置

本 Skill 支持 Windows、macOS 和 Linux。首次安装读 [references/setup.md](references/setup.md)。从压缩包运行也可，`install` 会将 Skill 安装到实际 `$CODEX_HOME/skills/codex-feishu-notify`，并将运行代码和私有状态存入单独数据目录。

1. 运行 `python3 -B scripts/manage.py bootstrap --install-cli`，使用返回的 `lark_cli` 绝对路径。已有原生 CLI 优先复用；Windows 缺少时下载 SHA-256 固定校验的官方 EXE，无需 Node.js；macOS/Linux 缺少时通过 npm 安装固定版本。Windows 使用 `python -X utf8 -B`，其他平台使用 `python3 -X utf8 -B`。缺 Python 或相应安装依赖时，告知用户。
2. 查看该 CLI 的 `auth status --json`，复用用户选定的应用和 profile。没有应用时，后台执行 `lark-cli config init --new --name codex-feishu-notify`，保留进程直到用户完成扫码。将输出的授权 URL 原样展示，并用 `lark-cli auth qrcode <URL> --output setup-qr.png` 生成二维码；在可写临时目录中执行，不将二维码写进 `~/.lark-cli`。不得替用户扫码、伪造授权成功或覆盖其他应用配置。
3. 确定接收人和发送身份：机器人私聊用当前应用下的 `ou_…`，群通知用已加入机器人的 `oc_…`。已有用户授权时可从 `auth status` 的 `identities.user.openId` 获取本人 ID；否则按安装参考以限定 scope 的本人授权获取，或由用户提供，不猜测、不复用分发者的 ID。仅发送小包不需要云盘权限；超限上传另需第 5 步的用户云盘权限。
4. 用户授权启用通用通知后，运行 `python3 -B scripts/manage.py install --lark-cli <绝对路径> --recipient-id <ID>`，使用命名 profile 时加 `--profile <名称>`；代理按实际需要加 `--proxy <URL>`。这会持续转发此 Codex 数据目录下今后每轮最终答复及引用附件，无需每个任务重复指定。安装前已完成的历史结果不会补发。
5. 默认将附件合为一个 ZIP，超过保守阈值 29,000,000 字节时以用户身份上传云盘，并由机器人发送下载卡片。本人私聊可使用本人的云盘根目录，建议配置专用文件夹 `install --drive-folder-token <token>`。云盘需要用户授权 `drive:file:upload drive:drive.metadata:readonly`；回读测试还需 `drive:file:download`，创建目录还需 `space:folder:create`，需要后台续期时包含 `offline_access`。这些权限缺失时按 lark-shared 正式流程授权，不修改公开权限。
6. 运行 `doctor`，在已授权窗口运行 `test --with-media` 验证正文和单个 ZIP，再运行 `test --cloud` 验证云盘大包与一张下载卡片。核对队列清空，并从飞书回读包内文件和 SHA-256，再报告已接通。用户暂未完成授权或测试未送达时，如实说明待完成步骤。

以上命令的 `scripts/` 均相对于本 Skill 目录；实际调用时使用绝对路径。`--codex-home`、`--runtime-dir` 是全局参数，放在子命令前。终端用户也可在 Windows 运行 `install.ps1`，或在 macOS/Linux 运行 `install.command`，由向导完成相同步骤。

## 使用与维护

运行 `python3 -B scripts/manage.py doctor` 获取运行状态、排队数、近期发送错误、`recent_attachment_issues` 和 `per_turn_bridge_dedupe` 状态。暂停用 `stop`，恢复用 `start`；故障修好后用 `retry` 恢复被阻塞的发送，不重新发送已成功部分。每个附件独立重试，单个失败不阻塞后续附件；默认每件最多尝试 8 次；遇 CLI 审批门禁立即阻塞，不能自动加 `--yes` 或修改信任配置。

卸载后台服务用 `uninstall`，默认保留本地队列；用户明确要求清除通知数据时才加 `--purge-data`。飞书凭证、其他 Skill、Codex 会话均保留。要移除本 Skill，另行删除其已安装目录即可。

平台细节及实机、离线和历史验证范围见 [COMPATIBILITY.md](COMPATIBILITY.md)。

## 行为与边界

- “完成”指 Codex **每轮**生成最终答复，不推断整个项目是否完成，也不额外总结。排除子代理。检测到支持发送登记的 cc-connect 后，按 `thread_id + turn_id` 去重；同一会话可以在桌面和飞书间交替使用。旧桥接没有登记协议时，保留原版的会话来源过滤。详见 [references/bridge-integration.md](references/bridge-integration.md)。
- 发送结论、正文、代码块、表格、网页链接；清理 Codex 专用引用、批注标记和已知 token 用量表。代码块中的原文保留。
- 只收集最终答复显式引用的文件与目录。图片和文件合并到一个 ZIP，保留文件名、目录结构并内置校验清单；单独引用已有 ZIP 时原样复用。显式目录最多 1000 项、1 GiB 原始内容，隐藏文件和内部符号链接排除，不打包个人主目录或仓库根目录。公开 HTTP(S) 图片限量下载后纳入结果包，失败时保留原链接并说明。
- ZIP 不超过 29,000,000 字节时，聊天中只发送一个文件附件；超过时上传一份云盘文件，再发送一张 Card 2.0 下载卡片，不发送聊天分卷。完整正文仍按需要分条，不计入附件数量。云盘目录需接收人可读；群或他人接收时，须配置已共享目录并显式使用 `--drive-shared-folder`，该选项不修改权限。
- 云盘文件回执在发送卡片前落盘；卡片重试复用文件。上传结果不明时保留现场并停止自动重传，不悄悄改发多个文件。已经开始的旧分卷队列保留原回执完成；新通知使用单包策略。详见 [references/operations.md](references/operations.md)。
- macOS 后台进程可能无权读取文稿、桌面或下载目录，即使 Codex 前台可以读取。遇到 `permission_denied`，按 [references/setup.md](references/setup.md) 的系统权限说明让用户授权，然后重启通知服务、用真实受限目录文件验证；不能只用临时目录的测试图认定修复。
- 本机需保持运行并能访问飞书；只处理本机可见的完成记录。Codex 日志协议升级后若不再产生该事件，需要适配，不能以“服务在运行”代替发送验证。
- 不改写 Codex `notify`、Stop hook、模型、代理全局设置。Secret、令牌交给 `lark-cli` 保存，不写入 Skill、命令参数或分发包。

## 验证本 Skill

Python 3.9+，只用标准库。运行 `python3 -B -m unittest discover -s scripts -p 'test_*.py'`；离线测试不发送消息、不调用模型、不操作真实系统服务。Windows 使用当前用户任务计划程序与 `pythonw.exe`，登录后自动运行；macOS 使用 launchd，Linux 使用用户级 systemd。运行 `python -X utf8 -B -m unittest discover -s scripts -p 'test_*.py'`（其他平台将 python 换成 python3）。本版基于 v1.1.2 兼容包，保留原有三平台安装、UTF-8、路径、文件锁、图片和附件逻辑。本版验证范围见 [references/validation.md](references/validation.md)，不要把模板测试说成三系统实机验收。
