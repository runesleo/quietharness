# X 内容发布 Skill：从已审稿到可核验排期

**中文** · [English](README.en.md) · [QuietHarness](../../README.md)

把已审定的 X 原创或引用帖交给现有获准发布器排期，再核对官方回执。解决正文截断、引用错对象、时间错误、提交结果不明和重复提交问题。

本版是独立的文本排期工作流和离线回执比较器，不是另一套发帖平台。真实提交需要用户已有支持该动作的获准发布入口；没有则停在可手动提交的定稿。不连接账号、不上传媒体、不安装调度器或修改其他 Skill。

## 先试一次（无需账号或 API Key）

在本仓库根运行：

```bash
python3 examples/x-publishing/verify.py examples/x-publishing/fixtures/intent.json examples/x-publishing/fixtures/snapshot.json
python3 -B examples/x-publishing/test.py
```

合成样例返回 `verdict=MATCH`、`state=SCHEDULED_MATCH`。反例检查错误正文、引用、账号、时间、媒体、重复结果、陈旧或不完整回读。样例不代表真实排期。

## 实际使用

把整个 `examples/x-publishing/` 目录交给已有 Agent，明确要求按 [SKILL.md](SKILL.md) 执行。若客户端支持 Agent Skills，可按其文档复制到项目级 Skill 目录；不必安装 Core 或覆盖全局配置。实际宿主自动发现和发布器兼容性仍需逐个验收。

示例：“使用 x-publishing，为这条稿件准备 X 原生排期，提交前确认全文、账号、引用和时间，提交后回读官方结果。”

比较器输入见 [intent.json](fixtures/intent.json) 和 [snapshot.json](fixtures/snapshot.json)。前者绑定账号、全文、引用 URL（原创为 null）、零上传媒体、带时区排期时间及本次提交开始时间。后者记录同一账号完整官方预排期列表的观察时间和实际标准化记录。保留原始证据，不用预期字段填补实际缺失。文件不是授权凭证。缺失为 UNKNOWN，冲突或无效输入为 BLOCK；两者均不允许自动重试。

上游仍用已有 [Content Pipeline Skill](https://github.com/runesleo/content-pipeline-skill) 或自己的流程；实际公开回读通过后，才更新原任务 published 状态。[X Reader](https://github.com/runesleo/x-reader) 可用于来源读取，不是写入发布器。

## 边界与反馈

离线 MATCH 仅说明输入严格匹配，不认证外部来源、不证明已经公开发布，也不替代发布前防重、用户批准和平台规则。

请在 [QuietHarness Issues](https://github.com/runesleo/quietharness/issues) 反馈首用场景、实际耗时、卡点和是否愿意复用；不提交账号、真实正文、凭证或私有回执。欢迎 Star 收藏，真实采用与可复现反馈更重要。
