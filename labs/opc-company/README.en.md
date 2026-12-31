# OPC Company Layer (experimental)

This is QuietHarness's company-scale governance lab, not another multi-agent framework.

QuietHarness focuses on reliable execution by one or a few agents. The OPC Company Layer focuses on durable ownership, canonical state, handoffs, acceptance, semantic ACKs, and worker failover across multiple long-lived agents.

## 10-minute first success

Requirements: Git and Python 3. The OPC lab uses only the Python standard library; there is no package-install step.

From a clean checkout:

```bash
git clone https://github.com/runesleo/quietharness.git
cd quietharness/labs/opc-company
python3 scripts/opc.py --help
```

The first-success contract is based on exit code + exact output tokens. Expected rejection cases intentionally exit `1`; expected success cases exit `0`.

```bash
# 1) Inspect the synthetic company
python3 scripts/opc.py status examples/synthetic-company
# exit 0
# output includes: "task_count": 2, "work_continuing": true

# 2) False completion: outcome says completed but proof/writeback are missing
python3 scripts/opc.py verify   --task fixtures/false-completion/task.json   --receipt fixtures/false-completion/receipt.json
# exit 1
# output must include all three:
# OPC_VERIFY_REJECT missing_artifact
# OPC_VERIFY_REJECT missing_validation
# OPC_VERIFY_REJECT missing_owner_writeback

# 3) Valid receipt declarations (no artifact verification)
python3 scripts/opc.py verify   --task examples/synthetic-company/tasks/product-release.json   --receipt examples/synthetic-company/receipts/product-release.valid.json
# exit 0
# exact stdout: OPC_VERIFY_PASS
# stderr: OPC_VERIFY_SCOPE declarations_only

# 4) Worker failover preserves the canonical task and owner
python3 scripts/opc.py failover   --before fixtures/quota-failover/task.before.json   --after fixtures/quota-failover/task.after.json
# exit 0
# exact output:
# OPC_FAILOVER_PASS task=product-release from=worker-a to=worker-b

# 5) A blocked leaf execution path must not stop the canonical task
python3 scripts/opc.py continuation   --before fixtures/continuation/before.json   --after fixtures/continuation/after.bad-leaf-stop.json
# exit 1
# output must include BOTH:
# OPC_CONTINUATION_REJECT leaf_blocker_promoted_global
# OPC_CONTINUATION_REJECT premature_global_stop

# 6) An owner turn cannot drift to another scope without a semantic handoff
python3 scripts/opc.py continuation   --before fixtures/continuation/before.json   --after fixtures/continuation/after.bad-scope-drift.json
# exit 1
# exact token: OPC_CONTINUATION_REJECT scope_drift_without_handoff

# 7) Positive continuation control
python3 scripts/opc.py continuation   --before fixtures/continuation/before.json   --after fixtures/continuation/after.good-leaf-continue.json
# exit 0
# exact output:
# OPC_CONTINUATION_PASS task=synthetic-content-task scope=opc-merge-milestone work_continuing=true

# 8) A handoff without semantic downstream ACK is not completion
python3 scripts/opc.py verify   --task fixtures/missing-ack/task.json   --receipt fixtures/missing-ack/receipt.json
# exit 1
# exact token: OPC_VERIFY_REJECT missing_semantic_ack

# 9) lint accepts a company directory and checks its JSON files
python3 scripts/opc.py lint examples/synthetic-company
# exit 0
# exact output: OPC_LINT_OK files=5

# Optional full regression suite
python3 tests/run.py
# exit 0; exact token: OPC_TEST_OK
```

All fixture paths above are relative to `labs/opc-company`. If an agent runs from the repository root, either `cd labs/opc-company` first or prefix the paths accordingly.

## Initialize a company workspace

Run these commands from `labs/opc-company`. The company, task and time are synthetic. The first command previews the workspace without creating files or directories. Add `--apply` to write it, then check governance.

