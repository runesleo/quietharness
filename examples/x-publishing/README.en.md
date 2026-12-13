# X publishing skill: approved draft to verified scheduling

[中文](README.md) · **English** · [QuietHarness](../../README.en.md)

Schedule an approved text-only original or quote with an existing authorized X publisher, then reconcile the native record. Address truncated text, wrong quote targets, incorrect times, uncertain submissions and duplicate attempts.

This package contains a standalone workflow and offline receipt comparator, not another publishing platform. Live use requires a separately authorized, supported publisher. Without one, stop at a ready-to-submit draft. No account connection, media upload, scheduler or global installation is included.

## Try it without an account or API key

From the repository root:

```bash
python3 examples/x-publishing/verify.py examples/x-publishing/fixtures/intent.json examples/x-publishing/fixtures/snapshot.json
python3 -B examples/x-publishing/test.py
```

The synthetic example returns `verdict=MATCH` and `state=SCHEDULED_MATCH`. Negative tests cover body, source, account, time, media, duplicates, stale and incomplete observations. These are not real schedules.

## Use with an agent

Give the entire `examples/x-publishing/` folder to your agent and explicitly ask it to follow [SKILL.md](SKILL.md). For clients supporting Agent Skills, copy it to their documented project-level skill location. No Core installation or global configuration change is required. Automatic discovery and actual publisher compatibility must be tested separately for each host.

Example request: "Use x-publishing to prepare a native X schedule. Confirm the complete body, account, quote and time before submitting, and read back the official record."

The comparator reads [intent.json](fixtures/intent.json) and [snapshot.json](fixtures/snapshot.json). The intent binds account, full text, exact quote URL (null for originals), zero uploaded media, timezone-aware scheduled time and submission-start time. The snapshot contains the same account's complete official scheduled list, observation time and normalized actual records. Preserve raw evidence; never fill missing actual fields from expectations. Neither file is authorization. Missing matches are UNKNOWN; conflicts or invalid inputs are BLOCK. Neither permits automatic replay.

Use your existing workflow or [Content Pipeline Skill](https://github.com/runesleo/content-pipeline-skill) for research and drafting. Mark the original item published only after verifying the actual public post. [X Reader](https://github.com/runesleo/x-reader) can help read sources; it is not a publisher.

## Limits and feedback

An offline MATCH only compares supplied records. It does not authenticate the external source, prove public publication, replace preflight deduplication, approval or platform rules.

Report your use case, actual time, blocker and willingness to reuse in [QuietHarness Issues](https://github.com/runesleo/quietharness/issues). Do not submit account details, real post bodies, credentials or private receipts. Star if useful; real adoption and reproducible feedback matter more.
