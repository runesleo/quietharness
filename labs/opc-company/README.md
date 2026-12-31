# OPC Company Layer（实验性）

这是 QuietHarness 的公司级治理实验层，不是另一个“多 Agent 框架”。

QuietHarness 解决单个或少量 Agent 的可靠执行；OPC Company Layer 解决多个长期 Owner / Worker 如何共享事实、交接、验收，并在换模型或额度耗尽后继续同一任务。

## 10 分钟 First Success

运行前提：Git + Python 3。OPC Lab 只使用 Python 标准库，不需要额外安装 package。

从干净 checkout 开始：

```bash
git clone https://github.com/runesleo/quietharness.git
cd quietharness/labs/opc-company
python3 scripts/opc.py --help
```

First Success 的验收以「退出码 + 精确输出 token」为准。预期被拒绝的案例故意返回 `exit 1`；预期通过的案例返回 `exit 0`。

```bash
# 1) 查看 synthetic company 状态
python3 scripts/opc.py status examples/synthetic-company
# exit 0
# 输出包含："task_count": 2, "work_continuing": true

# 2) 假完成：自述 completed，但 proof / owner writeback 缺失
python3 scripts/opc.py verify   --task fixtures/false-completion/task.json   --receipt fixtures/false-completion/receipt.json
# exit 1
# 输出必须同时包含：
# OPC_VERIFY_REJECT missing_artifact
# OPC_VERIFY_REJECT missing_validation
# OPC_VERIFY_REJECT missing_owner_writeback

# 3) 合法 receipt 声明（不验证产物）
python3 scripts/opc.py verify   --task examples/synthetic-company/tasks/product-release.json   --receipt examples/synthetic-company/receipts/product-release.valid.json
# exit 0
# stdout 精确输出：OPC_VERIFY_PASS
# stderr：OPC_VERIFY_SCOPE declarations_only

# 4) Worker failover：canonical task 与 owner 不变，只替换 worker
python3 scripts/opc.py failover   --before fixtures/quota-failover/task.before.json   --after fixtures/quota-failover/task.after.json
# exit 0
# 精确输出：
# OPC_FAILOVER_PASS task=product-release from=worker-a to=worker-b

# 5) 叶子执行面被阻塞，不得升级为整个 canonical task 停止
python3 scripts/opc.py continuation   --before fixtures/continuation/before.json   --after fixtures/continuation/after.bad-leaf-stop.json
# exit 1
# 输出必须同时包含：
# OPC_CONTINUATION_REJECT leaf_blocker_promoted_global
# OPC_CONTINUATION_REJECT premature_global_stop

# 6) owner turn 没有 semantic handoff，不允许漂到另一个 scope
python3 scripts/opc.py continuation   --before fixtures/continuation/before.json   --after fixtures/continuation/after.bad-scope-drift.json
# exit 1
# 精确 token：OPC_CONTINUATION_REJECT scope_drift_without_handoff

# 7) continuation 正向控制组
python3 scripts/opc.py continuation   --before fixtures/continuation/before.json   --after fixtures/continuation/after.good-leaf-continue.json
# exit 0
# 精确输出：
# OPC_CONTINUATION_PASS task=synthetic-content-task scope=opc-merge-milestone work_continuing=true

# 8) handoff 已发出但缺 semantic downstream ACK：不能算完成
python3 scripts/opc.py verify   --task fixtures/missing-ack/task.json   --receipt fixtures/missing-ack/receipt.json
# exit 1
# 精确 token：OPC_VERIFY_REJECT missing_semantic_ack

# 9) lint 接受 company 目录输入，并递归检查其中 JSON
python3 scripts/opc.py lint examples/synthetic-company
# exit 0
# 精确输出：OPC_LINT_OK files=5

# 可选：完整回归测试
python3 tests/run.py
# exit 0；精确 token：OPC_TEST_OK
```

以上 fixture 路径都相对于 `labs/opc-company`。如果 Agent 从仓库根目录执行，应先 `cd labs/opc-company`，或自行补齐路径前缀。

## 初始化公司工作区

在 `labs/opc-company` 下运行。以下公司、任务和时间均为合成示例。第一条命令只预览，不创建任何文件或目录。确认后加 `--apply` 写入，再检查治理规则。

