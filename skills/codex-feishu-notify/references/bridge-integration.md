# 与 cc-connect 协调每轮通知

## 安装范围

通知 Skill 可独立安装，不启动消息接收机器人，也不修改 cc-connect。自然语言会话路由、限时等待、显式分支和空闲释放由另外部署的 cc-connect 扩展提供。支持本协议的路由版本为 `v1.5.3-router.3`。

未检测到登记协议时，保留 v1.1.2 的 `excluded_originators` 行为，默认过滤 `cc-connect-codex-agent` 创建的会话。此兼容方式无法准确区分旧会话后来由哪一端发起的轮次；完整的每轮去重需要桥接同时支持下述协议。

## 自动发现

默认读取 `$CODEX_HOME/integrations/cc-connect/registry.json`，内容须为：

```json
{"schema":1,"owner":"cc-connect","per_turn":true}
```

桥接在自己的 `[projects.agent.options]` 中设置 `completion_registry` 为此目录的绝对路径。通知器通过 `settings.json` 的 `bridge_registry` 可覆盖路径；两边须指向同一目录。凭证、接收人、代理、项目目录和会话日志不写进分发包。

`doctor` 的 `per_turn_bridge_dedupe: true` 只表示协议标记有效。部署后还须验证同一 session 的“桥接轮次跳过、桌面轮次发送”，不能只看服务进程或此标记就认定去重已验收。

## 每轮登记

桥接用 UTF-8 编码 `thread_id + NUL + turn_id`，取 SHA-256 小写十六进制，写入 `turns/<hash>.json`。记录为原子替换，目录和文件按本机私有权限创建：

```json
{"schema":1,"owner":"cc-connect","thread_id":"thread-fixture","turn_id":"turn-fixture","owner_pid":123,"state":"pending","updated_at":"2026-11-27T00:00:00Z"}
```

登记中只保存轮次身份、桥接进程 PID、时间和发送状态，不保存答复、附件、飞书身份或凭证。

1. 桥接调用 `turn/start` 前写入 `starting/` 标记，在 `turn/started` 通知或 RPC 响应到达时登记 `pending`；通知器为尚未登记的完成事件默认等待 5 秒，避免完成记录先落盘造成重复。
2. 桥接收到最终结果，并确认最终消息发送成功后，将该轮次写成 `delivered`。通知器记录已由桥接处理，不再发送。
3. 桥接明确发送失败，写成 `failed`，通知器用原有富文本、图片和附件流程发送到已配置的通知接收窗口。
4. `pending` 在通知器首次观察完成事件后，默认最多等待 180 秒，仍未确认则尝试补发。网络发送和本地确认不能组成一个事务；进程在发送成功后、确认落盘前退出时，补发可能重复。这是尽力恢复，不承诺严格一次送达。

等待归属确认不消耗网络重试次数；原有八次重试、审批门禁、发送分段检查点和幂等键保持不变。`bridge_claim_grace_seconds` 和 `bridge_delivery_timeout_seconds` 可在通知配置中调整，修改后用 `start` 重启。

未登记的轮次按普通桌面完成处理，不再按会话最初的 `originator` 排除。因此桌面创建的会话可由桥接续接，桥接创建的会话也可回桌面继续。

## 升级与会话策略

安装时保留 `armed_at`、读取偏移、已发送记录和待发队列；首次读取旧缓存时重新判断元数据中的子代理标记，不回退文件偏移，不补发旧结果。不改变应用、接收人、profile、授权和 Codex 全局设置。

推荐桥接项目配置：`reset_on_idle_mins = 0`、`agent_session_idle_timeout_mins = 2`、`natural_session_route_wait_seconds = 120`。正常一轮结束后空闲释放进程，仍保存原 session ID；遇占用限时等待。超时只提供“继续等待 / 创建分支继续 / 取消”，收到明确分支选择才调用 `thread/fork`。等待和候选保存在桥接内存中，服务重启后需重新发送请求，不会在重启后突然执行旧指令。
