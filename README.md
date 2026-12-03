# Agent Skills

[![Validate](https://github.com/Asher-XunZhang/agent-skills/actions/workflows/validate.yml/badge.svg)](https://github.com/Asher-XunZhang/agent-skills/actions/workflows/validate.yml)

可单独安装、验证和分享的个人技能集合。每个技能保留自己的说明、脚本、依赖和版本；以后新增技能仍使用稳定的 `skills/<name>/` 路径。

## 技能目录

| 技能 | 当前版本 | 功能 | 平台与验证 |
| --- | --- | --- | --- |
| [codex-feishu-notify](skills/codex-feishu-notify/SKILL.md) | 1.4.0 | 自动把本机 Codex 最终答复、图片和文件发到飞书；附件合为单个 ZIP，超限用云盘卡片交付 | Windows / macOS / Linux 提供兼容实现；macOS 本版完成实机链路，Windows/Linux 仅离线 CI，范围见[兼容表](docs/compatibility.md) |

完整机器可读索引见 [catalog.json](catalog.json)。兼容声明与实机验证分别记录，CI 通过也不代表已验证后台服务和真实飞书发送。

## 安装第一个技能

在 Codex 中发送：

> 请从 https://github.com/Asher-XunZhang/agent-skills 安装 skills/codex-feishu-notify，然后帮我配置飞书完成通知，需要扫码时告诉我。

也可下载 [codex-feishu-notify v1.4.0](https://github.com/Asher-XunZhang/agent-skills/releases/tag/codex-feishu-notify-v1.4.0) 的 ZIP，解压后阅读 [INSTALL.md](skills/codex-feishu-notify/INSTALL.md)。安装技能与启用通知是两个步骤；首次使用要配置自己的应用和接收人。

安装、升级和版本固定方法见[安装指南](docs/installation.md)。

## 仓库结构

```text
agent-skills/
├── skills/                  # 每个技能完整、自包含的发布源码
│   └── codex-feishu-notify/
├── catalog.json             # 版本、用途、依赖、平台和包哈希
├── docs/                    # 安装、兼容、目录与发布约定
├── templates/skill-template/ # 新技能的最小模板
├── tools/                   # 校验、脱敏检查、测试和打包入口
├── .github/workflows/       # Windows / macOS / Linux 离线 CI
├── AGENTS.md                # 自动化维护规则
├── CONTRIBUTING.md          # 新增和更新技能的方法
└── LICENSE
```

完整约定见[目录设计](docs/structure.md)。ZIP 放在 GitHub Releases，本地构建的 `dist/` 不进入 Git。

## 维护规则

上传前检查技能及附件，不包含个人目录、账号标识、凭证、私有地址、运行配置、日志或真实业务数据；各技能必须说明兼容平台、依赖及实际验证范围。平台通用系统路径和清楚标记的合成示例可以保留。详情见[发布规则](CONTRIBUTING.md)。

```sh
python -m pip install -r requirements-dev.txt
python tools/skill_repo.py validate
python tools/skill_repo.py test
python tools/skill_repo.py build codex-feishu-notify
```

仓库维护工具需要 Python 3.9+；各技能的运行环境以自身说明为准。原创内容采用 MIT，未来引入第三方技能时保留其原有许可和来源。