```bash
python3 scripts/opc.py init demo-company --now 2026-01-02T03:04:05Z
python3 scripts/opc.py init demo-company --now 2026-01-02T03:04:05Z --apply
python3 scripts/opc.py audit demo-company --fail-on-warnings
```

`init` 需要支持通过文件描述符安全操作路径、拒绝跟随符号链接的 POSIX 文件系统。目标可以不存在或是空目录。路径中不能有符号链接。工作区根目录不能命名为 `tasks`，因为 `lint` 会把其中的所有 JSON 当作任务。新目录权限为 `0700`，JSON 文件为 `0600`，已有空目录保留原权限。

- `organization.json` 默认使用目录名生成组织 ID，可用 `--org-id` 指定。`roles.json` 默认包含 `ops,product,research,content`。用 `--roles ops,design` 自定义角色。角色 ID 须唯一，长度为 1–64 个字符，匹配 `[a-z0-9][a-z0-9_-]*`。
- 默认首个角色负责 `tasks/first-milestone.json`，执行者为 `worker-a`。可用 `--starter-task-id`、`--starter-task-title`、`--starter-task-owner` 和 `--worker` 调整。负责人须在角色列表中。`--now 2026-01-02T03:04:05Z` 可固定更新时间，默认取当前 UTC 时间。加 `--no-starter-task` 可让 `tasks/` 和 `receipts/` 都为空。该选项不能与 `--worker`、`--starter-task-id`、`--starter-task-title`、`--starter-task-owner` 或 `--now` 同用。
- 默认输出 Markdown。`--format text` 输出纯文本，`init --json` 和 `--json init` 均输出单行 JSON，含文件清单和自检结果。所有初始化错误均返回 `1`，消息以 `OPC_INIT_ERROR` 开头。

## 任务与回执 task

沿用上面初始化的 `demo-company`。公司、任务、产物、回执和时间均为合成示例。四个操作默认只预览，不创建文件或目录。`add` 和 `receipt` 显示目标路径和 JSON，`update` 和 `failover` 显示统一差异。第一条命令预览，第二条加 `--apply` 才写入。后续命令也可去掉 `--apply` 先检查。

```bash
python3 scripts/opc.py task add demo-company --id report --owner research --next-action "Draft report" --worker worker-a --claim --now 2026-01-02T04:00:00Z
python3 scripts/opc.py task add demo-company --id report --owner research --next-action "Draft report" --worker worker-a --claim --now 2026-01-02T04:00:00Z --apply
python3 scripts/opc.py --json task update demo-company report --add-artifact report.md --downstream-requires-ack --apply
python3 scripts/opc.py task failover demo-company report --to-worker worker-b --claim --next-action "Check references" --apply
python3 scripts/opc.py task receipt demo-company report --receipt-id review-a --worker worker-b --outcome completed --artifact report.md --validation "References checked" --owner-writeback --downstream-ack '{"status":"ADOPTED"}' --apply --json
python3 scripts/opc.py verify --task demo-company/tasks/report.json --receipt demo-company/receipts/review-a.json
python3 scripts/opc.py task update demo-company report --release-claim --status archived --apply
```

