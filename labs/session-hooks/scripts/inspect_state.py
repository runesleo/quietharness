#!/usr/bin/env python3
"""Inspect checklist pagination and per-session hook state without writing files."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import sys
import time
import unicodedata
from collections import Counter
from itertools import islice
from pathlib import Path

MAX_CHECKLIST_BYTES = 262144
MAX_STATE_BYTES = 1048576
MAX_STATE_FILES = 1000
MAX_ITEM_CHARS = 400
STATE = "~/.local/state/claude-session-hooks"


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--checklist", metavar="PATH", help="override NEEDS_ME_PATH")
    parser.add_argument("--seen-dir", metavar="PATH", help="override NEEDS_ME_SEEN_DIR")
    parser.add_argument("--title-dir", metavar="PATH", help="override TITLE_NUDGE_STATE_DIR")
    parser.add_argument("--session", metavar="ID", help="limit state inspection to one session")
    parser.add_argument("--source-markers", metavar="SPEC", help="pipe-separated markers (default 来源：|Source:)")
    parser.add_argument("--max-emit", metavar="N", help="first pass limit (default 40)")
    parser.add_argument("--stale-days", type=float, default=7.0, help="mtime age threshold (default 7)")
    parser.add_argument("--now", type=float, help="reference time in Unix seconds")
    parser.add_argument("--format", choices=("text", "markdown", "json"))
    parser.add_argument("--json", action="store_true", help="alias for --format json")
    parser.add_argument("--include-items", action="store_true", help="show open items (always included in JSON)")
    parser.add_argument("--strict", action="store_true", help="exit 2 on UNKNOWN or any finding")
    args = parser.parse_args()
    if args.json and args.format not in (None, "json"):
        parser.error("--json conflicts with --format " + args.format)
    args.format = "json" if args.json else args.format or "text"
    if not math.isfinite(args.stale_days) or args.stale_days <= 0:
        parser.error("--stale-days must be finite and positive")
    if args.now is None:
        args.now = time.time()
    if not math.isfinite(args.now) or args.now < 0:
        parser.error("--now must be finite and non-negative")
    for value in (args.checklist, args.seen_dir, args.title_dir, args.session):
        if value is not None and not value.strip():
            parser.error("expected a non-empty path or session ID")
    return args


def read_file(path, checklist=False):
    """Reject special files before opening and check the actual descriptor again."""
    info = path.lstat() if checklist else path.stat()
    if stat.S_ISLNK(info.st_mode):
        raise ValueError("symlink_rejected")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not_regular_file")
    limit = MAX_CHECKLIST_BYTES if checklist else MAX_STATE_BYTES
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if checklist:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not_regular_file")
        if info.st_size > limit:
            raise ValueError("too_large")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("too_large")
    try:
        return raw.decode("utf-8-sig" if checklist else "utf-8"), info.st_mtime
    except UnicodeDecodeError:
        raise ValueError("invalid_utf8") from None


def fingerprint(line, source_markers):
    core = line
    for marker in source_markers:
        core = core.split(marker, 1)[0]
    return hashlib.sha256(core.rstrip().encode("utf-8")).hexdigest()[:16]


def source_label(line, markers):
    matches = [(line.find(marker), marker) for marker in markers if marker in line]
    if matches:
        start, marker = min(matches, key=lambda match: match[0])
        return line[start + len(marker):].strip()
    return None


def inspect_checklist(path, markers, limit, findings):
    result = dict(path=str(path), status="UNKNOWN", open_count=None, raw_unchecked_count=None,
                  completed_count=None, max_emit=limit, returned_first_pass=None,
                  remaining_overflow_count=None, items=[], source_counts={})
    try:
        text, _ = read_file(path.expanduser(), checklist=True)
    except FileNotFoundError:
        return dict(result, reason="missing")
    except NotADirectoryError:
        return dict(result, reason="not_a_directory")
    except (OSError, RuntimeError):
        return dict(result, reason="unreadable")
    except ValueError as exc:
        return dict(result, reason=str(exc))

    raw = completed = 0
    items = {}
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith(("- [x]", "- [X]")):
            completed += 1
        if not line.startswith("- [ ]"):
            continue
        raw += 1
        desc = line[5:].strip()
        if not desc:
            findings.append(dict(id="empty_unchecked", line=number))
            continue
        fp = fingerprint(line, markers)
        truncated = len(desc) > MAX_ITEM_CHARS
        if truncated:
            findings.append(dict(id="truncated_item", line=number, fingerprint=fp))
        # Dict replacement preserves the first position but uses the last description.
        lines = items[fp]["lines"] if fp in items else []
        lines.append(number)
        items[fp] = dict(fingerprint=fp, lines=lines, description=desc[:MAX_ITEM_CHARS],
                         source=source_label(line, markers), truncated=truncated, duplicate=len(lines) > 1)
    for fp, item in items.items():
        if item["duplicate"]:
            findings.append(dict(id="duplicate_fingerprint", fingerprint=fp, lines=item["lines"]))
    sources = Counter(item["source"] for item in items.values() if item["source"])
    returned = min(limit, len(items))
    overflow = len(items) - returned
    if overflow:
        findings.append(dict(id="overflow", count=overflow))
    return dict(result, status="OK", raw_unchecked_count=raw, completed_count=completed,
                open_count=len(items), returned_first_pass=returned,
                remaining_overflow_count=overflow, items=list(items.values()), source_counts=dict(sources))


def coverage(value, open_ids):
    if value.get("version") != 2:
        raise ValueError("wrong_version")
    recorded = value.get("injected_fingerprints")
    if not isinstance(recorded, list) or not all(
        isinstance(fp, str) and re.fullmatch("[0-9a-f]{16}", fp) for fp in recorded
    ):
        raise ValueError("invalid_fingerprints")
    seen = set(recorded)
    matched = len(seen & open_ids) if open_ids is not None else None
    return dict(total_recorded_fingerprints=len(seen), seen_open_count=matched,
                unseen_open_count=None if matched is None else len(open_ids) - matched,
                orphan_fingerprint_count=None if matched is None else len(seen) - matched)


def title_state(value):
    prompts, last = value.get("prompts"), value.get("last_nudge")
    if type(prompts) is not int or prompts < 0:
        raise ValueError("invalid_prompts")
    if type(last) not in (int, float):
        raise ValueError("invalid_last_nudge")
    try:
        timestamp = float(last)
    except OverflowError:
        raise ValueError("invalid_last_nudge") from None
    if timestamp < 0 or not math.isfinite(timestamp):
        raise ValueError("invalid_last_nudge")
    return dict(prompts=prompts, last_nudge=last)


def reject_constant(token):
    raise ValueError(token)


def missing_reason(path, broken):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    return broken if stat.S_ISLNK(mode) else "unreadable"


def inspect_session(path, args, validate):
    try:
        text, mtime = read_file(path)
    except FileNotFoundError:
        return dict(valid=False, reason=missing_reason(path, "broken_symlink"))
    except NotADirectoryError:
        return dict(valid=False, reason="not_a_directory")
    except OSError:
        return dict(valid=False, reason="unreadable")
    except ValueError as exc:
        return dict(valid=False, reason=str(exc))
    stale = args.now - mtime > args.stale_days * 86400
    try:
        value = json.loads(text, parse_constant=reject_constant)
        if not isinstance(value, dict):
            raise ValueError
    except (ValueError, RecursionError):
        return dict(valid=False, stale=stale, reason="invalid_json")
    try:
        return dict(valid=True, stale=stale, **validate(value))
    except ValueError as exc:
        return dict(valid=False, stale=stale, reason=str(exc))


def needs_me_session_id(value):
    return re.sub(r"[^A-Za-z0-9_-]", "", value)[:80] or "unknown"


def title_session_id(value):
    sid = value.strip()
    return None if not sid or "/" in sid or sid.startswith(".") else sid


def inspect_directory(path, kind, normalize, args, validate, findings):
    sessions = []
    result = dict(path=str(path), sessions=sessions, truncated=False)
    try:
        path = path.expanduser()
        if not stat.S_ISDIR(path.stat().st_mode):
            raise NotADirectoryError
        if args.session is not None:
            sid = normalize(args.session)
            files = [] if sid is None else [path / f"{sid}.json"]
        else:
            # Path.iterdir() can materialize the entire directory on older Python.
            with os.scandir(path) as entries:
                names = (entry.name for entry in entries if entry.name.endswith(".json"))
                files = [path / name for name in islice(names, MAX_STATE_FILES)]
                result["truncated"] = next(names, None) is not None
            files.sort()
    except FileNotFoundError:
        reason = missing_reason(path, "broken_directory_symlink")
    except NotADirectoryError:
        reason = "not_a_directory"
    except (OSError, RuntimeError):
        reason = "unreadable"
    else:
        reason = "ok"
    result["status"] = reason
    if reason != "ok":
        if reason != "missing":
            findings.append(dict(id=reason, directory=kind))
        return result
    if result["truncated"]:
        findings.append(dict(id="scan_truncated", directory=kind, limit=MAX_STATE_FILES))
    for file in files:
        entry = inspect_session(file, args, validate)
        if args.session is not None and entry.get("reason") == "missing":
            continue
        sessions.append(dict(session_id=file.stem, **entry))
        if not entry["valid"]:
            findings.append(dict(id=entry["reason"], directory=kind, session_id=file.stem))
    return result


def report(args):
    findings = []

    def setting(override, name, default):
        if override is not None:
            return override
        value = os.environ.get(name)
        if value is not None and not value.strip():
            findings.append(dict(id="invalid_setting", setting=name))
        return (value or default).strip()

    checklist = Path(setting(args.checklist, "NEEDS_ME_PATH", "") or "~/.claude/needs-me.md")
    seen = Path(setting(args.seen_dir, "NEEDS_ME_SEEN_DIR", "") or STATE + "/needs-me-seen")
    title = Path(setting(args.title_dir, "TITLE_NUDGE_STATE_DIR", "") or STATE + "/title-nudge")
    spec = args.source_markers if args.source_markers is not None else os.environ.get("NEEDS_ME_SOURCE_MARKERS")
    spec = (spec or "来源：|Source:").strip()
    markers = [m for m in spec.split("|") if m]
    try:
        raw = args.max_emit if args.max_emit is not None else (os.environ.get("NEEDS_ME_MAX_EMIT") or "40")
        limit = int(raw.strip())
    except ValueError:
        limit = 40
        findings.append(dict(id="invalid_max_emit", fallback=limit))
    if limit < 1:
        limit = 1
        findings.append(dict(id="invalid_max_emit", clamped=limit))
    source = inspect_checklist(checklist, markers, limit, findings)
    open_ids = None
    if source["status"] == "OK":
        open_ids = {item["fingerprint"] for item in source["items"]}
    cursors = inspect_directory(seen, "needs-me-seen", needs_me_session_id, args,
                                lambda v: coverage(v, open_ids), findings)
    nudges = inspect_directory(title, "title-nudge", title_session_id, args, title_state, findings)
    return dict(schema_version=1, checklist=source, needs_me_seen=cursors, title_nudge=nudges, findings=findings)


def render(data, markdown, include_items):
    def safe(value):
        value = "".join(ascii(ch)[1:-1] if unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                        else ch for ch in str(value))
        if markdown:
            value = re.sub(r"([\\`*_{}\[\]()<>#+.!|~&=-])", r"\\\1", value)
        else:
            value = re.sub(r"([`|])", r"\\\1", value)
        return value

    def fields(values):
        return "  ".join(f"{k}={safe(v) if v is not None else 'UNKNOWN'}" for k, v in values.items())

    def heading(title):
        print(("\n## " if markdown else "\n") + title)

    print(("# " if markdown else "") + "Session Hook State")
    source = data["checklist"]
    heading("Checklist")
    print(fields({k: v for k, v in source.items() if k not in ("items", "source_counts")}))
    if include_items:
        for label, count in source["source_counts"].items():
            display = label if len(label) <= MAX_ITEM_CHARS else label[:MAX_ITEM_CHARS] + "…"
            print(f"- source={safe(display)}  count={count}")
        for item in source["items"]:
            tags = "".join(f" [{tag}]" for tag in ("duplicate", "truncated") if item[tag])
            print(f"- {item['fingerprint']}{tags} {safe(item['description'])}")
    for key in ("needs_me_seen", "title_nudge"):
        group = data[key]
        heading(key.replace("_", "-"))
        print(f"{safe(group['path'])}  status={group['status']}  sessions={len(group['sessions'])}"
              f"  truncated={group['truncated']}")
        for entry in group["sessions"]:
            print("- " + fields(entry))
    if data["findings"]:
        heading("Findings")
        for finding in data["findings"]:
            print("- " + fields(finding))


def main():
    args = arguments()
    data = report(args)
    if sys.stdout is None:
        return 0
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="backslashreplace")
        if args.format == "json":
            json.dump(data, sys.stdout, indent=2, sort_keys=True)
            print()
        else:
            render(data, args.format == "markdown", args.include_items)
        sys.stdout.flush()
    except BrokenPipeError:
        # Redirect the final interpreter flush away from the closed pipe.
        with open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        return 0
    if args.strict and (data["checklist"]["status"] == "UNKNOWN" or data["findings"]):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
