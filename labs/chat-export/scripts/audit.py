#!/usr/bin/env python3
"""Audit exported Markdown chats without printing messages or credential values."""
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import hashlib
import json
import os
import re
import stat
from collections import Counter, defaultdict
from pathlib import Path

import dossier
import search
import stats

MAX_FILE_BYTES = 32 * 1024 * 1024
DEFAULT = {"secrets", "integrity", "duplicates"}
HOME = re.compile(r"(?:/(?:users|home)/|[a-z]:[\\/]users[\\/]+|~/)[^/\\\s<>]+", re.I)
# Consume web URLs before looking for local paths within the same text.
WEB_OR_HOME = re.compile(r"""//[^\s<>"']+|(?<![\w./])(""" +
                         HOME.pattern + ")", re.I)
BEARER = re.compile(r"""\bbearer\s+(?:\\?["'])?([a-z0-9._~+/-]{20,}=*|eyJ[\w-]*\.[\w-]+\.[\w-]+)""",
                    re.I | re.ASCII)
PUBLIC_PEM = re.compile(
    r"-----BEGIN ((?:(?:RSA|EC|OPENSSH) )?PUBLIC KEY|CERTIFICATE)-----"
    r"[A-Za-z0-9+/= \t\n]+-----END \1-----"
)
SAFE_NAME = re.compile(r"[\w.-]+")
SENSITIVE_NAME = re.compile(r"(?i)sk-|ghp_|github_pat_|AKIA|xox[baprs]-|0x[0-9a-f]{64}|"
                            r"bearer|private.key|password|secret|token|api.key|[a-z0-9]{64}")


def digest(value):
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()


def transcript_digest(turns):
    # Preserve the compact JSON fingerprint, encoding one role at a time.
    sha = hashlib.sha256()
    sha.update(b"[")
    for i, turn in enumerate(turns):
        if i:
            sha.update(b",")
        sha.update(b"[")
        sha.update(json.dumps(turn["user"], ensure_ascii=False).encode("utf-8"))
        sha.update(b",")
        sha.update(json.dumps(turn["assistant"], ensure_ascii=False).encode("utf-8"))
        sha.update(b"]")
    sha.update(b"]")
    return sha.hexdigest()


def location(root, path, include_paths):
    # Reject the entire label on suspicious input. Partial masking can leave
    # fragments of a credential split across path components.
    raw = str(path)
    label = raw
    if not include_paths and path.parent != Path():
        label = "[dir-" + digest(str(path.parent))[:8] + "]/" + path.name
    if (not all(SAFE_NAME.fullmatch(p) for p in path.parts) or SENSITIVE_NAME.search(raw)
            or HOME.search("/" + raw) or any(p.search(raw) for p in dossier.EXTRA.values())):
        label = "[masked]"
    return dict(path=label, root=root, path_id=digest(raw)[:12])


def exposures(text, checks, cleaner):
    """Count overlapping credentials once, using the outer region as in dossier."""
    if "secrets" in checks:
        # Replace both shared bearer detectors with one audit-specific threshold.
        regions = [r for r in cleaner.regions(text) if r[2] != "bearer"]
        regions.extend((*m.span(1), "bearer") for m in BEARER.finditer(text))
        public_blocks = PUBLIC_PEM.finditer(text)
        block = None
        end = 0
        regions.sort(key=lambda r: (r[0], -r[1], r[2] != "bearer", r[2] == "assignment"))
        for start, stop, kind in regions:
            if kind == "blob":
                while block is None or block.end() <= start:
                    block = next(public_blocks, None)
                    if block is None:
                        break
                if block and block.start() <= start and stop <= block.end():
                    continue
            if dossier.PLACEHOLDER.match(text, start, stop):
                continue
            if (kind == "assignment" and text[start:stop].casefold() == "bearer"
                    and dossier.PLACEHOLDER.match(text, stop + 1)):
                continue
            if start >= end:
                if kind == "privkey":
                    kind = "pem_private_key" if text.startswith("-----", start) else "hex_private_key"
                yield start, stop, "secrets", kind
            end = max(stop, end)
    if "pii" in checks:
        for match in dossier.PII["email"].finditer(text):
            yield match.start(), match.end(), "pii", "email"
        for match in WEB_OR_HOME.finditer(text):
            if match[1]:
                yield match.start(), match.end(), "pii", "home_path"


