#!/usr/bin/env python3
"""Export selected Markdown chats as a read-only, redacted conversation dossier."""
import sys

sys.dont_write_bytecode = True

import argparse
import heapq
import json
import os
import re
import secrets
import stat
import string
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

import common
import search
from search import ISO, archive_files, fields, matches_filters, parse_markdown, parse_timestamp

CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
ABSOLUTE = re.compile(r"""(?:file://|(?<![\w./:])(?:[A-Za-z]:[\\/]|\\\\|~/|/))[^\s"'<>]+""")
PLACEHOLDER = re.compile(r"<REDACTED(?:_[A-Z0-9_]+)?>")
PRIVATE_BEGIN = re.compile(r"-----BEGIN ((?:[A-Z0-9]+(?:-[A-Z0-9]+)* )*PRIVATE KEY)-----")
PEM_LINE = re.compile(
    r"(?:[A-Za-z0-9+/_-]+=*|(?:Proc-Type|DEK-Info|Content-Domain):[^\n]*)[ \t]*(?=\n|$)",
    re.I,
)
USERINFO = re.compile(r"://([^/\s?#@]+)@")
PARAM_NAME = re.compile(r"(?i)[?&;](?:token|api_key|access_token|password|sig|signature|key|secret)=(?=[^&#;\s])")
PARAM = re.compile(PARAM_NAME.pattern + r"([^&#;\s]+)")
ASSIGNMENT = re.compile(r"""(?i)\b([A-Z0-9_]+)(?:\\?["'])?\s*[=:]\s*""")
AUTH = re.compile(r"(?i)\bauthorization[ \t]*:[ \t]*(bearer|basic|token)[ \t]+(\S+)")
QUOTE = re.compile(r"""\\?["']""")
VALUE = re.compile(r"\S+")
SENSITIVE = re.compile(r"(?i)SECRET|PASSWORD|PRIVATE_KEY|API_KEY|TOKEN")
EXTRA = {
    "google": re.compile(r"\bAIza[A-Za-z0-9_-]{20,}"),
    "npm": re.compile(r"\bnpm_[A-Za-z0-9]{16,}"),
    "jwt": re.compile(r"(?<![\w-])eyJ[\w-]*\.[\w-]+\.[\w-]+", re.ASCII),
    "stripe": re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{8,}"),
}
PII = {
    "email": re.compile(r"(?<![\w.+%-])[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}"),
    "phone": re.compile(r"(?<!\w)(?!\d{4}-\d\d-\d\d\b)\+?\(?(?:\d[ ().-]{0,3}){8,14}\d(?!\w)"),
}
ESCAPE = str.maketrans({c: "\\" + c for c in string.punctuation})