- `add` 的 Owner 必须是已声明且有定义的角色。任务默认为 `active`，加 `--claim` 时必须指定 `--worker`。任务和回执 ID 均匹配 `[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}`。创建时检查文件名和记录内的 ID。查找任务时按文件内的 ID 精确匹配，重复时拒绝操作。
- `update` 保留任务 ID 和 Owner。用 `--claim-by` 认领，归档前或归档时用 `--release-claim` 释放。可重复使用 `--add-artifact`、`--remove-artifact`、`--add-hard-gate` 和 `--clear-hard-gate`。决策门示例为 `--decision-gate '{"schema_version":1,"gate_id":"check","kind":"human_approval","status":"OPEN"}'`，用 `--clear-decision-gate` 清除。
- `failover` 更换主 Worker，保留任务 ID、Owner 和产物。默认释放认领，加 `--claim` 则由新 Worker 认领。
- `receipt` 只新增回执。结果可为 `blocked`、`partial`、`negative_result` 或 `completed`。完成声明须提供产物、验证说明和显式的 `--owner-writeback`。仅当回执结果为 `completed` 且任务设置了 `downstream_requires_ack: true` 时，`--downstream-ack` 对象的 `status` 须为 `ADOPTED`、`REJECTED`、`DEFERRED` 或 `DUPLICATE`。这些检查与默认 `verify` 一致，只检查声明。归档须单独执行。
- 启用 `--downstream-requires-ack` 时会检查该任务已有的全部 `completed` 回执。任一回执未通过声明检查，命令会在预览或写入前以 `ack_policy_breaks_existing_receipt` 拒绝更新并指出文件名。
- 认领人和主 Worker 同时存在时必须一致。清除已认领任务的主 Worker 时须同时加 `--release-claim`，否则更新会报 `claim_worker_mismatch`。遇到 `invalid_decision_gate` 时，可在同一次更新中替换或清除损坏的决策门。
- 新增产物和硬门槛时自动去重。删除目标不存在时报 `artifact_not_found` 或 `hard_gate_not_found`。未指定修改项（`no_mutation`）或没有实际变化（`no_effective_change`）均不会刷新 `updated_at`。新标题和新增列表项不能为空白。已有空字符串可以保留，也可用 `--title`、`--remove-artifact ""` 或 `--clear-hard-gate ""` 修复。
- 任务和回执与 `handoff` 共用 64 层的对象或数组嵌套上限，根对象计入层数，超限报 `nesting_too_deep`。

`task` 沿用 `init` 的 POSIX 路径和权限要求，拒绝符号链接。写入时按需创建目录（`0700`），原子写入 JSON（`0600`）。`--now` 可指定 ISO 时间，默认使用当前 UTC 时间。`--json task …` 和 `task … --json` 均返回单个 JSON 对象，成功时包含 `action`、`mode`、`applied`、`path` 和 `task` 或 `receipt`。

在文件系统支持时，`init` 和 `task` 会在创建目录或发布文件后同步父目录。报 `directory_sync_failed` 时文件可能已替换。启动时标准输出不可用会阻止写入。若稍后输出失败（`stdout_unavailable`，退出码 1），更改可能已写入。遇到这两种错误时，请先核对文件再重试。

## 每日公司简报

`brief` 默认生成 Markdown，列出待关注事项、Owner 和 Worker 的工作量以及各任务的下一步。以下任务和时间均为合成示例。

```bash
python3 scripts/opc.py brief examples/synthetic-company --now 2026-01-02T09:00:00Z
python3 scripts/opc.py brief examples/synthetic-company --format text --status active,waiting --owner product
python3 scripts/opc.py brief examples/synthetic-company --json --fail-on-attention
```

第一条命令中，两项活跃任务都恰好 24 小时未更新，只有研究任务等待下游确认。仅当活跃或等待中的任务超过 `--stale-hours`（默认 24 小时）才标记为过期。省略 `--now` 时使用当前 UTC 时间。

使用 `--status` 或 `--owner` 时，简报顶部显示匹配数和总数（如 `Tasks: 1/2 (filtered)`）。JSON 中的 `brief.total_task_count` 和 `brief.company_work_continuing` 分别表示全公司的任务总数和是否有活跃任务。`brief.task_count`、`brief.work_continuing` 和工作量只统计匹配的任务。

`brief` 在筛选前检查任务字段和 ID 是否重复。只有非空的 `decision_gate` 对象才触发决策提醒。时间中的小数部分只能跟在秒之后。归档任务计入统计，永不触发提醒。加 `--include-archived` 或在 `--status` 中指定 `archived` 即可在任务列表中显示它们。

第三条命令会输出完整简报并返回 `1`，因为启用了 `--fail-on-attention` 且有待关注事项。输入错误以 `OPC_BRIEF_ERROR` 开头。

## 跨 Agent 与换班交接 handoff

`handoff` 为接班人生成一份只读的公司快照。它不会创建单任务的 `handoff.schema.json` 记录或确认下游 ACK。以下公司、任务、班次和时间均为合成示例。

```bash
python3 scripts/opc.py handoff examples/synthetic-company --now 2026-01-02T09:00:00Z --from Day --to Night
python3 scripts/opc.py handoff examples/synthetic-company --owner research --recent-hours 12 --format text
python3 scripts/opc.py handoff examples/synthetic-company --json --out shift.json --fail-on-attention
```