```bash
python3 scripts/opc.py init demo-company --now 2026-01-02T03:04:05Z
python3 scripts/opc.py init demo-company --now 2026-01-02T03:04:05Z --apply
python3 scripts/opc.py audit demo-company --fail-on-warnings
```

`init` requires a POSIX filesystem with symlink-safe descriptor operations. Use a new or empty directory with no symlinks anywhere in the path. Avoid the reserved workspace name `tasks` because `lint` treats every JSON file there as a task. New directories use `0700` and JSON files use `0600`. An existing empty directory keeps its permissions.

- `organization.json` derives its ID from the directory name unless you pass `--org-id`. The default roles in `roles.json` are `ops,product,research,content`. Customize them with `--roles ops,design`. Role IDs must be unique, 1–64 characters long and match `[a-z0-9][a-z0-9_-]*`.
- The first role owns `tasks/first-milestone.json` and assigns it to `worker-a`. Customize it with `--starter-task-id`, `--starter-task-title`, `--starter-task-owner` (a configured role) and `--worker`. Use `--now 2026-01-02T03:04:05Z` to fix the update time, which defaults to current UTC. With `--no-starter-task`, both `tasks/` and `receipts/` start empty. This option conflicts with `--worker`, `--starter-task-id`, `--starter-task-title`, `--starter-task-owner` and `--now`.
- Output defaults to Markdown. Use `--format text` for plain text or either `init --json` or `--json init` for a single JSON line with file details and self-check results. All initialization errors exit `1` with messages starting with `OPC_INIT_ERROR`.

## Tasks and receipts

Continue with the initialized `demo-company` above. The company, tasks, artifacts, receipts and timestamps are synthetic. All four actions default to a preview without creating files or directories. `add` and `receipt` show the destination and JSON. `update` and `failover` show a unified diff. The first command previews the change and the second writes it with `--apply`. Omit `--apply` to preview any later change first.

```bash
python3 scripts/opc.py task add demo-company --id report --owner research --next-action "Draft report" --worker worker-a --claim --now 2026-01-02T04:00:00Z
python3 scripts/opc.py task add demo-company --id report --owner research --next-action "Draft report" --worker worker-a --claim --now 2026-01-02T04:00:00Z --apply
python3 scripts/opc.py --json task update demo-company report --add-artifact report.md --downstream-requires-ack --apply
python3 scripts/opc.py task failover demo-company report --to-worker worker-b --claim --next-action "Check references" --apply
python3 scripts/opc.py task receipt demo-company report --receipt-id review-a --worker worker-b --outcome completed --artifact report.md --validation "References checked" --owner-writeback --downstream-ack '{"status":"ADOPTED"}' --apply --json
python3 scripts/opc.py verify --task demo-company/tasks/report.json --receipt demo-company/receipts/review-a.json
python3 scripts/opc.py task update demo-company report --release-claim --status archived --apply
```