class Cleaner:
    assignment = ASSIGNMENT
    sensitive = SENSITIVE
    phone = PII["phone"]
    extra = EXTRA
    redactions = common.REDACTIONS

    def __init__(self, args):
        self.enabled = not args.no_redact
        self.mask_pii = self.enabled and args.mask_pii
        self.counts = Counter()

    @staticmethod
    def private_keys(text):
        markers = PRIVATE_BEGIN.finditer(text)
        marker = next(markers, None)
        while marker:
            following = next(markers, None)
            limit = following.start() if following else len(text)
            closing = "-----END " + marker[1] + "-----"
            end = text.find(closing, marker.end(), limit)
            if end >= 0:
                pos = end + len(closing)
            else:
                # Keep the newline before subsequent prose, including after blank lines.
                pos = marker.end()
                cursor = pos
                while cursor < limit:
                    if text[cursor] in " \t\n":
                        cursor += 1
                        continue
                    body = PEM_LINE.match(text, cursor, limit)
                    if not body:
                        break
                    pos = cursor = body.end()
            yield marker.start(), pos, "privkey"
            marker = following

    @classmethod
    def assignments(cls, text):
        # Test names separately and scan each value once, even for nested assignments.
        consumed = line_end = 0
        for match in cls.assignment.finditer(text):
            if match.start() < consumed or not cls.sensitive.search(match[1]):
                continue
            if match.start() and PARAM_NAME.match(text, match.start() - 1):
                continue
            start = match.end()
            quote = QUOTE.match(text, start)
            if quote:
                start = quote.end()
                # Cache the line boundary for compact JSON with many fields.
                if start > line_end:
                    line_end = text.find("\n", start)
                    if line_end < 0:
                        line_end = len(text)
                end = text.find(quote[0], start, line_end)
                while end > start and text[end - 1] == "\\" and len(quote[0]) == 1:
                    end = text.find(quote[0], end + 1, line_end)
                if end < 0:
                    consumed = end = line_end
                else:
                    consumed = end + len(quote[0])
            else:
                if PLACEHOLDER.match(text, start):
                    continue
                value = VALUE.match(text, start)
                if not value:
                    continue
                consumed = end = value.end()
            if start < end:
                yield start, end, "assignment"

    def regions(self, text):
        yield from self.private_keys(text)
        yield from self.assignments(text)
        for match in AUTH.finditer(text):
            yield (*match.span(2), "bearer" if match[1].lower() == "bearer" else "authorization")
        for pattern, category in ((USERINFO, "url_userinfo"), (PARAM, "url_param")):
            for match in pattern.finditer(text):
                yield (*match.span(1), category)
        for category, pattern in self.extra.items():
            for match in pattern.finditer(text):
                yield (*match.span(), category)
        for pattern, replacement in self.redactions[1:]:
            if replacement == r"\1=<REDACTED>":
                continue
            if replacement.startswith("\\1"):
                for match in pattern.finditer(text):
                    yield VALUE.search(text, match.end(1), match.end()).start(), match.end(), "bearer"
            else:
                category = replacement.removeprefix("<REDACTED_")[:-1].lower()
                for match in pattern.finditer(text):
                    yield (*match.span(), category)
        if self.mask_pii:
            for match in PII["email"].finditer(text):
                yield (*match.span(), "email")
            # Exclude whole ISO spans, including fractional seconds and offsets.
            start = 0
            for stamp in ISO.finditer(text):
                for match in self.phone.finditer(text, start, stamp.start()):
                    yield (*match.span(), "phone")
                start = stamp.end()
            for match in self.phone.finditer(text, start):
                yield (*match.span(), "phone")

    def redact(self, text):
        # Outer values take precedence. Merge intersecting spans before counting.
        regions = sorted(self.regions(text), key=lambda span: (span[0], -span[1]))
        parts = []
        cursor = 0
        for start, end, category in regions:
            if PLACEHOLDER.match(text, start, end):
                continue
            if start >= cursor:
                parts.extend((text[cursor:start], "<REDACTED_" + category.upper() + ">"))
                self.counts[category] += 1
            cursor = max(cursor, end)
        return "".join(parts) + text[cursor:]

    def clean(self, value, cwd=False):
        text = CONTROLS.sub("", value).encode("utf-8", "backslashreplace").decode("utf-8")
        if self.enabled:
            text = self.redact(text)
        if cwd and (text.startswith(("/", "~/")) or PureWindowsPath(text).is_absolute()):
            return "<ABSOLUTE_PATH>"
        return ABSOLUTE.sub("<ABSOLUTE_PATH>", text)


def select(args, warnings, inputs, summary):
    requested = set(args.session)
    missing = requested.copy()
    seen = set()
    for path in archive_files(args.root, warnings, structured=True):
        structured = path.name.endswith(".chat.jsonl")
        if structured:
            try:
                view = search.view_path(path).lstat()
                inputs.add((view.st_dev, view.st_ino))
            except OSError:
                pass
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                inputs.add((info.st_dev, info.st_ino))
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError
                parsed = Counter()
                if structured:
                    meta, turns = search.parse_v2(stream.read(), parsed, search.view_bytes(path))
                else:
                    text = stream.read().decode("utf-8-sig")
                    if search.is_view(text):
                        warnings["missing_authoritative_files"] += 1
                        raise ValueError
                    meta, turns = parse_markdown(text, parsed)
                warnings.update(parsed)
                meta["incomplete"] = bool(parsed["incomplete_sessions"])
        except (OSError, ValueError):
            warnings["invalid_or_unreadable_files"] += 1
            continue
        relative = str(path.relative_to(args.root))
        keys = (meta["session_id"], relative)
        selectors = (*keys, str(search.view_path(path).relative_to(args.root))) if structured else keys
        missing.difference_update(selectors)
        if requested and requested.isdisjoint(selectors):
            continue
        stamp = parse_timestamp(meta["timestamp"])
        if not matches_filters(meta, stamp, args):
            continue
        if not all(any(p.search(value) for _, _, value in fields(meta, turns, "all"))
                   for p in args.patterns):
            continue
        if search.repeated_copy(turns, seen, warnings):
            continue
        summary["sessions_matched"] += 1
        yield stamp, keys, meta, turns[:args.max_turns or None]
    if missing:
        warnings["unknown_sessions"] = len(missing)


