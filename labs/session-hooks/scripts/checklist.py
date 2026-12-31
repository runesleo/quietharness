#!/usr/bin/env python3
"""Preview, check or apply changes to a needs-me Markdown checklist."""
from __future__ import annotations

import argparse
import codecs
import difflib
import errno
import fcntl
import json
import math
import os
import re
import secrets
import stat
import sys
import unicodedata
from contextlib import ExitStack
from datetime import date, datetime, timezone
from pathlib import Path

# Import sibling helpers without creating cache files during a preview.
if __name__ == "__main__":
    sys.dont_write_bytecode = True
from configure import write_new
from inspect_state import MAX_CHECKLIST_BYTES, fingerprint


MAX_RECOVERY_BYTES = 16 * MAX_CHECKLIST_BYTES
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
ENDINGS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"


def deliver(stream, message):
    if stream is None or stream.closed:
        return
    try:
        if hasattr(stream, "buffer"):
            stream.buffer.write(message.encode("utf-8"))
        else:
            stream.write(message)
        stream.flush()
    except (OSError, ValueError) as exc:
        # Keep the edit's exit status and prevent a second flush at shutdown.
        try:
            with open(os.devnull, "w") as sink:
                os.dup2(sink.fileno(), stream.fileno())
        except (OSError, ValueError, AttributeError):
            pass
        if isinstance(exc, OSError) and exc.errno not in (errno.EPIPE, errno.EBADF):
            return exc


def wants_json(argv):
    for i, token in enumerate(argv):
        if token == "--":
            break
        if token in ("--json", "--format=json") or (token == "--format" and argv[i + 1:i + 2] == ["json"]):
            return True
    return False


class PlainFormatter(argparse.HelpFormatter):
    def __init__(self, prog, **kwargs):
        if sys.version_info >= (3, 14):
            kwargs["color"] = False
        super().__init__(prog, **kwargs)


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("formatter_class", PlainFormatter)
        if sys.version_info >= (3, 14):
            kwargs.setdefault("color", False)
        super().__init__(*args, **kwargs)

    def _print_message(self, message, file=None):
        if message:
            deliver(file, message)

    def error(self, message):
        if wants_json(sys.argv[1:]):
            deliver(sys.stdout, json.dumps(dict(ok=False, error=message, exit_code=2)) + "\n")
            self.exit(2)
        super().error(message)


def arguments():
    # Suppress defaults on subparsers so options before the command survive.
    common = Parser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--checklist", metavar="PATH", help="override NEEDS_ME_PATH")
    common.add_argument("--source-markers", metavar="SPEC", help="pipe-separated markers (default 来源：|Source:)")
    mode = common.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write changes (default is preview)")
    mode.add_argument("--check", action="store_true", help="exit 1 if changes are needed")
    common.add_argument("--no-backup", action="store_true", help="skip checklist backup with --apply")
    common.add_argument("--format", choices=("text", "markdown", "json"))
    common.add_argument("--json", action="store_true", help="alias for --format json")
    parser = Parser(description=__doc__, parents=[common], allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, parents=[common], allow_abbrev=False)

    add = command("add", "append unless already open")
    add.add_argument("text")
    add.add_argument("--source")
    add.add_argument("--source-marker", help="active marker to use with --source")
    add.add_argument("--create", action="store_true", help="allow creation in an existing directory")
    resolve = command("resolve", "complete all lines matching each fingerprint")
    resolve.add_argument("prefixes", nargs="+", metavar="HEX", help="4 to 16 hexadecimal digits")
    resolve.add_argument("--note")
    command("dedupe", "keep the first open line per fingerprint")
    archive = command("archive", "move completed lines to a dated archive")
    archive.add_argument("--archive", metavar="PATH", help="default: sibling <stem>.archive<suffix>")
    for sub in (resolve, archive):
        when = sub.add_mutually_exclusive_group()
        when.add_argument("--date", help="YYYY-MM-DD")
        when.add_argument("--now", type=float, help="Unix seconds (UTC)")
    defaults = argparse.Namespace(checklist=os.getenv("NEEDS_ME_PATH", "").strip(),
                                  source_markers=os.getenv("NEEDS_ME_SOURCE_MARKERS"),
                                  apply=False, check=False, no_backup=False, format=None, json=False)
    if any(re.search(r"[\udc80-\udcff]", arg) for arg in sys.argv[1:]):
        parser.error("cannot decode arguments. Use a UTF-8 locale or PYTHONUTF8=1")
    # parse_intermixed_args cannot handle subparsers. Only accept extra
    # positionals from resolve, leaving unknown options as usage errors.
    args, extras = parser.parse_known_args(namespace=defaults)
    if extras:
        if args.command != "resolve" or any(arg.startswith("-") for arg in extras):
            parser.error("unrecognized arguments: " + " ".join(extras))
        args.prefixes.extend(extras)
    if args.apply and args.check:
        parser.error("--apply conflicts with --check")
    if args.no_backup and not args.apply:
        parser.error("--no-backup requires --apply")
    if args.json and args.format not in (None, "json"):
        parser.error("--json conflicts with --format " + args.format)
    args.format = "json" if args.json else args.format or "text"
    if not args.checklist.strip():
        parser.error("provide --checklist PATH or set NEEDS_ME_PATH")
    spec = args.source_markers or "来源：|Source:"
    if any(forbidden(c) for c in spec):
        parser.error("--source-markers cannot contain control characters or line breaks")
    spec = spec.strip()
    args.markers = [m for m in spec.split("|") if m]
    return args


