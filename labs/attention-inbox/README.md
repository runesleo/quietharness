# Attention Inbox Lab

A small, deterministic human-attention layer for AI agents.

The problem is not that agents cannot keep working. The problem is that humans get interrupted by the wrong things: routine completions, internal `waiting_for_user` flags, stale status changes, or duplicate alerts. Meanwhile real decisions and real risks can be buried.

Attention Inbox turns agent/task events into one of three outcomes:

```text
SUPPRESS
RISK_ALERT
ACTION_REQUIRED
```

It is deliberately **not** a task database, scheduler, queue, router, or new control plane. Canonical task state stays where it already lives. This lab is only a derived attention surface over existing task/receipt/event outputs.

## 10-minute first success

Requires Python 3.9+ (standard library only).

From `labs/attention-inbox`:

```bash
python3 scripts/inbox.py check fixtures/decision-required.json
# exit 0
# ATTENTION_EVENT_VALID

python3 scripts/inbox.py render fixtures/internal-waiting.json
# exit 0
# SUPPRESS reason=no_concrete_user_decision

python3 scripts/inbox.py render fixtures/decision-required.json
# exit 0
# ACTION_REQUIRED task=synthetic-release gate=publish_release

python3 scripts/inbox.py render fixtures/risk-alert.json
# exit 0
# RISK_ALERT task=synthetic-worker-health severity=high

python3 scripts/inbox.py render fixtures/completion.json
# exit 0
# SUPPRESS reason=routine_completion

python3 scripts/inbox.py batch fixtures/events.jsonl
# exit 0
# output contains one duplicate suppression token

python3 tests/run.py
# exit 0
# ATTENTION_INBOX_TEST_OK
```

## Attention briefing with `digest`

Run from `labs/attention-inbox`. Tasks and timestamps below are synthetic.

```bash
python3 scripts/inbox.py digest fixtures/events.jsonl
python3 scripts/inbox.py digest fixtures/events.jsonl --format markdown --include-suppressed
python3 scripts/inbox.py digest - --min-severity high --json < fixtures/events.jsonl
```

`digest` reads a JSONL file, `-`, or `/dev/stdin` and renders a prioritized human briefing: `ACTION_REQUIRED` first, then `RISK_ALERT`, each sorted by severity (`critical` → `low`), timestamp, and input order. When nothing actionable or risky remains and input has no errors, it prints `All clear`.

- `--min-severity` accepts `low` (default), `medium`, `high`, or `critical`. Events are validated, deduplicated, and classified with the same rules as `batch` before severity filtering. Suppressed reasons are always summarized; pass `--include-suppressed` to list individual suppressed items.
- `--json` is an alias for `--format json`. It prints one UTF-8 JSON object containing `status`, `counts` (including `filtered_out`), `suppressed_by_reason`, `action_required`, `risk_alerts`, `suppressed`, and `invalid`.
- Invalid lines keep their 1-based line numbers; read or UTF-8 failures are recorded in top-level `errors`. Any error preserves earlier results and exits 1.

## 用 `diff` 比较两份快照

在 `labs/attention-inbox` 下运行。以下示例中的任务和时间均为合成数据。第一个文件是旧快照，第二个是新快照。任一快照可用 `-` 从标准输入读取，但不能同时指定两个 `-`。命令只读，报告写到标准输出。

```bash
python3 scripts/inbox.py diff fixtures/events.jsonl examples/adapter-output.jsonl \
  --now 2026-10-08T12:00:00Z --format markdown
python3 scripts/inbox.py diff fixtures/events.jsonl examples/adapter-output.jsonl \
  --now 2026-10-08T12:00:00Z --sla-hours 12 --sla-hours-by-severity critical=1,high=4 \
  --json --fail-on-new --fail-on-overdue
```

每份快照独立沿用 `batch` 的校验、去重和分类规则。同一 `dedupe_key` 和 `source_revision` 只取第一条有效记录。版本可以是字符串或哈希，因此按文件顺序取去重后的最后一条记录。请把更新放在旧版本之后。最后一条为 `SUPPRESS` 时，该键不再需要关注。

按 `dedupe_key` 对齐两份快照中的 `ACTION_REQUIRED` 和 `RISK_ALERT`。每个键只进入一个变化分组。