def sort_key(row):
    stamp, keys = row[:2]
    if stamp is None:
        return (True, None, 0, keys)
    # Reverse both time components without losing nanoseconds to a float.
    instant, nanos = stamp
    return (False, datetime.max.replace(tzinfo=timezone.utc) - instant, -nanos, keys)


def dossier(args, inputs):
    warnings = Counter()
    summary = dict(sessions_matched=0)
    matches = select(args, warnings, inputs, summary)
    # Keep only the requested number of conversations in memory by default.
    results = (heapq.nsmallest(args.max_sessions, matches, key=sort_key)
               if args.max_sessions else sorted(matches, key=sort_key))
    cleaner = Cleaner(args)
    sessions = []
    for _, keys, meta, turns in results:
        session = {key: cleaner.clean(meta[key], cwd=key == "cwd")
                   for key in ("session_id", "source", "title", "timestamp", "cwd")}
        if meta["incomplete"]:
            session["incomplete"] = True
        if args.include_paths:
            session["path"] = cleaner.clean(keys[1])
        for turn in turns:
            for role in ("user", "assistant"):
                turn[role] = cleaner.clean(turn.get(role, ""))
        session.update(turns=turns, truncated=len(turns) < meta["turns"])
        sessions.append(session)
    summary.update(sessions_included=len(sessions),
                   turns_included=sum(len(s["turns"]) for s in sessions),
                   truncated_sessions=sum(s["truncated"] for s in sessions),
                   skipped_files=warnings["invalid_or_unreadable_files"],
                   warnings=dict(sorted(warnings.items())))
    # Free-form selectors may themselves be sensitive, including unknown IDs.
    filters = {k: getattr(args, k) for k in ("since", "until", "regex", "case_sensitive",
                                             "max_sessions", "max_turns", "include_paths")}
    filters.update({k + "_count": len(getattr(args, k)) for k in ("query", "session", "cwd", "source")})
    redaction = dict(enabled=cleaner.enabled, mask_pii=cleaner.mask_pii,
                     counts=dict(sorted(cleaner.counts.items())), total=sum(cleaner.counts.values()))
    return dict(schema_version=1, generated_at=datetime.now(timezone.utc).isoformat(),
                filters=filters, redaction=redaction, summary=summary, sessions=sessions)


def summary_text(report):
    summary, redaction = report["summary"], report["redaction"]
    parts = [f"{k}={v}" for k, v in summary.items() if k != "warnings"]
    parts.append(f"redactions={redaction['total']}")
    parts.extend(f"{k}={v}" for k, v in redaction["counts"].items())
    if summary["warnings"]:
        parts.append("warnings " + ", ".join(f"{k}={v}" for k, v in summary["warnings"].items()))
    return ", ".join(parts)


def markdown(report):
    def literal(text):
        return " ".join(text.split()).translate(ESCAPE)

    redaction = report["redaction"]
    lines = ["# Conversation Dossier", "", "Generated at " + report["generated_at"],
             "", "Redaction " + ("enabled" if redaction["enabled"] else "DISABLED"),
             "", "PII masking " + ("enabled" if redaction["mask_pii"] else "disabled"),
             "", "## Summary", "", summary_text(report)]
    for session in report["sessions"]:
        lines.extend(["", "## " + literal(session["title"] or session["session_id"] or "Untitled"), ""])
        for key in ("session_id", "source", "timestamp", "cwd", "path"):
            if key in session:
                lines.append(f"- {key}: {literal(session[key])}")
        if session.get("incomplete"):
            lines.append("- Incomplete session (only recovered turns shown)")
        if session["truncated"]:
            lines.append("- Truncated")
        for turn in session["turns"]:
            lines.extend(["", f"### Turn {turn['turn']}" + (" (skipped)" if turn["skipped"] else "")])
            if not turn["skipped"]:
                for role in ("user", "assistant"):
                    # An indented code block contains even unmatched Markdown fences.
                    lines.extend(["", "**" + role.title() + "**", ""])
                    lines.extend("    " + line for line in turn[role].split("\n"))
    return "\n".join(lines)


