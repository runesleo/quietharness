#!/usr/bin/env python3
"""Search exported Markdown chats without writing an index or opening source databases."""
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import argparse
import heapq
import io
import stat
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

    turns, number = parse_turns(body, declared)
    if turns.unknown:
        meta["ambiguous"] = True
        if warnings is not None:
            warnings["ambiguous_sessions"] += 1
            warnings["ambiguous_spans"] += len(turns.unknown)
    if not turns and not turns.unknown and (number or declared != "0"):
        raise ValueError("no complete chat turns")
    if turns.unknown or len(turns) != number or (declared is not None and declared != str(number)):
        if warnings is not None:
            warnings["incomplete_sessions"] += 1
    meta["turns"] = len(turns)
    meta["skipped_turns"] = sum(t["skipped"] for t in turns)
    return meta, turns


def _user_start(lines, i):
    start = i + 1
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start < len(lines) and lines[start] == "**User:**":
        return start + 1
    return None


def _ordinal(heading):
    digits = heading[1]
    # Reject noncanonical or oversized numbers before integer conversion.
    if digits.startswith("0") or len(digits) > len(str(sys.maxsize)):
        return 0
    return int(digits)


def _separate_block(lines, i, heading):
    # common.render puts a blank line between turns and before the user label.
    # A heading in the middle of a message is too weak to infer a missing turn.
    return (not i or not lines[i - 1].strip()) and (
        heading[2] is not None or (i + 1 < len(lines) and not lines[i + 1].strip())
    )


def _recovery_points(lines):
    """Order possible starts by turn number, breaking ties by line number."""
    candidates = []
    pending = []
    for i, line in outside_fences(lines):
        if line == "**Assistant:**":
            candidates.extend(pending)
            pending.clear()
            continue
        heading = TURN.fullmatch(line)
        if not heading:
            continue
        ordinal = _ordinal(heading)
        if not ordinal or not _separate_block(lines, i, heading):
            continue
        if heading[2]:
            candidates.append((ordinal, i))
        elif _user_start(lines, i) is not None:
            # Keep competing starts until the reply. A quoted Turn 42 must
            # not hide the real Turn 2 that follows it before that reply.
            pending.append((ordinal, i))
    heapq.heapify(candidates)
    return candidates


class ParsedTurns(list):
    """Keep unresolved text out of serializable metadata and speaker fields."""
    def __init__(self):
        super().__init__()
        self.unknown = []


def _conflicts(lines, declared):
    # Only canonical, unfenced blocks can compete. A stale count cannot
    # invalidate a lone jump. Use it to exclude out-of-range examples when
    # there is also an in-range start (legacy Turn 42 regression).
    limit = int(declared) if declared and re.fullmatch(r"[1-9][0-9]{0,18}", declared) else None
    blocks = []
    for i, line in outside_fences(lines):
        if line == "**Assistant:**" and blocks and (not blocks[-1][3] or (
                not lines[i-1].strip() and i+2 < len(lines)
                and not lines[i+1].strip() and lines[i+2].strip())):
            blocks[-1][3] += 1
        heading = TURN.fullmatch(line)
        if not heading or not _separate_block(lines, i, heading):
            continue
        n = _ordinal(heading)
        if n and (heading[2] or _user_start(lines, i) is not None):
            blocks.append([i, n, bool(heading[2]), 0])

    # A cluster ends at a real reply or a skipped turn. Multiple starts
    # sharing one answer cannot independently establish their speakers.
    groups, pending = [], []
    for block in blocks:
        pending.append(block)
        if block[2] or block[3]:
            valid = [b for b in pending if not limit or b[1] <= limit]
            groups.append(valid or pending)
            pending = []
    # When all declared ordinals exist in order, an out-of-range
    # example between them is literal text, not a reversed sequence.
    if limit and len(groups) > limit:
        bounded = [g for g in groups if g[0][1] <= limit]
        if len(bounded) == limit and all(len(g) == 1 and g[0][1] == n
                                         for n, g in enumerate(bounded, 1)):
            groups = bounded
    # Merge overlapping or reversed ordinal ranges, including fully
    # formed duplicate examples. Never choose the smallest candidate.
    stack = []
    for group in groups:
        lo, hi = min(b[1] for b in group), max(b[1] for b in group)
        start = group[0][0]
        conflict = len(group) > 1 or group[-1][3] > 1
        while stack and stack[-1][2] >= lo:
            start, prev_lo, prev_hi, _ = stack.pop()
            lo, hi = min(lo, prev_lo), max(hi, prev_hi)
            conflict = True
        stack.append((start, lo, hi, conflict))
    cursor = 0
    # A complete example between two gaps has the same bytes as an
    # isolated surviving turn. Skipped records have no speaker to infer.
    for j, (start, lo, hi, conflict) in enumerate(stack):
        isolated = (0 < j < len(stack)-1 and stack[j-1][2]+1 < lo
                    and hi+1 < stack[j+1][1] and not TURN.fullmatch(lines[start])[2])
        if conflict or isolated:
            stop = stack[j+1][0] if j+1 < len(stack) else len(lines)
            while cursor < len(blocks) and blocks[cursor][0] < start:
                cursor += 1
            ids = set()
            while cursor < len(blocks) and blocks[cursor][0] < stop:
                ids.add(blocks[cursor][1])
                cursor += 1
            yield start, stop, sorted(ids)