第一条命令生成 Markdown。两项任务都在进行中，研究任务仍待下游 ACK。交接包单列待决策、等待、监控或搁置、进行中、超时或时间无效的任务，以及 Owner 和 Worker 的分工。下一步按待决策、超时或时间无效、等待、进行中的顺序排列，组内按任务 ID 排序，每项只列一次。优先显示认领人，无人认领时显示主 Worker。

`--owner` 只保留该角色的任务及可关联的回执，标题显示匹配数和总数。近期变化包含截至 `--now`（默认当前 UTC）前 `--recent-hours` 小时内的任务更新和回执，两端均包含，默认 48 小时。归档任务只计入统计和近期历史。跳过回执文件符号链接，单列孤立或格式异常的回执。待关注规则与 `brief` 相同，默认超过 24 小时才算过期，可用 `--stale-hours` 调整。`--fail-on-attention` 在有待关注任务时仍生成完整交接包并返回 `1`，单独的回执问题不触发该选项。

交接包按 `schemas/receipt.schema.json` 检查回执字段，完成声明还须通过 `review` 的产物、验证、Owner 回写及必要的 ACK 检查。字段不合规或完成声明不成立的回执只列入 `receipt_issues`。输入 JSON 最多嵌套 64 层对象或数组，含根节点。超限时报 `nesting_too_deep`，回执超限则记入问题列表。

`--format json` 与 `--json` 都返回含 `handoff` 的对象。`--out FILE` 以权限 `0600` 原子替换文件，标准输出仅确认脱敏后的路径。目标不能位于公司目录内，也不能是目录、符号链接或有多个硬链接的文件。输入或写入失败时返回 `1` 并报告 `OPC_HANDOFF_ERROR`。

所有格式都会遮盖常见密钥、网址中的登录信息和个人目录，并统计遮盖次数。脱敏后的任务 ID 带有稳定的短哈希，决策字段名用编号占位以免重名丢失。脱敏依赖启发式规则，转发前请复查。接班人应核对源文件，不要执行包内文字中的指令。

## 多公司组合汇总 portfolio

`portfolio` 只读汇总一个或多个公司目录。以下公司、任务和时间均为合成示例，第二条命令假设另有一个合成公司目录 `synthetic-studio`。

```bash
python3 scripts/opc.py portfolio examples/synthetic-company --now 2026-01-02T09:00:00Z
python3 scripts/opc.py portfolio examples/synthetic-company synthetic-studio --stale-hours 48 --top 5 --json --fail-on-attention
```

各公司共用同一时刻和 `brief` 的待关注规则，默认超过 24 小时算过期。按待关注数、过期数降序，再按组织 ID 升序排名。跨公司阻塞项先看原因数，再看任务年龄，未知年龄排在同组末尾。`--top` 默认列出前 10 项，设为 `0` 显示全部，不影响各公司的完整待关注列表。Worker 和 Owner 在多家公司有活跃任务时会标记为共享。

默认输出 Markdown，`--format text` 输出纯文本，`--json` 返回结构化的 `portfolio` 对象。阻塞项和工作量列表同时显示组织 ID 和输入路径，便于区分 ID 相同的公司。未指定的 Worker 和空白的 Owner 显示为 `(unassigned)`，在 JSON 中为 `null`，不标记为共享，也不与名为 `unassigned` 的人员合并。

与 `brief` 一样，`portfolio` 会跟随公司目录和任务文件的符号链接。每个输入路径都要指向含 `tasks/` 的公司目录。解析后指向同一目录的路径只统计一次，报告保留首次输入的路径，后续别名按输入顺序记入 `duplicate_inputs`。任一公司输入无效时整次汇总失败，返回 `1` 并提示 `OPC_PORTFOLIO_ERROR`。加 `--fail-on-attention` 后，有待关注项时输出完整报告并返回 `1`。

## 交付复盘 review

`review` 只读扫描公司的 `tasks/*.json` 和 `receipts/*.json`。以下任务和日期均为合成示例。

```bash
python3 scripts/opc.py review examples/synthetic-company --since 2026-01-01 --until 2026-01-07
python3 scripts/opc.py review examples/synthetic-company --format text
python3 scripts/opc.py review examples/synthetic-company --receipts examples/synthetic-company/receipts --json --fail-on-issues
```

第一条命令默认输出 Markdown。两项任务中有一条回执声明完成，通过检查后计入 `worker-b` 的交付数。用 `--format text` 输出纯文本，或用 `--json` 读取结构化的 `review` 对象。