class OversizedFile(Exception):
    pass


def read_file(directory, name, seen):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise OSError
    key = stats.identity(info)
    if key in seen:
        return None
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(fd)
        if not os.path.samestat(info, opened):
            raise OSError
        seen.add(key)
        if opened.st_size > MAX_FILE_BYTES:
            raise OversizedFile
        data = stream.read(MAX_FILE_BYTES + 1)  # Also bound files growing after fstat.
        if len(data) > MAX_FILE_BYTES:
            raise OversizedFile
    return data


class Audit:
    def __init__(self, args):
        self.args = args
        self.cleaner = dossier.Cleaner(args)
        self.findings = []
        self.totals = Counter(dict.fromkeys((
            "files_scanned", "files_audited", "symlinks", "unreadable_entries",
            "unreadable_directories", "unreadable_files", "error", "warn", "info"), 0))
        self.groups = defaultdict(list)

    def add(self, where, category, severity, code, message, **detail):
        if category in self.args.checks:
            self.findings.append(dict(where, category=category, severity=severity, code=code,
                                      message=message, **detail))
            self.totals[severity] += 1

    @staticmethod
    def markdown_header(text):
        stats.validate_header(text)
        header, body = text[4:].split("\n---\n", 1)
        meta = {}
        for line in header.split("\n"):
            key, value = line.split(": ", 1)
            meta[key] = value.strip()
        return "\0" not in text, meta, header, body

    def inspect(self, where, data, structured=False, view=None):
        try:
            text = data.decode("utf-8-sig")
            utf8 = True
        except UnicodeDecodeError:
            # Still inspect intact ASCII credentials on either side of bad bytes.
            text = data.decode("utf-8-sig", "replace")
            utf8 = False
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        meta = {}
        parsed = Counter()
        try:
            if structured:
                meta, turns = search.parse_v2(data, parsed, view)
                valid = True
            else:
                valid, meta, header, body = self.markdown_header(text)
        except ValueError:
            valid = False
        if structured:
            # Include escaped content and malformed lines, never emit values.
            decoded = []
            for raw in data.split(b"\n"):
                try:
                    obj = search._record(raw)
                    values = []
                    pending = [obj]
                    while pending:
                        item = pending.pop()
                        if isinstance(item, dict):
                            pending.extend(reversed(list(item.values())))
                        elif isinstance(item, list):
                            pending.extend(reversed(item))
                        elif isinstance(item, str):
                            values.append(item)
                    decoded.append("\n".join(values))
                except ValueError:
                    decoded.append(raw.decode("utf-8", "replace"))
            text = "\n".join(decoded)
            if view is not None and (not valid or parsed["missing_or_stale_views"]):
                text += "\n" + view[:MAX_FILE_BYTES].decode("utf-8", "replace")
        meta.setdefault("source", "")
        stamp = search.parse_timestamp(meta.get("timestamp", ""))
        if not search.matches_filters(meta, stamp, self.args):
            return
        self.totals["files_audited"] += 1
        previous = 0
        line = 1
        matches = sorted(exposures(text, self.args.checks, self.cleaner))
        # A bare assignment value or username can look like an ordinary filename.
        # Check before copying the location into any finding for this file.
        for start, stop, _, kind in matches:
            value = text[start:stop]
            if kind == "home_path":
                value = re.split(r"[/\\]", value)[-1]
            if value in where["path"]:
                where["path"] = "[masked]"
                break
        for pos, _, category, kind in matches:
            line += text.count("\n", previous, pos)
            previous = pos
            secret = category == "secrets"
            self.add(where, category, "error" if secret else "warn", kind,
                     "Possible exposed credential" if secret else "Possible personal data", line=line)
        if not utf8:
            self.add(where, "integrity", "error", "invalid_utf8", "Cannot decode as UTF-8")
        if not valid and not structured and search.is_view(text):
            self.add(where, "integrity", "error", "missing_authoritative_files", "Missing structured archive")
            return
        if not valid:
            self.add(where, "integrity", "error", "invalid_header", "Invalid export header or NUL byte")
            return
        if (not structured and not utf8) or self.args.checks.isdisjoint({"integrity", "duplicates"}):
            return
        for key in ("session_id", "source", "timestamp"):
            if not meta.get(key):
                self.add(where, "integrity", "error", "missing_" + key, "Missing " + key)
        if meta.get("timestamp") and not stamp:
            self.add(where, "integrity", "error", "invalid_timestamp", "Unparseable timestamp")

        if structured:
            for key in parsed:
                code = "incomplete_session" if key == "incomplete_sessions" else key
                self.add(where, "integrity", "warn", code, "Check structured archive", count=parsed[key])
            if meta["skipped_turns"]:
                self.add(where, "integrity", "info", "skipped_turn", "Skipped turns", count=meta["skipped_turns"])
            if not turns:
                self.add(where, "integrity", "warn", "empty_session", "No recovered turns")
            complete = bool(turns) and not parsed["incomplete_sessions"] and not meta["skipped_turns"]
        else:
            turns, number = search.parse_turns(body, meta.get("turns"))
            complete = self.integrity(where, meta, body, header.count("\n") + 4, turns, number)
        if "duplicates" in self.args.checks:
            if meta["source"] and meta.get("session_id"):
                key = json.dumps([meta["source"], meta["session_id"]])
                self.groups["duplicate_session", digest(key)].append(where)
            if complete:
                self.groups["duplicate_content", transcript_digest(turns)].append(where)

    def integrity(self, where, meta, body, first, turns, number):
        def warn(code, message, **detail):
            self.add(where, "integrity", "warn", code, message, **detail)

        if "turns" not in meta:
            warn("missing_turns", "Missing turns")
        headings = 0
        expected = None
        malformed = False
        for i, line in search.outside_fences(body.split("\n")):
            match = search.TURN.fullmatch(line)
            if match:
                headings += 1
                expected = None if match[2] else "**User:**"
                if match[1] != str(headings):
                    malformed = True
                    warn("turn_sequence", "Unexpected or repeated turn number", line=first + i)
                if match[2]:
                    self.add(where, "integrity", "info", "skipped_turn", "Skipped turn", line=first + i)
            elif line in ("**User:**", "**Assistant:**"):
                if line != expected:
                    malformed = True
                    warn("role_order", "Unexpected role marker", line=first + i)
                else:
                    expected = "**Assistant:**" if line == "**User:**" else None
        mismatch = "turns" in meta and meta["turns"] != str(len(turns))
        if mismatch:
            warn("turn_count_mismatch", "Declared count differs from parsed turns")
        incomplete = (headings != number or number != len(turns) or mismatch or
                      any(not t["skipped"] and (not t["user"] or not t["assistant"]) for t in turns))
        if incomplete:
            warn("incomplete_session", "Incomplete or recovered session")
        if not any(not t["skipped"] and (t["user"] or t["assistant"]) for t in turns):
            warn("empty_session", "No nonempty transcript")
        return bool(turns) and not (malformed or incomplete or any(t["skipped"] for t in turns))

    def scan(self):
        args = self.args
        seen = set()
        # stats collapses nested directories. Explicit unreadable targets must
        # still fail even if a parent directory also appears on the command line.
        for nested in args.directories.difference(args.roots):
            with stats.open_directory(nested) as fd:
                if stats.identity(os.fstat(fd)) != args.parents[nested]:
                    raise ValueError
                with os.scandir(fd) as entries:
                    next(entries, None)
        for index, root in enumerate(args.roots, 1):
            direct = root not in args.directories
            parent = root.parent if direct else root

            def failed(path, code):
                if path == Path():
                    raise ValueError
                self.add(location(index, path, args.include_paths), "integrity", "error",
                         code, "Cannot read archive entry")

            with stats.open_directory(parent) as fd:
                if stats.identity(os.fstat(fd)) != args.parents[parent]:
                    raise ValueError
                entries = ([(fd, Path(root.name))] if direct else
                           stats.candidates(fd, Path(), self.totals, args.protected, failed))
                for directory, path in entries:
                    where = location(index, path, args.include_paths)
                    try:
                        data = read_file(directory, path.name, seen)
                    except OversizedFile:
                        self.totals["files_scanned"] += 1
                        self.add(where, "integrity", "error", "oversized_file",
                                 f"File exceeds {MAX_FILE_BYTES} bytes")
                        continue
                    except OSError:
                        if direct:
                            raise
                        self.totals["unreadable_files"] += 1
                        self.totals["files_scanned"] += 1
                        self.add(where, "integrity", "error", "unreadable_file", "Cannot read file")
                        continue
                    if data is not None:
                        self.totals["files_scanned"] += 1
                        structured = path.name.endswith(".chat.jsonl")
                        view = search.view_bytes(path, directory, MAX_FILE_BYTES) if structured else None
                        if view is not None and len(view) > MAX_FILE_BYTES:
                            self.add(where, "integrity", "error", "oversized_view", "View exceeds limit")
                        self.inspect(where, data, structured, view)

        for (code, fingerprint), files in self.groups.items():
            if len(files) > 1:
                message = ("Same source and session ID" if code == "duplicate_session"
                           else "Same normalized transcript")
                for where in files:
                    self.add(where, "duplicates", "warn", code, message, fingerprint=fingerprint[:16])
        counts = Counter(f["code"] for f in self.findings)
        return dict(schema_version=1, checks=sorted(args.checks), totals=dict(self.totals),
                    counts=dict(counts), findings=self.findings)