def forbidden(c):
    return unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"}


def single_line(value, label):
    if not value.strip() or any(forbidden(c) for c in value):
        raise ValueError(f"{label} must be a non-empty single line without control characters")
    return value


def day(args):
    if args.date is not None:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", args.date):
            raise ValueError("expected --date YYYY-MM-DD")
        return date.fromisoformat(args.date)
    if args.now is None:
        return datetime.now(timezone.utc).date()
    if not math.isfinite(args.now) or args.now < 0:
        raise ValueError("--now must be finite and non-negative")
    return datetime.fromtimestamp(args.now, timezone.utc).date()


class Document:
    """Keep all file operations relative to a pinned, symlink-free directory."""

    def __init__(self, path, stack):
        self.path = path
        self.name = path.name
        if not self.name or self.name == "..":
            raise ValueError("expected a filename")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(path.anchor or ".", flags)
        try:
            for part in path.parent.parts[1:] if path.anchor else path.parent.parts:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
        except BaseException:
            os.close(fd)
            raise
        stack.callback(os.close, fd)
        self.directory = fd
        info = os.fstat(fd)
        self.key = (info.st_dev, info.st_ino, self.name)
        self.lock_name = self.name + ".lock"

    def snapshot(self, name, *, applying=False):
        try:
            info = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"symlink or special file rejected: {name}")
        if applying and info.st_nlink > 1:
            raise ValueError(f"multiple hard links rejected on --apply: {name}")
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_mode

    def lock(self, stack, locked):
        fd = os.open(self.lock_name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=self.directory)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("lock must be a regular file with a single hard link")
        identity = info.st_dev, info.st_ino
        # Different spellings may name one lock on case-insensitive volumes.
        if identity in locked:
            raise ValueError("archive and checklist share a lock file")
        locked.add(identity)
        fcntl.flock(fd, fcntl.LOCK_EX)
        if (self.snapshot(self.lock_name) or ())[:2] != identity:
            raise ValueError("lock file changed while waiting")

    def read(self, limit, applying):
        self.original = self.snapshot(self.name, applying=applying)
        raw = b""
        if self.original:
            fd = os.open(self.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.directory)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != self.original[:2]:
                    raise ValueError(f"{self.path} changed while opening")
                raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise ValueError(f"{self.path} exceeds {limit} bytes")
        self.raw = raw
        self.bom = codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b""
        self.before = self.after = raw.decode("utf-8-sig")
        counts = {c: self.before.count(c) for c in ENDINGS}
        counts["\r\n"] = self.before.count("\r\n")
        counts["\r"] -= counts["\r\n"]
        counts["\n"] -= counts["\r\n"]
        self.eol = max(counts, key=counts.get)
        self.breaks = sum(counts.values())

    def append(self, text):
        if self.after and self.after[-1] not in ENDINGS:
            self.after += self.eol
        self.after += text

    def backup(self):
        base = self.name + datetime.now(timezone.utc).strftime(".bak.%Y%m%dT%H%M%SZ")
        index = 0
        while True:
            name = base if not index else f"{base}.{index}"
            try:
                write_new(self.directory, name, self.raw, 0o600)
                return str(self.path.with_name(name))
            except FileExistsError:
                self.snapshot(name)  # reject links even on a timestamp collision
                index += 1

    def stage(self, stack):
        temp = ".checklist-" + secrets.token_hex(12)
        mode = self.original[-1] & 0o777 if self.original else 0o600
        write_new(self.directory, temp, self.content, mode)
        self.temp = temp
        stack.callback(self.cleanup)

    def cleanup(self):
        if self.temp:
            os.unlink(self.temp, dir_fd=self.directory)

    def replace(self, report, flag):
        if self.snapshot(self.name, applying=True) != self.original:
            raise ValueError(f"{self.path} changed during edit, retry")
        os.replace(self.temp, self.name, src_dir_fd=self.directory, dst_dir_fd=self.directory)
        self.temp = None
        report[flag] = True
        try:
            os.fsync(self.directory)
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.EBADF):
                raise OSError(f"{self.path} replaced but directory sync failed: {exc}") from exc

    def append_diff(self):
        # Do not split historical archive text or print a huge final line.
        if len(self.raw) <= MAX_CHECKLIST_BYTES:
            return self.diff()
        added = self.after[len(self.before):]
        offset = self.breaks
        header = f"--- {self.path}\n+++ {self.path}\n"
        if self.before[-1] not in ENDINGS:
            header += "\\ Adding newline at end of existing archive\n"
            added = added[len(self.eol):]
            offset += 1
        lines = added.splitlines(True)
        return header + f"@@ -{offset},0 +{offset + 1},{len(lines)} @@\n" + "".join("+" + line for line in lines)

    def diff(self):
        lines = difflib.unified_diff(self.before.splitlines(True), self.after.splitlines(True),
                                     fromfile=str(self.path) if self.original else "/dev/null",
                                     tofile=str(self.path))
        return "".join(line if line[-1] in ENDINGS else line + "\n\\ No newline at end of file\n"
                       for line in lines)


