#!/usr/bin/env python3
"""Preview, check or apply QuietHarness session hook settings."""

import argparse
import difflib
import io
import json
import os
import re
import secrets
import shlex
import stat
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from doctor import FILE_LIMIT, PYTHON, python_script_index, unwrap_env

try:
    import fcntl
except ImportError:
    fcntl = None

DEFAULT_DIR = "~/.claude/hooks"
SCRIPTS = {"needs-me": "needs_me_surface.py", "title": "session_title_nudge.py",
           "archive": "archive_readiness_nudge.py"}
ALIASES = {script: name for name, script in SCRIPTS.items()}
EVENTS = {"SessionStart": {"needs-me": 10}, "UserPromptSubmit": {"needs-me": 10, "title": 5},
          "Stop": {"archive": 5}}


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--settings", default="~/.claude/settings.json")
    parser.add_argument("--hooks", default="all", help="all or comma-separated needs-me,title,archive or filenames")
    parser.add_argument("--remove", action="store_true", help="uninstall selected hooks")
    parser.add_argument("--remove-env", action="store_true", help="also remove unused hook environment keys")
    parser.add_argument("--hooks-dir", default=DEFAULT_DIR)
    parser.add_argument("--python-bin", default="python3", help="Python executable or command prefix")
    parser.add_argument("--lang", choices=("en", "zh"))
    parser.add_argument("--checklist")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="write changes (default is preview only)")
    action.add_argument("--check", action="store_true", help="exit 1 if changes are needed")
    parser.add_argument("--no-backup", action="store_true", help="skip backup with --apply")
    parser.add_argument("--format", choices=("text", "markdown", "merged-json", "json"))
    parser.add_argument("--json", action="store_true", help="alias for --format json")
    args = parser.parse_args()
    if args.json and args.format not in (None, "json"):
        parser.error("--json conflicts with --format " + args.format)
    args.format = "json" if args.json else args.format or "text"
    if args.remove_env and not args.remove:
        parser.error("--remove-env requires --remove")
    if args.no_backup and not args.apply:
        parser.error("--no-backup requires --apply")
    selected = []
    for item in SCRIPTS if args.hooks == "all" else args.hooks.split(","):
        name = ALIASES.get(item.strip(), item.strip())
        if name not in SCRIPTS:
            parser.error(f"unknown hook: {item!r}")
        if name not in selected:
            selected.append(name)
    args.hooks = selected
    for key in ("settings", "hooks_dir", "python_bin", "checklist"):
        value = getattr(args, key)
        if value is not None and (not value.strip() or not value.isprintable()):
            parser.error("invalid --" + key.replace("_", "-"))
    for value in (args.hooks_dir, args.checklist, args.settings, args.python_bin):
        if value and re.match(r"^\$(?:HOME|\{HOME\})(?:/|$)", value):
            parser.error("use ~ or an absolute path instead of $HOME or ${HOME}")
    args.settings = Path(args.settings).expanduser()
    if not args.settings.name or args.settings.name == "..":
        parser.error("expected a settings filename")
    args.directories = {normalized(path) for path in (args.hooks_dir, DEFAULT_DIR)}
    binary = args.python_bin
    # An existing literal path may contain spaces. Otherwise parse a shell prefix.
    if "/" in binary and os.path.isfile(os.path.expanduser(binary)):
        prefix = [binary]
    else:
        prefix = shlex.split(binary)
    args.prefix = [os.path.expanduser(word) for word in prefix]
    tokens = unwrap_env(args.prefix)
    index, _ = python_script_index(tokens)
    if not PYTHON.fullmatch(os.path.basename(tokens[0])) or index != len(tokens):
        parser.error("expected a Python interpreter with optional env and Python flags")
    return args


def normalized(path):
    return os.path.abspath(os.path.expanduser(path))


def command(args, name):
    path = os.path.join(args.hooks_dir, SCRIPTS[name])
    # A quoted tilde loses shell expansion. Expand first if the rest needs quoting.
    if path.startswith("~/") and shlex.quote(path[2:]) == path[2:]:
        script = path
    else:
        if path.startswith("-"):
            path = "./" + path
        script = shlex.quote(os.path.expanduser(path))
    return shlex.join(args.prefix) + " " + script