def write_output(args, inputs, data):
    target = Path(args.out).expanduser().absolute()
    if not args.out or args.out.endswith(os.sep) or target.name in ("", ".."):
        raise ValueError("invalid --out")
    if target.parent.is_symlink():
        raise ValueError("--out parent cannot be a symlink")
    parent = target.parent.resolve(strict=True)
    root = args.root.resolve(strict=True)
    if parent == root or root in parent.parents:
        raise ValueError("--out cannot be inside the archive")

    # Pin the resolved parent for the checks, private temporary file and rename.
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def check():
        try:
            info = os.stat(target.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return None
        identity = (info.st_dev, info.st_ino)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("--out must be a regular file, never a symlink")
        if identity in inputs or info.st_nlink != 1:
            raise ValueError("--out cannot be an archive file or hard link")
        if not args.force:
            raise ValueError("--out already exists, use --force to overwrite")
        return identity

    try:
        original = check()
        temp = ".dossier-" + secrets.token_hex(16)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(fd, 0o600)
                stream.write(data)
            if check() != original:
                raise ValueError("--out changed during export")
            os.replace(temp, target.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            os.unlink(temp, dir_fd=directory)
            raise
    finally:
        os.close(directory)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse diagnostics may otherwise echo arbitrary option values.
        if message.startswith(("argument ", "unrecognized arguments", "ignored explicit")):
            message = "invalid arguments (see --help)"
        super().error(message)


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("query", nargs="*", help="all terms must occur within a session")
    parser.add_argument("--query", dest="terms", action="append", default=[], metavar="TERM",
                        help="repeatable, combined with positional terms using AND")
    parser.add_argument("--root", "--dest", default=str(common.DEST_ROOT))
    for flag in ("source", "cwd", "session"):
        parser.add_argument("--" + flag, action="append", default=[])
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--max-sessions", type=int, default=10, help="default 10, 0 for all")
    parser.add_argument("--max-turns", type=int, default=0, help="first N per session, 0 for all")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--out", help="new file outside the archive (default stdout)")
    for flag in ("regex", "case-sensitive", "no-redact", "mask-pii", "force", "include-paths"):
        parser.add_argument("--" + flag, action="store_true")
    args = parser.parse_intermixed_args(argv)
    args.query.extend(args.terms)
    if args.max_sessions < 0 or args.max_turns < 0:
        parser.error("session and turn limits must be nonnegative")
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
    except (re.error, ValueError, OverflowError, RecursionError):
        parser.error("invalid regex")
    try:
        if not args.root:
            parser.error("--root cannot be empty")
        args.root = Path(args.root).expanduser().absolute()
        if not args.root.is_dir():
            parser.error("--root must be an existing directory")
        if any(part.is_symlink() for part in (*args.root.parents, args.root)):
            parser.error("--root cannot contain a symlink")
    except (OSError, RuntimeError, ValueError):
        parser.error("invalid --root")
    if args.no_redact:
        print("WARNING: redaction disabled (--no-redact). Output may contain secrets.", file=sys.stderr)
    inputs = set()
    report = dossier(args, inputs)
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.format == "json" else markdown(report)
    data = (text + "\n").encode("utf-8")
    if args.out is None:
        try:
            sys.stdout.buffer.write(data)
            sys.stdout.flush()
        except BrokenPipeError:
            # Prevent a second flush of buffered data during interpreter shutdown.
            with open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), sys.stdout.fileno())
            return 1
    else:
        try:
            write_output(args, inputs, data)
        except ValueError as error:
            parser.error(str(error))
        except (OSError, RuntimeError):
            parser.error("cannot write --out safely, check the file and parent directory")
    print(summary_text(report), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