def add_line(args):
    line = "- [ ] " + single_line(args.text, "text")
    if args.source is not None:
        marker = args.source_marker
        if marker is None and args.markers:
            marker = "Source:" if "Source:" in args.markers else args.markers[0]
        if marker not in args.markers:
            raise ValueError("choose an active --source-marker")
        attributed = line + " " + single_line(marker, "marker") + " " + single_line(args.source, "source")
        if fingerprint(attributed, args.markers) != fingerprint(line, args.markers):
            raise ValueError("overlapping source markers change the fingerprint. Check --source-markers")
        line = attributed
    elif args.source_marker is not None:
        raise ValueError("--source-marker requires --source")
    return line


def select(prefixes, items):
    selected = set()
    for prefix in prefixes:
        if not re.fullmatch("[a-fA-F0-9]{4,16}", prefix):
            raise ValueError("expected a 4–16 digit hexadecimal fingerprint or prefix")
        matches = sorted(fp for fp in items if fp.startswith(prefix.lower()))
        if not matches:
            raise ValueError(f"no open item matches {prefix}")
        if len(matches) > 1:
            raise ValueError(f"ambiguous prefix {prefix}: " + ", ".join(matches))
        selected.update(matches)
    return selected


def visible_lines(lines, *, appending):
    """Yield top-level candidates, ignoring fenced examples and HTML comments."""
    fence = None
    comment = False
    for index, line in enumerate(lines):
        body = line.splitlines()[0]
        if fence:
            if fence.fullmatch(body):
                fence = None
            continue
        if not comment:
            opening = re.match(r" {0,3}(`{3,}|~{3,})", body)
            if opening and (opening[1][0] == "~" or "`" not in body[opening.end():]):
                token = opening[1]
                fence = re.compile(r" {0,3}" + token[0] + "{%d,}[ \t]*" % len(token))
                continue
        hidden = comment
        pos = 0
        while True:
            delimiter = "-->" if comment else "<!--"
            start = body.find(delimiter, pos)
            if start == -1:
                break
            comment = not comment
            pos = start + len(delimiter)
        if not hidden and not comment:
            yield index, body
    if appending and (fence or comment):
        raise ValueError("cannot append inside an unclosed fence or HTML comment")