- `new` 和 `resolved` 分别表示只在新快照或只在旧快照中需要关注，包括从静默转为提醒或因完成而静默。
- 风险转为待决策记为 `escalated`，反向记为 `deescalated`。分类不变时，按严重程度的升降判断升级或降级。
- 分类和严重程度都没变时，摘要、决策门标识或问题有变化记为 `changed`，否则记为 `unchanged`。仅版本或时间变化不会触发 `changed`。

新快照中仍需关注的事项按 `--now` 减去当前记录的 `occurred_at` 计算等待小时数。默认使用当前 UTC 时间。未来时间按 0 小时计算，无法解析的时间单列在 `unknown_age`，不判超时。各组先按严重程度从高到低，再按等待时间从长到短（未知排最后），最后按键排序。已解决项用旧记录排序。

`--now` 和 `occurred_at` 共用以下时间格式，数字均为 ASCII。合成示例 `20300101T120000+0800` 与 `2030-01-01T04:00:00Z` 表示同一时刻。

- 日期为 `YYYY-MM-DD` 或 `YYYYMMDD`。仅有日期时按 UTC 零点计算。
- 日期后可用大写 `T` 或一个空格接时间，格式为 `HH:MM`、`HH:MM:SS`、`HHMM` 或 `HHMMSS`。秒后可用小数点或逗号接 1 至 6 位小数，超出微秒精度即无效。
- 时间后可接大写 `Z`、`±HH`、`±HHMM` 或 `±HH:MM`，省略时区按 UTC 处理。时间和偏移量的小时均为 00–23，分、秒为 00–59。日期及转换后的 UTC 时间必须有效。无效的 `--now` 会报参数错误，无效的事件时间归入 `unknown_age`。

SLA 默认 24 小时。`--sla-hours` 统一设置，`--sla-hours-by-severity` 覆盖指定级别，均须为有限正数。每个级别只能指定一次。按精确时长比较，严格超过 SLA 才列入 `overdue`，恰好相等不超时。仅展示时舍入，极短的超时时长在文本和 Markdown 中以微秒显示，JSON 仍以小时表示。两个时长分组可与变化分组重叠。

默认输出文本。`--format markdown` 转义事件字段中的 Markdown 和 HTML 标记。`--json` 等同于 `--format json`，即使重复指定 `--format` 也不能与其他格式混用。JSON 包含 `status`、`now`、`counts`、各组列表、带输入名和从 1 开始行号的 `invalid`，以及文件读取或编码错误 `errors`。输入有误时报告仅反映已读取的有效记录，退出码为 1，请先修复输入再判断变化。参数错误也返回 1。输入有效时默认返回 0，指定的 `--fail-on-new` 或 `--fail-on-overdue` 条件命中时，输出完整报告后返回 1。

## 用 `triage` 汇总多路提醒

在 `labs/attention-inbox` 下运行。示例中的任务、来源和时间均为合成数据。命令只读，`channel` 仅在报告中标注建议渠道，不发送通知，也不回写任务。

```bash
python3 scripts/inbox.py triage fixtures/events.jsonl examples/adapter-output.jsonl \
  --policy examples/policy.example.json --now 2030-01-02T00:00:00Z
python3 scripts/inbox.py triage fixtures/events.jsonl - --format markdown \
  --include-suppressed --max-interrupts 1 < examples/adapter-output.jsonl
python3 scripts/inbox.py triage fixtures/events.jsonl --json --fail-on-interrupt
```

按参数顺序逐行读取一个或多个 JSONL 文件，忽略空行，最多用一次 `-` 读取标准输入。所有输入共用一份去重记录。同一 `dedupe_key` 和 `source_revision` 首次有效的投递生效，重复投递记为 `duplicate`。与 `diff` 一样，请将新版本放在旧版本之后。新版本会取代该键之前的提醒（`superseded`），即使之后重放旧版本也不会恢复提醒。最新分类为 `SUPPRESS` 的键不再活跃。

不传策略时，所有活跃提醒都进入 `interrupt`。可从[合成策略](examples/policy.example.json)开始修改，字段见[策略契约](schema/inbox-policy.schema.json)。最小策略为 `{"schema_version": 1}`。每条静音或路由规则至少指定一个匹配条件，所有条件须同时满足。各列表内的 `id` 必须唯一。策略中任意层级的 JSON 对象都不能有重复键。处理顺序如下。