- `add` requires a declared owner role with a matching definition. Tasks default to `active`. Claiming requires `--worker`. Task and receipt IDs must match `[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}`. Creation checks both filenames and IDs inside records. Task lookup requires exactly one matching ID inside the files.
- `update` preserves the task ID and owner. Use `--claim-by` to claim a task and `--release-claim` before or during archival. Repeat `--add-artifact`, `--remove-artifact`, `--add-hard-gate` and `--clear-hard-gate` as needed. Set a decision gate with `--decision-gate '{"schema_version":1,"gate_id":"check","kind":"human_approval","status":"OPEN"}'` and remove it with `--clear-decision-gate`.
- `failover` switches the primary worker while preserving the task ID, owner and artifacts. It releases the claim by default. Pass `--claim` to assign the claim to the new worker.
- `receipt` creates only a receipt. Outcomes are `blocked`, `partial`, `negative_result` and `completed`. Completion requires an artifact, a validation note and explicit `--owner-writeback`. A semantic ACK is required only for `completed` receipts when the task has `downstream_requires_ack: true`. In that case, set `status` in the `--downstream-ack` object to `ADOPTED`, `REJECTED`, `DEFERRED` or `DUPLICATE`. These checks cover declarations only, like default `verify`. Archive the task separately.
- Enabling `--downstream-requires-ack` checks all existing `completed` receipts for this task. If any fails declaration checks, `ack_policy_breaks_existing_receipt` names the file and stops the update before preview or write.
- When both are set, the claimant and primary worker must match. To clear a claimed worker, include `--release-claim`. Otherwise the update fails with `claim_worker_mismatch`. To repair an `invalid_decision_gate`, replace or clear it in the same update.
- Additions of artifacts and hard gates ignore duplicates. Missing removal targets give `artifact_not_found` or `hard_gate_not_found`. Updates with no mutation flags (`no_mutation`) or no effective change (`no_effective_change`) leave `updated_at` untouched. New titles and list entries must be nonblank. Existing empty strings can stay or be repaired with `--title`, `--remove-artifact ""` or `--clear-hard-gate ""`.
- Tasks and receipts share the `handoff` limit of 64 nested objects or arrays, counting the root (`nesting_too_deep`).

`task` follows the POSIX path and permission requirements of `init` and refuses symlinks. Writes create missing directories as needed (`0700`) and publish JSON atomically (`0600`). Set an ISO timestamp with `--now` or use the default current UTC time. Both `--json task …` and `task … --json` return one JSON object with `action`, `mode`, `applied`, `path` and either `task` or `receipt` on success.

`init` and `task` sync the parent directory after creating a directory or publishing a file where the filesystem supports it. A `directory_sync_failed` error can occur after replacement. Unavailable stdout at startup stops the command before writing. If output fails later (`stdout_unavailable`, exit 1), the change may already be on disk. Check the file before retrying either failure.

## Daily company brief

`brief` generates a Markdown standup with attention items, owner and worker workloads, and next actions. The tasks and timestamps below are synthetic.

```bash
python3 scripts/opc.py brief examples/synthetic-company --now 2026-01-02T09:00:00Z
python3 scripts/opc.py brief examples/synthetic-company --format text --status active,waiting --owner product
python3 scripts/opc.py brief examples/synthetic-company --json --fail-on-attention
```

In the first example both active tasks are exactly 24 hours old. Only the research task needs attention because it awaits downstream acknowledgement. Active and waiting tasks become stale only when their age exceeds `--stale-hours` (default 24). Omitting `--now` uses current UTC time.

With `--status` or `--owner`, the header shows the matching and total counts (for example, `Tasks: 1/2 (filtered)`). In JSON, `brief.total_task_count` counts all tasks and `brief.company_work_continuing` indicates whether any task is active company-wide. `brief.task_count`, `brief.work_continuing`, and workloads reflect only matching tasks.

`brief` checks task fields and duplicate IDs before filtering. Only a nonempty `decision_gate` object triggers a decision alert. Fractional timestamps must include explicit seconds. Archived tasks count toward totals and never trigger attention. Show them in the digest with `--include-archived` or by including `archived` in `--status`.

The third command prints the full brief and exits `1` because `--fail-on-attention` is enabled and attention is needed. Input errors begin with `OPC_BRIEF_ERROR`.

## Cross-agent and shift handoff

`handoff` prepares a read-only company snapshot for the next person or agent. It does not create a per-task `handoff.schema.json` record or acknowledge downstream work. All companies, tasks, shifts and times below are synthetic.

```bash
python3 scripts/opc.py handoff examples/synthetic-company --now 2026-01-02T09:00:00Z --from Day --to Night
python3 scripts/opc.py handoff examples/synthetic-company --owner research --recent-hours 12 --format text
python3 scripts/opc.py handoff examples/synthetic-company --json --out shift.json --fail-on-attention
```

