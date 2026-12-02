# 安装与升级

## 通过 Codex 安装

告诉 Codex 仓库地址和技能目录即可。使用已安装的 `skill-installer` 时，对应参数为：

```sh
python <skill-installer目录>/scripts/install-skill-from-github.py \
  --repo Asher-XunZhang/agent-skills \
  --path skills/codex-feishu-notify \
  --ref codex-feishu-notify-v1.3.1
```

`<skill-installer目录>` 是当前环境实际提供的系统技能目录，不是本仓库的一部分。固定 Tag 便于复现；日常跟随源码可用 `--ref main`。安装目标遵循当前 `CODEX_HOME`，没有设置时使用 `~/.codex`。下一轮对话可发现新技能。

## 通过 ZIP 安装

进入对应技能的 GitHub Release，下载 ZIP 和同名 `.sha256`。核对 SHA-256 后解压，再按技能自己的安装说明操作。不要把整个仓库直接当成一个技能安装。

macOS/Linux 可以用 `shasum -a 256 <文件.zip>`，Windows 可以用 `Get-FileHash <文件.zip> -Algorithm SHA256`，与发布的校验值比较。

`codex-feishu-notify` 提供 `install.command` 和 `install.ps1`，但首次配置仍需要使用者自己的飞书应用、授权及接收人。分发包没有作者的账号配置。

## 升级

先看技能的升级说明和实际兼容范围。安装器发现同名目录会拒绝覆盖，应先备份旧技能目录，再安装目标版本；常驻服务、配置和队列要按该技能的升级流程保留。仅复制技能目录不等于已经升级正在运行的后台程序。

本仓库不默认执行任何系统安装、外部消息发送或账号授权。不要删除运行状态来解决升级冲突。