1. `mutes` 取首条匹配的有效静音，放入 `muted`。`max_severity` 包含指定级别。省略 `until` 表示长期有效，到达或超过该时刻时跳过并列入 `expired_mutes`。`until` 和 `--now` 沿用上文的时间格式，默认按当前 UTC 时间评估。
2. `rules` 取首条匹配的规则。`min_severity` 包含指定级别，`task_ref_prefix` 按前缀匹配，其他字段按值匹配。`suppress` 进入 `suppressed`，`defer` 进入延后列表，`interrupt` 和未匹配项继续检查静默时段。
3. `quiet_hours` 从 `start` 起生效，到 `end` 即结束。两者用不同的 `HH:MM`，支持跨午夜。`timezone` 默认为 UTC，也可用 `Z` 或固定偏移 `±HH:MM`、`±HHMM`、`±HH`。时段内仅放行 `allow_severities`（默认仅 `critical`）或 `allow_kinds`（默认空）命中的提醒，其余延后。
4. 先排待决策，再排风险。各类按严重程度降序、发生时间升序（未知排最后）、键和事件 ID 升序排列。`max_interrupts` 限制立即提醒数，默认不限，命令行 `--max-interrupts` 可覆盖，均须为正整数。超额项延后并标记 `interruption_budget_exceeded`。

默认文本和 `--format markdown` 仅在加上 `--include-suppressed` 时展开静默明细。`--json` 等同于 `--format json`，始终包含四个分组、过期静音、按输入统计的 `by_input` 和按事件来源统计的 `by_source`。`raw_events` 统计读到的非空行，`active_keys` 统计策略处理前仍需关注的键。每条有效记录只计入一个分组，重复、被替代和常规静默的记录都计入 `suppressed`。降噪率为有效记录中未进入 `interrupt` 的百分比，无有效记录时为 0.0%。

参数或策略无效时退出码为 1。输入有误时保留有效结果，在 `invalid` 中标明输入和从 1 开始的行号，遇到无效 UTF-8 行时继续处理同一输入的后续行。读取或编码错误另列在 `errors`，退出码为 1。输入有效时默认返回 0。指定 `--fail-on-interrupt` 且最终仍有立即提醒时，打印完整报告后返回 1。

## 用 `decide` 记录选择，用 `reconcile` 核对结果

在 `labs/attention-inbox` 下运行。以下事件、任务、标识和时间均为合成数据。两个命令都只读，结果写到标准输出。`DECISION_RECORDED` 表示已输出一条[决策记录](schema/inbox-decision.schema.json)。保存记录、回写任务和恢复执行仍由原系统负责。

```bash
python3 scripts/inbox.py decide fixtures/decision-required.json \
  --task-ref synthetic-release --gate-id publish_release --expected-revision 4 --action hold

set -o pipefail
python3 scripts/inbox.py decide fixtures/events.jsonl --event-id evt-batch-1 \
  --expected-revision 1 --action hold --actor synthetic-reviewer \
  --decided-at 2026-10-06T14:12:00Z --format jsonl \
  | python3 scripts/inbox.py reconcile fixtures/events.jsonl --decisions - --format markdown

python3 scripts/inbox.py reconcile fixtures/events.jsonl examples/adapter-output.jsonl \
  --decisions examples/decisions.example.jsonl --json --fail-on-pending --fail-on-conflict
```

管道示例得到 1 项 `resolved`。最后一条命令用[合成决策](examples/decisions.example.jsonl)核对两个来源，得到 2 项 `resolved`。两个命令都按输入顺序跨文件处理事件。对同一个 `dedupe_key`，每种版本只处理第一次出现的记录，后续新版本替换当前状态。版本同时比较类型和值，整数 `1` 与字符串 `"1"` 是两个版本。例如，后者的完成事件会关闭前者的待决策项，再次收到前者也不会重开。事件和决策输入合计最多用一次 `-` 读取标准输入。

