# QuietHarness v3.2.0

[English release notes](RELEASE_NOTES.en.md)

QuietHarness 的官方仓库是 `runesleo/quietharness`。上一版的发行记录见 [v3.1.0](https://github.com/runesleo/quietharness/releases/tag/v3.1.0)。

## 开始试用

- 把 [安装指南](install.md) 交给已有的 Claude Code、Codex 或 Cursor，任选一个客户端。先只读检查依赖和预演安装，再在一次性练习目录内应用规则。
- 根据 [首次成功练习](examples/first-success/README.md) 完成一个小任务。十分钟是目标，实际记录完成所需时间。
- 试用后可以提交一份[使用回执](https://github.com/runesleo/quietharness/issues/new?template=quiet-harness-usage-receipt.yml)，记录耗时、是否需要帮助、观察结果和卡点。回执只包含可以公开的证据。

## 本次新增

- [离线 OPC 业务闭环示例](examples/opc-first-workflow/README.md) 用虚构机会演示研究、待审草稿、进程接力及模拟决策。
- 可选的严格验收会检查本地产物的 SHA-256 与下游交接的绑定关系。原有声明检查模式保持兼容。外部事实、模型身份和发布授权各有独立的验证方式。
- 公开 AGENTS 示例和实验性的会话钩子供按需使用。
- 安装指南、只读前置自检和隔离练习共同覆盖首次使用。练习在自己的 Git 目录内初始化，按指南在本地工作区运行。

## 兼容性、隐私与验证

项目级安装器继续拒绝通过符号链接写入项目目录之外。自动回滚无法恢复文件时，会保留恢复副本并告知路径。安装只写入所选范围，使用现有客户端和账号权限。练习与离线 OPC 示例均使用虚构数据，获取源码后可直接运行离线示例。

仓库验证运行 `./scripts/verify.sh`。首用结果以一次真实客户端练习、独立检查所用的文件和测试为准。真人采用请通过公开使用回执观察。
