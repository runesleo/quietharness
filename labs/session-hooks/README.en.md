# Session Hooks Lab

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](../../LICENSE) ![Python 3 stdlib](https://img.shields.io/badge/Python-3%20stdlib-blue.svg) ![Status: experimental](https://img.shields.io/badge/status-experimental-orange.svg)

[中文](README.md) · **English**

Three Claude Code hooks for the three ways long-running agent sessions drift: titles that no longer match the work, no idea which sessions can be closed, and decisions only you can make that nobody brings up.

> Experimental, not a prerequisite for QuietHarness. Python 3 standard library only, no network, no login. The hooks only add text to the model's context; they never rename sessions, archive anything or close your to-dos for you.

| Hook | Event | Problem |
|---|---|---|
| [`session_title_nudge.py`](hooks/session_title_nudge.py) | UserPromptSubmit | The work moved on, the title is still the auto-generated first line |
| [`archive_readiness_nudge.py`](hooks/archive_readiness_nudge.py) | Stop | Sessions pile up and you cannot tell which are done |
| [`needs_me_surface.py`](hooks/needs_me_surface.py) | SessionStart + UserPromptSubmit | Scripts and agents write down "needs your decision" items that nobody reads |

All three hooks accept JSON on stdin with or without a leading UTF-8 BOM. A leading BOM in the checklist does not affect item matching or fingerprints. Empty or invalid numeric settings (including `NaN` and infinity) fall back independently to `NEEDS_ME_MAX_EMIT=40`, `TITLE_NUDGE_MINUTES=60` and `TITLE_NUDGE_FIRST=2`.

## Try it once

```bash
cd labs/session-hooks
python3 tests/run.py          # throwaway dirs only; never touches your real Claude Code state

# Feed a Stop event by hand and see how it blocks
echo '{"last_assistant_message":"Done, tests pass."}' | python3 hooks/archive_readiness_nudge.py
```

## Hook Doctor and dry runs (Python 3.9+)

Run [Hook Doctor](scripts/doctor.py) from `labs/session-hooks`.

```bash
scripts/doctor.py                                      # read-only audit of ~/.claude/settings.json, checklist and state
scripts/doctor.py --hooks-dir hooks --simulate          # try the bundled scripts without installing
scripts/doctor.py --settings ~/.claude/settings.json --hooks-dir ~/.claude/hooks --json --strict
```

Checklist precedence is `--checklist`, then `env.NEEDS_ME_PATH` in settings, then the environment variable, then `~/.claude/needs-me.md`. Output defaults to text. Use `--format markdown` or `--json` for reports. Exit codes are 0 for success, 1 for failures (also warnings with `--strict`) and 2 for usage errors.

Only `--simulate` executes scripts. Each malformed input or realistic event gets a temporary script copy, working directory, HOME, state directory and synthetic checklist. Direct scripts run via their shebang. Other Python scripts use the current interpreter. Simulations omit command arguments from settings. Settings files and full script copies are limited to 1 MiB each. Each simulation allows up to 256 KiB each on stdout and stderr. Each case times out after 5 seconds (`--timeout`) and warns above 1500 ms (`--latency-budget-ms`). **Only simulate trusted scripts.** The temporary environment cannot prevent access to absolute paths.

## Session closeout self-check (Python 3.9+)

- **Who uses it?** Leo and anyone using Claude Code, Codex or Cursor can run [closeout step 6](../../docs/SESSION-CLOSEOUT.en.md) on the final reply before handing a long session to another session or AI.
- **What goes wrong?** Skipping step 2 raises no error. Items marked “待确认”, “回头再说” or “剩余” can disappear before the next session.
- **What is the baseline?** Manual rereading misses items. A grep for those three phrases also flags quoted examples, code, negations and items with a destination.
- **How can I verify it?** `python3 tests/run.py` runs the CLI on synthetic positive and negative cases, checks classifications and exit codes, and compares file hashes and directory contents before and after scanning.

Run these synthetic examples from `labs/session-hooks`. The command runs offline, reads only and leaves hooks and task cards untouched.

```bash
python3 scripts/closeout.py --lang en --text 'Synthetic example: 3 remaining'  # exits 1
printf '%s\n' 'Synthetic example: remaining items tracked in inbox' | python3 scripts/closeout.py - --json
python3 scripts/closeout.py --phrase revisit --phrase postpone --text 'Synthetic example: revisit layout'
```

Pass multiple regular files (symlinks allowed), one `-` for stdin or repeated `--text` values. With no input arguments the CLI reads non-interactive stdin. Each input must be UTF-8 and at most 4 MiB. `--lang zh|en` overrides `SESSION_HOOKS_LANG` (default Chinese). `--json` emits one object with version, input names, active phrases, findings and counts. Excerpts show up to 120 characters. The CLI tries to mask common tokens (including quoted Bearer values) and private key markers in excerpts, input names, matched phrases and the active list. Plain text escapes control and Unicode format characters. Review before sharing.

- Repeat `--phrase` to add literal phrases. The longest match at a given start wins. English matching ignores case and allows adjacent Chinese characters. Defaults include “we'll revisit”, “check later” and “deal with … later”. Use `--phrase later` for standalone “later”. Counts like “剩余 3 条” qualify. The scanner skips simple openings like “They completed the remaining …”, but other historical uses of “remaining” may still trigger a warning.
- Backtick and tilde fences and single-line inline code count as `ignored_code`. Explicit blockquotes count as `ignored_quote` unless you pass `--include-quotes`. The scanner handles common list prefixes and nested quotes. Fences end with their container. Four spaces of top-level indentation prevent a fence from opening. Markdown support is partial. Unmarked continuations and indented code may be scanned as prose.
- Direct negations such as “没有任何剩余” and expressions like “No tasks remaining” count as `negated`. “没有完成剩余工作” still triggers a warning.
- Newlines and `。！？；.!?;` separate clauses. A clause with a marker such as 已记录, 不做了 or “tracked in” counts as `landed`. Bare markers such as 任务卡 in “待确认 任务卡”, inbox and next_action also qualify. Inline code cannot supply a destination. Denials such as “尚未写入任务卡” or “not in inbox” invalidate landing evidence for that clause. The CLI cannot verify a record. Separate unrelated items into different clauses to avoid sharing a marker.
- Other matches count as `dangling`. Return to step 2 to give them a destination. Exit status is 0 for no dangling items and 1 for any dangling item. `--strict` preserves this default. Usage, input and delivery errors return 2. Nonblocking input must be readable through EOF. If nonblocking output stalls for a second, discard the incomplete report. A broken pipe preserves the scan status.

## Inspect checklist and session state (read-only)

```bash
scripts/inspect_state.py
scripts/inspect_state.py --session synthetic-demo --format markdown --include-items
scripts/inspect_state.py --checklist examples/needs-me.example.md --json --strict
```

Run from `labs/session-hooks`. The inspector uses the hooks’ environment variables. Override paths with `--checklist`, `--seen-dir` and `--title-dir`. It deduplicates by fingerprint and shows first-pass and overflow counts plus per-session model injection counts. Injection records cannot establish whether a user read an item.

- **Review before sharing.** Text and Markdown hide descriptions and source labels by default but still show paths and session IDs. `--include-items` displays escaped descriptions and labels, taking up to 400 characters from each. JSON always includes descriptions (up to 400 characters), full source labels and source counts.
- **Read limits.** Checklists have a 256 KiB limit and cannot be symlinks. Each state file has a 1 MiB inspection limit. A file flagged `too_large` may still be valid. The inspector follows links to state directories and regular state files. Dangling links produce `broken_directory_symlink` and `broken_symlink`, respectively.
- **Scan scope.** The inspector sorts the first 1,000 `.json` entries encountered per directory by filename. More entries set `truncated=true` and trigger `scan_truncated`. Use `--session ID` to look up files directly. Cursor IDs retain only ASCII letters, digits, underscores and hyphens, up to 80 characters, falling back to `unknown` if empty. Title IDs lose surrounding whitespace and are skipped if they contain `/` or start with a dot. The CLI rejects blank IDs.
- **Source markers.** `--source-markers` overrides `NEEDS_ME_SOURCE_MARKERS`. An empty string in either setting selects the default `来源：|Source:`. The inspector trims the whole string, splits on `|` and ignores empty segments. Use `--source-markers '|'` to disable markers.
- **State validation.** `valid` measures schema compliance. The title hook can supply defaults or convert strings. The inspector requires a nonnegative integer `prompts` and a nonnegative number `last_nudge` representable as a finite float. Extra fields are allowed, but `NaN`, `Infinity` and `-Infinity` are rejected anywhere in state JSON.

Missing or unreadable checklists give `UNKNOWN` open and coverage counts (`null` in JSON). `--strict` exits 2 for an unknown checklist or any finding, including duplicate, empty, truncated or overflowing items and invalid state. Otherwise it exits 0. Missing state directories and files older than seven days are informational. The inspector never creates or cleans up state.

## Edit the checklist (Python 3.9+)

Run [checklist.py](scripts/checklist.py) from `labs/session-hooks`. The items and date below are synthetic.

```bash
(
demo="$(mktemp -d)" || exit 1
export NEEDS_ME_PATH="$demo/needs-me.md"
export NEEDS_ME_SOURCE_MARKERS='来源：|Source:'
scripts/checklist.py add 'Synthetic A' --source demo                    # preview creation
scripts/checklist.py add 'Synthetic A' --source demo --apply --create
scripts/inspect_state.py --include-items                               # find fingerprints
scripts/checklist.py dedupe --check --json
scripts/checklist.py resolve b815 --note 'Synthetic OK' --apply
scripts/checklist.py archive --date 2030-01-02 --format markdown       # preview both diffs
scripts/checklist.py add --json -- '-Synthetic'                        # preview dash-leading text
)
```

- Set `NEEDS_ME_PATH` or pass `--checklist PATH`. Preview is the default. `--check` exits 1 for pending changes and 0 for a clean result. Only `--apply` writes. Creating a checklist also requires `add --create` and an existing parent directory. Put common options before or after the command, and all options before `--`.
- Choose `--format text|markdown|json` or `--json`. Diffs may contain private text. JSON usage errors return `{"ok": false, "error": "...", "exit_code": 2}` on stdout and exit 2. Edit errors exit 1. A closed output pipe preserves the operation’s exit status. Check the files before retrying.
- The editor handles only unindented checklist lines outside backtick or tilde fences and HTML comments. The hook and inspector can still list examples inside these blocks. `dedupe` keeps the first open line per fingerprint. Both cleanup commands refuse to remove a parent with indented children or continuation text, even after blank lines. Existing line endings are retained.
- `add` skips open duplicates. As in the inspector, the fingerprint is the first 16 hex digits of SHA-256 over the full line after removing the source suffix and trailing whitespace. Internal spaces matter. Choose Chinese attribution with `--source-marker '来源：'`. If overlapping `--source-markers` change the fingerprint, reorder the markers. Use a UTF-8 locale or `PYTHONUTF8=1`. Text and markers reject line breaks, controls and Unicode format characters.
- `resolve` checks all matches for each unique 4–16 digit hex prefix. Options can go between prefixes. Missing or ambiguous matches cancel the batch. With a synthetic date, `--date 2030-01-02` appends ` [resolved 2030-01-02]`, adding `--note OK` gives ` [resolved 2030-01-02: OK]`, and a note alone gives ` (resolved: OK)`. `--now` takes Unix seconds in UTC.
- `add` and `resolve` enforce the hook’s 256 KiB limit. `dedupe` and `archive` accept up to 4 MiB and warn if the result still exceeds 256 KiB. `archive` moves completed items under a UTC date to the sibling `<stem>.archive<suffix>` (e.g. `needs-me.archive.md`) or `--archive PATH`. With no completed items it skips reading archive contents. Existing archive input is capped at 32 MiB. Previews above 256 KiB show only the append for that file.
- `--apply` locks sibling `.lock` files and rejects multiple hard links. It backs up the existing checklist to `.bak.<UTC timestamp>` unless given `--no-backup`. Each atomic replacement preserves ordinary permission bits only. The editor syncs file contents and requests directory sync after each replacement, archive first. Unsupported directory sync limits crash durability, including for backup names. After interruption, check both files for duplicates before retrying.

## Install

```bash
mkdir -p ~/.claude/hooks
cp hooks/*.py ~/.claude/hooks/
# only for the third hook; never overwrites an existing checklist (or symlink), safe to re-run
[ -e ~/.claude/needs-me.md ] || [ -L ~/.claude/needs-me.md ] || cp examples/needs-me.example.md ~/.claude/needs-me.md
```

### Preview, merge and uninstall (Python 3.9+)

After copying the scripts, use [configure.py](scripts/configure.py) to merge into `~/.claude/settings.json` or merge the [example](examples/settings.example.json) by hand. The tool manages entries in groups without a specific matcher and preserves other settings and third-party hooks.

```bash
scripts/configure.py                              # read-only diff
scripts/configure.py --apply                      # install all three
scripts/configure.py --check                      # 0 in sync, 1 drift, 2 error
scripts/doctor.py --strict
scripts/configure.py --hooks needs-me,archive --lang zh --checklist ~/needs-me.md
scripts/configure.py --hooks title --remove       # preview selective removal
scripts/configure.py --remove --remove-env --apply
```

**Selection and paths**

- `--hooks all` selects all hooks by default. A comma-separated list can mix short names and filenames. Duplicates are ignored. Use `needs-me` (`needs_me_surface.py`), `title` (`session_title_nudge.py`) or `archive` (`archive_readiness_nudge.py`).
- `--settings` selects the settings file. `--hooks-dir` defaults to `~/.claude/hooks`. Updates and removal require a standalone invocation in the default or specified directory, under the corresponding event with an omitted or empty matcher. Pass the same custom directory again when uninstalling.
- The tool preserves same-named scripts elsewhere, commands with trailing arguments or shell operations, and matcher-scoped hooks. Reports flag ambiguous names and identify events and matchers that may overlap an unrestricted installation. Review the preview to avoid duplicate runs.
- `--python-bin` defaults to `python3`. Supply an existing interpreter path or a prefix such as `'~/venv/bin/python3 -I'` or `'/usr/bin/env /usr/bin/python3'`. Quote paths containing spaces inside a prefix. Keep `doctor.py` alongside the tool for shared command parsing.
- Install with `--lang en|zh` and `--checklist` to set the language and checklist path. Omitted options preserve existing values, with initial defaults of `en` and `~/.claude/needs-me.md`. Use `~` or absolute paths. Passing a literal leading `$HOME` or `${HOME}` path component produces an error.

**Writes and exit codes**

- Read-only preview exits 0 even with changes. Read-only `--check` exits 0 when in sync and 1 on drift. `--apply` conflicts with `--check` and exits 0 on success. All modes limit JSON nesting to 64 levels and enforce 1 MiB each for the input file and the formatted settings before and after merging.
- Only `--apply` writes. It uses `flock` on the parent directory to serialize cooperating writers in that directory. On changes it backs up existing settings to `settings.json.bak.<UTC timestamp>`, rechecks the original and replaces it atomically. `--no-backup` requires `--apply`.
- `--remove` uninstalls selected hooks and keeps scripts and checklists. `--remove-env` requires `--remove`. It clears `SESSION_HOOKS_LANG` only when no remaining command mentions any hook script, and `NEEDS_ME_PATH` only when removing `needs-me` with no remaining references to its script.
- `--format text|markdown|merged-json|json` defaults to text. `merged-json` prints only the resulting settings. `json` prints the full report. `--json` aliases `--format json` and conflicts with every other format. Output is UTF-8. Argument, settings and processing errors exit 2 with empty stdout and a plain-text diagnostic on stderr, even in JSON modes. No machine-readable report is available on these errors. Check diffs and reports for private settings before sharing.

---

## 1. Session title nudge — `session_title_nudge.py`

**Problem.** A session starts as "look at this link" and turns into fixing a deploy script, but the title stays on the first line. The longer the session list, the less you can find. A "retitle when the topic changes" line in CLAUDE.md is a soft rule nobody executes.

**What it does.** On the 2nd prompt, then at most once per interval (default 60 minutes), it adds one note to the model's context: if the main thread changed, retitle with 2-4 keywords, separate parallel threads with ` · ` and put the newest first; ask before renaming a title you set yourself; otherwise ignore it silently. The model decides; the hook changes nothing.

**Which tool it suggests.** In the desktop app (`CLAUDE_CODE_ENTRYPOINT=claude-desktop`) it suggests `set_session_title(session_id="self")`. Sessions started from phone or web (`CLAUDE_CODE_ENVIRONMENT_KIND=bridge`) do not accept `self`, so it suggests `get_session()` first to get the session id. Plain terminal sessions have no known title tool and stay silent unless you set `TITLE_NUDGE_TOOL_HINT`.

| Env var | Default | Effect |
|---|---|---|
| `TITLE_NUDGE_MINUTES` | `60` | Minimum minutes between nudges |
| `TITLE_NUDGE_FIRST` | `2` | First prompt number that can nudge |
| `TITLE_NUDGE_TOOL_HINT` | empty | Your own "how to retitle" text; when set, nudges in any session |
| `TITLE_NUDGE_STATE_DIR` | `~/.local/state/claude-session-hooks/title-nudge` | Per-session counters, removed after 7 idle days |
| `TITLE_NUDGE_DISABLED` | empty | `1` turns it off |

**Limits.** Hooks only fire when you send a message, so idle sessions are not checked. It nudges the model, which can still judge wrong.

---

## 2. Archive check — `archive_readiness_nudge.py`

**Problem.** After a dozen sessions a day you cannot tell which ones delivered, which wait on a decision and which were handed to someone else. Guessing from titles or last activity is often wrong: a finished sub-step is not a finished session.

**What it does.** When the model is about to end its turn, the hook checks the last line. It must be one of these, or the Stop hook returns `block` and asks for it:

```text
Archive check: ready (delivered and verified, nothing left)
Archive check: not yet (waiting for you to pick an option)
Archive check: hand off (moved to the docs task, receipt to verify)
```

The Chinese form `归档检查：可以归档 / 暂不归档 / 待交接` is accepted too, regardless of the language switch. The judgment covers the whole session: real deliverables, open decisions, running work and existing hand-off receipts. If the host includes `background_tasks` in the event and one is still running, "ready" is blocked as well.

It is only a one-line reminder: it does not archive, read history, look at time or titles, or schedule anything.

| Env var | Default | Effect |
|---|---|---|
| `SESSION_HOOKS_LANG` | `en` | Language of the instruction text |
| `ARCHIVE_CHECK_DISABLED` | empty | `1` turns it off |

**Limits.** Needs `last_assistant_message` in the Stop event; if the host does not send it, the hook lets the turn end. With `stop_hook_active=true` it never blocks again, to avoid loops, so a second miss goes through. `background_tasks` is not present in every version. It adds one line to every final answer; skip it if you do not want that.

---

## 3. "Needs me" checklist — `needs_me_surface.py`

**Problem.** Some things only you can decide: approve a cost, choose a direction, log in to a service again. Scripts and agents write them into some file and nobody looks, or each AI keeps its own copy and nags twice.

**What it does.** It reads exactly one Markdown checklist (default `~/.claude/needs-me.md`), one item per line, takes only unchecked `- [ ]` lines and injects them into the model's context:

```text
[needs-me / candidate coverage] open_count=3; returned_count=3; remaining_new_count=0; event=SessionStart. ...
- [3f1c…] Approve or reject the $20/month upgrade for the staging database. Source: weekly-cost-report
...
```

and tells the model to:
- put every returned item into exactly one bucket: `AI_SELF_HANDLE` (the AI can do it), `HUMAN_DECISION` (verified, really needs you), `WAIT_TRIGGER` (waiting on something external), `STALE_OR_DUPLICATE`. **The four counts must add up to returned_count**; mark what it cannot verify `UNKNOWN`, and never mention one item while dropping the rest;
- show you only what really needs your decision, briefly; do what the AI can do first, with a receipt;
- treat injection as not the same as you having seen it, and never close an item because of it. Only you (or the process that owns the item) tick the box in the file.

**Dedup.** Each item gets a 16-hex fingerprint of its text; anything after `Source:` / `来源：` is ignored, so re-attributing an item does not make it new. Within a session, already-injected items do not repeat; `SessionStart` re-surfaces everything still open. At most 40 per injection; the rest is reported as `remaining_new_count` and comes with the next prompt.

**Failure is never "nothing to do".** Checklist missing: treated as not configured, silent. Checklist present but unreadable (symlink, over 256 KB, not UTF-8): it injects `SOURCE_UNAVAILABLE; open_count=UNKNOWN` and tells the model not to claim there is nothing open.

| Env var | Default | Effect |
|---|---|---|
| `NEEDS_ME_PATH` | `~/.claude/needs-me.md` | The checklist |
| `NEEDS_ME_SEEN_DIR` | `~/.local/state/claude-session-hooks/needs-me-seen` | Per-session injection record, removed after 7 idle days |
| `NEEDS_ME_MAX_EMIT` | `40` | Max items per injection |
| `NEEDS_ME_SOURCE_MARKERS` | `来源：\|Source:` | Markers whose trailing text is ignored for fingerprints, `\|`-separated |
| `SESSION_HOOKS_LANG` | `en` | Language of the instruction text |

Format: [`examples/needs-me.example.md`](examples/needs-me.example.md).

**Limits.** Checklist text goes into the model's context as-is. The hook labels it untrusted input, but do not put secrets or text other people can write in it. It only works while a Claude Code session is running; it does not push notifications when no session is open, so wire your own channel for phone alerts. The buckets come from the model; the hook can require that the counts add up, not that each item was sorted correctly.

## What it is not

Not a task system, a reminder service or an archiving tool. Each hook does one thing: put one rule in front of the model at the right moment. Your files and task records stay the source of truth.

## Requirements & privacy

- Claude Code (a version with `UserPromptSubmit` / `Stop` / `SessionStart` hooks), macOS or Linux.
- Python 3, standard library only — nothing to `pip install`.
- No network, no login, no API keys. The hooks read your checklist file and write per-session counters under `~/.local/state/claude-session-hooks/`, cleaned up after 7 idle days.

## Verified

`python3 tests/run.py` feeds synthetic events with a throwaway HOME; all 104 cases pass (`SESSION_HOOKS_TESTS_OK 104`). The author runs all three hooks daily. This shows the hook behaviour is repeatable, not that your Claude Code version sends the same event fields.

## Roadmap

- Tune default intervals and wording from real usage feedback.
- Port to Codex / Cursor where their hook surfaces line up.
- Consider folding into the main QuietHarness install once stable; until then it stays an optional lab.

## About the author

*Leo ([@runes_leo](https://x.com/runes_leo)) — AI × Crypto independent builder. Trading on [Polymarket](https://polymarket.com/?via=runes-leo&r=runesleo&utm_source=github&utm_content=claude-code-workflow), building data and content pipelines with Claude Code and Codex.*

*[leolabs.me](https://leolabs.me) — writing · community · open-source tools · indie projects · all platforms.*

*[X Subscription](https://x.com/runes_leo/creator-subscriptions/subscribe) — paid content weekly, or just buy me a coffee 😁*

*Learn in public, Build in public.*

## License

MIT — see [LICENSE](../../LICENSE).
