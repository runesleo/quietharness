#!/usr/bin/env python3
"""Audit Claude Code session hooks and optionally simulate trusted scripts."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import selectors
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import NamedTuple

EVENTS = ("SessionStart", "UserPromptSubmit", "Stop")
CANONICAL = ("needs_me_surface.py", "session_title_nudge.py", "archive_readiness_nudge.py")
LEVELS = ("pass", "info", "warn", "fail")
FILE_LIMIT = 1024 * 1024
HEADER_LIMIT = 512
STREAM_LIMIT = 256 * 1024
PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")


class Script(NamedTuple):
    path: Path
    data: bytes
    direct: bool


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--settings", help="Claude Code settings (default ~/.claude/settings.json)")
    parser.add_argument("--hooks-dir", help="inspect Python hooks here, optionally alongside settings")
    parser.add_argument("--checklist", help="override NEEDS_ME_PATH for the audit")
    parser.add_argument("--simulate", action="store_true", help="execute trusted script copies in temporary homes")
    parser.add_argument("--timeout", type=float, default=5.0, help="seconds per simulation (default 5)")
    parser.add_argument("--latency-budget-ms", type=int, default=1500, help="warn above this duration (default 1500)")
    parser.add_argument("--format", choices=("text", "markdown", "json"), default=None)
    parser.add_argument("--json", action="store_true", help="alias for --format json")
    parser.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    args = parser.parse_args()
    if args.json and args.format not in (None, "json"):
        parser.error("--json conflicts with --format " + args.format)
    args.format = "json" if args.json else args.format or "text"
    if not math.isfinite(args.timeout) or args.timeout <= 0 or args.latency_budget_ms <= 0:
        parser.error("timeout and latency budget must be finite and positive")
    if args.settings is None and args.hooks_dir is None:
        args.settings = "~/.claude/settings.json"
    for key in ("settings", "hooks_dir", "checklist"):
        value = getattr(args, key)
        if value is not None:
            if not value.strip():
                parser.error("expected a non-empty path")
            setattr(args, key, os.path.expanduser(value))
    return args


def finding(code, severity, category, target, message, remediation="", **extra):
    return dict(id=code, severity=severity, category=category, target=str(target),
                message=message, remediation=remediation, **extra)


def read_file(path, checklist=False, header=False):
    info = path.lstat() if checklist else path.stat()
    if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o444:
        raise ValueError("Expected a readable regular file")
    flags = os.O_RDONLY | os.O_NONBLOCK
    if checklist:
        flags |= os.O_NOFOLLOW
    limit = 256 * 1024 if checklist else FILE_LIMIT
    error = "Checklist exceeds 256 KiB" if checklist else "File exceeds 1 MiB"
    with os.fdopen(os.open(path, flags), "rb", buffering=0 if header else -1) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular file")
        if header:
            return stream.read(HEADER_LIMIT)
        if info.st_size > limit:
            raise ValueError(error)
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError(error)
        return data


def unwrap_env(tokens):
    index = 0
    while index < len(tokens) and Path(tokens[index]).name == "env":
        if not shutil.which(tokens[index]):
            raise ValueError("Missing env executable.")
        index += 1
        while index < len(tokens):
            flag = tokens[index]
            if flag == "--":
                index += 1
                break
            if flag in ("-u", "--unset"):
                index += 2
            elif flag in ("-i", "--ignore-environment") or flag.startswith("--unset="):
                index += 1
            elif flag.startswith("-"):
                raise ValueError("Unsupported env option.")
            else:
                break
        while index < len(tokens) and re.match(r"[A-Za-z_][A-Za-z_0-9]*=", tokens[index]):
            index += 1
    if index >= len(tokens) or not tokens[index]:
        raise ValueError("Expected a command after env.")
    return tokens[index:]


def python_script_index(tokens):
    index = 1
    while index < len(tokens) and re.fullmatch(r"-[BuIEsSObdPqvRix]+", tokens[index]):
        index += 1
    terminated = tokens[index:index + 1] == ["--"]
    if terminated:
        index += 1
    return index, terminated


def shebang_interpreter(header):
    line, newline, _ = header.partition(b"\n")
    if not line.startswith(b"#!") or (not newline and len(header) == HEADER_LIMIT):
        raise ValueError("Missing or invalid shebang.")
    if b"\r" in line or b"\0" in line:
        raise ValueError("Invalid shebang interpreter.")
    parts = os.fsdecode(line[2:]).strip(" \t").split(maxsplit=1)
    if not parts or not os.path.isabs(parts[0]) or not shutil.which(parts[0]):
        raise ValueError("Missing or non-executable shebang interpreter.")
    if Path(parts[0]).name == "env":
        if len(parts) != 2 or parts[1].startswith("-") or not shutil.which(parts[1]):
            raise ValueError("Missing or unsupported env shebang command.")
        return parts[1]
    return parts[0]


def reject_constant(value):
    raise ValueError("Invalid JSON number")


def parse_json(data):
    return json.loads(data.decode("utf-8-sig"), parse_constant=reject_constant)


class Audit:
    def __init__(self, simulate=False):
        self.simulate = simulate
        self.checks = []
        self.scripts = {}
        self.checklist = None

    def add(self, *args):
        self.checks.append(finding(*args))

    def settings(self, path):
        try:
            config = parse_json(read_file(path))
            if not isinstance(config, dict):
                raise ValueError("Expected a JSON object")
        except (OSError, ValueError, RecursionError) as exc:
            self.add("settings.read", "fail", "settings", path, str(exc),
                     "Provide a readable UTF-8 settings file containing a JSON object.")
            return
        self.add("settings.read", "pass", "settings", path, "Loaded JSON object.")
        env = config.get("env", {})
        if not isinstance(env, dict):
            self.add("settings.env", "fail", "settings", "env", "Invalid environment.", "Use a JSON object.")
            env = {}
        for name, value in env.items():
            if not isinstance(value, str):
                self.add("settings.env", "fail", "settings", name, "Invalid environment value.",
                         "Use a string for each environment value.")
        language = env.get("SESSION_HOOKS_LANG")
        if isinstance(language, str) and language.strip().lower() not in ("en", "zh"):
            self.add("settings.language", "warn", "settings", "SESSION_HOOKS_LANG",
                     "Unsupported language.", "Set en or zh.")
        if "NEEDS_ME_PATH" in env:
            value = env["NEEDS_ME_PATH"]
            if isinstance(value, str) and value.strip() and not re.search(r"[\0\ud800-\udfff]", value):
                self.checklist = os.path.expanduser(value.strip())
                if not os.path.isabs(self.checklist):
                    self.checklist = os.path.abspath(self.checklist)
                    self.add("settings.relative", "warn", "settings", "NEEDS_ME_PATH",
                             f"Relative checklist resolves to {self.checklist}", "Use an absolute path.")
            else:
                self.add("settings.checklist", "fail", "settings", "NEEDS_ME_PATH",
                         "Invalid checklist path.", "Supply a non-empty path string.")
        hooks = config.get("hooks")
        if not isinstance(hooks, dict):
            self.add("settings.hooks", "fail", "settings", "hooks", "Expected a hooks object.",
                     "Use the structure in examples/settings.example.json.")
            hooks = {}
        for event in EVENTS:
            if event not in hooks:
                self.add("settings.event", "warn", "settings", event, "Recommended event missing.",
                         "Merge this event from examples/settings.example.json if needed.")
        for event, groups in hooks.items():
            if not isinstance(groups, list) or not groups:
                self.add("settings.groups", "fail", "settings", event, "Invalid matcher list.",
                         "Provide a non-empty array of matcher objects.")
                continue
            for index, group in enumerate(groups):
                target = f"{event}[{index}]"
                if (not isinstance(group, dict) or not isinstance(group.get("matcher", ""), str)
                        or not isinstance(group.get("hooks"), list) or not group["hooks"]):
                    self.add("settings.matcher", "fail", "settings", target, "Invalid matcher or hooks.",
                             "Use an optional string matcher and a non-empty hooks array.")
                    continue
                for i, entry in enumerate(group["hooks"]):
                    self.command(f"{target}.hooks[{i}]", entry)

    def command(self, target, entry):
        if (not isinstance(entry, dict) or entry.get("type") != "command"
                or not isinstance(entry.get("command"), str) or not entry["command"].strip()):
            self.add("settings.entry", "fail", "settings", target, "Invalid command hook.",
                     "Set type to command and supply a non-empty command string.")
            return
        timeout = entry.get("timeout", 1)
        if (type(timeout) not in (int, float) or timeout <= 0
                or isinstance(timeout, float) and not math.isfinite(timeout)):
            self.add("settings.timeout", "fail", "settings", target, "Invalid command timeout.",
                     "Use a positive number of seconds.")
        try:
            entry["command"].encode("utf-8")  # Reject lone surrogates before filesystem lookups.
            tokens = [os.path.expanduser(t) for t in shlex.split(entry["command"])]
            if not tokens or not tokens[0] or any("\0" in t for t in tokens):
                raise ValueError("Cannot parse command.")
            tokens = unwrap_env(tokens)
        except ValueError as exc:
            self.add("command.parse", "fail", "command", target, str(exc),
                     "Check quoting and the executable name.")
            return
        program = tokens[0]
        python = PYTHON.fullmatch(Path(program).name)
        executable = shutil.which(program)
        if not executable or not Path(executable).is_file():
            self.add("command.executable", "fail", "command", target, f"Missing or non-executable: {program}",
                     "Install the interpreter or check the executable path and execute permission.")
        else:
            self.add("command.executable", "pass", "command", target, f"Executable found: {program}")
        if python:
            index, terminated = python_script_index(tokens)
            if index >= len(tokens) or not tokens[index] or (not terminated and tokens[index].startswith("-")):
                self.add("command.script", "fail", "command", target, "Expected a Python script path.",
                         "Use python3 followed by the hook file.")
                return
            script = tokens[index]
        else:
            script = program
        if not os.path.isabs(script) and (python or "/" in script or script.endswith(".py")):
            self.add("command.relative", "warn", "command", target, f"Relative path: {script}",
                     "Use an absolute path to work across project directories.")
        if python or executable:
            self.script(Path(script if python else executable), direct=not python,
                        runnable=bool(executable))

    def directory(self, path):
        try:
            mode = path.stat().st_mode
            if not stat.S_ISDIR(mode) or not mode & 0o444 or not os.access(path, os.R_OK | os.X_OK):
                raise ValueError("Expected a readable directory")
            files = sorted(p for p in path.iterdir() if p.suffix == ".py")
        except (OSError, ValueError) as exc:
            self.add("directory.read", "fail", "hooks", path, str(exc), "Check directory path and permissions.")
            return
        self.add("directory.read", "pass", "hooks", path, f"Found {len(files)} Python scripts.")
        for name in CANONICAL:
            if path / name not in files:
                self.add("directory.missing", "warn", "hooks", path / name, "Recommended hook missing.",
                         "Copy this script from hooks/ if needed.")
        for file in files:
            self.script(file, directory=True)

    def script(self, path, direct=False, directory=False, runnable=True):
        try:
            key = (path.resolve(strict=True), direct)
            cached = self.scripts.get(key)
            if cached:
                data = cached.data
            else:
                python = not direct or path.suffix == ".py"
                if direct:
                    header = read_file(path, header=True)
                    if not python and not header.startswith(b"#!"):
                        self.add("script.read", "pass", "hooks", path, "Readable executable.")
                        return
                    interpreter = shebang_interpreter(header)
                    python = python or bool(PYTHON.fullmatch(Path(interpreter).name))
                    if not python and not self.simulate:
                        self.add("script.read", "pass", "hooks", path, "Readable executable script.")
                        return
                data = read_file(path)
                if direct and data[:HEADER_LIMIT] != header:
                    raise ValueError("Executable changed during audit.")
                if python:
                    compile(data, str(path), "exec", dont_inherit=True)
                self.add("script.read", "pass", "hooks", path,
                         "Python syntax OK." if python else "Readable executable.")
                if runnable:
                    self.scripts[key] = Script(path, data, direct)
        except (OSError, ValueError, SyntaxError, RuntimeError, OverflowError) as exc:
            detail = f"Syntax error on line {exc.lineno}: {exc.msg}" if isinstance(exc, SyntaxError) else str(exc)
            self.add("script.read", "fail", "hooks", path, detail, "Check the hook path, permissions and syntax.")
            return
        shebang = data.startswith(b"#!")
        if directory and (not shebang or not os.access(path, os.X_OK)):
            self.add("script.direct", "warn" if shebang else "info", "hooks", path,
                     "No execute permission." if shebang else "No shebang. Invoke with python3.",
                     "Invoke with python3 or add execute permission." if shebang else "")

    def sources(self, path):
        try:
            lines = read_file(path, checklist=True).decode("utf-8-sig").splitlines()
        except FileNotFoundError:
            self.add("checklist.missing", "info", "checklist", path,
                     "Missing. needs_me_surface.py stays silent. Seed from examples/needs-me.example.md.")
        except (OSError, ValueError) as exc:
            self.add("checklist.read", "fail", "checklist", path, str(exc),
                     "Use a readable UTF-8 file up to 256 KiB without symlinks.")
        else:
            count = sum(1 for line in lines if line.startswith("- [ ]") and line[5:].strip())
            self.add("checklist.read", "pass", "checklist", path, f"Unchecked items: {count}.")
        state = Path.home() / ".local/state/claude-session-hooks"
        try:
            if not stat.S_ISDIR(state.lstat().st_mode):
                raise ValueError("Expected a real directory")
        except FileNotFoundError:
            self.add("state.directory", "info", "state", state, "No state directory yet.")
        except (OSError, ValueError) as exc:
            self.add("state.directory", "fail", "state", state, str(exc), "Provide a directory without a symlink.")
        else:
            self.add("state.directory", "pass", "state", state, "State directory exists.")


def cases(name):
    yield "empty_stdin", ""
    yield "malformed_json", "{not-json"
    yield "bom_empty_object", "\ufeff{}"
    if name == "needs_me_surface.py":
        yield "session_start", json.dumps({"session_id": "doctor-sim-1", "hook_event_name": "SessionStart"})
    elif name == "session_title_nudge.py":
        yield "user_prompt_submit", json.dumps({"session_id": "doctor-sim-2"})
    elif name == "archive_readiness_nudge.py":
        yield "stop_without_footer", json.dumps({"last_assistant_message": "Done with task."})
        yield "stop_with_footer", json.dumps({"last_assistant_message": "Done.\nArchive check: ready (verified)"})
    else:
        yield "generic", json.dumps({"session_id": "doctor-sim-generic", "hook_event_name": "UserPromptSubmit"})


def context_error(case, result):
    if set(result) != {"hookSpecificOutput"}:
        return "Expected hookSpecificOutput."
    output = result["hookSpecificOutput"]
    if not isinstance(output, dict) or set(output) != {"hookEventName", "additionalContext"}:
        return "Expected hookEventName and additionalContext."
    context = output["additionalContext"]
    event = "SessionStart" if case == "session_start" else "UserPromptSubmit"
    if output["hookEventName"] != event or not isinstance(context, str):
        return f"Expected {event} with string context."
    if case == "session_start":
        lines = context.splitlines()
        if (len(lines) != 4 or not lines[0].startswith(
                "[needs-me / candidate coverage] open_count=2; returned_count=2; "
                "remaining_new_count=0; event=SessionStart.")
                or not re.fullmatch(r"- \[[0-9a-f]{16}\] Synthetic item one", lines[1])
                or not re.fullmatch(r"- \[[0-9a-f]{16}\] Synthetic item two", lines[2])
                or not lines[3].strip()):
            return "Expected candidate coverage with both synthetic checklist items."
    elif (not context.startswith("[Session title check] ")
          or 'set_session_title(session_id="self")' not in context):
        return "Expected a desktop session title check."
    return ""


def violation(name, case, proc):
    if proc.returncode:
        return f"Hook exited with code {proc.returncode}."
    try:
        out = proc.stdout.decode("utf-8")
        err = proc.stderr.decode("utf-8")
    except UnicodeDecodeError:
        return "Invalid UTF-8 on stdout or stderr."
    if "Traceback" in err:
        return "Python traceback on stderr."
    if case in ("session_start", "user_prompt_submit") or name == "archive_readiness_nudge.py":
        if not out and name == "archive_readiness_nudge.py" and case != "stop_without_footer":
            return ""
        try:
            result = json.loads(out, parse_constant=reject_constant)
        except (ValueError, RecursionError):
            return "Invalid hook JSON."
        if not isinstance(result, dict):
            return "Expected a JSON object."
        if case in ("session_start", "user_prompt_submit"):
            return context_error(case, result)
        if case == "stop_without_footer":
            reason = result.get("reason")
            if result.get("decision") != "block" or not isinstance(reason, str) or not reason.strip():
                return "Expected block with a non-empty reason."
        elif result.get("decision") == "block":
            return "Unexpected block on complete or invalid input."
    return ""


def terminate_group(proc):
    if os.name == "posix":
        # The leader may already have exited while a descendant holds a pipe.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            if sig == signal.SIGTERM:
                time.sleep(0.05)
    else:
        proc.kill()
    proc.wait()


def run_bounded(command, root, env, payload, timeout):
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=os.name == "posix") as proc:
        try:
            stdout, stderr = bytearray(), bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ, ("stdout", stdout))
                selector.register(proc.stderr, selectors.EVENT_READ, ("stderr", stderr))
                # Every synthetic payload fits in a single atomic pipe write.
                try:
                    proc.stdin.write(payload.encode("utf-8"))
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    for key, _ in selector.select(min(remaining, 60)):
                        name, buffer = key.data
                        chunk = os.read(key.fd, min(65536, STREAM_LIMIT + 1 - len(buffer)))
                        if not chunk:
                            selector.unregister(key.fileobj)
                        elif len(buffer) + len(chunk) > STREAM_LIMIT:
                            raise ValueError(f"{name} exceeds the 256 KiB output limit.")
                        else:
                            buffer.extend(chunk)
            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
            return subprocess.CompletedProcess(command, code, stdout, stderr)
        except BaseException:
            terminate_group(proc)
            raise


def simulate(script, case, payload, args):
    path, data, direct = script
    start = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).absolute()
            home, state, checklist = root / "home", root / "state", root / "needs-me.md"
            home.mkdir()
            state.mkdir()
            checklist.write_text("- [ ] Synthetic item one\n- [ ] Synthetic item two\n", encoding="utf-8")
            env = {"HOME": str(home), "XDG_STATE_HOME": str(state), "NEEDS_ME_PATH": str(checklist),
                   "TMPDIR": str(root), "PATH": os.defpath, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
            if case == "user_prompt_submit":
                env.update(CLAUDE_CODE_ENTRYPOINT="claude-desktop", TITLE_NUDGE_FIRST="1")
            copy = root / "hooks" / path.name
            copy.parent.mkdir()
            copy.write_bytes(data)
            copy.chmod(0o700)
            command = [str(copy)] if direct else [sys.executable, str(copy)]
            start = time.perf_counter()
            proc = run_bounded(command, root, env, payload, args.timeout)
            elapsed = time.perf_counter() - start
            error = violation(path.name, case, proc)
    except ValueError as exc:
        elapsed = time.perf_counter() - start
        error = str(exc)
    except subprocess.TimeoutExpired:
        elapsed = time.perf_counter() - start
        error = f"Timeout after {args.timeout:g} seconds."
    except (OSError, OverflowError) as exc:
        elapsed = time.perf_counter() - start
        error = f"Simulation unavailable: {exc.strerror if isinstance(exc, OSError) else 'timeout too large'}."
    if error:
        level, message = "fail", error
        hint = ("Check for blocking work or increase --timeout." if error.startswith("Timeout")
                else "Check stdin handling, runtime dependencies and event output.")
    elif elapsed * 1000 > args.latency_budget_ms:
        level, message = "warn", f"Passed but exceeded the {args.latency_budget_ms} ms latency budget."
        hint = "Reduce hook startup work or adjust --latency-budget-ms."
    else:
        level, message, hint = "pass", "Contract satisfied.", ""
    return finding("simulation." + case, level, "simulation", path, message, hint,
                   case=case, duration_ms=round(elapsed * 1000, 3))


def report(args):
    audit = Audit(args.simulate)
    if args.settings:
        audit.settings(Path(args.settings))
    if args.hooks_dir:
        audit.directory(Path(args.hooks_dir))
    checklist = args.checklist or audit.checklist or os.environ.get("NEEDS_ME_PATH", "").strip()
    args.checklist = os.path.expanduser(checklist or "~/.claude/needs-me.md")
    audit.sources(Path(args.checklist))
    simulations = []
    if args.simulate:
        for _, script in sorted(audit.scripts.items()):
            for case, payload in cases(script.path.name):
                simulations.append(simulate(script, case, payload, args))
    results = audit.checks + simulations
    counts = {key: sum(item["severity"] == key for item in results) for key in LEVELS}
    counts["simulations_run"] = len(simulations)
    status = "fail" if counts["fail"] else "warn" if counts["warn"] else "ok"
    config = {key: value for key, value in vars(args).items() if key != "json"}
    return dict(schema_version=1, status=status, summary=counts, config=config,
                checks=audit.checks, simulations=simulations)


def render(data, markdown):
    def heading(title, depth=2):
        print(("#" * depth + " " if markdown else "") + title)

    def safe(value):
        value = "".join(ascii(ch)[1:-1] if unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                        else ch for ch in str(value))
        if markdown:
            value = re.sub(r"([\\`*_{}\[\]()<>#+.!|~&=-])", r"\\\1", value)
        return value

    def row(*cells):
        if markdown:
            print("| " + " | ".join(map(str, cells)) + " |")
        else:
            print("  ".join(map(str, cells)))

    def detail(item):
        hint = item["remediation"]
        return item["message"] + (" " + hint if hint else "")

    heading("Session Hook Doctor — " + data["status"].upper(), 1)
    counts = data["summary"]
    if markdown:
        print()
        heading("Summary")
        print()
        row(*counts)
        row(*(["---"] * len(counts)))
        row(*counts.values())
    else:
        print("  ".join(f"{name}={value}" for name, value in counts.items()))
    print()
    heading("Findings")
    groups = {}
    for item in data["checks"]:
        groups.setdefault(item["category"], []).append(item)
    for category, items in groups.items():
        print()
        heading(category.title(), 3)
        for item in items:
            print(f"- [{item['severity'].upper()}] {safe(item['target'])} — {safe(detail(item))}")
    if data["simulations"]:
        print()
        heading("Simulations")
        print()
        row("Hook", "Case", "Duration (ms)", "Result", "Details")
        if markdown:
            row("---", "---", "---:", "---", "---")
        for item in data["simulations"]:
            row(safe(item["target"]), item["case"], item["duration_ms"], item["severity"], safe(detail(item)))


def main():
    args = arguments()
    data = report(args)
    if args.format == "json":
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        render(data, args.format == "markdown")
    return int(data["status"] == "fail" or (args.strict and data["status"] == "warn"))


if __name__ == "__main__":
    sys.exit(main())
