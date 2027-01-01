#!/usr/bin/env python3
"""Summarize exported Markdown chats without printing message bodies."""
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import csv
import heapq
import io
import json
import os
import re
import secrets
import stat
import unicodedata
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path

import common
import dossier
import search
from search import fields, matches_filters, parse_markdown, parse_timestamp

METRICS = ("sessions", "messages", "user_messages", "assistant_messages", "words", "chars")
BUCKET = ("sessions", "messages", "words")
WARNINGS = ("symlinks", "unreadable_entries", "unreadable_directories",
            "invalid_or_unreadable_files", "incomplete_sessions")
DEFINITIONS = {
    "messages": "One per nonempty user or assistant block in a recovered, non-skipped turn.",
    "words": ("One per CJK ideograph, kana or Hangul syllable, or other alphanumeric run "
              "with internal underscores and combining marks."),
    "chars": "Unicode code points in trimmed message bodies, including internal spaces and line breaks.",
}
# Fixed ranges also cover supplementary characters unknown to older Python versions.
SINGLE = re.compile(
    r"[〇㐀-䶿一-鿿豈-﫿\U00020000-\U0002a6df\U0002a700-\U0002ee5f"
    r"\U0002f800-\U0002fa1f\U00030000-\U0003347f"
    r"ぁ-ゖゝ-ゟァ-ヺー-ヿㇰ-ㇿｦ-ﾝ\U0001aff0-\U0001afff\U0001b000-\U0001b16f가-힣]"
)
HEADER_KEYS = {"session_id", "source", "title", "timestamp", "cwd", "turns", "source_file"}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def words(text):
    count = 0
    in_run = False
    for char in text:
        if SINGLE.fullmatch(char):
            count += 1
            in_run = False
            continue
        category = unicodedata.category(char)[0]
        if char in "_ﾞﾟ" or category == "M":
            continue
        if category in "LN":
            count += not in_run
            in_run = True
        else:
            in_run = False
    return count


def measure(meta, turns):
    counts = dict.fromkeys(METRICS, 0)
    counts["sessions"] = 1
    for _, role, body in fields(meta, turns, "all"):
        if role != "title" and body:
            counts[role + "_messages"] += 1
            counts["messages"] += 1
            counts["words"] += words(body)
            counts["chars"] += len(body)
    return counts


def period(stamp, group):
    day = stamp[0].date()
    if group == "week":
        year, week, _ = day.isocalendar()
        return f"{year:04d}-W{week:02d}"
    return day.isoformat()[:7 if group == "month" else 10]


def validate_header(text):
    # The reader has already normalized newlines and stripped the UTF-8 BOM.
    if not text.startswith("---\n"):
        raise ValueError
    seen = set()
    guards = set()
    start = 4
    while True:
        end = text.find("\n", start)
        if end < 0:
            raise ValueError
        line = text[start:end]
        start = end + 1
        if line == "---":
            return guards
        key, sep, value = line.partition(": ")
        if not sep or key not in HEADER_KEYS or key in seen:
            raise ValueError
        seen.add(key)
        # search strips whitespace from unquoted fields before we see them.
        if re.match(r"^\s*\t", value):
            guards.add(key)


def identity(info):
    return info.st_dev, info.st_ino


