# 使用、格式和故障排查

## 通知范围

监听本机 Codex 主会话每轮的 `task_complete` 记录，发送最终答复，不发送推理、工具调用全过程或会话全文。首次安装之前的完成记录不会补发；重启后继续按已存偏移和回执处理停机期间的新结果。

排除子代理。支持登记协议的 cc-connect 按 thread_id 与 turn_id 逐轮去重，具体见 [bridge-integration.md](bridge-integration.md)。没有协议时保留创建来源过滤。此技能不负责飞书内的 Codex 聊天桥接。

## 默认单包策略

有附件时只产生一个结果包，不再为图片、普通文件和分卷分别发送消息：

1. 收集最终答复显式引用的图片、文件和目录，先复制到私有快照。
2. 合并为一个 ZIP，保留文件名和目录结构，并在包内生成 `CONTENTS.sha256`。同名文件自动区分；单独引用现成 ZIP 时原样复用，避免重复套包。
3. ZIP 不超过 29,000,000 字节时，在聊天中发送一个文件附件。
4. 超过该保守阈值时，以用户身份上传飞书云盘，聊天中只发送一张下载卡片。云盘的分片在后台合成为一个文件，接收人无需下载、合并分片或运行还原脚本。

飞书聊天上传 API 的上限为 30 MB，参考[官方说明](https://open.feishu.cn/document/server-docs/im-v1/file/create.md)。29 MB 阈值留出余量；超过时改变交付方式，不丢弃内容，也不悄悄改发多个聊天附件。完整正文仍转为富文本，长文可分条，正文条数不等于附件数量。

图片在 ZIP 内保留原文件，不再单独逐张发送。超大包需要接收人打开卡片并下载，聊天里呈现为链接卡片，云盘里是一份完整 ZIP。

## 哪些文件会收集

支持 Markdown 文件链接、行内文件路径和纯文本文件路径；带行号的源码定位及代码块示例保持正文，不当成附件。重复引用同一文件只收集一次。

显式目录会打包；目录和结果包输入内容默认最多 1 GiB，显式目录最多 1000 项。隐藏文件、内部符号链接、应用包、个人主目录和仓库根目录不自动打包。只枚举明确引用的目录，不扫描其他项目。

公开 HTTP(S) 图片先下载到快照再收入 ZIP，单个远程资源最多 64 MiB，拒绝明显内网地址、带凭据 URL 和非标准端口。下载失败时保留原图链接、记录遗漏原因，其他可读附件照常合包。最终答复没有引用的预览图片不会自动收集。

文件丢失、读取权限不足或目录超限时，正文说明哪些内容未附上。macOS 权限配置见 [setup.md](setup.md)。本机原文件一直保留；成功后清理通知快照。

## 云盘配置与权限

消息以机器人身份发送；超限 ZIP 以当前 CLI 的用户身份上传。默认仅自动用于本人私聊，实际上传前检查当前用户与接收人一致。可在自己的云盘根目录上传，推荐选择专用文件夹：

```sh
python3 -B scripts/manage.py install --drive-folder-token <FOLDER_TOKEN>
```

首次启用云盘需要用户 scope `drive:file:upload drive:drive.metadata:readonly`；回读验收还需 `drive:file:download`，创建目录还需 `space:folder:create`，后台续期通常需 `offline_access`。使用 `lark-shared` 的正式授权流程，不能只开应用权限而跳过用户授权，也不复制其他使用者的令牌。

群或其他人接收时，需先由操作者配置接收人可读的共享文件夹，再显式运行：

```sh
python3 -B scripts/manage.py install --drive-folder-token <SHARED_FOLDER_TOKEN> --drive-shared-folder
```

该选项记录“目录已对接收人共享”的配置意图，不修改云盘权限、公开范围或所有者。没有这项配置时大包留在队列并说明原因，不能把仅上传者可读的链接当作已完成交付。

云盘目录 token、账号信息和代理只存在私有运行配置；不进入技能源码或分享包。

## 回执、重试与升级

上传成功的 file_token 和链接先保存，再发送卡片。卡片发送失败后复用同一文件，不重新上传。每段正文和最终附件/卡片有独立发送回执，成功部分不重发。

云盘上传超时、进程在上传途中退出，或成功结果没有返回 file_token 时，保留 uploading/uncertain 状态并阻塞自动重传。先核对目标目录与私有回执再处理，不能清空状态后盲目重传；`retry` 也不会绕过这个检查。文件和回执仍保留。

升级保留 armed_at、文件偏移、历史和队列。已经开始的 v1.3 分卷计划按原回执续完；没有这些旧计划的新通知只用单包策略，不能撤回之前已经收到的文件。

## 管理与验收

```sh
python3 -B scripts/manage.py doctor
python3 -B scripts/manage.py test --with-media
python3 -B scripts/manage.py test --cloud
python3 -B scripts/manage.py stop
python3 -B scripts/manage.py start
python3 -B scripts/manage.py retry
```

Windows 用 `python -X utf8 -B` 代替 python3。两个 test 命令都会真实发送到已配置窗口，运行前确认当前任务已授权：`--with-media` 发送正文和一个包含测试图片、CSV 的 ZIP；`--cloud` 另生成 32 MiB 合成数据，验证云盘大包及一张下载卡片。测试不调用模型。

验收应从飞书重新下载 ZIP，核对包内文件和 SHA-256，并确认聊天中没有散文件或分卷。进程运行、CLI 成功或卡片有消息 ID，分别只证明对应步骤，不能代替文件读取与内容验证。

`doctor` 显示附件策略、是否配置云盘目录、待发和阻塞数量、上传结果不明数量、遗漏与近期错误。停止会等待有界上传操作保存回执；不要用强制终止代替正常停止。CLI 审批门禁立即停止，不能自动添加确认开关。

卸载默认保留私有状态、账号和原文件；只有明确要求清除通知数据时才用 `uninstall --purge-data`。不改 Codex notify、Stop hook、模型或 cc-connect。