- 事件 JSONL 每行最多 1 MiB（不含行尾换行符）。`decide` 也接受单个多行 JSON 事件对象，从首个非空行起累计最多 1 MiB（含换行符）。事件和决策都拒绝任意层级的重复键和孤立代理码点。只有空格、制表符、回车和换行组成的空行才会跳过。
- 待决策事件的 `event_id`、`task_ref`、`dedupe_key`、`gate_id` 和每个允许的操作都必须是非空白文本，不能含控制字符或 BOM。不符合决策文本要求的可选来源和归属信息（`source`、`owner`）在生成决策时省略。版本 `source_revision` 可以是符合上述要求的文本，或 −9007199254740991 至 9007199254740991 之间的 JSON 整数（含两端）。JSON Schema 按数值判定整数，命令行还检查原始写法，拒绝 `1.0`、`1e0` 等小数或指数形式。
- `decide` 接受一个或多个事件文件。至少指定 `--event-id`、`--dedupe-key`、`--task-ref` 之一，可加 `--gate-id`。所有条件合起来必须选中唯一的活跃 `ACTION_REQUIRED`。必填的 `--action` 须在允许列表中。`--expected-revision` 按文本精确核对，输出保留版本原有类型。
- 可加 `--actor`、`--note`、`--channel` 和 `--decision-id`。`--decided-at` 沿用 `diff` 的时间格式，默认取当前 UTC 时间。默认 ID 由除 ID 本身以外的全部决策字段确定，包括时间和可选的 `actor`、`note`、`channel`、`source`、`owner`。即使只改备注也会生成新 ID。`--format jsonl` 只在成功时输出一行紧凑 JSON，失败信息写到标准错误。
- `reconcile` 读取事件 JSONL 和一个或多个 `--decisions FILE`。按键查找当前事件，未知键、已静默或仅剩风险的键归入 `orphaned_decisions`。依次核对任务、决策门、版本（含类型）、事件 ID 和允许的操作。任务、门或操作不符归入 `rejected_decisions`，版本或事件 ID 不符归入 `stale_decisions`。
- 所有决策文件共享一个 ID 表。首次通过格式校验的记录确定该 ID 的全部字段。字段顺序和 JSON 排版不影响比较。相同 ID 和内容只保留一份，按首次出现顺序处理，报告顶层的 `duplicate_count` 统计全部重复次数。同一 ID 的任一字段发生变化（包括增删备注）都会使后来的记录被拒，列入 `invalid_decisions`，原因为 `decision_id_reuse`。该记录不会解决其他任务，报告状态为 `invalid`，即使未指定失败选项也返回 1。
- 当前有效选择一致时归入 `resolved`，列出操作、决策 ID、决策人、最近决策时间和完全重复的记录数。选择不同归入 `conflicted`，保留全部冲突记录。没有有效选择归入 `pending`，附上对应的过期和被拒记录。
- `--min-severity`（默认 `low`）筛选以上三组和 `risk_alerts`，过滤数见 `filtered_out`。过期、被拒和无对应待决策项的记录仍完整列出。`suppressed_count` 包含重复、被替代和常规静默的事件。默认文本，可选 `--format markdown`。

文本输出用 JSON 引号和转义显示字符串，用数组显示列表。单值选项不能重复，`--decisions` 可多次指定。两条命令都支持 `--json`（等同于 `--format json`，两者互斥）。参数错误返回 2。输入无效返回 1，`decide` 不生成决策，`reconcile` 保留有效结果，在 `invalid_events` 和 `invalid_decisions` 标明文件、从 1 开始的行号和原因，读取或编码错误另列在 `errors`。正常返回 0。核对时可组合 `--fail-on-pending`、`--fail-on-conflict`、`--fail-on-stale` 和 `--fail-on-rejected`，任一指定分组非空时输出完整报告后返回 1。

## 用 `stats` 分析提醒噪声和策略影响

在 `labs/attention-inbox` 下运行。以下任务、来源和时间均为合成数据。命令只读，结果写到标准输出。可按顺序传入多个 JSONL 文件，标准输入用 `-` 或 `/dev/stdin`，最多一次。若用 `--policy /dev/stdin` 读取策略，事件必须从文件读取。

```bash
python3 scripts/inbox.py stats fixtures/events.jsonl --top 3
python3 scripts/inbox.py stats fixtures/events.jsonl - --format markdown \
  --since 2026-10-06T00:00:00Z --until 2026-10-12T23:59:59.999999Z \
  --tz +08:00 < examples/adapter-output.jsonl
python3 scripts/inbox.py stats fixtures/events.jsonl examples/adapter-output.jsonl \
  --policy examples/policy.example.json --now 2030-01-02T00:00:00Z --max-interrupts 1 --json
```

第一条命令读取 3 条有效事件。一次重复投递和一次常规完成都被静默，剩下 1 条待决策提醒，基线降噪率为 66.7%。

