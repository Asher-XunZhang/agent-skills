# 使用、格式和故障排查

## 通知范围

此 Codex 数据目录下的主会话每轮最终答复都会发送。“完成”指一次请求结束，不代表业务验收；回复中的待确认事项也原样通知。不发送推理、工具调用全过程、输入消息或会话全文。

默认跳过子代理及具有 `parent_thread_id` 的会话。支持发送登记的 cc-connect 按每轮去重：桥接已发送的轮次跳过，桌面轮次照常通知，即使两者共用同一 session ID。旧桥接未提供协议时，仍按 `excluded_originators` 过滤创建来源。协议、补发及迁移见 [bridge-integration.md](bridge-integration.md)。

源事件为本机 JSONL：`type=event_msg`、`payload.type=task_complete`，正文 `payload.last_agent_message`。没有该事件的旧客户端、远程或云端执行、日志不可见的任务不能通知。首次安装记录开始时间，后续重启可处理停机期间的完成记录；休眠期间不能即时发送，恢复联网后继续。

## 格式与媒体

正文转为飞书 `post` 的 `md` 内容，支持标题、强调、列表、表格、代码和网页链接。长文按段落分条，代码补齐围栏，表格重复表头；超长不可拆分内容保存为完整 Markdown 附件，不静默截断。部分排版取决于飞书客户端版本，原文仍在 Codex 中。

清理 Codex 内部引用、批注标记、记忆引用和已知六列 token 用量表，保留业务正文、代码原文。代码反馈转成标题、说明和位置，本机代码链接变成路径，网页链接保留。

媒体须在最终答复中显式引用。Markdown 链接、行内代码文件路径和纯文本文件路径都支持；重复引用同一文件只发送一次：

```markdown
![结果图](</absolute/path/result.png>)
结果保存在 `/absolute/path/result.csv`。
[报告](</absolute/path/report.pdf>)
[结果数据](</absolute/path/result.csv>)
```

PNG、JPEG、GIF、WEBP、BMP、TIFF 作为图片；SVG、HEIC、AVIF、PDF、Office、ZIP、CSV、Markdown、JSON、TXT、HTML、MP4、MP3 等已识别扩展作为附件。图片和附件跟在正文后独立发送；音视频暂不转换为原生播放器或语音。显式 Markdown 文件链接支持未知扩展；自动发现行内或纯文本路径时只识别已支持的文件扩展，避免把命令或系统程序误当成交付文件。

Windows 支持盘符、正反斜杠、`/C:/...`、file URI、中文和空格路径；带 `:行号` 的源码位置引用只显示位置，不上传。

显式目录链接会打成 ZIP，默认最多 1000 个文件与目录项、20 MiB 未压缩文件内容；不包含隐藏项，不跟随内部符号链接；应用包、隐藏目录、主目录和仓库根目录不自动打包，需引用具体交付文件或自行生成 ZIP。超限或读权限不足时说明该目录未附上，其他附件和正文仍发送。只枚举被显式引用的目录，不扫描整个项目。

