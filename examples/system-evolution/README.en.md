# System Evolution Skill

[中文](README.md) · [Full skill](SKILL.md)

A manually invoked system review method for a newly available model, growing project complexity, repeated failures, or a fresh look at historical architecture.

It is not part of QuietHarness Core. It does not trigger automatically, install background services, change global rules or introduce a scheduler. It does not train a model or grant permissions.

## How to use

1. Open the project to review and give [SKILL.md](SKILL.md) to the AI agent you already use.
2. Explicitly request System Evolution, for example: `Use System Evolution to review this project. The first pass is read-only; do not modify any files.`
3. The first pass should deliver the objective, baseline, evidence, keep/remove/simplify/replace/defer decisions, a prioritized experiment, acceptance checks and rollback. Actual experiments or changes require separate authorization and the project's existing safety and release gates.

If your tool supports native skills, manually install the SKILL.md in this directory according to its own documentation. Other tools can simply read the file. No QuietHarness installer, additional modules, API key or background service is required.

## Synthetic example

Suppose both the full-rule and minimal-rule variants pass some tests but fail a mandatory permission check. Even if the smaller variant has fewer instructions and an equal score, that is not evidence that the rules can be removed. Fix the actual mechanism first, then compare under the same conditions; defer adoption if evidence remains incomplete.

This is a synthetic example explaining the decision method, not measured model performance or proof of cost savings.

## Related modules

System Evolution focuses on system-level improvement decisions and verifiable experiment proposals. [Skill Audit](https://github.com/runesleo/skill-audit) and [Skill Drift](https://github.com/runesleo/skill-drift) are related review tools, not dependencies of this skill.

Current version: 0.1.2, manual-only pilot. Documentation and offline structural checks are not cross-model behavior validation. Test actual behavior in an isolated project first.