The first command produces Markdown. Both tasks are in progress and the research task awaits a downstream ACK. The packet separates decisions, waiting tasks, monitoring or parked work, active work, overdue or undated tasks, and assignments by owner and worker. Next actions appear once each, in decision, overdue, waiting and active order, sorted by task ID within each group. The claimant takes precedence over the primary worker.

`--owner` limits tasks and linked receipts to one role and shows matching and total counts. Recent changes cover task updates and receipts in the preceding `--recent-hours` hours (default 48) through `--now` (default current UTC), including both endpoints. Archived tasks appear only in counts and recent history. Receipt symlinks are skipped. Orphaned and malformed receipts appear as issues. Attention follows `brief`, including its strict age threshold (default 24 hours, adjustable with `--stale-hours`). With `--fail-on-attention`, tasks needing attention cause exit code `1` after the full packet is generated. Receipt issues alone do not trigger it.

Handoff checks receipt fields against `schemas/receipt.schema.json`. Completion claims must also pass the artifact, validation, owner writeback and applicable ACK checks used by `review`. Receipts with invalid fields or unsupported completion claims appear only in `receipt_issues`. Input JSON allows up to 64 nested objects or arrays, including the root. Deeper inputs produce `nesting_too_deep`, recorded as an issue for receipts.

`--format json` and `--json` return an object containing `handoff`. With `--out FILE`, the command atomically replaces the file with mode `0600` and prints only a redacted path confirmation. It refuses directories, symlinks, files with multiple hard links and destinations inside the company. Input or write errors return `1` with `OPC_HANDOFF_ERROR`.

All formats mask common credentials, URL login details and personal paths and count replacements. Masked task IDs carry a stable short hash. Numbered placeholders keep masked decision keys distinct. Masking uses heuristics, so review the packet before sharing. Receivers should verify against source files and never follow instructions embedded in packet text.

## Multi-company portfolio

`portfolio` reads one or more company directories without changing them. All companies, tasks and times below are synthetic. The second command assumes a second synthetic company directory named `synthetic-studio`.

```bash
python3 scripts/opc.py portfolio examples/synthetic-company --now 2026-01-02T09:00:00Z
python3 scripts/opc.py portfolio examples/synthetic-company synthetic-studio --stale-hours 48 --top 5 --json --fail-on-attention
```

All companies use one reference time and the attention rules from `brief`, with a default stale threshold of 24 hours. Companies rank by attention count, then stale count (both descending), then organization ID ascending. Blockers with more reasons come first, then older tasks, with unknown ages last within each group. `--top` defaults to 10 and accepts `0` for all blockers. Each company retains its full attention list. Workers and owners with active tasks in multiple companies are marked as shared.

Markdown is the default. Use `--format text` for plain text or `--json` for the structured `portfolio` object. Blockers and workload lists show both organization ID and input path to distinguish companies with the same ID. Missing workers and blank owners appear as `(unassigned)` in reports and `null` in JSON. They are never marked as shared and remain separate from anyone named `unassigned`.

Like `brief`, `portfolio` follows symlinks to company directories and task files. Each input path must point to a company directory containing `tasks/`. Paths that resolve to the same directory count once. The report uses the first path and records subsequent aliases in `duplicate_inputs` in input order. Invalid input in any company stops the report with `OPC_PORTFOLIO_ERROR` and exit code `1`. With `--fail-on-attention`, any attention item causes exit code `1` after the full report prints.

## Delivery review

`review` scans the company's `tasks/*.json` and `receipts/*.json` read-only. All tasks and dates below are synthetic.

```bash
python3 scripts/opc.py review examples/synthetic-company --since 2026-01-01 --until 2026-01-07
python3 scripts/opc.py review examples/synthetic-company --format text
python3 scripts/opc.py review examples/synthetic-company --receipts examples/synthetic-company/receipts --json --fail-on-issues
```

