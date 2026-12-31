#!/usr/bin/env python3
"""Search exported Markdown chats without writing an index or opening source databases."""
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import argparse
import json
import os
import re
from collections import Counter
from datetime import datetime, time, timezone
from pathlib import Path

from common import DEST_ROOT

TURN = re.compile(r"## Turn ([0-9]+)( \(skipped:.*\))?")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
ISO = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.([0-9]{1,9}))?)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])?)?"
)


def parse_timestamp(value, end=False):
    """Compare in UTC, assuming UTC for timestamps without a zone."""
    match = ISO.fullmatch(value)
    if not match:
        return None
    nanos = int((match[1] or "").ljust(9, "0"))
    if match[1]:
        value = value[:match.start(1) - 1] + value[match.end(1):]
    value = re.sub(r"([+-][0-9]{2})([0-9]{2})$", r"\1:\2", value.replace("Z", "+00:00"))
    try:
        stamp = datetime.fromisoformat(value)
        if len(value) == 10 and end:
            stamp = datetime.combine(stamp, time(23, 59, 59))
            nanos = 999_999_999
        return stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).astimezone(timezone.utc), nanos
    except (ValueError, OverflowError):
        return None


def outside_fences(lines):
    """Yield structural candidates with their original line indices."""
    fence = None
    for i, line in enumerate(lines):
        marker = FENCE.fullmatch(line)
        if fence:
            if (marker and marker[1].startswith(fence) and not marker[2].strip(" \t")):
                fence = None
        elif marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
        elif line.strip():
            yield i, line


def parse_markdown(text, warnings=None):
    """Return metadata and actual turn blocks. A skipped turn has no message fields."""
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not text.startswith("---\n") or "\0" in text:
        raise ValueError("not chat Markdown")
    header, separator, body = text[4:].partition("\n---\n")
    meta = dict.fromkeys(("session_id", "source", "title", "timestamp", "cwd", "source_file"), "")
    declared = None
    for line in header.split("\n"):
        key, colon, value = line.partition(":")
        if colon and key == "turns":
            declared = value.strip()
        elif colon and key in meta:
            meta[key] = value.strip()
    if not separator or not meta["session_id"] or not meta["source"]:
        raise ValueError("missing chat header")
    if meta["title"].startswith('"'):
        try:
            title = json.loads(meta["title"])
        except json.JSONDecodeError:
            pass  # An unquoted title may itself begin with a quote.
        else:
            title.encode("utf-8")  # Reject unpaired surrogates before printing.
            meta["title"] = title

    turns, number = parse_turns(body)
    if not turns and (number or declared != "0"):
        raise ValueError("no complete chat turns")
    if len(turns) != number or (declared is not None and declared != str(number)):
        if warnings is not None:
            warnings["incomplete_sessions"] += 1
    meta["turns"] = len(turns)
    meta["skipped_turns"] = sum(t["skipped"] for t in turns)
    return meta, turns


def parse_turns(body):
    """Recover complete blocks and count sequential headings even in broken sessions."""
    lines = body.split("\n")
    turns = []
    number = 0
    user = assistant = None
    for i, line in outside_fences(lines):
        heading = TURN.fullmatch(line)
        if heading and heading[1] == str(number + 1):
            if assistant is not None:
                turns[-1]["assistant"] = "\n".join(lines[assistant:i]).strip()
            number += 1
            user = assistant = None
            if heading[2]:
                turns.append({"turn": number, "skipped": True})
            else:
                start = i + 1
                while start < len(lines) and not lines[start].strip():
                    start += 1
                if start < len(lines) and lines[start] == "**User:**":
                    user = start + 1
        elif user is not None and assistant is None and line == "**Assistant:**":
            turns.append({"turn": number, "skipped": False,
                          "user": "\n".join(lines[user:i]).strip()})
            assistant = i + 1
    if assistant is not None:
        turns[-1]["assistant"] = "\n".join(lines[assistant:]).strip()
    return turns, number


def archive_files(root, warnings):
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            warnings["symlinks"] += 1
                        elif entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.name.lower().endswith(".md") and entry.is_file(follow_symlinks=False):
                            yield Path(entry.path)
                    except OSError:
                        warnings["unreadable_entries"] += 1
        except OSError:
            warnings["unreadable_directories"] += 1