def display(report, markdown):
    lines = [("# " if markdown else "") + "Chat Export Audit", "",
             "Checks: " + ", ".join(report["checks"])]
    for key in ("totals", "counts"):
        lines.append("  ".join(f"{k}={v}" for k, v in sorted(report[key].items())))
    lines.append("")
    for f in report["findings"]:
        path = f["path"] + (f":{f['line']}" if "line" in f else "")
        path = f"{f['root']}/{path}"
        if markdown:
            path = f"`{path}`"
        row = (f"[{f['severity']}] {f['category']}/{f['code']} "
               f"{path} ({f['path_id']}) {f['message']}")
        if "fingerprint" in f:
            row += " " + f["fingerprint"]
        lines.append(("- " if markdown else "") + row)
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = dossier.Parser(description=__doc__, allow_abbrev=False)
    parser.set_defaults(cwd=[], no_redact=False, mask_pii=False)
    parser.add_argument("paths", nargs="*", metavar="PATH", help="archive directories, Markdown or .chat.jsonl files")
    parser.add_argument("--source", action="append", default=[], help="repeat or separate by commas")
    parser.add_argument("--since", help="inclusive UTC date or ISO timestamp")
    parser.add_argument("--until", help="inclusive UTC date or ISO timestamp")
    parser.add_argument("--checks", action="append", help="repeat or combine secrets,integrity,duplicates,pii")
    parser.add_argument("--check-pii", action="store_true", help="also check emails and home paths")
    parser.add_argument("--format", choices=("text", "markdown", "json"))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--include-paths", action="store_true", help="include masked relative directories")
    parser.add_argument("--fail-on", choices=("none", "error", "warn", "secret"), default="none")
    parser.add_argument("--out", help="new private file outside all archive directories")
    args = parser.parse_intermixed_args(argv)
    if args.json and args.format not in (None, "json"):
        parser.error("--json conflicts with --format")
    args.format = "json" if args.json else args.format or "text"
    args.checks = ({s.strip() for group in args.checks for s in group.split(",")}
                   if args.checks else DEFAULT.copy())
    if args.checks - DEFAULT - {"pii"}:
        parser.error("invalid --checks selection")
    if args.check_pii:
        args.checks.add("pii")
    args.start = search.parse_timestamp(args.since) if args.since is not None else None
    args.end = search.parse_timestamp(args.until, end=True) if args.until is not None else None
    if ((args.since is not None and not args.start) or (args.until is not None and not args.end)
            or (args.start and args.end and args.start > args.end)):
        parser.error("invalid date range")
    sources = {s.strip().casefold() for group in args.source for s in group.split(",") if s.strip()}
    if args.source and not sources:
        parser.error("--source requires at least one non-empty source")
    args.source = sources
    try:
        stats.validate_paths(args)
        report = Audit(args).scan()
    except (OSError, ValueError, RuntimeError):
        parser.error("expected readable directories or Markdown files without symlinks")
    text = (json.dumps(report, sort_keys=True, ensure_ascii=False) + "\n" if args.format == "json"
            else display(report, args.format == "markdown"))
    data = text.encode("utf-8")
    if args.out is not None:
        try:
            stats.write_output(args, data)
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
    totals = report["totals"]
    if args.fail_on == "secret":
        return int(any(f["category"] == "secrets" for f in report["findings"]))
    if args.fail_on == "warn":
        return int(bool(totals["error"] or totals["warn"]))
    return int(args.fail_on == "error" and totals["error"] > 0)


if __name__ == "__main__":
    sys.exit(main())