@contextmanager
def open_directory(path):
    """Walk the original absolute path without following even intermediate links."""
    fd = os.open(path.anchor, DIR_FLAGS)
    try:
        for name in path.parts[1:]:
            child = os.open(name, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def candidates(directory, relative, warnings, protected, on_error=None):
    try:
        with os.scandir(directory) as entries:
            ordered = sorted(entries, key=lambda entry: entry.name)
    except OSError:
        warnings["unreadable_directories"] += 1
        if on_error:
            on_error(relative, "unreadable_directories")
        return
    names = {entry.name for entry in ordered}
    for entry in ordered:
        path = relative / entry.name
        try:
            if entry.is_symlink():
                warnings["symlinks"] += 1
            elif entry.is_dir(follow_symlinks=False):
                try:
                    child = os.open(entry.name, DIR_FLAGS, dir_fd=directory)
                except OSError:
                    warnings["unreadable_directories"] += 1
                    if on_error:
                        on_error(path, "unreadable_directories")
                    continue
                try:
                    # A bind mount can expose a subtree without its usual ancestors.
                    protected.add(identity(os.fstat(child)))
                    yield from candidates(child, path, warnings, protected, on_error)
                finally:
                    os.close(child)
            elif entry.is_file(follow_symlinks=False) and (
                    entry.name.endswith(".chat.jsonl") or
                    (entry.name.endswith(".md") and path.with_suffix(".chat.jsonl").name not in names)
                    or (entry.name.lower().endswith(".md") and not entry.name.endswith(".md"))):
                yield directory, path
        except OSError:
            warnings["unreadable_entries"] += 1
            if on_error:
                on_error(path, "unreadable_entries")


def archive_inputs(args, warnings):
    for root in args.roots:
        is_dir = root in args.directories
        parent = root if is_dir else root.parent
        try:
            with open_directory(parent) as fd:
                if identity(os.fstat(fd)) != args.parents[parent]:
                    raise OSError
                if is_dir:
                    yield from candidates(fd, Path(), warnings, args.protected)
                else:
                    yield fd, Path(root.name)
        except OSError:
            if is_dir:
                warnings["unreadable_directories"] += 1
            else:
                yield None, Path(root.name)


def decode(directory, path, data, parsed):
    if path.name.endswith(".chat.jsonl"):
        meta, turns = search.parse_v2(data, parsed, search.view_bytes(path, directory, 64 << 20))
        return meta, turns, {k for k, v in meta.items() if isinstance(v, str) and re.match(r"^\s*\t", v)}
    text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    if search.is_view(text):
        parsed["missing_authoritative_files"] += 1
        raise ValueError("missing structured archive")
    guards = validate_header(text)
    return (*parse_markdown(text, parsed), guards)


def read_sessions(args, warnings, totals):
    seen = set()
    for directory, path in archive_inputs(args, warnings):
        totals["files_scanned"] += 1
        parsed = Counter()
        try:
            if directory is None:
                raise ValueError
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            key = identity(info)
            if key in seen:
                totals["files_scanned"] -= 1
                continue
            seen.add(key)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                if not os.path.samestat(info, os.fstat(fd)):
                    raise ValueError
                meta, turns, guards = decode(directory, path, stream.read(), parsed)
        except (OSError, ValueError):
            warnings.update(parsed)
            warnings["invalid_or_unreadable_files"] += 1
            continue
        stamp = parse_timestamp(meta["timestamp"])
        if matches_filters(meta, stamp, args):
            warnings.update(parsed)
            if not search.repeated_copy(turns, seen, warnings):
                yield stamp, meta, turns, str(path), guards


class MetadataCleaner(dossier.Cleaner):
    def regions(self, text):
        yield from super().regions(text)
        for match in re.finditer(r"sk-[A-Za-z0-9_-]{20,}", text):
            yield *match.span(), "apikey"
        for match in dossier.PII["email"].finditer(text):
            yield *match.span(), "email"


# Spaces may belong to the path. Conservatively mask through the end of the line.
ABSOLUTE = re.compile(r"""(?:file://|(?<![\w./])(?:[A-Za-z]:[\\/]|\\\\|~/|/))[^\n]+""")


def summarize(args):
    cleaner = MetadataCleaner(args)

    def clean(value, guarded=False):
        # Preserve the CSV guard even for a leading control removed by Cleaner.
        guard = guarded or re.match(r"^\s*[\t\r]", value)
        value = ABSOLUTE.sub("<ABSOLUTE_PATH>", cleaner.redact(dossier.CONTROLS.sub("", value)))
        value = value.encode("utf-8", "backslashreplace").decode("utf-8")
        value = "".join(c if c.isprintable() else " " for c in value)
        if args.format == "csv" and (guard or value.lstrip().startswith(("=", "+", "-", "@"))):
            return "'" + value
        return value

    warnings = Counter(dict.fromkeys(WARNINGS, 0))
    totals = Counter(dict.fromkeys((*METRICS, "files_scanned", "undated_sessions", "skipped_turns"), 0))
    sources = defaultdict(Counter)
    buckets = defaultdict(Counter)
    dates = {}
    guarded_sources = set()

    def rankings():
        for stamp, meta, turns, path, guards in read_sessions(args, warnings, totals):
            counts = measure(meta, turns)
            totals.update(counts)
            totals["skipped_turns"] += meta["skipped_turns"]
            source = meta["source"]
            if "source" in guards:
                guarded_sources.add(source)
            sources[source].update(counts)
            timestamp = meta["timestamp"] if stamp else None
            if stamp:
                point = stamp, timestamp
                first, last = dates.get(source, (point, point))
                dates[source] = min(first, point), max(last, point)
                buckets[period(stamp, args.group_by)].update({k: counts[k] for k in BUCKET})
            else:
                totals["undated_sessions"] += 1
            if args.top:
                key = (-counts["messages"], -counts["words"],
                       dossier.sort_key((stamp, (meta["session_id"], path))))
                row = dict(source=source, timestamp=timestamp, session_id=meta["session_id"],
                           **{k: counts[k] for k in METRICS[1:]})
                if not args.no_titles:
                    row["title"] = meta["title"]
                if args.include_paths:
                    row["path"] = path
                yield key, row, guards

    # Even with --top 0 the generator must run to completion for the totals.
    ranked = heapq.nsmallest(args.top or 1, rankings(), key=lambda item: item[0])
    labels = {}
    used = set()
    suffix = Counter()
    for source in sorted(sources):
        base = clean(source, source in guarded_sources)
        label = base
        while label in used:
            suffix[base] += 1
            label = f"{base} #{suffix[base] + 1}"
        labels[source] = label
        used.add(label)

    def bounds(values):
        return dict(earliest=min(values)[1] if values else None, latest=max(values)[1] if values else None)

    top = []
    for rank, (_, row, guards) in enumerate(ranked, 1):
        row["source"] = labels[row["source"]]
        for field in ("session_id", "title", "path"):
            if field in row:
                row[field] = clean(row[field], field in guards)
        top.append(dict(rank=rank, **row))
    summary = dict(totals, warnings=dict(warnings),
                   skipped_files=warnings["invalid_or_unreadable_files"],
                   incomplete_sessions=warnings["incomplete_sessions"])
    filters = {k: getattr(args, k) for k in ("since", "until", "top", "include_paths", "no_titles")}
    filters["source_count"] = len(args.source)
    return dict(schema_version=1, filters=filters, totals=summary, definitions=DEFINITIONS,
                date_range=bounds([v for values in dates.values() for v in values]),
                by_source={labels[s]: dict(sources[s], **bounds(dates.get(s))) for s in sorted(sources)},
                timeline=dict(group_by=args.group_by, buckets=[
                    dict(period=p, **buckets[p]) for p in sorted(buckets)]),
                top_sessions=top)


def tables(report):
    totals = report["totals"]
    values = {k: v for k, v in totals.items() if k != "warnings"}
    values.update(report["date_range"])
    yield "total", "Totals", ("name", "value"), [dict(name=k, value=v) for k, v in values.items()]
    yield "source", "By source", ("source", *METRICS, "earliest", "latest"), [
        dict(source=k, **v) for k, v in report["by_source"].items()]
    timeline = report["timeline"]
    yield "timeline", "Timeline by " + timeline["group_by"], ("period", *BUCKET), timeline["buckets"]
    columns = ["rank", "session_id", "source", "timestamp", *METRICS[1:]]
    if not report["filters"]["no_titles"]:
        columns.append("title")
    if report["filters"]["include_paths"]:
        columns.append("path")
    yield "top", "Top sessions", columns, report["top_sessions"]
    yield "total", "Warnings", ("name", "value"), [
        dict(name="warnings." + k, value=v) for k, v in totals["warnings"].items()]


def csv_output(report):
    rows = list(tables(report))
    columns = dict.fromkeys(c for _, _, names, _ in rows for c in names)
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=["section", *columns], lineterminator="\n")
    writer.writeheader()
    for section, _, _, records in rows:
        for row in records:
            writer.writerow(dict(section=section, **row))
    return out.getvalue()