def matches_filters(meta, stamp, args):
    source = meta["source"].casefold()
    if args.source and not any(source == s or ("-" not in s and source.startswith(s + "-"))
                               for s in args.source):
        return False
    if args.cwd and not any(c.casefold() in meta["cwd"].casefold() for c in args.cwd):
        return False
    if args.start and (stamp is None or stamp < args.start):
        return False
    if args.end and (stamp is None or stamp > args.end):
        return False
    return True


def fields(meta, turns, role):
    if role == "all" and meta["title"]:
        yield None, "title", meta["title"]
    for turn in turns:
        if not turn["skipped"]:
            for name in ("user", "assistant"):
                if role in ("all", name):
                    yield turn["turn"], name, turn[name]


def find_matches(meta, turns, args):
    if not args.patterns:
        return []
    found = set()
    matches = []
    for number, role, content in fields(meta, turns, args.role):
        first, stop, count = len(content), 0, 0
        for index, pattern in enumerate(args.patterns):
            for hit in pattern.finditer(content):
                found.add(index)
                if hit.start() < first or (hit.start() == first and hit.end() > stop):
                    first, stop = hit.span()
                count += 1
        if count:
            width = args.context_chars
            before = min(width // 3, max(0, width - (stop - first)))
            start = max(0, min(first - before, len(content) - width))
            snippet = " ".join(content[start:start + width].split())
            matches.append(dict(turn=number, role=role, snippet=snippet, match_count=count))
    return matches if len(found) == len(args.patterns) else None


def search(args):
    warnings = Counter()
    sources, projects = Counter(), Counter()
    stats = dict(total_files_scanned=0, matched_sessions=0, matched_turns=0,
                 total_turns=0, skipped_turns=0, skipped_files=0)
    results = []
    dates = []
    for path in archive_files(args.root, warnings):
        stats["total_files_scanned"] += 1
        try:
            meta, turns = parse_markdown(path.read_text(encoding="utf-8-sig"), warnings)
        except (OSError, ValueError):
            stats["skipped_files"] += 1
            warnings["invalid_or_unreadable_files"] += 1
            continue
        stamp = parse_timestamp(meta["timestamp"])
        if not matches_filters(meta, stamp, args):
            continue
        matches = find_matches(meta, turns, args)
        if matches is None:
            continue
        stats["matched_sessions"] += 1
        stats["total_turns"] += meta["turns"]
        stats["skipped_turns"] += meta["skipped_turns"]
        stats["matched_turns"] += len({m["turn"] for m in matches if m["turn"] is not None})
        sources[meta["source"]] += 1
        if meta["cwd"]:
            projects[meta["cwd"]] += 1
        if stamp:
            dates.append((stamp, meta["timestamp"]))
        if not args.stats:
            meta.update(path=str(path.relative_to(args.root)), absolute_path=str(path),
                        matches=matches, match_count=sum(m["match_count"] for m in matches))
            results.append((stamp, meta))

    # Stable second sort preserves the count and identity tie-breakers.
    results.sort(key=lambda r: (-r[1]["match_count"], r[1]["session_id"], r[1]["path"]))
    results.sort(key=lambda r: (r[0] is not None, r[0]), reverse=True)
    returned = [meta for _, meta in results[:args.limit or None]]
    stats.update(returned_sessions=len(returned), warnings=dict(sorted(warnings.items())),
                 by_source=dict(sorted(sources.items())),
                 by_cwd=dict(sorted(projects.items(), key=lambda p: (-p[1], p[0]))),
                 date_range=dict(earliest=min(dates)[1] if dates else None,
                                 latest=max(dates)[1] if dates else None))
    filters = {k: getattr(args, k) for k in ("source", "since", "until", "cwd", "role",
                                            "regex", "case_sensitive", "limit", "context_chars")}
    return dict(root=str(args.root), query=args.query, filters=filters, stats=stats, results=returned)


def display(report, markdown, stats_only):
    def literal(value):
        clean = "".join(c if c.isprintable() else " " for c in value)
        if markdown:
            return re.sub(r"([\\`*_{}\[\]()<>#+.!|~&:=@-])", r"\\\1", clean)
        return clean

    stats = report["stats"]
    prefix = "- " if markdown else ""
    if markdown:
        print("# Chat Export Digest\n")
        for key in ("query", "filters"):
            print(f"- {key.title()}: {literal(json.dumps(report[key], ensure_ascii=False))}")
        print("\n## Summary\n")
    if stats_only:
        print(f"{prefix}Total sessions: {stats['matched_sessions']}")
    else:
        print(f"{prefix}Matched sessions: {stats['matched_sessions']}  (returned {stats['returned_sessions']})")
    if stats_only or markdown:
        dates = stats["date_range"]
        print(f"{prefix}Total turns: {stats['total_turns']}  Skipped turns: {stats['skipped_turns']}"
              f"  Matched turns: {stats['matched_turns']}")
        print(f"{prefix}Date range: {dates['earliest'] or '-'} .. {dates['latest'] or '-'}")
        for label, entries in (("Sources", stats["by_source"].items()),
                               ("Top projects", list(stats["by_cwd"].items())[:10])):
            print(f"{prefix}{label}:")
            for name, count in entries:
                print(f"  {prefix}{count:5}  {literal(name)}")
    if stats["warnings"]:
        print(prefix + "Warnings: " + ", ".join(f"{k}={v}" for k, v in stats["warnings"].items()))
    if not stats["matched_sessions"]:
        print("No matching sessions.")
    for result in report["results"]:
        title = " ".join(result["title"].split()) or result["session_id"]
        print("\n" + ("## " if markdown else "") + literal(title))
        print(f"{prefix}{literal(result['timestamp'] or 'undated')} | {literal(result['source'])} | "
              f"{result['match_count']} matches")
        print(f"{prefix}cwd: {literal(result['cwd'] or '-')}")
        print(f"{prefix}File: {literal(result['path'])}")
        for match in result["matches"]:
            if match["role"] != "title":
                label = f"Turn {match['turn']} [{match['role']}]"
                print(("\n> " if markdown else "  ") + f"{label}: {literal(match['snippet'])}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("query", nargs="*", help="terms must all occur within a session")
    parser.add_argument("--root", "--dest", default=str(DEST_ROOT), help="archive directory")
    parser.add_argument("--regex", action="store_true")
    parser.add_argument("--case-sensitive", action="store_true")
    parser.add_argument("--source", action="append", default=[], help="repeat or separate by commas")
    parser.add_argument("--since", help="inclusive ISO date or timestamp (default zone UTC)")
    parser.add_argument("--until", help="inclusive ISO date or timestamp (whole day for dates)")
    parser.add_argument("--cwd", action="append", default=[], help="match any substring, ignoring case")
    parser.add_argument("--role", choices=("all", "user", "assistant"), default="all",
                        help="all includes the title")
    parser.add_argument("--limit", type=int, default=20, help="session limit (0 for all)")
    parser.add_argument("--context-chars", type=int, default=160, help="snippet length per message")
    parser.add_argument("--stats", action="store_true", help="summary only, before limiting sessions")
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--format", choices=("text", "markdown", "json"))
    formats.add_argument("--json", action="store_const", dest="format", const="json")
    args = parser.parse_intermixed_args(argv)
    if args.limit < 0 or args.context_chars < 0:
        parser.error("--limit and --context-chars must be nonnegative")
    args.start = parse_timestamp(args.since) if args.since is not None else None
    args.end = parse_timestamp(args.until, end=True) if args.until is not None else None
    if args.since is not None and not args.start:
        parser.error("invalid --since date or timestamp")
    if args.until is not None and not args.end:
        parser.error("invalid --until date or timestamp")
    if args.start and args.end and args.start > args.end:
        parser.error("--since must be earlier than or equal to --until")
    sources = sorted({s.strip().casefold() for group in args.source for s in group.split(",") if s.strip()})
    if args.source and not sources:
        parser.error("--source requires at least one non-empty source")
    args.source = sources
    try:
        args.patterns = [re.compile(term if args.regex else re.escape(term),
                                    0 if args.case_sensitive else re.I) for term in args.query]
    except (re.error, ValueError, OverflowError, RecursionError) as error:
        parser.error(f"invalid regex: {error}")
    if not args.root:
        parser.error("--root cannot be empty")
    try:
        root = Path(args.root).expanduser().absolute()
        if any(part.is_symlink() for part in [*reversed(root.parents), root]):
            parser.error("--root cannot contain a symlink")
        if not root.is_dir():
            parser.error(f"--root is not a directory: {root}")
    except (OSError, RuntimeError) as error:
        parser.error(f"invalid --root: {error}")
    args.root = root
    report = search(args)
    if args.format == "json":
        # A filesystem name may contain bytes decoded via surrogateescape.
        print(json.dumps(report, ensure_ascii=False).encode("utf-8", "backslashreplace").decode("utf-8"))
    else:
        display(report, args.format == "markdown", args.stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
