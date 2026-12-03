# 兼容与验证

`catalog.json` 是平台声明的来源。每个技能必须逐项登记 Windows、macOS、Linux，包含是否兼容、验证状态、版本与范围；不支持的平台也不能省略。技能说明还要交代最低运行时、外部工具及账号条件。

| 技能 | macOS | Windows | Linux |
| --- | --- | --- | --- |
| codex-feishu-notify 1.4.0 | 提供支持；本版已验证 launchd、小 ZIP、云盘大包及卡片回读 | 提供支持；1.1.2 有实机记录，1.4.0 尚未完成服务与飞书实机验收 | 提供支持；1.4.0 尚未完成 systemd 与飞书实机验收 |

验证细节见[技能验证记录](../skills/codex-feishu-notify/references/validation.md)。GitHub Actions 在三种系统运行的内容是离线单元测试，不包含账号授权、系统服务注册或真实消息发送。

可用验证状态：

- `live-tested`：记录明确版本的真实系统服务或外部链路验收。
- `offline-only`：只验证离线逻辑。
- `historical-only`：只有旧版本实机记录，当前版本仍待验收。
- `not-tested`：当前版本尚未完成目标环境验证。
- `unsupported`：明确不兼容，`compatible` 必须为 false。

这几个状态描述范围，不是平台质量排名。不要用 CI 通过自动覆盖人工验收记录；新增实机结果时更新 notes、日期和详细证据，公开证据不得包含用户信息。