def display(report, markdown):
    lines = [("# " if markdown else "") + "Chat Export Stats"]
    for _, heading, columns, records in tables(report):
        lines.extend(["", ("## " if markdown else "") + heading, ""])
        rows = [[str(row[k]) if row[k] is not None else "" for k in columns] for row in records]
        if markdown:
            lines.extend(["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"])
            for row in rows:
                lines.append("| " + " | ".join(v.translate(dossier.ESCAPE) for v in row) + " |")
        else:
            widths = [max(map(len, cells)) for cells in zip(columns, *rows)]
            for row in [columns, *rows]:
                lines.append("  ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip())
    return "\n".join(lines) + "\n"


def validate_paths(args):
    args.roots = []
    args.directories = set()
    args.parents = {}
    for value in args.paths or [common.DEST_ROOT]:
        path = Path(value).expanduser().absolute()
        if not value or any(p.is_symlink() for p in (*reversed(path.parents), path)):
            raise ValueError
        if path.name.endswith(".md") and path.is_file() and os.path.lexists(path.with_suffix(".chat.jsonl")):
            path = path.with_suffix(".chat.jsonl")
        info = path.lstat()
        path = Path(os.path.normpath(path))
        if stat.S_ISDIR(info.st_mode):
            args.parents[path] = identity(info)
            args.directories.add(path)
        elif not stat.S_ISREG(info.st_mode) or not (path.name.lower().endswith(".md") or path.name.endswith(".chat.jsonl")):
            raise ValueError
        else:
            args.parents[path.parent] = identity(path.parent.lstat())
        args.roots.append(path)
    args.protected = set(args.parents.values())
    # Scan each subtree once, even for nested roots with skipped symlinks.
    args.roots = [p for p in dict.fromkeys(args.roots)
                  if p not in args.directories or args.directories.isdisjoint(p.parents)]


def check_ancestry(directory, protected):
    fd = os.dup(directory)
    try:
        while True:
            current = identity(os.fstat(fd))
            if current in protected:
                raise ValueError
            parent = os.open("..", DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = parent
            if identity(os.fstat(fd)) == current:
                return
    finally:
        os.close(fd)


def write_output(args, data):
    target = Path(args.out).expanduser().absolute()
    if not args.out or args.out.endswith(os.sep) or target.name in ("", ".."):
        raise ValueError
    with open_directory(target.parent) as directory:
        check_ancestry(directory, args.protected)
        try:
            os.stat(target.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError

        temp = ".stats-" + secrets.token_hex(16)
        if temp == target.name:
            raise ValueError
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(fd, 0o600)
                stream.write(data)
                stream.flush()
                intended = os.fstat(fd)
                current = os.stat(temp, dir_fd=directory, follow_symlinks=False)
                if not os.path.samestat(intended, current) or current.st_nlink != 1:
                    raise ValueError
                check_ancestry(directory, args.protected)
                # link fails atomically if any directory entry won the race.
                os.link(temp, target.name, src_dir_fd=directory, dst_dir_fd=directory,
                        follow_symlinks=False)
                published = os.stat(target.name, dir_fd=directory, follow_symlinks=False)
                if not os.path.samestat(intended, published) or published.st_nlink != 2:
                    raise ValueError
        finally:
            os.unlink(temp, dir_fd=directory)
        published = os.stat(target.name, dir_fd=directory, follow_symlinks=False)
        if not os.path.samestat(intended, published) or published.st_nlink != 1:
            raise ValueError


def main(argv=None):
    parser = dossier.Parser(description=__doc__, allow_abbrev=False)
    parser.set_defaults(cwd=[], no_redact=False, mask_pii=False)
    parser.add_argument("paths", nargs="*", metavar="PATH", help="archive directories, Markdown or .chat.jsonl files")
    parser.add_argument("--source", action="append", default=[], help="repeat or separate by commas")
    parser.add_argument("--since", help="inclusive ISO date or timestamp")
    parser.add_argument("--until", help="inclusive ISO date or timestamp")
    parser.add_argument("--group-by", choices=("day", "week", "month"), default="month")
    parser.add_argument("--top", type=int, default=10, help="session limit (default 10, 0 disables)")
    parser.add_argument("--format", choices=("text", "markdown", "json", "csv"))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--include-paths", action="store_true")
    parser.add_argument("--no-titles", action="store_true")
    parser.add_argument("--out", help="new file outside all archive directories")
    args = parser.parse_intermixed_args(argv)
    if args.json and args.format not in (None, "json"):
        parser.error("--json conflicts with --format")
    args.format = "json" if args.json else args.format or "text"
    if args.top < 0:
        parser.error("--top must be nonnegative")
    args.start = parse_timestamp(args.since) if args.since is not None else None
    args.end = parse_timestamp(args.until, end=True) if args.until is not None else None
    if ((args.since is not None and not args.start) or (args.until is not None and not args.end)
            or (args.start and args.end and args.start > args.end)):
        parser.error("invalid date range")
    sources = sorted({s.strip().casefold() for group in args.source for s in group.split(",") if s.strip()})
    if args.source and not sources:
        parser.error("--source requires at least one non-empty source")
    args.source = sources
    try:
        validate_paths(args)
    except (OSError, RuntimeError, ValueError):
        parser.error("expected existing directories or Markdown files without symlinks")
    report = summarize(args)
    if args.format == "json":
        text = json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n"
    elif args.format == "csv":
        text = csv_output(report)
    else:
        text = display(report, args.format == "markdown")
    data = text.encode("utf-8", "backslashreplace")
    if args.out is not None:
        try:
            write_output(args, data)
        except (OSError, ValueError, RuntimeError):
            parser.error("cannot safely create --out outside the archive")
    else:
        try:
            sys.stdout.buffer.write(data)
            sys.stdout.flush()
        except BrokenPipeError:
            with open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), sys.stdout.fileno())
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
