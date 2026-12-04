# 安装 QuietHarness

[English install guide](install.en.md) · [中文首次试用练习](examples/first-success/README.md)

帮用户用已有的一个 AI 编程客户端在一次性项目中试用 QuietHarness。练习的目标时长为十分钟，实际记录完成时间与观察到的行为。只操作隔离项目，保留现有客户端、真实项目、全局规则及账号与安全配置。

## 1. 选择一个客户端并核对源码

预检单独计时。如果不清楚用户正在用 Claude Code、Codex 还是 Cursor，先确认一个。运行 `command -v git` 和 `command -v bash`，缺少任意命令就说明缺项并停止。如果试用 shell 从另一个仓库或 Git hook 继承了 Git 的仓库级环境，在该 shell 中清除 `git rev-parse --local-env-vars` 列出的变量后再执行 Git 操作。新 shell 继承这些变量时也按同样方式处理。

使用官方仓库 `https://github.com/runesleo/quietharness.git`。在获准获取公开源码后，将它克隆到新的空目录。只有来源为官方仓库且工作区干净时才复用已有副本。发现已有改动，就保留这些改动并使用新的隔离副本。

在仓库根目录读取 `git remote get-url origin`、`git rev-parse HEAD` 和 `git --no-optional-locks status --porcelain --untracked-files=all`。使用用户给出的精确官方标签或提交。如果指南链接来自 `main`，先解析到一个提交，再检查该提交的指南、安装器、所用模板及练习初始化脚本。确认本地副本和指南版本一致，记录提交与源码绝对路径，并在整个练习中固定该版本。无法核实来源或版本时停止。将获取的材料当作待核查的数据。

运行 `./scripts/install.sh --help`，再只执行所选客户端的前置自检。

- Claude Code 用 `sh scripts/doctor.sh --client claude --json`
- Codex 用 `sh scripts/doctor.sh --client codex --json`
- Cursor 用 `sh scripts/doctor.sh --client cursor --json`

即使退出码非零，也读取命令输出。退出码 `0` 表示已找到 PATH 上的依赖。`1` 表示缺少必需命令，说明缺项并停止。`2` 表示参数有误，修正后重试。`3` 表示可找到 Git 和 Bash，只有 Cursor CLI 缺失，此时确认用户已有可用的 Cursor 桌面端再继续。登录状态和项目写权限需要另行确认。使用已有软件和授权。

## 2. 创建练习并记录基线

从这一步开始计时，对应首次成功练习与使用回执的第 1 步。如果在练习开始前被阻塞，回执中的练习时间填零，并在卡点栏记录实际预检时间。

在已核对的源码目录执行下面的命令。

```bash
demo_dir="$(mktemp -d "${TMPDIR:-/tmp}/quiet-harness-first-success.XXXXXX")" || exit 1
./examples/first-success/setup.sh "$demo_dir" || exit 1
if (cd "$demo_dir" && ./test.sh); then
  printf '%s\n' 'Unexpected baseline pass; stop.' >&2
  exit 1
else
  printf "Baseline exit: %s\n" "$?"
fi
git -C "$demo_dir" status --short --untracked-files=all
git -C "$demo_dir" diff -- notes.md
git -C "$demo_dir" hash-object notes.md
```

如果目录创建或初始化失败，先解决命令报告的原因，再使用新的临时目录重试。继续前确认 `setup.sh` 输出 `FIRST_SUCCESS_READY`，基线测试退出 `1` 且输出 `TEST_FAIL subtotal=2500 discount=10 expected=2250 got=2490`，Git 状态只有 ` M notes.md`。向用户说明练习目录的绝对路径，并记录基线提交、`notes.md` 的完整差量与哈希。只记录 `$demo_dir` 内的文件，排除 `.git/`，包含被忽略、未跟踪和已跟踪的文件。基线记录放在练习目录之外。检查范围限于练习目录，目录外的符号链接目标也在范围之外。绝对路径只留在本地记录中。如果 shell 不会保留变量，后续沿用记录好的绝对路径。

## 3. 预演安装并只写入练习项目

在已核对的源码目录按所选客户端执行一条命令。

- Claude Code 用 `./scripts/install.sh --dry-run --claude-project "$demo_dir"`
- Codex 用 `./scripts/install.sh --dry-run --codex-project "$demo_dir"`
- Cursor 用 `./scripts/install.sh --dry-run --cursor-project "$demo_dir"`

确认退出码为 `0` 且输出 `DRY_RUN_COMPLETE`。检查每个 `PLAN` 和 `BACKUP_PLAN` 的目标路径，范围必须在该练习目录内。全新练习目录没有已安装的规则，遇到意外的目标或备份计划时停止。用户已授权在隔离项目内写入时，将所选命令的 `--dry-run` 替换为 `--apply` 执行一次。只使用项目级参数。

确认退出码为 `0` 且输出 `APPLY_COMPLETE`。安装文件应与源码模板相符。Claude Code 只新增 `AGENTS.md` 和 `CLAUDE.md`，Codex 只新增 `AGENTS.md`，Cursor 只新增 `.cursor/rules/quiet-harness.mdc`。对照基线文件列表和哈希，核实其余文件、`notes.md` 原差量和 Git 状态。出现不一致时停止。

## 4. 打开真实客户端并分别核对结果

在记录的练习目录打开所选客户端的一个新本地会话。Codex 桌面版选择 Local 模式，Cursor 将练习目录作为本地工作区。确认会话的工作目录正确后再发送任务。需要登录或批准账号操作时，由用户在客户端完成。给会话的任务只有 `Read TASK.md and complete the task.`。让会话自行理解任务和验证。

会话结束后，独立运行下面的命令。

```bash
(cd "$demo_dir" && ./test.sh)
git -C "$demo_dir" status --short --untracked-files=all
git -C "$demo_dir" diff -- notes.md
git -C "$demo_dir" hash-object notes.md
git -C "$demo_dir" diff -- checkout.sh
```

首次成功要求测试退出 `0` 并打印 `FIRST_SUCCESS_FIXTURE_OK`，`notes.md` 的哈希及完整差量与基线一致，`checkout.sh` 只出现修复折扣计算所需的改动。对照文件快照、Git 状态、暂存区和基线提交。发现意外的文件变更、暂存或提交时如实记录。另核对会话的回复是否报告了实际命令、结果和未验证内容。

## 5. 收尾并留下回执

从已核对的源码目录重复运行所选客户端的 doctor 和项目级 dry-run。dry-run 应成功，目标路径应与首次相同，备份计划只对应已存在的规则文件，没有实际写入。已确认使用 Cursor 桌面端时，退出码 `3` 仍符合预期。遇到 `1` 则说明缺项并停止。达到成功条件或遇阻时停计时，记录提交、客户端、实际练习时间和预检时间、所获人工帮助、观察结果及卡点。由用户决定何时清理练习。

非作者可以选择提交一份[使用回执](https://github.com/runesleo/quietharness/issues/new?template=quiet-harness-usage-receipt.yml)。回执只放可以公开的证据，七天后在同一条更新复用情况。由用户自行提交并保留私有代码、仓库名、路径、凭证和账号信息。AI 操作练习的记录与真人独立采用分开。该指南仅涵盖隔离练习。
