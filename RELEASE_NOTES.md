# QuietHarness — next release candidate / 下一次发行候选

Version and date are pending the final release gate. / 版本及日期以最终发行门为准。

The previous published release is [v3.1.0](https://github.com/runesleo/quietharness/releases/tag/v3.1.0). Its release history is retained at that tag. The canonical repository is now `runesleo/quietharness`.

## Start here / 从这里开始

- [AI agent install guide](install.md): one existing Claude Code, Codex or Cursor client; one disposable practice project; read-only prerequisite discovery and project dry-run before apply.
- [中文首次成功练习](examples/first-success/README.md) · [English first-success exercise](examples/first-success/README.en.md). Ten minutes is a target, not a measured guarantee or proof of model improvement.
- [Optional usage receipt](https://github.com/runesleo/quietharness/issues/new?template=quiet-harness-usage-receipt.yml): actual elapsed time, support, observed behaviors and blockers; do not submit private code or credentials.

## Included / 本次范围

- Offline OPC First Workflow Preview: fictional opportunity, research brief, unpublished draft, process handoff and simulated founder decision. [中文](examples/opc-first-workflow/README.md) · [English](examples/opc-first-workflow/README.en.md).
- Optional strict-proof checks local artifact SHA256 and downstream handoff binding; default declaration-only mode remains compatible. Neither certifies external facts, model identity or publication authority.
- Optional public AGENTS examples and experimental session hooks are not installed by default.
- New agent-facing guide and read-only prerequisite discovery do not install clients, inspect credentials or change global rules.

## Compatibility, privacy and verification / 兼容、隐私与验收

The existing project-scoped installer and Core are unchanged by this onboarding update. The installer still rejects project-path symlink escapes, preserves recovery backups when rollback cannot restore files, and performs no network, credential, account, scheduler, production or publication operations. The exercise and offline OPC example use fictional data. The offline example requires no API key after source acquisition. Installer acceptance does not establish successful AI task completion or human adoption.

Before release, run `./scripts/verify.sh`, independently review the final exact tree, and complete one real client-driven first-success exercise. These are open release gates until actual evidence confirms them.