飞书 IM 文件上传上限为 30 MB（[官方说明](https://open.feishu.cn/document/server-docs/im-v1/file/create.md)）。为留出余量，本机文件超过 20 MiB 自动拆成不大于 20 MiB 的 `.part001`、`.part002` 等分卷，以普通文件附件发送；图片超过该阈值也按文件分卷处理。通知同时附还原清单 `attachments.json` 和标准库脚本 `restore_attachments.py`。将它们与分卷下载到同一目录，再执行：

```sh
python3 restore_attachments.py
```

Windows 使用 `python -X utf8 restore_attachments.py`。脚本不联网，先校验每卷和合并结果的 SHA-256，再生成原文件；不同内容的已有文件不会覆盖，已正确还原的文件可重复校验。多个分卷通知应分别下载到不同目录，避免清单重名。小文件保持原文件名。

每个正文分段和附件都有稳定幂等键、独立重试预算与送达回执；其中一件失败仍继续其他附件。重启和 `retry` 只重试未确认部分。旧版已发送的前缀记录会迁移为逐件回执，大文件分卷使用新的子键，其他文件继续沿用原键；CLI 审批门禁立即停止该条通知。

HTML 链接只上传被引用的文件，不自动推断网页的依赖。需要离线网页整体可用时，应显式引用包含全部相对路径资源的 ZIP；不能仅发送入口 HTML 就声称页面可用。

本机引用文件先复制快照，成功后清理快照，保留原文件。文件已消失时正文说明缺失，其他结果照常发送。只有工具预览里有、最终答复未引用的图片，以及本机无法访问的文件不会自动上传。

HTTP(S) Markdown 图片由官方 CLI 获取并上传，普通网页和远程文件链接保留。远程图片无法访问、文件过大或格式被拒时保留队列和错误；不要宣称已发送，上传限制以实时 API 返回为准。

## 管理

Windows 将 `python3 -B` 换为 `python -X utf8 -B`。在 Skill 目录运行，自定义目录在子命令前加 `--runtime-dir`：

```sh
python3 -B scripts/manage.py doctor
python3 -B scripts/manage.py stop
python3 -B scripts/manage.py start
python3 -B scripts/manage.py retry
python3 -B scripts/manage.py uninstall
```

`stop` 暂停并取消自动启动，`start` 恢复，停机期间的结果恢复后补发。`retry` 重置待发项的重试状态，不重发已成功分段。错误指数退避，最多 8 次后阻塞；CLI 审批门禁则立即阻塞，需用户按正式流程解决，不能自动加 `--yes`、切身份或修改安全配置。

`uninstall` 移除后台服务，保留数据和 Skill，重装可续发。用户明确删除待发结果、日志和下载 CLI 时用 `uninstall --purge-data`，不会删除飞书凭证或 Codex 会话；不再需要 Skill 时另行删除其目录。Linux 单元缓存会在下一次 daemon-reload 后消失。

运行目录中 `settings.json` 保存接收 ID、CLI/profile、代理，`state.json` 保存文件偏移、待发正文及发送记录，`seed.json` 保存初始监听点，`notify.log` 轮转保存错误。macOS/Linux 目录权限 700、私有文件 600；Windows 运行目录使用当前用户和 SYSTEM 的 ACL；待发正文和附件在本机保留到成功或用户清除。不要分发这些运行数据或 `~/.lark-cli`。

## 排错

| 现象 | 处理 |
| --- | --- |
| `watcher_running=false` | 看 `doctor` 的日志路径；Windows 另看任务计划程序的 `codex-feishu-notify-<SID>` 任务及退出码；macOS 另看数据目录 `launchd.stderr.log`；Linux 用 `journalctl --user -u codex-feishu-notify.service`。确认 Python 和目录仍可用。 |
| 正文有文件路径但无附件 | 看 `recent_attachment_issues`。`permission_denied` 常见于 macOS 后台不能读取文稿/桌面/下载目录；按安装参考完成系统授权，再用该目录真实文件验证。源码行号引用和代码块示例保持文本。 |
| 服务运行但没有通知 | 在本机完成一轮，检查 JSONL 是否有 `task_complete`、数据目录和排除项是否正确。`test` 只验证发送通道。 |
| 权限或机器人不可用 | 核对发布版本、可见范围、消息和上传权限、ID 所属应用，按 CLI 具体缺项处理。 |
| 超时、HTTP 500/2200 | 检查实际网络和代理，需要时配置 `--proxy`，再 `retry`。 |
| 部分成功后失败 | 已成功部分已落盘，继续原队列，不删除 `state.json` 或反复手工发送。 |
| 换账号后失败 | 核对 CLI/profile 是否仍指向原应用，先处理旧队列，再换接收人或应用。 |

幂等键由会话、轮次、分段生成，配合逐条落盘降低重复概率；极端崩溃且超过飞书幂等有效期时不能保证绝对只发一次。转发没有额外模型用量，但仍使用本机资源、网络和飞书 API。

附件因系统权限限制或在发送前被移动、删除时，正文仍会发送，并在正文末尾说明未附上的附件。不会绕过系统授权；需要补发附件时，先将文件放到通知进程可读目录，再明确要求发送。若整个运行目录不可写或磁盘空间不足，则继续使用队列错误与重试机制。