def parse_turns(body, declared=None):
    lines = body.split("\n")
    result = ParsedTurns()
    offset = number = 0
    for start, stop, ids in _conflicts(lines, declared):
        certain, number = _parse_blocks("\n".join(lines[offset:start]), declared)
        result.extend(certain)
        result.unknown.append(("\n".join(lines[start:stop]), ids))
        offset = stop
    certain, number = _parse_blocks("\n".join(lines[offset:]), declared)
    result.extend(certain)
    # Preserve audit.py's two-value interface and exclude ambiguous sessions
    # from complete-content deduplication even if a declared count matches.
    return result, number if not result.unknown else -1


def _parse_blocks(body, declared=None):
    """Return complete blocks and the last ordinal, so gaps still signal an incomplete session."""
    lines = body.split("\n")
    turns = []
    number = 0
    user = assistant = None
    candidates = None
    recovered = False
    for i, line in outside_fences(lines):
        heading = TURN.fullmatch(line)
        if heading:
            ordinal = _ordinal(heading)
            if ordinal <= number:
                continue
            jump = ordinal > number + 1
            # Keep a recovered question intact through its first reply marker,
            # including an embedded next-number heading and user label.
            if user is not None and assistant is None and (recovered or jump):
                continue
            if jump and number and len(turns) == number and declared == str(number):
                # A complete export can end with a quoted example.
                continue
            if jump or (recovered and assistant is not None):
                if candidates is None:
                    candidates = _recovery_points(lines)
                # Prefer the smallest remaining forward step. Both cursors
                # only advance, so discard each stale candidate at most once.
                while candidates and (candidates[0][0] <= number or candidates[0][1] < i):
                    heapq.heappop(candidates)
                if not candidates or candidates[0] != (ordinal, i):
                    continue
            recovered = jump
            if assistant is not None:
                turns[-1]["assistant"] = "\n".join(lines[assistant:i]).strip()
            number = ordinal
            user = assistant = None
            if heading[2]:
                turns.append({"turn": number, "skipped": True})
            else:
                user = _user_start(lines, i)
        elif user is not None and assistant is None and line == "**Assistant:**":
            turns.append({"turn": number, "skipped": False,
                          "user": "\n".join(lines[user:i]).strip()})
            assistant = i + 1
    if assistant is not None:
        turns[-1]["assistant"] = "\n".join(lines[assistant:]).strip()
    return turns, number


def _record(raw):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate key")
        return dict(pairs)
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(obj, dict):
            raise ValueError("expected record")
        json.dumps(obj, ensure_ascii=False).encode()
        return obj
    except RecursionError as exc:
        raise ValueError("invalid nesting") from exc


def is_view(text):
    normalized = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    header = normalized[4:].partition("\n---\n")[0]
    return normalized.startswith("---\n") and bool(re.search(r"(?m)^archive_version:", header))


def repeated_copy(turns, copies, warnings):
    # Only byte-identical structured archives. Never conflate edits, different
    # sources or distinct damaged records with the same surviving messages.
    key = getattr(turns, "archive_digest", None)
    if key is None:
        return False
    if key in copies:
        warnings["duplicate_copies"] += 1
        return True
    copies.add(key)
    return False


def view_path(path):
    return path.with_name(path.name[:-len(".chat.jsonl")] + ".md")


