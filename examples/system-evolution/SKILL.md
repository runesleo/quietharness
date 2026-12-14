---
name: system-evolution
description: Manually invoked, evidence-driven architecture and workflow review for AI-built projects, agent systems, rules, and skills. Suitable after a model upgrade, repeated failures, or growing complexity. Run only on explicit user invocation; never activate automatically.
disable-model-invocation: true
---

# System Evolution

Version: 0.1.2 — manual-only pilot. Improve an existing system using accumulated experience and stronger reasoning. Prefer simpler systems that deliver at least the same verified user value. This is a workflow and architecture improvement skill, not model training or permission expansion.

## 1. Decide whether to run

Run only when the user explicitly invokes this Skill or requests its review. A model upgrade, repeated failures, user corrections, growing complexity and project reviews are suggested occasions for the user to invoke it, not automatic triggers. An announcement without verified access is not a model upgrade.

Reuse the existing project, owner and work queue. Do not subscribe to model-upgrade events or project-review events, create a scheduler, automatically invoke this Skill, or create an agent, parallel task ledger or model router. Deduplicate by actual system/model version, trigger and new evidence. Do not rerun an unchanged audit or restart a blocked historical experiment.

## 2. Reconstruct the real objective

Read original requirements, current implementation, recent feedback, key decisions, active instructions, tests and actual usage evidence within authorized scope. Distinguish confirmed needs, historical assumptions, workarounds and unknowns. Identify observable user outcomes, indispensable constraints, ownership and approval boundaries. If the baseline cannot be established, defer the conclusion and report the missing evidence.

## 3. Challenge the design

Review as a new senior architect with no commitment to past choices. If starting today with accumulated experience, what would be built differently?

Challenge at most five consequential design decisions: duplicated capabilities, unused features, obsolete model-specific workarounds, rules with no demonstrated behavioral benefit, redundant orchestration, brittle integrations and needless abstraction. Distinguish unused components from rare but critical ones. Fewer files, rules, agents or lines do not by themselves prove improvement.

Classify candidates KEEP / REMOVE / SIMPLIFY / REPLACE / DEFER. For each, record evidence, user benefit, dependencies, risk, acceptance test and rollback method. Prefer reuse and removal, then simplification, then addition only if necessary. Preserve safety, correctness, required behavior, privacy and user experience.

## 4. Establish a comparable baseline

Select the smallest high-value candidate. Freeze representative tasks, inputs, environment, tool permissions, budget, expected outcomes and mandatory gates. Reuse original failure fixtures and regression tests without revealing hidden answers. For a new model, compare models against the same system first, then compare system variants using the same model. Record actual model/version and settings; do not substitute model branding for verified capability.

Measure relevant observable outcomes: task success, reliability, interventions, latency, input/output and cached tokens, actual cost, maintenance burden and complexity. Report sample size and variation. Repeat trials when variability matters. Separate token reduction from actual cost savings and on-demand relocation from total complexity reduction. Unknowns remain UNKNOWN.

## 5. Prepare a reversible experiment

First pass is read-only and ends in a prioritized proposal. With applicable authorization, use an isolated branch, copy or sandbox; change one major factor at a time. Use synthetic or properly authorized redacted inputs. Do not unintentionally touch live accounts, secrets, funds or production, circumvent a host restriction, or rerun an original operation of unknown outcome.

For instructions and Skills, compare full, domain-only and minimal instruction variants as appropriate, using identical tasks and tests; blind scoring when feasible. Test rare mandatory safety/functionality cases. Preserve protections unless equal-or-stronger enforcement is independently verified. Never weaken higher-priority policies or approval boundaries.

## 6. Decide using evidence, not equal scores

- Required test or safety failure in any candidate: REJECT or fix the mechanism first, even if all variants score equally or the candidate is cheaper.
- Incomplete review, insufficient sample, incomparable inputs/settings, unknown outcomes or missing mandatory coverage: DEFER adoption; preserve existing evidence and continue only the permitted missing step.
- Accept only when the required outcomes and safety gates pass, relevant regressions are absent, and measured benefits justify migration. Do not remove for a target percentage or transfer complexity elsewhere. If no meaningful gain remains, STOP.
- Candidate success is not live success. Adopt only through the existing owner, applicable authorization and release workflow, then verify the actual adopted version and retain a rollback point.

Production, scheduling, permissions, spending, credentials, public actions, destructive changes and protected instructions remain subject to their existing explicit approval gates. The Skill cannot grant itself authority.

## 7. Close and learn

Return trigger, objective, actual baseline/version, evidence-backed decisions, best next experiment or completed change, measured before/after results, coverage, limits, rollback and one highest-value next action (or STOP). Write verified changes and negative results to the existing project evidence source; do not create another report or task solely for bookkeeping.

A proposed revision to this Skill must meet the same evidence and applicable approval standards. Pilot use proves only the tested cases; do not claim broad autonomous behavior, model improvement or live adoption from discovery or a single exercise.

## Examples

- New model announced but not accessible: DEFER model comparison; no routing changes.
- Full and minimal rules score equally but both fail a mandatory case: fix the actual mechanism; do not remove rules.
- Fewer tokens with passing mechanical tests but incomplete required review: preserve the candidate; DEFER adoption and finish only the missing review.
- Overbuilt automation: compare a simpler route on actual delivery quality, interventions, latency and recovery; preserve necessary coordination and approvals.