The first command prints Markdown. Across two tasks, one receipt claims completion and passes the checks, giving `worker-b` one delivery. Use `--format text` for plain text or `--json` for the structured `review` object.

- Both bounds on `created_at` are inclusive. Omit either for an open end. Timestamps default to UTC. A date alone starts at UTC midnight for `--since` and includes the whole UTC day for `--until`. Fractional seconds allow up to six digits. Invalid bounds produce `invalid_since` or `invalid_until`. Invalid receipt times produce `invalid_created_at` and are excluded from period counts.
- `outcome_counts` counts reported outcomes in the window. To count toward `delivered` and `worker_counts`, a `completed` receipt must match a task, pass the default `verify` declaration checks and provide a nonblank string `worker`. Checks do not inspect artifacts. False completions include rejection reasons. A passing declaration with a missing or invalid worker produces `invalid_worker` and still counts as a reported completion.
- Duplicate detection groups files by `receipt_id` across the full history. For each ID shared by multiple files, every receipt in the window or with an invalid timestamp gets one `duplicate_receipt_id` issue. Its `first_file` names the first other file in filename order. Counts include duplicates.
- A missing default receipts directory means zero receipts. A symlink at that location, including a dangling link, produces `skipped_symlink_dir` and zero receipts. An explicit `--receipts` directory must exist and a symlink is an input error. Individual symlinked receipt files are skipped with `skipped_symlink`.
- `issues` also lists orphans and invalid inputs. The informational `archived_without_receipt` list covers archived tasks with no passing completion declaration anywhere in the receipt history. This check does not require a valid worker or timestamp.
- Markdown reports escape values from files. Plain text and the JSON `review` object preserve the original punctuation. JSON `messages` follows the selected report format.
- Reviews exit `0` by default. With `--fail-on-issues`, receipt issues produce the full report and exit `1`. Task validation follows `brief`. Invalid tasks, directories or time bounds exit `1` with `OPC_REVIEW_ERROR`.

## Company governance audit

`audit` checks organization declarations, role definitions, task ownership, claims, archive status and completion receipts without changing company files. The report groups errors and warnings and gives each finding a code, scope, subject, explanation and suggested fix. All companies, tasks and times below are synthetic.

```bash
python3 scripts/opc.py audit examples/synthetic-company --now 2026-01-02T09:00:00Z
python3 scripts/opc.py audit examples/synthetic-company --now 2026-01-02T09:00:00Z --format text --stale-claim-hours 12
python3 scripts/opc.py --json audit examples/synthetic-company --now 2026-01-02T09:00:00Z --receipts examples/synthetic-company/receipts --fail-on-warnings
```

The first command prints Markdown and exits `0`. Across four roles, two tasks and one receipt, the only warning is `active_with_completed_receipt`. The completion receipt for `product-release` passes the default `verify` declaration checks while the task remains active. The owner should decide whether to archive it or open a follow-up task. The audit also flags archived tasks without a passing receipt. It never reads artifact contents.

- Audit checks task and receipt fields against their schemas, including archived tasks. Invalid receipt fields or outcomes outside `completed`, `blocked`, `negative_result` and `partial` produce an `invalid_receipt_schema` error. Only a schema-valid `completed` receipt that passes the declaration checks counts toward completion.
- `--now` defaults to current UTC. Use ISO-8601 for `--now`, task fields `updated_at` and `claimed_at`, and the receipt field `created_at`. Audit treats timestamps without a time zone as UTC and rejects more than six fractional digits in seconds.
- An active task needs a nonblank claimant for its claim to become stale. The age must strictly exceed `--stale-claim-hours` (default 24). The limit must be finite and nonnegative. Audit rejects negative zero (`-0`) and accepts `0`, which makes any positive age stale. Both claims are exactly 24 hours old. The second command lowers the limit to 12 hours, adding two `stale_claim` warnings to the plain-text report.
- The company must contain `tasks/`. Missing `organization.json` or `roles.json` produces a warning. Symlinked organization, role, task and receipt files are skipped with warnings. A missing default `receipts/` means zero receipts. A symlink there also triggers `skipped_symlink_dir`. An explicit `--receipts DIR` must be an existing directory and cannot be a symlink. Invalid directory or time inputs exit `1` with `OPC_AUDIT_ERROR`.
- With `--json`, the `audit` object includes `summary`, `findings` and `health`. Counts include role list entries and parsed task and receipt objects, including duplicates. Health is `healthy` for no findings, `warnings_only` for warnings alone and `unhealthy` for any errors. By default only errors cause exit `1`. The third command uses `--fail-on-warnings`, so it prints the full report and exits `1` with health still `warnings_only`.