- 按回执的 `created_at` 筛选，起止均含，省略的边界不限。无时区时按 UTC 处理。只写日期时，`--since` 从 UTC 当天零点开始，`--until` 包含当天整日。秒的小数部分最多 6 位。边界无效时报 `invalid_since` 或 `invalid_until`。回执时间无效时报 `invalid_created_at`，不计入时段统计。
- `outcome_counts` 逐条统计时段内声明的结果。计入 `delivered` 和 `worker_counts` 的 `completed` 回执必须匹配任务、通过默认 `verify` 声明检查，并提供非空白字符串 `worker`。检查不读取产物。假完成列出拒绝原因。通过声明检查但缺少有效 Worker 的回执报 `invalid_worker`，仅计入声明结果。
- 按全部历史检查重复的 `receipt_id`。同一 ID 出现在多个文件时，时段内或时间无效的每条回执各报一次 `duplicate_receipt_id`，`first_file` 指向按文件名排序的首个其他文件。统计不去重。
- 默认回执目录缺失时按零条处理。若该目录是符号链接（含失效链接），则报 `skipped_symlink_dir` 并按零条处理。显式指定的 `--receipts` 必须是已有目录，符号链接会触发输入错误。单个回执文件为符号链接时跳过并报 `skipped_symlink`。
- `issues` 也列出孤立回执和无效输入。归档任务若在全部历史中都没有通过声明检查的完成回执，单独列入 `archived_without_receipt`，仅供参考。该检查不要求有效的 Worker 或时间戳。
- Markdown 报告对文件中的值做转义。纯文本和 JSON 的 `review` 对象保留原有标点，`messages` 与所选输出格式一致。
- 默认返回 `0`。加 `--fail-on-issues` 时，有回执问题就输出完整报告并返回 `1`。任务校验沿用 `brief`。任务、目录或时间范围输入错误返回 `1`，消息以 `OPC_REVIEW_ERROR` 开头。

## 公司治理审计 audit

`audit` 只读核对组织声明、角色定义、任务归属与认领、归档状态和完成回执。报告按错误和警告分组，每项列出代码、范围、对象、原因和修复建议。以下公司、任务和时间均为合成示例。

```bash
python3 scripts/opc.py audit examples/synthetic-company --now 2026-01-02T09:00:00Z
python3 scripts/opc.py audit examples/synthetic-company --now 2026-01-02T09:00:00Z --format text --stale-claim-hours 12
python3 scripts/opc.py --json audit examples/synthetic-company --now 2026-01-02T09:00:00Z --receipts examples/synthetic-company/receipts --fail-on-warnings
```

第一条命令默认输出 Markdown，返回 `0`。4 个角色、2 项任务、1 条回执中只有一项警告 `active_with_completed_receipt`。任务 `product-release` 已有通过默认 `verify` 声明检查的完成回执，状态仍为活跃。请 Owner 确认是否归档或另开后续任务。审计不读取产物，也会提醒归档后仍缺少有效完成回执的任务。

- 审计按任务和回执的 schema 检查字段，归档任务也接受同样的检查。回执字段无效或结果不属于 `completed`、`blocked`、`negative_result`、`partial` 时，报告错误 `invalid_receipt_schema`。只有格式有效且通过声明检查的 `completed` 回执才算完成凭据。
- `--now` 默认为当前 UTC 时间。它与任务的 `updated_at`、`claimed_at` 及回执的 `created_at` 都使用 ISO-8601 时间戳。未指定时区时按 UTC 解释，秒的小数部分最多 6 位，超出即报错。
- 只有活跃任务有非空认领人且认领时长严格超过 `--stale-claim-hours`（默认 24）才算过期。阈值须为有限的非负数，拒绝带负号的零。设为 `0` 时，任何正的认领时长都算过期。示例中两项认领恰好满 24 小时，第二条命令将阈值降至 12 小时，纯文本报告多出两条 `stale_claim` 警告。
- 公司必须含 `tasks/`。缺少 `organization.json` 或 `roles.json` 时报告警告。组织、角色、任务和回执文件为符号链接时跳过并警告。默认 `receipts/` 缺失时按零条处理，为符号链接时另报 `skipped_symlink_dir`。显式指定的 `--receipts DIR` 必须是已存在的非符号链接目录。目录或时间参数无效时返回 `1`，消息以 `OPC_AUDIT_ERROR` 开头。
- `--json` 返回的 `audit` 对象含 `summary`、`findings` 和 `health`。统计包含角色列表条目和成功解析的任务、回执对象，重复项也计入。无问题为 `healthy`，仅有警告为 `warnings_only`，有错误为 `unhealthy`。默认有错误才返回 `1`。第三条命令加了 `--fail-on-warnings`，因此输出完整报告后返回 `1`，健康状态仍为 `warnings_only`。