def guard_removal(lines, index):
    for child in range(index + 1, len(lines)):
        if not lines[child].strip():
            continue
        if lines[child].startswith((" ", "\t")):
            raise ValueError(f"cannot remove line {index + 1}: indented child or continuation on line {child + 1}")
        break


def edit(args, checklist, archive, report):
    lines = checklist.before.splitlines(True)
    items = {}
    completed = []
    for index, body in visible_lines(lines, appending=args.command == "add"):
        if args.command == "archive":
            if body.startswith(("- [x]", "- [X]")):
                completed.append(index)
        elif body.startswith("- [ ]") and body[5:].strip():
            items.setdefault(fingerprint(body, args.markers), []).append(index)

    if args.command == "add":
        line = add_line(args)
        fp = fingerprint(line, args.markers)
        report["fingerprint"] = fp
        if fp in items:
            report.update(status="duplicate", matched_lines=[i + 1 for i in items[fp]])
            return
        checklist.append(line + checklist.eol)
        report.update(items_affected=1, created=checklist.original is None)
        return

    if args.command == "resolve":
        selected = select(args.prefixes, items)
        suffix = ""
        note = single_line(args.note, "note") if args.note is not None else None
        if args.date is not None or args.now is not None:
            suffix = f" [resolved {day(args)}" + (f": {note}]" if note else "]")
        elif note:
            suffix = f" (resolved: {note})"
        indices = sorted(i for fp in selected for i in items[fp])
        if len(checklist.raw) + len(indices) * len(suffix.encode("utf-8")) > MAX_CHECKLIST_BYTES:
            raise ValueError(f"resolution notes would exceed {MAX_CHECKLIST_BYTES} checklist bytes")
        for i in indices:
            body = lines[i].splitlines()[0]
            lines[i] = body.replace("- [ ]", "- [x]", 1) + suffix + lines[i][len(body):]
        report.update(fingerprints=sorted(selected), matched_lines=[i + 1 for i in indices],
                      items_affected=len(indices))
    elif args.command == "dedupe":
        removed = []
        for fp, indices in items.items():
            for i in indices[1:]:
                guard_removal(lines, i)
                removed.append(dict(line=i + 1, fingerprint=fp, text=lines[i][5:].strip()))
                lines[i] = ""
        report.update(removed=sorted(removed, key=lambda item: item["line"]), items_affected=len(removed))
    else:
        stamp = day(args)
        report.update(archive=str(archive.path), date=str(stamp), items_affected=len(completed))
        if not completed:
            original = archive.snapshot(archive.name, applying=args.apply)
            if original and original[:2] == checklist.original[:2]:
                raise ValueError("archive and checklist must be different files")
            return
        for i in completed:
            guard_removal(lines, i)
        archive.read(MAX_ARCHIVE_BYTES, args.apply)
        if archive.original and archive.original[:2] == checklist.original[:2]:
            raise ValueError("archive and checklist must be different files")
        if not archive.before:
            archive.eol = checklist.eol
        eol = archive.eol
        archive.append((eol if archive.before else "") + f"## Archived {stamp}" + eol + eol)
        archive.after += "".join(lines[i].splitlines()[0] + eol for i in completed)
        for i in completed:
            lines[i] = ""
    checklist.after = "".join(lines)