def view_bytes(path, directory=None, limit=None):
    view = view_path(path)
    try:
        fd = os.open(view if directory is None else view.name,
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                return stream.read(-1 if limit is None else limit + 1)
    except OSError:
        pass
    return None


def parse_v2(data, warnings, view):
    import hashlib
    with io.BytesIO(data) as stream:
        h = _record(next(stream, b""))
        keys = ("session_id", "source", "timestamp", "title", "cwd", "source_file")
        if (h.get("type") != "session" or h.get("version") != 2
                or type(h.get("version")) is not int or type(h.get("turns")) is not int or h["turns"] < 0
                or not all(isinstance(h.get(k), str) for k in keys)
                or not h["source"] or not h["session_id"]):
            raise ValueError("bad v2 header")
        meta = {k: h[k] for k in keys}
        records, seen = {}, set()
        damaged = 0
        for raw in stream:
            try:
                r = _record(raw)
                n = r.get("turn")
                if r.get("type") != "turn" or type(n) is not int or not 1 <= n <= h["turns"]:
                    raise ValueError("bad ordinal")
                if n in seen:
                    records.pop(n, None)
                    raise ValueError("duplicate ordinal")
                seen.add(n)
                if r.get("skipped") is True and set(r) == {"turn", "type", "skipped"}:
                    records[n] = dict(turn=n, skipped=True)
                elif (isinstance(r.get("user"), str) and isinstance(r.get("assistant"), list)
                      and r["user"].strip() and r["assistant"]
                      and all(isinstance(v, str) and v.strip() for v in r["assistant"])
                      and set(r) == {"type", "turn", "user", "assistant"}):
                    records[n] = dict(turn=n, skipped=False, user=r["user"],
                                      assistant="\n\n".join(r["assistant"]))
                else:
                    raise ValueError("bad message")
            except ValueError:
                damaged += 1
    if damaged:
        warnings["invalid_records"] += damaged
    if damaged or len(records) != h["turns"]:
        warnings["incomplete_sessions"] += 1
    if view is None or hashlib.sha256(view).hexdigest() != h.get("view_sha256"):
        warnings["missing_or_stale_views"] += 1
    turns = ParsedTurns()
    turns.archive_digest = hashlib.sha256(data).digest()
    turns.extend(records[n] for n in sorted(records))
    meta.update(turns=len(turns), skipped_turns=sum(t["skipped"] for t in turns), archive_version=2)
    return meta, turns


def read_v2(path, warnings):
    return parse_v2(path.read_bytes(), warnings, view_bytes(path))


def read_search_archive(path, warnings):
    if path.name.endswith(".chat.jsonl"):
        return read_v2(path, warnings)
    text = path.read_text(encoding="utf-8-sig")
    if is_view(text):
        warnings["missing_authoritative_files"] += 1
        raise ValueError("missing v2 data")
    return parse_markdown(text, warnings)


def archive_files(root, warnings, *, structured=False):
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
                        elif structured and entry.name.endswith(".chat.jsonl") and entry.is_file(follow_symlinks=False):
                            yield Path(entry.path)
                        elif entry.name.lower().endswith(".md") and entry.is_file(follow_symlinks=False):
                            if structured and os.path.lexists(Path(entry.path).with_suffix(".chat.jsonl")):
                                continue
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
    def searchable():
        yield from fields(meta, turns, args.role)
        # Other consumers (stats and dossier) require actual speakers only.
        if args.role == "all":
            for text, candidates in turns.unknown:
                yield None, "unknown", text

    unknown = iter(turns.unknown)
    for number, role, content in searchable():
        if role == "unknown":
            candidates = next(unknown)[1]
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
            if role == "unknown":
                matches[-1].update(ambiguous=True, candidate_turns=candidates)
    return matches if len(found) == len(args.patterns) else None


def search(args):
    warnings = Counter()
    sources, projects = Counter(), Counter()
    stats = dict(total_files_scanned=0, matched_sessions=0, matched_turns=0,
                 total_turns=0, skipped_turns=0, skipped_files=0)
    results = []
    dates = []
    copies = set()
    for path in archive_files(args.root, warnings, structured=True):
        stats["total_files_scanned"] += 1
        try:
            meta, turns = read_search_archive(path, warnings)
        except (OSError, ValueError):
            stats["skipped_files"] += 1
            warnings["invalid_or_unreadable_files"] += 1
            continue
        stamp = parse_timestamp(meta["timestamp"])
        if not matches_filters(meta, stamp, args):
            continue
        if repeated_copy(turns, copies, warnings):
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
                if match["role"] == "unknown":
                    label = "Ambiguous [unknown]"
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