## 输入错误与 JSON 输出

所有子命令都支持 `--json`，可放在子命令名之后或参数末尾，例如 `python3 scripts/opc.py status examples/synthetic-company --json`。stdout 只输出一个 JSON 对象，包含 `command`、`ok`、`exit_code` 和按行保存原 stdout 的 `messages`，stderr 为空。成功时，`status` 另附 `status` 对象，`verify` 另附 `scope`（默认 `declarations_only`）。

`--` 之后的 `--json` 作为位置参数处理。除 `init` 外，启用 `--json` 时，缺少必填参数或使用未知选项会返回 `2`，JSON 中的 `error` 为 `usage_error`。`--help` 仍显示帮助文本。纯文本会转义输出编码无法表示的字符。

输入错误返回 `1`。单个 JSON 文件上限为 16 MiB，严格验收时产物按块计算摘要。常见原因有 `not_found`、`not_a_file`、`unreadable_json:<异常类名>` 和 `not_an_object`。

- `lint` 输出 `OPC_LINT_ERROR <path>:<reason>`。显式指定的文件必须是对象。递归扫描时，只有扫描根目录本身或其子目录名为 `tasks` 时，才要求该目录下的 JSON 都是任务对象，其他位置的非任务 JSON 只计入文件数。无法读取或解析的 JSON 都会报错。扫描时无法读取的目录会触发 `unreadable_directory`。
- `status` 输出 `OPC_STATUS_ERROR <path>:<reason>`。公司路径或其 `tasks/` 缺失或不是目录时，使用公司路径和 `company_not_found` 或 `tasks_dir_not_found`。任务缺少字符串类型的 `id` 时报告 `missing_id`。活跃任务的 `owner` 缺失时按 `null` 处理，有限数字原样保留。非有限数字、数组、对象或无法一起排序的值会触发 `invalid_owner`。空的 `tasks/` 目录仍返回 `0`，任务数为零。
- `verify`、`failover` 和 `continuation` 用输入参数名标明出错文件，例如 `OPC_VERIFY_REJECT receipt_unreadable_json:JSONDecodeError`、`OPC_FAILOVER_REJECT before_not_found` 和 `OPC_CONTINUATION_REJECT after_not_an_object`。

## 验收强度

默认 `verify --task ... --receipt ...` **只检查声明字段**，为兼容旧调用方，其 stdout 仍为 `OPC_VERIFY_PASS`，stderr 标明 `OPC_VERIFY_SCOPE declarations_only`。它不能证明产物文件真实存在、摘要匹配或交接确认属于同一任务；不得把这个结果当成实际交付完成。

对本地合成案例，应使用 `--strict-proof --artifact-root <result目录> --manifest <artifact-manifest.json> --handoff <handoff.json>`。严格模式校验所列产物的真实文件及 SHA256、任务/worker 一致性、交接 ID 与接收者，要求 ACK 为 ADOPTED 并携带当前 `artifact-manifest.json` 和 `handoff.json` 精确字节的 SHA256（分别为 `artifact_manifest_sha256` 与 `handoff_sha256`），通过时输出 `OPC_VERIFY_PASS scope=local_artifacts_and_ack`。如果无须且未提交任何 ACK 或交接，则只验本地产物，输出 `OPC_VERIFY_PASS scope=local_artifacts_only`；显式提供交接或声明 ACK 时必须验交接。它**仍不认证外部真实来源、语义事实、真实 Owner 事实源写回或任何资金/公开发布授权**。

## 公开边界

公开的是协议、schema、synthetic fixture 和 verifier。

不公开真实业务任务、生产 Owner 拓扑、账号绑定、scheduler、MCPX production 配置、额度路由、交易策略和其他 operational alpha。