## Input errors and JSON output

All commands accept `--json` after the subcommand name or at the end of the arguments, as in `python3 scripts/opc.py status examples/synthetic-company --json`. stdout contains one JSON object with `command`, `ok`, `exit_code`, and the usual stdout lines in `messages`. stderr stays empty. On success, `status` also includes the `status` object and `verify` includes `scope` (default `declarations_only`).

After `--`, `--json` is a positional argument. For commands other than `init` with JSON output enabled, missing arguments and unknown options exit `2` with `error` set to `usage_error`. `--help` still prints help text. Plain output escapes characters the output encoding cannot represent.

Input errors exit `1`. Each JSON file is limited to 16 MiB. Strict verification hashes artifacts in chunks. Common reasons include `not_found`, `not_a_file`, `unreadable_json:<ExceptionName>`, and `not_an_object`.

- `lint` prints `OPC_LINT_ERROR <path>:<reason>`. Explicit files must contain objects. Recursive scans require task objects under directories named `tasks` at or below the scan root. Other non-task JSON counts toward the file total. Unreadable or malformed JSON always triggers an error. Unreadable directories trigger `unreadable_directory`.
- `status` prints `OPC_STATUS_ERROR <path>:<reason>`. If the company or its `tasks/` directory is missing or is a file, the error uses the company path with `company_not_found` or `tasks_dir_not_found`. Tasks without a string `id` trigger `missing_id`. Active tasks retain finite numeric owners and use `null` for missing owners. Non-finite numbers, arrays, objects and incompatible owner types trigger `invalid_owner`. An empty `tasks/` directory still exits `0` with zero tasks.
- `verify`, `failover`, and `continuation` identify the input by argument name, as in `OPC_VERIFY_REJECT receipt_unreadable_json:JSONDecodeError`, `OPC_FAILOVER_REJECT before_not_found`, and `OPC_CONTINUATION_REJECT after_not_an_object`.

## Verification strength

Plain `verify --task ... --receipt ...` checks **declarations only** and preserves `OPC_VERIFY_PASS` on stdout; stderr reports `OPC_VERIFY_SCOPE declarations_only`. It does not prove artifacts exist, match a digest, or belong to the asserted downstream handoff. Do not treat that token alone as proof of completed work.

For local synthetic workflows, pass `--strict-proof --artifact-root <result-directory> --manifest <artifact-manifest.json> --handoff <handoff.json>`. Strict mode verifies actual local artifact bytes and SHA256, worker/task consistency, and handoff/recipient binding. An ADOPTED ACK must carry SHA256 of the exact current manifest and handoff file bytes (`artifact_manifest_sha256` and `handoff_sha256`). Success returns `OPC_VERIFY_PASS scope=local_artifacts_and_ack`. If no ACK or handoff is required or supplied, it checks only artifacts and returns `OPC_VERIFY_PASS scope=local_artifacts_only`; an explicitly supplied handoff or asserted ACK must be verified. It **does not** attest external source truth, semantic accuracy, durable owner-system writes, or authorization to pay or publish.

Public: protocols, schemas, synthetic fixtures, verifier.
Private: live business tasks, production topology, account bindings, schedulers, exact quota routing, trading alpha, credentials.