# Consume literal quoted spans before looking for shell syntax. shlex.split alone
# loses quoting and treats attached operators and comments as ordinary text.
SHELL_SYNTAX = re.compile(r"""'[^']*'|"[^"\\`$]*"|([;&|<>()#`$\\*?\[{}'"])""")


def references(entry):
    if entry["type"] != "command":
        return set()
    return {name for script, name in ALIASES.items() if script in entry["command"]}


def identify(raw, directories):
    if any(c in raw for c in "\r\n\0") or any(m[1] for m in SHELL_SYNTAX.finditer(raw)):
        return None
    try:
        tokens = unwrap_env(shlex.split(raw))
    except ValueError:
        return None
    if PYTHON.fullmatch(os.path.basename(tokens[0])):
        index, terminated = python_script_index(tokens)
        if not terminated and index < len(tokens) and tokens[index].startswith("-"):
            return None
    else:
        index = 0
    if index != len(tokens) - 1:
        return None
    script = tokens[index]
    if script.startswith("~") and not raw.rstrip().endswith(script):
        return None  # A quoted tilde names a literal directory.
    if normalized(os.path.dirname(script)) in directories:
        return ALIASES.get(os.path.basename(script))
    return None


def validate(env, hooks):
    if not isinstance(env, dict) or not isinstance(hooks, dict):
        raise ValueError("env and hooks must be objects")
    if any(not isinstance(value, str) for value in env.values()):
        raise ValueError("env values must be strings")
    checklist = env.get("NEEDS_ME_PATH", "~")
    if not checklist.strip() or "\0" in checklist:
        raise ValueError("invalid NEEDS_ME_PATH")
    for event, groups in hooks.items():
        if not isinstance(groups, list) or not groups:
            raise ValueError(f"{event}: expected a non-empty array of matcher groups")
        for group in groups:
            if (not isinstance(group, dict) or not isinstance(group.get("matcher", ""), str)
                    or not isinstance(group.get("hooks"), list) or not group["hooks"]):
                raise ValueError(f"{event}: expected optional string matcher and non-empty hooks array")
            for entry in group["hooks"]:
                if (not isinstance(entry, dict) or not isinstance(entry.get("type"), str)
                        or not entry["type"].strip()):
                    raise ValueError(f"{event}: expected a hook object with a type")
                if entry["type"] == "command":
                    raw = entry.get("command")
                    timeout = entry.get("timeout", 1)
                    if not isinstance(raw, str) or not raw.strip() or "\0" in raw:
                        raise ValueError(f"{event}: invalid command")
                    if type(timeout) not in (int, float) or timeout <= 0:
                        raise ValueError(f"{event}: invalid timeout")


