---
name: x-publishing
description: Prepare and schedule an explicitly approved text-only X original or quote with an existing authorized publisher, verify the exact native scheduled record, and reconcile uncertain outcomes without duplicate submission. Use when explicitly asked to prepare, schedule, or verify an X post. Not for automatic engagement or bulk posting.
disable-model-invocation: true
---

# Reliable X publishing

Use independently of the QuietHarness Core. This is the last mile after a draft exists. It neither installs a publisher nor grants permission to post.

1. Recover the existing draft, account, publisher and prior operation. Reuse the original content record; do not create another queue. Read the actual source before preparing a quote. If research or drafting is needed, use the existing content workflow.
2. Show the complete body, account, exact quoted post (or none), attachments and intended time in the user's timezone. Obtain explicit approval for this payload and scheduling action. This version supports text-only originals and quotes, without uploaded media. Approval is not a blanket future posting grant. Renew approval if the payload or destination changes.
3. Use only an authorized, platform-supported publishing surface already connected by the user. Verify account identity and read the fresh official scheduled list, recent posts and unresolved operations. Check exact duplicates, existing spacing policy, platform limits and availability. If evidence or scope is unclear, stop the affected action. Never bypass platform controls, rate limits, login challenges or authorization. If no supported publisher exists, deliver a ready-to-submit draft and the manual scheduling steps instead.
4. Preserve the original task's single-writer and idempotency protection. Confirm the exact source post ID and quote card rather than choosing an embedded post with similar text. Submit the native schedule once using the approved payload.
5. Obtain a fresh, complete official readback for the same account: native schedule ID, exact body, exact quote URL or explicit null, time, scheduled state and media count. Normalize the actual observation to the JSON shape in [README.en.md](README.en.md). Execute `python3 verify.py intent.json snapshot.json` from this skill directory. Never fill missing actual fields using expected values. A composer screenshot, click acknowledgement, local draft, fixture or cache is not proof.
6. Write back only the original content item's verified state and evidence. Scheduled is not published. A timeout or missing observation is UNKNOWN; reconcile the original operation and official state without blind replay. After the intended time, verify the actual public post URL, content and source before marking published.

The comparator is offline and read-only. It compares supplied records; it cannot authenticate their origin, grant authorization, acquire publisher locks, submit, or verify the later public post. No new scheduler is included. Preserve platform and user authorization at every external action.