def execute(args, report):
    with ExitStack() as stack:
        path = Path(single_line(args.checklist, "checklist")).expanduser()
        report["checklist"] = str(path)
        checklist = Document(path, stack)
        documents = [checklist]
        archive = None
        if args.command == "archive":
            target = (Path(single_line(args.archive, "archive")).expanduser() if args.archive is not None
                      else path.with_name(path.stem + ".archive" + path.suffix))
            archive = Document(target, stack)
            if checklist.key == archive.key:
                raise ValueError("archive and checklist must be different files")
            documents.append(archive)
        allow_missing = args.command == "add" and (not args.apply or args.create)
        for doc in documents:
            backup_name = doc.key[:2] == checklist.key[:2] and doc.name.startswith(path.name + ".bak.")
            if doc.name.endswith(".lock") or backup_name:
                raise ValueError("reserved lock or backup filename")
            original = doc.snapshot(doc.name)
            if doc is checklist and not original and not allow_missing:
                raise ValueError("missing checklist (use add --apply --create to create it)")
            doc.snapshot(doc.lock_name)
        if args.apply:
            # Use the same order even when two writers share an archive.
            locked = set()
            for doc in sorted(documents, key=lambda d: d.key):
                doc.lock(stack, locked)
        recovery = args.command in ("archive", "dedupe")
        checklist.read(MAX_RECOVERY_BYTES if recovery else MAX_CHECKLIST_BYTES, args.apply)
        if not checklist.original and not allow_missing:
            raise ValueError("checklist disappeared before editing")
        edit(args, checklist, archive, report)
        checklist.content = checklist.bom + checklist.after.encode("utf-8")
        if len(checklist.content) > MAX_CHECKLIST_BYTES:
            if not recovery:
                raise ValueError(f"edit would exceed {MAX_CHECKLIST_BYTES} checklist bytes")
            report["warning"] = f"checklist still exceeds {MAX_CHECKLIST_BYTES} bytes after cleanup"
        if not report["items_affected"]:
            return
        if archive:
            archive.content = archive.bom + archive.after.encode("utf-8")
        report.update(changed=True, status="planned", diff=checklist.diff() + (archive.append_diff() if archive else ""))
        if args.apply:
            for doc in documents:
                doc.stage(stack)
            if checklist.original and not args.no_backup:
                report["backup"] = checklist.backup()
            # Publish the archive first so an interrupted move cannot lose items.
            if archive:
                archive.replace(report, "archive_written")
            checklist.replace(report, "applied")
            report["status"] = "applied"


def render(report, fmt):
    if fmt == "json":
        return json.dumps(report, indent=2, sort_keys=True)
    lines = [f"{report['command']} ({report['mode']}) {report['status']}  items={report['items_affected']}",
             report["checklist"]]
    for key in ("error", "warning", "fingerprint", "matched_lines", "backup"):
        if report.get(key):
            lines.append(f"{key}={report[key]}")
    for item in report.get("removed", []):
        lines.append("line {line}  {fingerprint}  {text}".format(**item))
    if report["diff"]:
        lines.extend(["", report["diff"].rstrip("\n")])
    output = "\n".join(lines)
    output = "".join(ascii(c)[1:-1] if c != "\n" and forbidden(c)
                     else c for c in output.replace("\r\n", "\n"))
    if fmt == "markdown":
        fence = "`" * max(3, 1 + max(map(len, re.findall(r"`+", output)), default=0))
        return f"{fence}diff\n{output}\n{fence}"
    return output


def main():
    args = arguments()
    mode = "apply" if args.apply else "check" if args.check else "dry-run"
    report = dict(schema_version=1, command=args.command, mode=mode, checklist=args.checklist,
                  ok=True, changed=False, applied=False, status="unchanged", items_affected=0,
                  diff="", backup=None)
    try:
        execute(args, report)
    except (OSError, RuntimeError, ValueError, OverflowError) as exc:
        error = str(exc)
        if report.get("archive_written") and not report["applied"]:
            error = "archive written, checklist update failed. Check for duplicates before retrying. " + error
        report.update(ok=False, status="error", error=error)
    stream = sys.stdout if report["ok"] or args.format == "json" else sys.stderr
    failure = deliver(stream, render(report, args.format) + "\n")
    if failure and stream is sys.stdout:
        deliver(sys.stderr, f"output delivery failed ({report['status']}): {failure}\n")
        return 1
    return int(not report["ok"] or (args.check and report["changed"]))


if __name__ == "__main__":
    sys.exit(main())