- **统计范围**。`summary` 和 `breakdowns.by_input` 的原始行数（忽略空行）、有效数和无效数覆盖全部输入。可单独或同时指定 `--since`、`--until`，两端均包含，时间格式同 `diff`。先按 `occurred_at` 筛选，再按 `triage` 的输入顺序跨文件去重、替代和分类。时间无法解析的有效事件计入 `summary.window.unknown_timestamp_events`，不参与日期和小时统计。指定任一边界时，这些事件也计入 `filtered_out_by_window` 并排除在窗口外。
- **基线和排名**。`unique_keys` 包含窗口内已静默的键。基线提醒数为仍有效的待决策和风险提醒之和，提醒率与降噪率分别为提醒数和静默数占窗口内有效事件的百分比。分母为零时返回 0.0%。来源按静默数、总数降序，任务和负责人按总数、提醒数降序，决策门和静默原因按次数降序，同分按名称升序。重复和被替代的事件归入各自原始来源和发生时间。
- **决策门**。`breakdowns.by_gate` 只统计窗口内最终仍有效的 `ACTION_REQUIRED` 事件，计数之和等于 `summary.baseline.action_required`。重复投递、被后续修订或完成事件替代的决策和其他静默事件均不计入。
- **时间分布**。`cadence` 按日及小时汇总非空时段，并列出提醒最多的所有小时。没有提醒时峰值列表为空。`--tz` 默认为 UTC，接受与 `quiet_hours.timezone` 相同的固定偏移（如 `Z`、`+08:00`、`-0500`），仅影响分桶。窗口时间统一显示为 UTC。若换算后本地年份超出 0001–9999，事件仍参与基线统计，并计入窗口和时间分布的未知时间数。`cadence.unknown_timestamp_events` 只计窗口内时间无法解析或本地日期越界的事件。按日和按小时的总数都等于 `in_window_events` 减去该值。
- **策略试算**。未指定 `--policy` 时 `policy_impact` 为 `null`，显式传入 `--now` 或 `--max-interrupts` 会报错并返回 1。指定后，按上文 `triage` 的顺序对基线提醒应用策略。`--now` 默认取当前 UTC 时间，可固定评估时刻以复现实验。`--max-interrupts` 用正整数覆盖策略上限。`deferred` 含超额延后，`snoozed` 为静音命中数，`policy_suppressed` 仅计策略新增静默。`by_rule` 和 `by_mute` 按命中的首条规则或静音 ID 计数，后续延后仍保留命中。`baseline_interrupts` 等于 `policy_interrupts`、`deferred`、`snoozed` 和 `policy_suppressed` 之和。`interrupt_reduction_pct` 以基线提醒数为分母，`noise_reduction_pct` 以窗口内有效事件数为分母。
- **试用指标**。按 [PRODUCT.md](PRODUCT.md) 评估时请选取一周数据。`pilot_readiness` 以不同来源数和基线提醒数检查 2 个来源、5 次有意义提醒的目标。`decision_events` 只统计待决策提醒，手机端是否完成 3 次决策需要另行核实。
- **行长限制**。`stats` 每个 JSONL 物理行最多 1 MiB（1,048,576 字节，不含 LF 或 CRLF）。超长行即使全是空白也会在 `invalid` 中记一次 `line_too_long`，随后继续读取下一行。
- **输出和错误**。默认文本会清理控制字符并用 JSON 双引号包围字符串，`--format markdown` 转义标记。两者的排名表默认各显示前 10 行，可用正整数 `--top` 调整。`--json` 等同于 `--format json`，返回完整排名，不能与其他格式混用。无效 JSON、事件校验失败或无效 UTF-8 行在 `invalid` 中列出输入名和从 1 开始的行号。编码和读取错误另列在 `errors`，文件读取失败不算一条无效事件。输入有误时保留有效结果并返回 1，参数或策略错误也返回 1，正常返回 0。

## Built-in adapters with `adapt`

`adapt` reads an existing checklist or OPC task artifact and emits schema-valid `AttentionEvent` JSONL to stdout, ready to pipe into `batch` or `digest`. Use `set -o pipefail` in Bash so upstream adapter errors are not masked by the downstream reader.

