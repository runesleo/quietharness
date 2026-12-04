# QuietHarness v3.2.0

[中文发行说明](RELEASE_NOTES.md)

The official repository is `runesleo/quietharness`. See [v3.1.0](https://github.com/runesleo/quietharness/releases/tag/v3.1.0) for the previous release history.

## Start here

- Give the [install guide](install.en.md) to one existing Claude Code, Codex, or Cursor client. Check prerequisites and preview the installation before applying rules to a disposable exercise project.
- Complete a small task using the [first-success exercise](examples/first-success/README.en.md). Ten minutes is the target. Record the actual elapsed time.
- Optionally submit a [usage receipt](https://github.com/runesleo/quietharness/issues/new?template=quiet-harness-usage-receipt.yml) with the time, assistance needed, observed behavior, and blockers. Share only evidence suitable for public view.

## Included

- The [offline OPC workflow](examples/opc-first-workflow/README.en.md) uses a fictional opportunity to demonstrate research, a draft awaiting review, process handoff, and a simulated decision.
- Optional strict proof checks local artifact SHA-256 hashes and binds them to the downstream handoff. The original declaration-only mode remains compatible. External facts, model identity, and publication authority use separate validation.
- Public AGENTS examples and experimental session hooks are available on demand.
- The install guide, read-only prerequisite check, and isolated exercise cover first use. The exercise has its own Git directory and runs in a local workspace.

## Compatibility, privacy, and verification

The project installer rejects writes through symlinks that escape the project. If rollback cannot restore a file, it keeps a recovery backup and reports the path. Installation writes only to the selected scope and uses existing clients and permissions. Both examples use fictional data. The offline OPC demo can run once the source is present.

Run `./scripts/verify.sh` for repository verification. A first-use result requires a real client exercise with independent checks of the files and tests. Human adoption is recorded in public usage receipts.
