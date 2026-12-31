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

Any agent, CLI, daemon, MCP adapter, or workflow may emit this event shape. The adapter owns translation; Attention Inbox owns only validation, escalation, rendering, and dedupe.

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