def merge(data, args):
    env = data.get("env", {})
    hooks = data.get("hooks", {})
    validate(env, hooks)
    changes = dict(added=[], updated=[], removed=[], already_present=[])
    warnings = []
    managed = {}
    preserved = 0
    for event, groups in hooks.items():
        # A single long event or matcher can be shared by thousands of warnings.
        event_label = event if len(event) <= 128 else event[:128] + "..."
        for group in groups:
            matcher = group.get("matcher", "")
            matcher_label = matcher if len(matcher) <= 128 else matcher[:128] + "..."
            for entry in group["hooks"]:
                names = references(entry)
                name = identify(entry["command"], args.directories) if names else None
                if names and not name:
                    warnings.append(f"{event_label}: preserved ambiguous or unmanaged hook: "
                                    + ", ".join(SCRIPTS[n] for n in sorted(names)))
                if matcher and names:
                    warning = f"{event_label} matcher={matcher_label!r}: preserved scoped hook " + ", ".join(sorted(names))
                    if not args.remove and names.intersection(args.hooks, EVENTS.get(event, {})):
                        warning += " (may overlap unrestricted installation)"
                    warnings.append(warning)
                if name and not matcher and name in EVENTS.get(event, {}):
                    managed[id(entry)] = name
                else:
                    preserved += 1

    for event, wiring in EVENTS.items():
        selected = [name for name in wiring if name in args.hooks]
        if not selected:
            continue
        groups = hooks.get(event, [])
        kept = []
        destination = None
        seen = set()
        for group in groups:
            if group.get("matcher"):
                kept.append(group)
                continue
            entries = []
            for entry in group["hooks"]:
                name = managed.get(id(entry))
                if name not in selected:
                    entries.append(entry)
                    continue
                label = f"{event}/{name}"
                duplicate = name in seen
                seen.add(name)
                if duplicate:
                    warnings.append(f"Removed duplicate {label}")
                if duplicate or args.remove:
                    changes["removed"].append(label)
                    continue
                desired = command(args, name)
                if entry["command"] == desired and entry.get("timeout") == wiring[name]:
                    changes["already_present"].append(label)
                else:
                    entry.update(command=desired, timeout=wiring[name])
                    changes["updated"].append(label)
                entries.append(entry)
            if group["hooks"] and not entries:
                continue
            group["hooks"] = entries
            kept.append(group)
            if destination is None:
                destination = entries
        if not args.remove:
            for name in selected:
                if name in seen:
                    continue
                if destination is None:
                    destination = []
                    kept.append({"hooks": destination})
                destination.append(dict(type="command", command=command(args, name), timeout=wiring[name]))
                changes["added"].append(f"{event}/{name}")
        if kept:
            hooks[event] = kept
        elif groups:
            del hooks[event]

    if not args.remove:
        env["SESSION_HOOKS_LANG"] = args.lang or env.get("SESSION_HOOKS_LANG", "en")
        if args.checklist or "needs-me" in args.hooks:
            env["NEEDS_ME_PATH"] = args.checklist or env.get("NEEDS_ME_PATH", "~/.claude/needs-me.md")
        data.update(env=env, hooks=hooks)
    else:
        if not hooks and changes["removed"]:
            del data["hooks"]
        if args.remove_env and env:
            remaining = {name for groups in hooks.values() for group in groups
                         for entry in group["hooks"] for name in references(entry)}
            if "needs-me" in args.hooks and "needs-me" not in remaining:
                env.pop("NEEDS_ME_PATH", None)
            if not remaining:
                env.pop("SESSION_HOOKS_LANG", None)
            if not env:
                del data["env"]
    return changes, preserved, warnings


@contextmanager
def parent_directory(path, apply, create):
    """Pin the directory for all reads and writes, refusing symlink traversal on apply."""
    if not apply:
        yield None
        return
    if fcntl is None or not hasattr(fcntl, "flock"):
        raise ValueError("--apply requires directory locking with flock")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor or ".", flags)
    try:
        for part in (path.parts[1:] if path.anchor else path.parts):
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    yield None
                    return
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass  # A concurrent installer created it. Reopen without following links.
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        # Lock a stable inode across replacements. Closing fd releases the lock.
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def snapshot(name, directory):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("settings must be a regular file, not a symlink or special file")
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_mode


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def reject_number(value):
    raise ValueError(f"invalid JSON number: {value}")