```bash
set -o pipefail
python3 scripts/inbox.py adapt --from needs-me ../session-hooks/examples/needs-me.example.md \
  | python3 scripts/inbox.py digest - --format markdown

company=../opc-company/examples/synthetic-company
python3 scripts/inbox.py adapt --from opc "$company" | python3 scripts/inbox.py batch /dev/stdin
python3 scripts/inbox.py adapt --from opc "$company/tasks/product-release.json" \
  | python3 scripts/inbox.py digest - --include-suppressed
```

- `--from needs-me`: converts unchecked `- [ ]` checklist items into `decision_required` events (default owner `human`, source from trailing `Source:` / `来源：` marker or `needs-me`, evidence limited to basename and line number). Pass `--include-completed` to also emit checked `- [x]` items as `completion` events.
- `--from opc`: accepts a single task JSON file or a company directory containing `tasks/*.json` (sorted by filename). Tasks with a concrete `decision_gate` or `hard_gates_pending` emit `decision_required` events for every distinct pending gate; other tasks map by normalized status to `blocked`, `failure`, `completion`, or `info`.
- Both adapters support `--owner`, `--source`, and `--severity` overrides, sanitize control characters and path prefixes, and report invalid or unreadable input cleanly on stderr with exit code 1.

## JSON output and invalid input

For `check`, `render`, and `batch`, add `--json` before or after the path to print one UTF-8 JSON object to stdout.

```bash
python3 scripts/inbox.py check --json fixtures/decision-required.json
python3 scripts/inbox.py render fixtures/risk-alert.json --json
python3 scripts/inbox.py batch --json fixtures/events.jsonl
```

`check` returns a validation status. A successful `render` includes the outcome, reason, event ID, task reference, and any applicable gate ID or severity. `batch` returns a status (`ok` or `invalid`), line-numbered results, and counts by outcome and invalid event. Duplicates count as `SUPPRESS`.

Invalid input exits 1 in either mode. Text mode prints `ATTENTION_EVENT_INVALID <reason>` and JSON mode includes an `errors` array.

`batch` reads JSONL one line at a time, including from `/dev/stdin`. It skips blank lines and flushes each text result immediately. With `--json`, it streams the `results` array and finishes the object with counts and status.

- Malformed JSON or an invalid event produces `ATTENTION_EVENT_INVALID line=N <reason>` (lines start at 1). In JSON, the corresponding entry in `results` contains `line` and `errors`. Processing continues.
- A read failure or invalid UTF-8 stops the batch with `ATTENTION_EVENT_INVALID read` or `ATTENTION_EVENT_INVALID utf8`. JSON reports the reason in the top-level `errors` array. Both modes retain earlier results.
- `counts.invalid` counts each invalid line once, plus one for a file error. If the file cannot be opened, `results` is empty and `counts.invalid` is 1.

## Core rule

`waiting_for_user`, `blocked`, or similar internal statuses are not proof that a user decision exists.

An event becomes `ACTION_REQUIRED` only when `decision.required=true` **and** the event contains a concrete gate and a concrete question/action. Otherwise it stays suppressed unless it is a meaningful risk alert.

## Event shape

See [`schema/inbox-event.schema.json`](schema/inbox-event.schema.json).

The reference event has:

- stable `event_id`
- canonical `task_ref`
- source/owner
- event `kind`
- severity
- concise summary
- evidence references
- optional concrete `decision`
- deterministic `dedupe_key`
- source revision/freshness

The schema intentionally does not store credentials, private payloads, or execution tokens.

## Adapter contract

Any agent, CLI, daemon, MCP adapter, or workflow may emit this event shape. The adapter owns translation; Attention Inbox owns only validation, escalation, rendering, dedupe, and decision reconciliation.

Recommended flow:

```text
Agent / existing worker
        ↓
existing receipt / task writeback
        ↓
adapter → AttentionEvent
        ↓
Attention Inbox policy
   ├─ SUPPRESS
   ├─ RISK_ALERT
   └─ ACTION_REQUIRED
        ↓
existing notification / phone surface
        ↓
human decision
        ↓
existing owner/writeback/resume path
```

The final resume/writeback remains part of the existing system. This lab must not invent another execution path.

## Public boundary

Safe to open-source:

- schema
- policy
- synthetic fixtures
- reference CLI
- tests

Keep private:

- production routing
- push/relay credentials
- machine identities
- real task data
- account/wallet/trading execution
- private memory
