# 发布一个技能

每个技能独立发布，不用仓库总版本代替技能版本。下面以已存在的技能为例，发布新版本时替换版本号并更新 catalog。

```sh
python tools/skill_repo.py validate
python tools/skill_repo.py test
python tools/skill_repo.py build codex-feishu-notify
```

`build` 校验清单、包内路径与哈希，输出 ZIP 及同名 `.sha256` 到 `dist/`。原生构建脚本必须接受一个输出 ZIP 路径，只从技能目录读取发布文件。没有脚本时，通用打包器只使用 MANIFEST 中的文件，不扫描其他本机目录。

首次制作或升级版本时，可以用 `build <name> --record-hash` 更新 catalog 的包哈希，随后重新运行 `validate`。它不能代替敏感内容审阅，也不能用于重写已发布版本的包。

提交、审查并推送后，等待同一提交的三平台 CI 结束。再在该提交打版本 Tag，上传核对过的产物：

```sh
git tag -a codex-feishu-notify-v1.3.0 -m "Release codex-feishu-notify 1.3.0"
git push origin codex-feishu-notify-v1.3.0
gh release create codex-feishu-notify-v1.3.0 \
  --verify-tag \
  --title "codex-feishu-notify v1.3.0" \
  --notes-file <发布说明文件> \
  dist/00-00-codex-feishu-notify-v1.3.0.zip \
  dist/00-00-codex-feishu-notify-v1.3.0.zip.sha256 \
  LICENSE
```

Release 说明写清用途、支持平台、验证范围和首次授权要求。不同版本的历史验收不合并成当前版通过。下载 Release 资产并核对 SHA-256，再使用隔离安装目录验证 GitHub 安装路径，避免覆盖本机正在使用的技能。

发布授权由本次实际任务决定；该指南不是自动授权。仓库 CI 只上传临时构建产物，不自动创建公开 Release，也不操作使用者的飞书。