def read_settings(name, directory, original):
    if original is None:
        return {}, b""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != original[:2]:
            raise ValueError("settings changed while opening")
        raw = source.read(FILE_LIMIT + 1)
    if len(raw) > FILE_LIMIT:
        raise ValueError("settings exceeds 1 MiB")
    data = json.loads(raw.decode("utf-8-sig"), parse_constant=reject_number, object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise ValueError("settings must be a JSON object")
    return data, raw


def write_new(directory, name, content, mode):
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fchmod(fd, mode)
            os.fsync(fd)
    except BaseException:
        os.unlink(name, dir_fd=directory)
        raise


def replace_settings(directory, path, original, raw, content, backup, prepare=None):
    mode = stat.S_IMODE(original[-1]) if original else 0o600
    temp = ".settings-" + secrets.token_hex(12)
    write_new(directory, temp, content, mode)
    try:
        saved = None
        if original and backup:
            base = path.name + datetime.now(timezone.utc).strftime(".bak.%Y%m%dT%H%M%SZ")
            index = 0
            while True:
                name = base if not index else f"{base}.{index}"
                try:
                    write_new(directory, name, raw, 0o600)
                    saved = str(path.with_name(name))
                    break
                except FileExistsError:
                    index += 1
        result = prepare(saved) if prepare else saved
        if snapshot(path.name, directory) != original:
            raise ValueError("settings changed during merge, retry")
        os.replace(temp, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        return result
    except BaseException:
        os.unlink(temp, dir_fd=directory)
        raise


def check_depth(value, depth=0):
    if isinstance(value, (dict, list)):
        if depth >= 64:
            raise ValueError("settings nesting exceeds 64 levels")
        for child in value.values() if isinstance(value, dict) else value:
            check_depth(child, depth + 1)


def bounded_settings(data):
    check_depth(data)
    stream = io.BytesIO()
    encoder = json.JSONEncoder(indent=2, ensure_ascii=False, allow_nan=False)
    for chunk in encoder.iterencode(data):
        encoded = chunk.encode("utf-8")
        if stream.tell() + len(encoded) + 1 > FILE_LIMIT:
            raise ValueError("formatted settings exceed 1 MiB")
        stream.write(encoded)
    stream.write(b"\n")
    return stream.getvalue()


def pretty(data):
    return json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def configure(args):
    path = args.settings
    with parent_directory(path.parent, args.apply, not args.remove) as directory:
        name = path.name if directory is not None else path
        # A missing parent on uninstall is already clean. Never reopen it by path on apply.
        original = None if args.apply and directory is None else snapshot(name, directory)
        data, raw = read_settings(name, directory, original)
        before = bounded_settings(data)
        changes, preserved, warnings = merge(data, args)
        after = bounded_settings(data)
        changed = before != after
        diff = ""
        if changed and args.format != "merged-json":
            diff = "".join(difflib.unified_diff(before.decode().splitlines(True), after.decode().splitlines(True),
                                                fromfile=str(path), tofile=str(path) + " (merged)"))
        report = dict(schema_version=1, mode="remove" if args.remove else "install",
                      applied=args.apply and changed, changed=changed, settings_path=str(path),
                      settings_existed=original is not None, backup_path=None, selected_hooks=args.hooks,
                      changes=changes, preserved_other_hooks=preserved, warnings=warnings,
                      diff=diff, merged_settings=data)

        def output(backup):
            report["backup_path"] = backup
            return render(report, args.format).encode("utf-8")

        if report["applied"]:
            result = replace_settings(directory, path, original, raw, after, not args.no_backup, output)
        else:
            result = output(None)
        return result, changed


def render(report, fmt):
    if fmt == "merged-json":
        return pretty(report["merged_settings"])
    if fmt == "json":
        return pretty(report)
    markdown = fmt == "markdown"
    status = "applied" if report["applied"] else "preview" if report["changed"] else "unchanged"
    title = f"Session hooks: {report['mode']} ({status})"
    lines = ["## " + title if markdown else title, ""]
    counts = report["changes"]
    rows = ["Settings: " + report["settings_path"], "Hooks: " + ", ".join(report["selected_hooks"]),
            ", ".join(f"{key}: {len(counts[key])}" for key in ("added", "updated", "removed"))
            + f", unchanged: {len(counts['already_present'])}",
            f"Preserved other hooks: {report['preserved_other_hooks']}"]
    if report["backup_path"]:
        rows.append("Backup: " + report["backup_path"])
    rows.extend("Warning: " + warning for warning in report["warnings"])
    lines.extend(("- " if markdown else "") + row for row in rows)
    if report["diff"]:
        lines.append("")
        if markdown:
            lines.append("```diff")
        lines.append(report["diff"].rstrip("\n"))
        if markdown:
            lines.append("```")
    return "\n".join(lines) + "\n"


def main():
    try:
        args = arguments()
        output, changed = configure(args)
        sys.stdout.buffer.write(output)
        return int(args.check and changed)
    except (OSError, ValueError, RuntimeError, OverflowError) as exc:
        print(f"configure.py: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
