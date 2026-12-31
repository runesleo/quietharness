#!/usr/bin/env python3
"""Feed synthetic hook stdin JSON to each hook and assert its output.

Python 3 stdlib only. Every run uses a throwaway HOME and state dirs, so it
never reads or writes your real Claude Code state.
"""
from __future__ import annotations

import json
import os
import runpy
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

LAB = Path(__file__).resolve().parents[1]
HOOKS = LAB / "hooks"
EXAMPLE = LAB / "examples" / "needs-me.example.md"
CASES = []
TMP = ""


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def run(hook, payload, env=None, raw=None):
    base = {k: v for k, v in os.environ.items()
            if not k.startswith(("TITLE_NUDGE_", "NEEDS_ME_", "ARCHIVE_CHECK_", "SESSION_HOOKS_", "CLAUDE_CODE_"))}
    base["HOME"] = TMP
    base.update(env or {})
    stdin = raw if raw is not None else json.dumps(payload)
    proc = subprocess.run([sys.executable, str(HOOKS / hook)], input=stdin, text=True,
                          capture_output=True, env=base, timeout=20)
    expect(proc.returncode == 0, f"{hook} exit {proc.returncode}: {proc.stderr}")
    out = proc.stdout.strip()
    return json.loads(out) if out else None


def case(fn):
    CASES.append(fn)
    return fn


# ---------- session_title_nudge ----------

def title_env(**extra):
    env = {"CLAUDE_CODE_ENTRYPOINT": "claude-desktop", "TITLE_NUDGE_STATE_DIR": str(Path(TMP) / "title")}
    env.update(extra)
    return env


@case
def title_silent_in_plain_terminal():
    expect(run("session_title_nudge.py", {"session_id": "t0"}, {}) is None, "terminal session should be silent")


@case
def title_nudges_on_second_prompt_then_waits():
    env = title_env()
    expect(run("session_title_nudge.py", {"session_id": "t1"}, env) is None, "1st prompt should be silent")
    out = run("session_title_nudge.py", {"session_id": "t1"}, env)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    expect(out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit", "wrong event name")
    expect('set_session_title(session_id="self")' in ctx and "2-4 keywords" in ctx, ctx)
    expect(run("session_title_nudge.py", {"session_id": "t1"}, env) is None, "3rd prompt inside interval should be silent")


@case
def title_interval_zero_nudges_every_prompt_and_zh():
    env = title_env(TITLE_NUDGE_MINUTES="0", TITLE_NUDGE_FIRST="1", SESSION_HOOKS_LANG="zh")
    for _ in range(2):
        ctx = run("session_title_nudge.py", {"session_id": "t2"}, env)["hookSpecificOutput"]["additionalContext"]
        expect("对话标题检查" in ctx, ctx)


@case
def title_bridge_hint_and_override_and_disable():
    env = {"CLAUDE_CODE_ENVIRONMENT_KIND": "bridge", "TITLE_NUDGE_STATE_DIR": str(Path(TMP) / "title"),
           "TITLE_NUDGE_FIRST": "1"}
    ctx = run("session_title_nudge.py", {"session_id": "t3"}, env)["hookSpecificOutput"]["additionalContext"]
    expect("get_session()" in ctx, ctx)
    env2 = {"TITLE_NUDGE_TOOL_HINT": "/rename", "TITLE_NUDGE_STATE_DIR": str(Path(TMP) / "title"),
            "TITLE_NUDGE_FIRST": "1"}
    ctx = run("session_title_nudge.py", {"session_id": "t4"}, env2)["hookSpecificOutput"]["additionalContext"]
    expect("/rename" in ctx, ctx)
    expect(run("session_title_nudge.py", {"session_id": "t5"}, title_env(TITLE_NUDGE_DISABLED="1",
           TITLE_NUDGE_FIRST="1")) is None, "disabled hook should be silent")


@case
def title_rejects_bad_session_id():
    env = title_env(TITLE_NUDGE_FIRST="1")
    expect(run("session_title_nudge.py", {"session_id": "../x"}, env) is None, "path-like id must be ignored")
    expect(run("session_title_nudge.py", None, env, raw="not json") is None, "bad stdin must fail silently")


@case
def title_concurrent_cleanup_does_not_swallow_nudge():
    state = Path(TMP) / "title-race"
    state.mkdir()
    # A dangling entry behaves like a file another session deleted between glob() and stat().
    (state / "gone.json").symlink_to(state / "already-deleted")
    env = title_env(TITLE_NUDGE_STATE_DIR=str(state), TITLE_NUDGE_FIRST="1")
    out = run("session_title_nudge.py", {"session_id": "t6"}, env)
    expect(out and "Session title check" in out["hookSpecificOutput"]["additionalContext"],
           "cleanup race must not suppress the reminder")


# ---------- archive_readiness_nudge ----------

def stop(message, **extra):
    payload = {"hook_event_name": "Stop", "last_assistant_message": message}
    payload.update(extra)
    return run("archive_readiness_nudge.py", payload)


@case
def archive_blocks_without_footer():
    out = stop("Done. Tests pass.")
    expect(out["decision"] == "block" and "Archive check" in out["reason"], out)


@case
def archive_accepts_en_and_zh_footers():
    for footer in ("Archive check: ready (delivered and verified)",
                   "archive check: not yet (waiting on review)",
                   "Archive check: hand off (owner: docs task)",
                   "归档检查：可以归档（已验收）",
                   "归档检查：暂不归档（等待决定）",
                   "归档检查:待交接"):
        expect(stop(f"Summary.\n\n{footer}") is None, f"footer rejected: {footer}")


@case
def archive_footer_must_be_last_line():
    out = stop("Archive check: ready (x)\nOne more thing.")
    expect(out and out["decision"] == "block", "footer not on last line should block")


@case
def archive_ready_with_running_task_blocks():
    out = stop("Archive check: ready (done)", background_tasks=[{"status": "running"}])
    expect(out and "running" in out["reason"], out)
    expect(stop("Archive check: not yet (running tasks)", background_tasks=[{"status": "running"}]) is None,
           "not-yet with running task should pass")


@case
def archive_never_loops_and_fails_open():
    expect(stop("no footer", stop_hook_active=True) is None, "stop_hook_active must not block again")
    expect(run("archive_readiness_nudge.py", {"hook_event_name": "Stop"}) is None, "missing message fails open")
    expect(run("archive_readiness_nudge.py", None, raw="{bad") is None, "bad stdin fails open")
    expect(run("archive_readiness_nudge.py", {"last_assistant_message": "x"},
               {"ARCHIVE_CHECK_DISABLED": "1"}) is None, "disabled hook should be silent")


@case
def archive_zh_reason():
    out = run("archive_readiness_nudge.py", {"last_assistant_message": "完成"}, {"SESSION_HOOKS_LANG": "zh"})
    expect("归档检查" in out["reason"], out)


# ---------- needs_me_surface ----------

def needs_env(path, seen="seen"):
    return {"NEEDS_ME_PATH": str(path), "NEEDS_ME_SEEN_DIR": str(Path(TMP) / seen)}


def ctx_of(out):
    return out["hookSpecificOutput"]["additionalContext"]


@case
def needs_silent_when_checklist_missing():
    expect(run("needs_me_surface.py", {"hook_event_name": "SessionStart", "session_id": "n0"},
               needs_env(Path(TMP) / "nope.md")) is None, "missing checklist should be silent")


@case
def needs_surfaces_open_items_and_dedupes_per_session():
    env = needs_env(EXAMPLE, "seen1")
    out = run("needs_me_surface.py", {"hook_event_name": "SessionStart", "session_id": "n1"}, env)
    ctx = ctx_of(out)
    expect(out["hookSpecificOutput"]["hookEventName"] == "SessionStart", out)
    expect("open_count=3" in ctx and "returned_count=3" in ctx and "remaining_new_count=0" in ctx, ctx)
    expect("keep the old landing page" not in ctx, "checked item must not surface")
    for bucket in ("AI_SELF_HANDLE", "HUMAN_DECISION", "WAIT_TRIGGER", "STALE_OR_DUPLICATE"):
        expect(bucket in ctx, f"missing bucket {bucket}")
    expect(run("needs_me_surface.py", {"hook_event_name": "UserPromptSubmit", "session_id": "n1"}, env) is None,
           "already-injected items should not repeat in the same session")
    again = run("needs_me_surface.py", {"hook_event_name": "SessionStart", "session_id": "n1"}, env)
    expect("returned_count=3" in ctx_of(again), "SessionStart must re-surface everything still open")


@case
def needs_new_item_only_and_source_marker_ignored():
    path = Path(TMP) / "needs.md"
    path.write_text("- [ ] Approve budget. Source: a\n", encoding="utf-8")
    env = needs_env(path, "seen2")
    run("needs_me_surface.py", {"hook_event_name": "UserPromptSubmit", "session_id": "n2"}, env)
    path.write_text("- [ ] Approve budget. Source: b\n- [ ] Choose a name.\n", encoding="utf-8")
    ctx = ctx_of(run("needs_me_surface.py", {"hook_event_name": "UserPromptSubmit", "session_id": "n2"}, env))
    expect("returned_count=1" in ctx and "Choose a name" in ctx and "Approve budget" not in ctx, ctx)


@case
def needs_pagination_reports_remaining():
    path = Path(TMP) / "many.md"
    path.write_text("".join(f"- [ ] item {i}\n" for i in range(5)), encoding="utf-8")
    env = needs_env(path, "seen3")
    env["NEEDS_ME_MAX_EMIT"] = "2"
    ctx = ctx_of(run("needs_me_surface.py", {"hook_event_name": "UserPromptSubmit", "session_id": "n3"}, env))
    expect("returned_count=2" in ctx and "remaining_new_count=3" in ctx, ctx)
    ctx = ctx_of(run("needs_me_surface.py", {"hook_event_name": "UserPromptSubmit", "session_id": "n3"}, env))
    expect("returned_count=2" in ctx and "remaining_new_count=1" in ctx and "item 2" in ctx, ctx)


@case
def needs_restart_after_full_consumption_keeps_later_pages():
    path = Path(TMP) / "restart.md"
    path.write_text("".join(f"- [ ] task {i}\n" for i in range(5)), encoding="utf-8")
    env = needs_env(path, "seen7")
    env["NEEDS_ME_MAX_EMIT"] = "2"
    ups = {"hook_event_name": "UserPromptSubmit", "session_id": "n7"}
    for _ in range(3):  # consume all five
        run("needs_me_surface.py", ups, env)
    expect(run("needs_me_surface.py", ups, env) is None, "everything consumed")
    ctx = ctx_of(run("needs_me_surface.py", {"hook_event_name": "SessionStart", "session_id": "n7"}, env))
    expect("returned_count=2" in ctx and "remaining_new_count=3" in ctx, ctx)
    seen_text = []
    for _ in range(2):
        out = run("needs_me_surface.py", ups, env)
        expect(out is not None, "later pages after restart must not be silently dropped")
        seen_text.append(ctx_of(out))
    joined = "\n".join(seen_text)
    for i in (2, 3, 4):
        expect(f"task {i}" in joined, f"task {i} lost after restart")
    expect(run("needs_me_surface.py", ups, env) is None, "no repeats once the restart pass is done")


@case
def install_snippet_never_overwrites_existing_checklist():
    lines = []
    for readme in ("README.md", "README.en.md"):
        hit = [l for l in (LAB / readme).read_text(encoding="utf-8").splitlines()
               if "needs-me.example.md ~/.claude/needs-me.md" in l]
        expect(len(hit) == 1, f"{readme}: expected one checklist install line")
        lines.append(hit[0])
    for n, line in enumerate(lines):
        home = Path(TMP) / f"home-install-{n}"
        (home / ".claude").mkdir(parents=True)
        env = {"HOME": str(home), "PATH": os.environ.get("PATH", "")}
        sh = lambda: subprocess.run(["bash", "-c", line], cwd=LAB, env=env, timeout=20)
        target = home / ".claude" / "needs-me.md"
        sh()
        expect(target.read_text(encoding="utf-8") == EXAMPLE.read_text(encoding="utf-8"), "fresh install")
        target.write_text("- [ ] my real decision\n", encoding="utf-8")
        sh()  # reinstall
        expect(target.read_text(encoding="utf-8") == "- [ ] my real decision\n", "reinstall overwrote checklist")
        target.unlink()
        real = home / "real-needs.md"
        real.write_text("- [ ] linked decision\n", encoding="utf-8")
        target.symlink_to(real)
        sh()
        expect(real.read_text(encoding="utf-8") == "- [ ] linked decision\n", "symlink target overwritten")
        target.unlink()
        target.symlink_to(home / "missing-target.md")  # dangling link: still must not create through it
        sh()
        expect(not (home / "missing-target.md").exists(), "wrote through a dangling symlink")


@case
def needs_unreadable_source_is_unknown_not_empty():
    big = Path(TMP) / "big.md"
    big.write_text("- [ ] x\n" + "y" * 300000, encoding="utf-8")
    ctx = ctx_of(run("needs_me_surface.py", {"hook_event_name": "UserPromptSubmit", "session_id": "n4"},
                     needs_env(big, "seen4")))
    expect("SOURCE_UNAVAILABLE" in ctx and "UNKNOWN" in ctx, ctx)
    link = Path(TMP) / "link.md"
    link.symlink_to(EXAMPLE)
    ctx = ctx_of(run("needs_me_surface.py", {"hook_event_name": "UserPromptSubmit", "session_id": "n5"},
                     needs_env(link, "seen5")))
    expect("SOURCE_UNAVAILABLE" in ctx, "symlinked checklist must not be followed")


@case
def needs_zh_text():
    env = needs_env(EXAMPLE, "seen6")
    env["SESSION_HOOKS_LANG"] = "zh"
    ctx = ctx_of(run("needs_me_surface.py", {"hook_event_name": "SessionStart", "session_id": "n6"}, env))
    expect("不等于用户已经获知" in ctx, ctx)


@case
def needs_bom_preserves_items_and_fingerprints():
    path = Path(TMP) / "bom.md"
    env = needs_env(path, "seen-bom")
    event = {"hook_event_name": "SessionStart", "session_id": "bom"}
    lines = "- [ ] First\n- [ ] Second\n  - [ ] Indented\n* [ ] Star\n"
    path.write_text(lines, encoding="utf-8")
    plain = run("needs_me_surface.py", event, env)
    ctx = ctx_of(plain)
    expect("open_count=2" in ctx and "First" in ctx and "Second" in ctx, ctx)
    path.write_text(lines, encoding="utf-8-sig")
    expect(run("needs_me_surface.py", event, env) == plain, "BOM changed items or fingerprints")
    path.write_bytes(b"\xef\xbb\xbf- [ ] invalid \xff")
    expect("SOURCE_UNAVAILABLE" in ctx_of(run("needs_me_surface.py", event, env)), "invalid UTF-8")


@case
def needs_limit_defaults_and_clamps():
    path = Path(TMP) / "limits.md"
    path.write_text("".join(f"- [ ] item {i}\n" for i in range(41)), encoding="utf-8")
    env = needs_env(path, "seen-limits")
    for value in ("abc", "1.5", "nan", "inf", "   ", "", "0", "-2"):
        env["NEEDS_ME_MAX_EMIT"] = value
        count = 1 if value in ("0", "-2") else 40
        ctx = ctx_of(run("needs_me_surface.py", {"hook_event_name": "SessionStart"}, env))
        expect(f"returned_count={count}; remaining_new_count={41-count}" in ctx, value)


@case
def title_invalid_first_defaults_to_second_prompt():
    for i, value in enumerate(("abc", "nan", "inf", "1e999", "1.5", " ", "")):
        env = title_env(TITLE_NUDGE_FIRST=value, TITLE_NUDGE_MINUTES="0")
        event = {"session_id": f"first-{i}"}
        expect(run("session_title_nudge.py", event, env) is None, value)
        expect(run("session_title_nudge.py", event, env) is not None, value)


@case
def title_invalid_minutes_defaults_to_one_hour():
    event = {"session_id": "interval"}
    state = Path(TMP) / "interval-state"
    state.mkdir()
    for value in ("abc", "nan", "inf", "-inf", "1e999", " ", ""):
        env = title_env(TITLE_NUDGE_MINUTES=value, TITLE_NUDGE_STATE_DIR=str(state))
        for minutes in (59, 61):
            data = {"prompts": 1, "last_nudge": time.time() - 60 * minutes}
            (state / "interval.json").write_text(json.dumps(data), encoding="utf-8")
            out = run("session_title_nudge.py", event, env)
            expect((out is not None) == (minutes == 61), (value, minutes))


@case
def stdin_bom_matches_plain_events():
    event = {"hook_event_name": "UserPromptSubmit", "session_id": "bom"}
    results = []
    for prefix, folder in (("", "plain-title"), ("\ufeff", "bom-title")):
        env = title_env(TITLE_NUDGE_STATE_DIR=str(Path(TMP) / folder))
        results.append([run("session_title_nudge.py", event, env, raw=prefix + json.dumps(event))
                        for _ in range(2)])
    expect(results[0] == results[1] and results[0][0] is None and results[0][1], results)

    event = {"hook_event_name": "SessionStart", "session_id": "bom-event"}
    env = needs_env(EXAMPLE, "seen-bom-event")
    plain = run("needs_me_surface.py", event, env)
    expect("event=SessionStart" in ctx_of(plain), plain)
    expect(run("needs_me_surface.py", event, env, raw="\ufeff" + json.dumps(event)) == plain, "SessionStart")

    event = {"hook_event_name": "Stop", "last_assistant_message": "Missing footer"}
    plain = run("archive_readiness_nudge.py", event)
    expect(plain["decision"] == "block", plain)
    expect(run("archive_readiness_nudge.py", event, raw="\ufeff" + json.dumps(event)) == plain, "Stop")


@case
def archive_malformed_tasks_and_deep_json_fail_open():
    for tasks in (1, [{"status": []}], [{"status": {}}]):
        expect(stop("Archive check: ready", background_tasks=tasks) is None, tasks)
    expect(run("archive_readiness_nudge.py", None, raw="[" * 2000 + "]" * 2000) is None, "deep JSON")


@case
def invalid_paths_and_event_name_fail_open():
    bad = "~nonexistent-synthetic-session-hooks-user/state"
    env = needs_env(EXAMPLE)
    env["NEEDS_ME_SEEN_DIR"] = bad
    expect("open_count=3" in ctx_of(run("needs_me_surface.py", {}, env)), "bad cursor path")
    expect("SOURCE_UNAVAILABLE" in ctx_of(run("needs_me_surface.py", {}, needs_env(bad))), "bad source")
    expect(run("session_title_nudge.py", {"session_id": "bad"}, title_env(TITLE_NUDGE_STATE_DIR=bad))
           is None, "bad state path")
    out = run("needs_me_surface.py", {"hook_event_name": "\ud800"}, env)
    expect("SOURCE_UNAVAILABLE" in ctx_of(out), out)


@case
def closed_stdout_fd_exits_zero():
    if os.name != "posix":
        return
    for hook, event, settings in (
        ("archive_readiness_nudge.py", {"last_assistant_message": "Missing footer"}, {}),
        ("session_title_nudge.py", {"session_id": "no-fd"}, title_env(TITLE_NUDGE_FIRST="1")),
        ("needs_me_surface.py", {"session_id": "no-fd", "hook_event_name": "SessionStart"},
         needs_env(EXAMPLE, "no-fd-seen")),
    ):
        proc = subprocess.run([sys.executable, str(HOOKS / hook)], env={"HOME": TMP, **settings},
                              input=json.dumps(event).encode(), preexec_fn=lambda: os.close(1),
                              stderr=subprocess.PIPE, timeout=20)
        expect(proc.returncode == 0 and not proc.stderr, (hook, proc.returncode, proc.stderr))
    expect(not (Path(TMP) / "no-fd-seen" / "no-fd.json").exists(), "undelivered items marked seen")


@case
def title_follows_regular_state_link():
    state = Path(TMP) / "linked-title"
    state.mkdir()
    target = state / "target"
    target.write_text('{"prompts": 1}', encoding="utf-8")
    link = state / "linked.json"
    link.symlink_to(target)
    env = title_env(TITLE_NUDGE_STATE_DIR=str(state))
    out = run("session_title_nudge.py", {"session_id": "linked"}, env)
    expect("Session title check" in ctx_of(out), out)
    data = json.loads(target.read_text(encoding="utf-8"))
    expect(link.is_symlink() and data["prompts"] == 2 and data["last_nudge"] > 0, data)


@case
def needs_dedupes_through_cursor_link():
    state = Path(TMP) / "linked-seen"
    state.mkdir()
    target = state / "target"
    target.write_text("{}", encoding="utf-8")
    link = state / "linked.json"
    link.symlink_to(target)
    env = needs_env(EXAMPLE, "linked-seen")
    event = {"session_id": "linked", "hook_event_name": "UserPromptSubmit"}
    expect("returned_count=3" in ctx_of(run("needs_me_surface.py", event, env)), "initial batch")
    data = json.loads(target.read_text(encoding="utf-8"))
    expect(link.is_symlink() and len(data["injected_fingerprints"]) == 3, data)
    expect(run("needs_me_surface.py", event, env) is None, "linked cursor repeated items")


@case
def archive_checks_only_complete_events_within_limit():
    raw = json.dumps({"last_assistant_message": "Missing footer"}).ljust(262144)
    for prefix in ("", "\ufeff"):
        out = run("archive_readiness_nudge.py", None, raw=prefix + raw)
        expect(out["decision"] == "block", out)
        expect(run("archive_readiness_nudge.py", None, raw=prefix + raw + "!") is None, "oversized event")


@case
def state_pipes_do_not_block_hooks():
    if not hasattr(os, "mkfifo"):
        return
    state = Path(TMP) / "pipe-state"
    state.mkdir()
    os.mkfifo(state / "pipe.json")
    (state / "linked.json").symlink_to(state / "pipe.json")
    for sid in ("pipe", "linked"):
        event = {"session_id": sid}
        expect(run("session_title_nudge.py", event, title_env(TITLE_NUDGE_STATE_DIR=str(state))) is None, sid)
        out = run("needs_me_surface.py", event, needs_env(EXAMPLE, "pipe-state"))
        expect("open_count=3" in ctx_of(out), out)


@case
def closed_output_pipe_exits_zero():
    event = {"session_id": "closed", "last_assistant_message": "Missing footer"}
    for hook, settings in (
        ("archive_readiness_nudge.py", {"ARCHIVE_CHECK_DISABLED": "0"}),
        ("session_title_nudge.py", title_env(TITLE_NUDGE_FIRST="1", TITLE_NUDGE_DISABLED="0")),
        ("needs_me_surface.py", needs_env(EXAMPLE, "closed-seen")),
    ):
        env = {"HOME": TMP, **settings}
        with subprocess.Popen([sys.executable, str(HOOKS / hook)], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            proc.stdout.close()
            proc.stdin.write(json.dumps(event).encode())
            proc.stdin.close()
            expect(proc.wait(timeout=20) == 0, hook)
    expect(not (Path(TMP) / "closed-seen" / "closed.json").exists(), "undelivered items marked seen")


# ---------- doctor ----------

def doctor(*args, code=0, env=None, output="json"):
    home = Path(TMP) / "doctor-home"
    home.mkdir(exist_ok=True)
    base = {"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath)}
    base.update(env or {})
    command = [sys.executable, str(LAB / "scripts/doctor.py"), *map(str, args)]
    if output == "json":
        command.append("--json")
    proc = subprocess.run(command, env=base, cwd=LAB, capture_output=True, text=True, timeout=20)
    expect(proc.returncode == code, (args, proc.returncode, proc.stdout, proc.stderr))
    if code == 2:
        expect("usage:" in proc.stderr, proc.stderr)
        return
    expect(not proc.stderr, proc.stderr)
    if output != "json":
        return proc.stdout
    data = json.loads(proc.stdout)
    results = data["checks"] + data["simulations"]
    expect(data["schema_version"] == 1, data)
    for item in results:
        expect({"id", "category", "target", "severity", "message", "remediation"} <= item.keys(), item)
        expect(bool(item["remediation"]) == (item["severity"] in ("warn", "fail")), item)
    for level in ("pass", "info", "warn", "fail"):
        expect(data["summary"][level] == sum(i["severity"] == level for i in results), data)
    expect(data["summary"]["simulations_run"] == len(data["simulations"]), data)
    return data


def settings_for(command):
    entry = {"type": "command", "command": command}
    return {"hooks": {event: [{"hooks": [entry]}] for event in ("SessionStart", "UserPromptSubmit", "Stop")}}


def settings_file(config):
    path = Path(TMP) / "doctor-settings.json"
    path.write_text(json.dumps(config), encoding="utf-8-sig")
    return path


def custom_hook(name, source):
    folder = Path(TMP) / "synthetic hooks"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(source, encoding="utf-8")
    return settings_file(settings_for(f'python3 "{path}"'))


@case
def doctor_default_settings_and_directory():
    home = Path(TMP) / "doctor-install"
    config = home / ".claude"
    config.mkdir(parents=True)
    (config / "hooks").symlink_to(HOOKS)
    (config / "settings.json").write_bytes((LAB / "examples/settings.example.json").read_bytes())
    (config / "needs-me.md").write_bytes(EXAMPLE.read_bytes())
    env = {"HOME": str(home), "NEEDS_ME_PATH": str(home / "missing")}
    data = doctor("--strict", env=env)
    expect(data["status"] == "ok" and not data["simulations"], data)
    expect(any("Unchecked items: 3" in c["message"] for c in data["checks"]), data)
    data = doctor("--settings", "~/.claude/settings.json", "--hooks-dir", HOOKS,
                  "--checklist", home / "other", "--simulate", "--strict", env=env)
    expect(data["status"] == "ok" and len(data["simulations"]) == 13, data)
    expect(any(c["id"] == "checklist.missing" for c in data["checks"]), data)


@case
def doctor_real_hooks_and_state_isolation():
    home = Path(TMP) / "doctor-isolation"
    home.mkdir()
    source = home / "checklist"
    source.write_text("- [ ] Synthetic private text", encoding="utf-8")
    env = {"HOME": str(home), "NEEDS_ME_PATH": str(source), "NEEDS_ME_SEEN_DIR": str(home / "seen"),
           "TITLE_NUDGE_STATE_DIR": str(home / "state"), "TITLE_NUDGE_DISABLED": "1",
           "ARCHIVE_CHECK_DISABLED": "1", "SESSION_HOOKS_LANG": "zh", "NEEDS_ME_MAX_EMIT": "1"}
    data = doctor("--hooks-dir", HOOKS, "--simulate", "--strict", env=env)
    runs = data["simulations"]
    expect(data["config"]["checklist"] == str(source) and len(runs) == 13, data)
    for script in HOOKS.glob("*.py"):
        names = {r["case"] for r in runs if r["target"] == str(script)}
        expect({"empty_stdin", "malformed_json", "bom_empty_object"} <= names, names)
    expect(all(r["duration_ms"] >= 0 and r["severity"] == "pass" for r in runs), runs)
    expect(list(home.iterdir()) == [source] and source.read_text() == "- [ ] Synthetic private text", home)
    expect("Synthetic private text" not in json.dumps(data), "checklist contents leaked")


@case
def doctor_output_formats():
    text = doctor("--hooks-dir", HOOKS, output="text")
    expect("Doctor" in text and "pass=" in text and "Findings" in text, text)
    md = doctor("--format", "markdown", "--hooks-dir", HOOKS, "--simulate", output="markdown")
    expect("## Summary" in md and "| pass |" in md and "## Simulations" in md and "Duration (ms)" in md, md)
    raw = doctor("--format", "json", "--hooks-dir", HOOKS, output="raw")
    expect(json.loads(raw) == doctor("--hooks-dir", HOOKS), raw)


@case
def doctor_bad_settings():
    path = settings_file([])
    for raw in (b"[]", b"{broken", b'{"hooks":NaN}', b"\xff", b'{"hooks":null}', b'{"hooks": {"Stop":[]}}'):
        path.write_bytes(raw)
        data = doctor("--settings", path, code=1)
        expect(data["status"] == "fail", data)
    for group in (None, {"matcher": [], "hooks": [{}]}, {"hooks": {}}, {"hooks": [None]},
                  {"hooks": [{"type": "command", "command": " "}]},
                  {"hooks": [{"type": "command", "command": "python3 '"}]}):
        doctor("--settings", settings_file({"hooks": {"Stop": [group]}}), code=1)
    for bad in (True, 0, -1, "5", None):
        config = settings_for(f"python3 {HOOKS}/needs_me_surface.py")
        config["hooks"]["Stop"][0]["hooks"][0]["timeout"] = bad
        doctor("--settings", settings_file(config), code=1)


@case
def doctor_env_checks():
    config = settings_for(f"python3 {HOOKS}/needs_me_surface.py")
    config["env"] = {"SESSION_HOOKS_LANG": "other", "NEEDS_ME_PATH": ""}
    data = doctor("--settings", settings_file(config), code=1)
    expect({"settings.language", "settings.checklist"} <= {c["id"] for c in data["checks"]}, data)


@case
def doctor_missing_and_invalid_scripts():
    missing = settings_file(settings_for(f"python3 {TMP}/missing.py"))
    doctor("--settings", missing, code=1)
    path = custom_hook("bad.py", "if :")
    data = doctor("--settings", path, "--simulate", code=1)
    expect(not data["simulations"] and "Syntax error" in str(data), data)
    direct = Path(TMP) / "direct.py"
    direct.write_text("#!/usr/bin/env python3\npass\n", encoding="utf-8")
    direct.chmod(0o644)
    doctor("--settings", settings_file(settings_for(str(direct))), code=1)
    direct.chmod(0o755)
    doctor("--settings", settings_file(settings_for(str(direct))), "--strict")


@case
def doctor_relative_and_missing_event_strict():
    config = settings_for("python3 hooks/needs_me_surface.py")
    del config["hooks"]["Stop"]
    path = settings_file(config)
    data = doctor("--settings", path)
    expect(data["status"] == "warn", data)
    warnings = {c["id"] for c in data["checks"] if c["severity"] == "warn"}
    expect(warnings == {"settings.event", "command.relative"}, warnings)
    doctor("--settings", path, "--strict", code=1)


@case
def doctor_special_files_and_state():
    folder = Path(TMP) / "doctor-special"
    folder.mkdir()
    broken = folder / "broken.py"
    broken.symlink_to(folder / "gone")
    pipe = folder / "pipe.py"
    os.mkfifo(pipe)
    for path in (folder, broken, pipe):
        doctor("--settings", path, code=1)
        doctor("--hooks-dir", HOOKS, "--checklist", path, code=1)
    data = doctor("--hooks-dir", folder, "--simulate", code=1)
    expect(data["summary"]["fail"] == 2 and data["summary"]["warn"] == 3, data)
    state = folder / ".local/state/claude-session-hooks"
    state.parent.mkdir(parents=True)
    state.symlink_to(folder / "gone")
    doctor("--hooks-dir", HOOKS, env={"HOME": str(folder)}, code=1)


@case
def doctor_custom_hook_isolated():
    path = custom_hook("probe.py", """
import os, sys
from pathlib import Path
root = Path.cwd()
assert Path.home() == root / "home"
assert Path(os.environ["XDG_STATE_HOME"]) == root / "state"
assert Path(os.environ["NEEDS_ME_PATH"]).read_text().count("- [ ]") == 2
assert "TITLE_NUDGE_STATE_DIR" not in os.environ
assert Path(__file__).resolve().parent.parent == root
(root / "fresh").touch(exist_ok=False)
""")
    data = doctor("--settings", path, "--simulate", env={"TITLE_NUDGE_STATE_DIR": TMP})
    expect(len(data["simulations"]) == 4 and data["status"] == "ok", data)


@case
def doctor_crash_traceback_and_contract_failures():
    for name, source in (("crash.py", "raise RuntimeError()"),
                         ("trace.py", "import sys; print('Traceback (most recent call last):', file=sys.stderr)"),
                         ("archive_readiness_nudge.py", "print('invalid JSON')"),
                         ("session_title_nudge.py", "pass"), ("needs_me_surface.py", "pass")):
        data = doctor("--settings", custom_hook(name, source), "--simulate", code=1)
        expect(data["simulations"][-1]["severity"] == "fail", data)


@case
def doctor_timeout_and_latency():
    path = custom_hook("slow.py", "import time; time.sleep(0.1)")
    data = doctor("--settings", path, "--simulate", "--timeout", "0.02", code=1)
    expect(all("Timeout" in r["message"] for r in data["simulations"]), data)
    data = doctor("--settings", path, "--simulate", "--latency-budget-ms", "5")
    expect(data["status"] == "warn" and data["summary"]["warn"] == 4, data)


@case
def doctor_usage_errors():
    for option, value in (("--timeout", "0"), ("--timeout", "-2"), ("--timeout", "nan"), ("--timeout", "inf"),
                          ("--latency-budget-ms", "0"), ("--latency-budget-ms", "1.5"),
                          ("--format", "invalid"), ("--format", "markdown")):
        doctor(option, value, code=2)


@case
def doctor_bounded_files_and_binary_header():
    path = settings_file(settings_for("python3 hooks/needs_me_surface.py"))
    with path.open("ab") as stream:
        stream.write(b" " * (1024 * 1024))
    data = doctor("--settings", path, code=1)
    expect("1 MiB" in data["checks"][0]["message"], data)
    path = custom_hook("large.py", "#" * (1024 * 1024 + 1))
    data = doctor("--settings", path, "--simulate", code=1)
    expect("1 MiB" in str(data) and not data["simulations"], data)
    binary = Path(TMP) / "binary"
    with binary.open("wb") as stream:
        stream.truncate(8 * 1024 * 1024)
    binary.chmod(0o700)
    data = doctor("--settings", settings_file(settings_for(str(binary))), "--simulate")
    expect(not data["simulations"], data)


@case
def doctor_output_limits():
    for stream in ("stdout", "stderr"):
        path = custom_hook("large_output.py", f"import sys; sys.{stream}.write('x' * 262145)")
        data = doctor("--settings", path, "--simulate", code=1)
        expect(all(stream in r["message"] and "256 KiB" in r["message"]
                   for r in data["simulations"]), data)
    path = custom_hook("exact.py", "import sys; sys.stderr.write('x' * 262144); print('y' * 262143)")
    doctor("--settings", path, "--simulate", "--strict")


@case
def doctor_kills_descendants():
    import fcntl

    lock = Path(TMP) / "descendant.lock"
    for action in ("pass", "print('x' * 262145)"):
        path = custom_hook("descendant.py", f"""
import fcntl, os, signal, time
if os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open({str(lock)!r}, 'a') as stream:
        fcntl.flock(stream, fcntl.LOCK_SH)
        {action}
        time.sleep(6)
""")
        data = doctor("--settings", path, "--simulate", "--timeout", "0.3", code=1)
        message = "Timeout" if action == "pass" else "output limit"
        expect(all(message in r["message"] for r in data["simulations"]), data)
        with lock.open() as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


@case
def doctor_env_wrappers_and_python_flags():
    for command in ("env FOO=bar python3 missing.py", "/usr/bin/env -u FOO python3 missing.py",
                    "env -S 'python3 missing.py'", "env FOO=bar"):
        data = doctor("--settings", settings_file(settings_for(command)), "--simulate", code=1)
        expect(not data["simulations"], data)
    command = f"/usr/bin/env -u FOO BAR=baz python3 -Bu -sE -- {HOOKS}/session_title_nudge.py"
    data = doctor("--settings", settings_file(settings_for(command)), "--strict", "--simulate")
    expect(len(data["simulations"]) == 4, data)


@case
def doctor_compile_before_simulating():
    for source in ("return 1", "break"):
        path = custom_hook("invalid.py", source)
        data = doctor("--settings", path, "--simulate", code=1)
        expect("Syntax error" in str(data) and not data["simulations"], data)


@case
def doctor_direct_shebang_and_invocation():
    path = Path(TMP) / "shebang.py"
    settings = settings_file(settings_for(str(path)))
    for header in ("", "#!/missing/interpreter", "#!/usr/bin/env missing-synthetic-interpreter"):
        path.write_text(header + "\npass\n")
        path.chmod(0o700)
        data = doctor("--settings", settings, "--simulate", code=1)
        expect("shebang" in str(data) and not data["simulations"], data)
    path.write_text("#!/bin/false\npass\n")
    config = settings_for(str(path))
    config["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": f"python3 {path}"}]}]
    data = doctor("--settings", settings_file(config), "--simulate", code=1)
    expect(data["summary"]["fail"] == 4 and len(data["simulations"]) == 8, data)


@case
def doctor_env_types_and_relative_checklist():
    config = settings_for(f"python3 {HOOKS}/needs_me_surface.py")
    config["env"] = {"BOOL": True, "INT": 1, "LIST": [], "DICT": {}, "NEEDS_ME_PATH": "relative.md"}
    data = doctor("--settings", settings_file(config), code=1)
    expect({c["target"] for c in data["checks"] if c["severity"] == "fail"} ==
           {"BOOL", "INT", "LIST", "DICT"}, data)
    expect(data["summary"]["warn"] == 1 and data["config"]["checklist"] == str(LAB / "relative.md"), data)


@case
def doctor_normalizes_language():
    config = settings_for(f"python3 {HOOKS}/needs_me_surface.py")
    config["env"] = {"SESSION_HOOKS_LANG": " ZH "}
    doctor("--settings", settings_file(config), "--strict")


@case
def doctor_safe_reports():
    bad = "bad\n# [link](url)|<tag>*\x1b\ud800"
    path = settings_file({"hooks": {bad: []}})
    for fmt in ("text", "markdown"):
        report = doctor("--settings", path, "--format", fmt, code=1, output=fmt)
        expect("bad\n" not in report and "\x1b" not in report and "ud800" in report, report)
        if fmt == "markdown":
            expect(r"\# \[link\]\(url\)\|\<tag\>\*" in report, report)


@case
def doctor_strict_context_output():
    for name, text in (("needs_me_surface.py", "candidate coverage Synthetic item"),
                       ("session_title_nudge.py", "Session title check")):
        wrong = {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": text}}
        for output in (text, json.dumps(wrong), json.dumps({"hookSpecificOutput": []})):
            path = custom_hook(name, f"print({output!r})")
            data = doctor("--settings", path, "--simulate", code=1)
            expect(data["simulations"][-1]["severity"] == "fail", data)


@case
def doctor_strict_utf8():
    for fd in (1, 2):
        path = custom_hook("needs_me_surface.py", f"import os; os.write({fd}, bytes([255]))")
        data = doctor("--settings", path, "--simulate", code=1)
        expect(all("UTF-8" in r["message"] for r in data["simulations"]), data)


@case
def doctor_strict_archive_output():
    path = custom_hook("archive_readiness_nudge.py", """
import sys
data = sys.stdin.read()
if "Archive check" in data:
    print("[]")
elif "last_assistant_message" in data:
    print('{"decision":"block","reason":" "}')
else:
    print('{"decision":"block","reason":"unexpected"}')
""")
    data = doctor("--settings", path, "--simulate", code=1)
    expect(data["summary"]["fail"] == 5, data)


# ---------- inspect_state (synthetic files and timestamps only) ----------

def inspect_state(home, *args, env=None, code=0, usage=False):
    command = [sys.executable, str(LAB / "scripts/inspect_state.py"), *map(str, args)]
    proc = subprocess.run(command, cwd=LAB, env={"HOME": str(home), "PYTHONUTF8": "1", **(env or {})},
                          capture_output=True, text=True, timeout=5)
    expect(proc.returncode == code, (args, proc.returncode, proc.stdout, proc.stderr))
    if usage:
        expect("usage:" in proc.stderr and "Traceback" not in proc.stderr, proc.stderr)
        return
    expect(not proc.stderr, proc.stderr)
    return proc.stdout


def inspected(home, *args, **kwargs):
    return json.loads(inspect_state(home, "--json", *args, **kwargs))


@case
def inspect_matches_real_hook():
    home = Path(TMP) / "inspect-parity"
    home.mkdir()
    source = home / "list"
    env = needs_env(source, "inspect-parity/seen")
    for spec in ("来源：|Source:", "Origin:|经由"):
        first, second = spec.split("|")
        source.write_text(f"- [ ] Synthetic A   {first} old\n- [ ] 合成 B\n- [ ] Synthetic A {second} new\n"
                          "- [x] Synthetic C\n- [X] Synthetic D\n  - [ ] Ignored\n* [ ] Ignored", encoding="utf-8-sig")
        env["NEEDS_ME_SOURCE_MARKERS"] = spec
        event = {"session_id": "synthetic", "hook_event_name": "SessionStart"}
        context = ctx_of(run("needs_me_surface.py", event, env))
        data = inspected(home, env=env)
        check = data["checklist"]
        expect((check["raw_unchecked_count"], check["open_count"], check["completed_count"]) == (3, 2, 2), check)
        items = check["items"]
        expect(context.splitlines()[1:3] == [f"- [{i['fingerprint']}] {i['description']}" for i in items], context)
        expect(check["source_counts"] == {"new": 1}, check)
        expect(items[0]["source"] == "new" and items[0]["duplicate"], items)
        expect(data["findings"] == [dict(id="duplicate_fingerprint", lines=[1, 3],
                                         fingerprint=items[0]["fingerprint"])], data)
        expect(data["needs_me_seen"]["sessions"][0]["unseen_open_count"] == 0, data)
        other = inspected(home, "--checklist", source, "--source-markers", spec)
        expect(other["checklist"] == check, other)


@case
def inspect_missing_and_empty():
    home = Path(TMP) / "inspect-default"
    home.mkdir()
    data = inspected(home, "--strict", code=2)
    check = data["checklist"]
    expect(check["status"] == "UNKNOWN" and check["reason"] == "missing" and check["open_count"] is None, data)
    for key in ("needs_me_seen", "title_nudge"):
        expect(data[key]["status"] == "missing" and not data[key]["sessions"], data)
    for fmt in ("text", "markdown"):
        output = inspect_state(home, "--format", fmt)
        expect("open_count=UNKNOWN" in output, output)
    expect(not list(home.iterdir()), home)
    (home / ".claude").mkdir()
    (home / ".claude/needs-me.md").write_bytes(b" " * 262144)
    expect(inspected(home, "--strict")["checklist"]["open_count"] == 0, home)
    expect(not (home / ".local").exists(), "created state directories")


@case
def inspect_unavailable_sources():
    home = Path(TMP) / "inspect-unknown"
    home.mkdir()
    (home / "link").symlink_to(EXAMPLE)
    (home / "bad").write_bytes(b"\xff")
    (home / "large").write_bytes(b" " * 262145)
    (home / "denied").touch(mode=0)
    denied = inspected(home, "--checklist", home / "denied")["checklist"]
    expect(denied["status"] == ("OK" if os.access(home / "denied", os.R_OK) else "UNKNOWN"), denied)
    os.mkfifo(home / "pipe")
    for name, reason in (("link", "symlink_rejected"), ("bad", "invalid_utf8"), ("large", "too_large"),
                         ("pipe", "not_regular_file"), (".", "not_regular_file")):
        check = inspected(home, "--checklist", home / name)["checklist"]
        expect(check["status"] == "UNKNOWN" and check["reason"] == reason and check["open_count"] is None, check)


@case
def inspect_item_limits():
    home = Path(TMP) / "inspect-limits"
    home.mkdir()
    source = home / "list"
    source.write_text("- [ ]  \t\n- [ ] " + "a" * 400 + "\n- [ ] " + "b" * 401 + "\n- [ ] " + "a" * 400)
    args = ("--checklist", source, "--max-emit", "1", "--strict")
    data = inspected(home, *args, code=2)
    check = data["checklist"]
    expect(check["raw_unchecked_count"] == 4 and check["open_count"] == 2, check)
    expect(check["returned_first_pass"] == check["remaining_overflow_count"] == 1, check)
    expect([i["truncated"] for i in check["items"]] == [False, True], check)
    expect({f["id"] for f in data["findings"]} ==
           {"empty_unchecked", "truncated_item", "duplicate_fingerprint", "overflow"}, data)
    text = inspect_state(home, *args, "--include-items", code=2)
    expect("[duplicate]" in text and "[truncated]" in text and "b" * 401 not in text, text)


@case
def inspect_emit_settings():
    home = Path(TMP) / "inspect-settings"
    env = {"NEEDS_ME_PATH": str(EXAMPLE), "NEEDS_ME_MAX_EMIT": "bad"}
    for args, limit in (((), 40), (("--max-emit", "nan"), 40), (("--max-emit", "-2"), 1)):
        data = inspected(home, *args, "--strict", env=env, code=2)
        expect(data["checklist"]["max_emit"] == limit and data["findings"][0]["id"] == "invalid_max_emit", data)
    inspected(home, "--max-emit", "5", "--strict", env=env)
    env["NEEDS_ME_MAX_EMIT"] = "2"
    expect(inspected(home, "--strict", env=env, code=2)["checklist"]["remaining_overflow_count"] == 1, env)


@case
def inspect_coverage_session_filter_and_read_only():
    home = Path(TMP) / "inspect-state"
    seen, title = home / "seen", home / "title"
    seen.mkdir(parents=True)
    title.mkdir()
    source = home / "list"
    source.write_bytes(EXAMPLE.read_bytes())
    fp = inspected(home, "--checklist", source)["checklist"]["items"][0]["fingerprint"]
    cursor = seen / "synthetic1.json"
    cursor.write_text(json.dumps(dict(version=2, injected_fingerprints=[fp, "0" * 16])))
    target = title / "target"
    target.write_text('{"prompts": 3, "last_nudge": 1.5}')
    (title / "synthetic.1.json").symlink_to(target)
    for folder in (seen, title):
        (folder / "other.json").write_text("{}")
    os.utime(cursor, (0, 0))
    os.utime(target, (1, 1))

    def snapshot():
        return {p: p.lstat().st_mtime_ns for p in home.rglob("*")}

    before = snapshot()
    args = ("--seen-dir", seen, "--title-dir", title, "--session", "synthetic.1", "--now", "604801")
    data = inspected(home, *args, "--checklist", source)
    session, = data["needs_me_seen"]["sessions"]
    expect(session["valid"] and session["stale"] and session["total_recorded_fingerprints"] == 2, session)
    expect((session["seen_open_count"], session["unseen_open_count"], session["orphan_fingerprint_count"])
           == (1, 2, 1), session)
    nudge, = data["title_nudge"]["sessions"]
    expect(nudge["valid"] and not nudge["stale"] and nudge["prompts"] == 3 and nudge["last_nudge"] == 1.5, nudge)
    data = inspected(home, *args, "--stale-days", "0.5")
    session, = data["needs_me_seen"]["sessions"]
    expect(session["total_recorded_fingerprints"] == 2 and session["seen_open_count"] is None
           and session["unseen_open_count"] is None and session["orphan_fingerprint_count"] is None, session)
    expect(data["title_nudge"]["sessions"][0]["stale"], data)
    expect(before == snapshot(), "inspection changed state")


@case
def inspect_large_cursor():
    home = Path(TMP) / "inspect-large"
    home.mkdir()
    cursor = home / "synthetic.json"
    raw = json.dumps(dict(version=2, injected_fingerprints=[f"{i:016x}" for i in range(13106)])).encode()
    expect(len(raw) > 262144, len(raw))
    for content in (raw, raw.ljust(1048576)):
        cursor.write_bytes(content)
        data = inspected(home, "--checklist", EXAMPLE, "--seen-dir", home, "--strict")
        entry, = data["needs_me_seen"]["sessions"]
        expect(entry["valid"] and entry["total_recorded_fingerprints"] == 13106, entry)


@case
def inspect_marker_and_emit_normalization():
    home = Path(TMP) / "inspect-markers"
    home.mkdir()
    source = home / "list"
    source.write_text("- [ ] Synthetic Source: one\n- [ ] Synthetic Source: two")
    for spec, count in (("", 1), ("  Source:  ", 1), ("|", 2), ("   ", 2)):
        env = {"NEEDS_ME_SOURCE_MARKERS": spec, "NEEDS_ME_MAX_EMIT": "\x1c2\x1c"}
        data = inspected(home, "--checklist", source, env=env)
        check = data["checklist"]
        expect(check["max_emit"] == 2 and check["open_count"] == count, data)
        expect(all(f["id"] == "duplicate_fingerprint" for f in data["findings"]), data)
        env["NEEDS_ME_SOURCE_MARKERS"] = "|" if count == 1 else "Source:"
        other = inspected(home, "--checklist", source, "--source-markers", spec, env=env)
        expect(other == data, other)


@case
def inspect_scan_limit():
    home = Path(TMP) / "inspect-scan"
    home.mkdir()
    args = ("--checklist", EXAMPLE, "--title-dir", home, "--strict")
    target = home / "target"
    target.write_text('{"prompts":1,"last_nudge":0,"extra":true}')
    for i in reversed(range(1000)):
        (home / f"synthetic{i}.json").symlink_to(target)
    group = inspected(home, *args)["title_nudge"]
    expect(len(group["sessions"]) == 1000 and not group["truncated"], group["status"])
    (home / "extra.json").symlink_to(target)
    data = inspected(home, *args, code=2)
    group = data["title_nudge"]
    ids = [s["session_id"] for s in group["sessions"]]
    expect(group["truncated"] and len(ids) == 1000 and ids == sorted(ids), len(ids))
    expect(data["findings"] == [dict(id="scan_truncated", directory="title-nudge", limit=1000)], data["findings"])


@case
def inspect_direct_session_lookup():
    home = Path(TMP) / "inspect-direct"
    seen, title = home / "seen", home / "title"
    seen.mkdir(parents=True)
    title.mkdir()
    for name in ("foo", "unknown", "x" * 80):
        (seen / f"{name}.json").write_text('{"version":2,"injected_fingerprints":[]}')
    for name in (".foo", "foo", "!!!", "x" * 81):
        (title / f"{name}.json").write_text('{"prompts":1,"last_nudge":0}')
    guard = """
import runpy, sys
sys.argv.pop(0)
def guard(event, args):
    if event in ("os.listdir", "os.scandir") and str(args[0]) in sys.argv:
        raise AssertionError(event)
sys.addaudithook(guard)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    for raw, cursors, titles in ((".foo", ["foo"], []), ("../foo", ["foo"], []),
                                 (" !!! ", ["unknown"], ["!!!"]), ("absent", [], []),
                                 ("x" * 81, ["x" * 80], ["x" * 81])):
        command = [sys.executable, "-c", guard, "scripts/inspect_state.py", "--strict", "--json",
                   "--checklist", str(EXAMPLE), "--seen-dir", str(seen), "--title-dir", str(title), "--session", raw]
        proc = subprocess.run(command, cwd=LAB, env={"HOME": str(home)}, capture_output=True, timeout=5)
        expect(proc.returncode == 0 and not proc.stderr, proc.stderr)
        data = json.loads(proc.stdout)
        for key, expected in (("needs_me_seen", cursors), ("title_nudge", titles)):
            expect([s["session_id"] for s in data[key]["sessions"]] == expected, data)


@case
def inspect_source_privacy_and_encoding():
    home = Path(TMP) / "inspect-private"
    home.mkdir()
    source = home / "合成"
    label = "SyntheticPrivate`|\x1b\u202e" + "z" * 20000
    source.write_text("- [ ] 合成 Source: " + label, encoding="utf-8")
    args = ("--checklist", source)
    env = {"PYTHONIOENCODING": "ascii"}
    check = inspected(home, *args, env=env)["checklist"]
    expect(check["source_counts"] == {label: 1} and check["items"][0]["source"] == label, "JSON lost label")
    for fmt in ("text", "markdown"):
        summary = inspect_state(home, *args, "--format", fmt)
        expect("SyntheticPrivate" not in summary and "source=" not in summary, summary)
        for encoding in (None, env):
            text = inspect_state(home, *args, "--format", fmt, "--include-items", env=encoding)
            expect(r"SyntheticPrivate\`\|" in text and "z" * 401 not in text, text)
            expect("\x1b" not in text and "\u202e" not in text, text)
            if encoding:
                expect(text.isascii(), text)


@case
def inspect_closed_pipe():
    for fmt in ("text", "markdown", "json"):
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "wb") as pipe:
            command = [sys.executable, "scripts/inspect_state.py", "--format", fmt, "--checklist", str(EXAMPLE)]
            proc = subprocess.run(command, cwd=LAB, env={"HOME": TMP}, stdout=pipe,
                                  stderr=subprocess.PIPE, timeout=5)
        expect(proc.returncode == 0 and not proc.stderr, (fmt, proc.returncode, proc.stderr))


@case
def inspect_bad_state_files():
    home = Path(TMP) / "inspect-invalid"
    seen, title = home / "seen", home / "title"
    seen.mkdir(parents=True)
    title.mkdir()
    common = dict(pipe="not_regular_file", linked="not_regular_file", directory="not_regular_file",
                  large="too_large", broken="invalid_json", deep="invalid_json", dangling="broken_symlink",
                  encoding="invalid_utf8", constant="invalid_json", parent="not_a_directory")
    for folder in (seen, title):
        os.mkfifo(folder / "pipe.json")
        (folder / "linked.json").symlink_to(folder / "pipe.json")
        (folder / "directory.json").mkdir()
        (folder / "large.json").write_bytes(b" " * 1048577)
        (folder / "broken.json").write_text("{")
        (folder / "deep.json").write_text("[" * 2000 + "]" * 2000)
        (folder / "dangling.json").symlink_to(folder / "absent")
        (folder / "encoding.json").write_bytes(b"\xff")
        (folder / "parent.json").symlink_to(EXAMPLE / "child")
        (folder / "constant.json").write_text(
            '{"version":2,"injected_fingerprints":[],"prompts":1,"last_nudge":0,"extra":NaN}')
    expected_seen = dict(common, old="wrong_version")
    (seen / "old.json").write_text('{"version":1,"injected_fingerprints":[]}')
    for i, bad in enumerate((None, "abc", [True], ["A" * 16], ["0" * 15])):
        (seen / f"bad{i}.json").write_text(json.dumps(dict(version=2, injected_fingerprints=bad)))
        expected_seen[f"bad{i}"] = "invalid_fingerprints"
    expected_title = dict(common, overflow="invalid_last_nudge")
    (title / "overflow.json").write_text('{"prompts":1,"last_nudge":1e999}')
    for reason, cases in (
        ("invalid_prompts", [{}, {"last_nudge": 0}] + [dict(prompts=p, last_nudge=0) for p in (False, -1, 1.5, "2")]),
        ("invalid_last_nudge", [{"prompts": 1}] + [dict(prompts=1, last_nudge=t)
                                                   for t in (True, -1, None, "1", 10**310)]),
        ("invalid_json", [dict(prompts=1, last_nudge=t) for t in (float("inf"), float("-inf"), float("nan"))]),
    ):
        for i, value in enumerate(cases):
            name = f"{reason}{i}"
            (title / f"{name}.json").write_text(json.dumps(value))
            expected_title[name] = reason
    env = {"NEEDS_ME_SEEN_DIR": str(seen), "TITLE_NUDGE_STATE_DIR": str(title), "NEEDS_ME_PATH": str(EXAMPLE)}
    data = inspected(home, "--strict", env=env, code=2)
    for key, expected in (("needs_me_seen", expected_seen), ("title_nudge", expected_title)):
        reasons = {s["session_id"]: s.get("reason") for s in data[key]["sessions"] if not s["valid"]}
        expect(reasons == expected, reasons)
        findings = {f["session_id"]: f["id"] for f in data["findings"] if f["directory"] == key.replace("_", "-")}
        expect(findings == expected, findings)
    filtered = inspected(home, "--session", "dangling", "--strict", env=env, code=2)
    expect([f["id"] for f in filtered["findings"]] == ["broken_symlink"] * 2, filtered)


@case
def inspect_bad_directories():
    home = Path(TMP) / "inspect-directories"
    home.mkdir(mode=0o700)
    (home / "blocked").mkdir(mode=0)
    data = inspected(home, "--checklist", EXAMPLE, "--seen-dir", EXAMPLE, "--title-dir", home / "blocked",
                     "--strict", code=2)
    blocked = "ok" if os.access(home / "blocked", os.R_OK) else "unreadable"
    expect(data["needs_me_seen"]["status"] == "not_a_directory" and data["title_nudge"]["status"] == blocked, data)
    (home / "link").symlink_to(home / "absent")
    data = inspected(home, "--checklist", EXAMPLE, "--seen-dir", home / "link", "--strict", code=2)
    expect(data["needs_me_seen"]["status"] == "broken_directory_symlink", data)
    expect(data["findings"] == [dict(id="broken_directory_symlink", directory="needs-me-seen")], data)
    check = inspected(home, "--checklist", EXAMPLE / "child")["checklist"]
    expect(check["reason"] == "not_a_directory", check)


@case
def inspect_safe_formats():
    home = Path(TMP) / "inspect-output"
    home.mkdir()
    source = home / "source"
    source.write_text("- [ ] Synthetic \x1b[31m\u202e# [link](url)|<tag>*", encoding="utf-8")
    (home / "bad\n# heading.json").write_text("{}")
    args = ("--checklist", source, "--seen-dir", home)
    data = inspected(home, *args)
    expect(json.loads(inspect_state(home, *args, "--format", "json")) == data, data)
    expect("Synthetic" not in inspect_state(home, *args), "text exposed items by default")
    for fmt in ("text", "markdown"):
        text = inspect_state(home, *args, "--format", fmt, "--include-items")
        expect(data["checklist"]["items"][0]["fingerprint"] in text, text)
        expect("\x1b" not in text and "\u202e" not in text and "bad\n" not in text, text)
        if fmt == "markdown":
            expect("## Checklist" in text and r"\# \[link\]\(url\)\|\<tag\>\*" in text, text)


@case
def inspect_usage_errors():
    for args in (("--now", "-1"), ("--now", "nan"), ("--now", "inf"), ("--stale-days", "0"),
                 ("--stale-days", "-1"), ("--stale-days", "nan"), ("--stale-days", "inf"),
                 ("--format", "bad"), ("--format", "text", "--json"), ("--session", " "), ("--checklist", "")):
        inspect_state(TMP, *args, code=2, usage=True)


# ---------- configure.py ----------

def configure(home, *args, code=0, output="json"):
    command = [sys.executable, str(LAB / "scripts/configure.py"), *map(str, args)]
    if output == "json":
        command.append("--json")
    proc = subprocess.run(command, env={"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath)},
                          cwd=LAB, capture_output=True, text=True, timeout=10)
    expect(proc.returncode == code, (args, proc.returncode, proc.stdout, proc.stderr))
    if code == 2:
        expect(proc.stderr and "Traceback" not in proc.stderr and not proc.stdout, proc)
        return
    expect(not proc.stderr, proc.stderr)
    return json.loads(proc.stdout) if output == "json" else proc.stdout


@case
def configure_fresh_and_doctor():
    home = Path(TMP).resolve() / "configure-fresh"
    path = home / ".claude/settings.json"
    example = json.loads((LAB / "examples/settings.example.json").read_bytes())
    preview = configure(home)
    expect(preview["merged_settings"] == example and len(preview["changes"]["added"]) == 4, preview)
    expect(preview["changed"] and not preview["applied"] and not preview["settings_existed"], preview)
    expect(configure(home, "--check", code=1) == preview, preview)
    expect(not configure(home, "--remove", "--apply")["changed"] and not home.exists(), home)
    result = configure(home, "--apply")
    expect(result["applied"] and result["backup_path"] is None and json.loads(path.read_bytes()) == example, result)
    inode = path.stat().st_ino
    for action in ("--check", "--apply"):
        data = configure(home, action)
        expect(not data["changed"] and not data["diff"] and len(data["changes"]["already_present"]) == 4, data)
    expect(path.stat().st_ino == inode and list(path.parent.iterdir()) == [path], path)
    (path.parent / "hooks").symlink_to(HOOKS)
    (path.parent / "needs-me.md").write_bytes(EXAMPLE.read_bytes())
    audit = doctor("--strict", env={"HOME": str(home)})
    expect(audit["status"] == "ok" and audit["summary"]["fail"] == audit["summary"]["warn"] == 0, audit)
    removed = configure(home, "--remove", "--remove-env", "--apply")
    expect(json.loads(path.read_bytes()) == {} and len(removed["changes"]["removed"]) == 4, removed)
    expect(not configure(home, "--remove", "--remove-env", "--check")["changed"], removed)


@case
def configure_preserves_other_settings():
    home = Path(TMP).resolve() / "configure-rich"
    home.mkdir()
    path = home / "custom.json"
    config = settings_for("python3 other.py needs_me_surface.py")
    config.update(model="synthetic", permissions={"allow": ["Read"]}, custom=[1, None],
                  env={"OTHER": "保留", "SESSION_HOOKS_LANG": "zh", "NEEDS_ME_PATH": "~/custom.md"})
    events = config["hooks"]
    events["SessionStart"] = [{"matcher": "startup", "hooks": [{"type": "command", "command": "other"}]}]
    events["Stop"] = [{"hooks": [{"type": "command", "command": "broken '"}]}]
    events["Notification"] = [{"hooks": [{"type": "prompt", "prompt": "synthetic"}]}]
    raw = json.dumps(config, ensure_ascii=False).encode("utf-8-sig")
    path.write_bytes(raw)
    path.chmod(0o640)
    inode = path.stat().st_ino
    args = ("--settings", path)
    plan = configure(home, *args)
    expect(path.read_bytes() == raw and list(home.iterdir()) == [path], plan)
    result = configure(home, *args, "--apply")
    backup = Path(result["backup_path"])
    expect(backup.read_bytes() == raw and backup.name.startswith("custom.json.bak."), backup)
    expect(path.stat().st_ino != inode and path.stat().st_mode & 0o777 == 0o640, path)
    merged = json.loads(path.read_bytes())
    expect(merged == plan["merged_settings"] and result["preserved_other_hooks"] == 4, result)
    expect(merged["env"] == config["env"] and merged["hooks"]["SessionStart"][0] == events["SessionStart"][0], merged)
    expect(len(merged["hooks"]["UserPromptSubmit"][0]["hooks"]) == 3, merged)
    configure(home, *args, "--remove", "--apply", "--no-backup")
    expect(json.loads(path.read_bytes()) == config and len(list(home.iterdir())) == 2, path)


@case
def configure_select_update_and_remove():
    home = Path(TMP).resolve() / "configure-selection"
    path = home / ".claude/settings.json"
    configure(home, "--hooks", "needs-me,archive", "--apply")
    initial = json.loads(path.read_bytes())
    entries = initial["hooks"]["UserPromptSubmit"][0]["hooks"]
    expect(len(entries) == 1, entries)
    entries[0].update(command="/opt/python3.9 ~/.claude/hooks/needs_me_surface.py", timeout=2, extra=True)
    initial["hooks"]["UserPromptSubmit"].append({"hooks": [{"type": "command", "command": "~/.claude/hooks/needs_me_surface.py"}]})
    path.write_text(json.dumps(initial))
    folder = home / "hooks with ' and $"
    args = ("--hooks", "needs_me_surface.py,archive", "--lang", "zh", "--hooks-dir", folder,
            "--checklist", EXAMPLE, "--python-bin", "python3 -I")
    result = configure(home, *args, "--apply")
    data = result["merged_settings"]
    expect(len(result["changes"]["updated"]) == 3 and result["warnings"], result)
    expect(len(data["hooks"]["UserPromptSubmit"]) == 1, data)
    entry = data["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    expect(entry["extra"] and entry["timeout"] == 10, entry)
    expect(shlex.split(entry["command"]) == ["python3", "-I", str(folder / "needs_me_surface.py")], entry)
    expect(data["env"] == {"SESSION_HOOKS_LANG": "zh", "NEEDS_ME_PATH": str(EXAMPLE)}, data)
    configure(home, *args, "--check")
    result = configure(home, "--hooks-dir", folder, "--hooks", "needs-me", "--remove", "--remove-env", "--apply")
    data = result["merged_settings"]
    expect(data["env"] == {"SESSION_HOOKS_LANG": "zh"} and list(data["hooks"]) == ["Stop"], data)
    expect(configure(home, "--hooks-dir", folder, "--remove", "--remove-env")["merged_settings"] == {}, data)


@case
def configure_atomic_failure_and_backup_collision():
    home = Path(TMP).resolve() / "configure-atomic"
    home.mkdir()
    path = home / "settings.json"
    path.write_bytes(b"{}")
    with patch.object(sys, "path", [str(LAB / "scripts"), *sys.path]):
        module = runpy.run_path(str(LAB / "scripts/configure.py"))
    with module["parent_directory"](home, True, False) as directory:
        original = module["snapshot"](path.name, directory)
        replace = module["replace_settings"]
        with patch.object(os, "replace", side_effect=OSError("synthetic failure")):
            try:
                replace(directory, path, original, b"{}", b"{ }", False)
            except OSError as exc:
                expect(str(exc) == "synthetic failure", exc)
            else:
                raise AssertionError("expected replacement failure")
        expect(path.read_bytes() == b"{}" and list(home.iterdir()) == [path], path)
        render_failure = Mock(side_effect=ValueError("synthetic render failure"))
        try:
            replace(directory, path, original, b"{}", b"{ }", False, render_failure)
        except ValueError as exc:
            expect(str(exc) == "synthetic render failure", exc)
        else:
            raise AssertionError("expected rendering failure")
        expect(path.read_bytes() == b"{}" and list(home.iterdir()) == [path], path)
        with patch.dict(replace.__globals__, datetime=Mock()) as namespace:
            namespace["datetime"].now.return_value.strftime.return_value = ".bak.synthetic"
            occupied = home / "settings.json.bak.synthetic"
            occupied.write_bytes(b"existing")
            backup = replace(directory, path, original, b"{}", b"{ }", True)
            expect(backup == str(occupied) + ".1" and Path(backup).read_bytes() == b"{}", backup)
            expect(occupied.read_bytes() == b"existing" and path.read_bytes() == b"{ }", occupied)


@case
def configure_reports_and_usage():
    home = Path(TMP) / "configure-reports"
    report = configure(home)
    expect(json.loads(configure(home, "--format", "json", output=None)) == report, report)
    merged = configure(home, "--format", "merged-json", output=None)
    expect(merged == json.dumps(report["merged_settings"], indent=2) + "\n", merged)
    for fmt in ("text", "markdown"):
        text = configure(home, "--format", fmt, output=None)
        expect(report["diff"] in text and "added: 4" in text and ("```diff" in text) == (fmt == "markdown"), text)
    for args in (("--apply", "--check"), ("--format", "text"), ("--remove-env",), ("--no-backup",),
                 ("--hooks", "missing"), ("--format", "merged-json"), ("--format", "markdown"), ("--hooks", "title,missing"), ("--hooks", ""), ("--python-bin", " "),
                 ("--python-bin", "python\ncmd"), ("--python-bin", "python\x1b"), ("--app",)):
        configure(home, *args, code=2)
    expect(not home.exists(), home)


@case
def configure_rejects_unsafe_input():
    home = Path(TMP).resolve() / "configure-invalid"
    home.mkdir()
    path = home / "settings.json"
    for raw in (b"{", b"null", b"[]", b'{"env":[]}', b'{"hooks":null}', b'{"hooks":{"Stop":[{}]}}',
                b'{"x":1,"x":2}', b'{"x":NaN}', b"\xff", b"{}" + b" " * (1024 * 1024 - 1)):
        path.write_bytes(raw)
        configure(home, "--settings", path, "--apply", code=2)
        expect(path.read_bytes() == raw and list(home.iterdir()) == [path], path)
    path.write_bytes(b"{}")
    link = home / "link"
    link.symlink_to(path)
    parent = home / "parent"
    parent.symlink_to(home)
    fifo = home / "fifo"
    os.mkfifo(fifo)
    for target in (link, home, fifo):
        configure(home, "--settings", target, code=2)
        configure(home, "--settings", target, "--apply", code=2)
    configure(home, "--settings", parent / "nested/settings.json", "--apply", code=2)
    expect(path.read_bytes() == b"{}" and not (home / "nested").exists(), path)


@case
def configure_preserves_ambiguous_commands():
    home = Path(TMP).resolve() / "configure-ambiguous"
    home.mkdir()
    path = home / "settings.json"
    base = "python3 ~/.claude/hooks/session_title_nudge.py"
    commands = ["python3 /opt/unrelated/session_title_nudge.py", "session_title_nudge.py",
                "python3 '~/.claude/hooks/session_title_nudge.py'", "python3 other.py session_title_nudge.py"]
    commands += [base + tail for tail in (" --verbose", " --verbose; echo done", ";true", "|cat",
                                         "&&true", ">out", " 2>&1", "<in", " # note", "\ntrue", " &")]
    commands += ["(" + base + ")", "echo test; " + base, base + " $(true)"]
    entries = [dict(type="command", command=cmd) for cmd in commands]
    entries.append(dict(type="prompt", prompt="Synthetic example"))
    config = {"env": {"SESSION_HOOKS_LANG": "en"},
              "hooks": {"UserPromptSubmit": [{"hooks": entries}]}}
    path.write_text(json.dumps(config))
    args = ("--settings", path, "--hooks", "session_title_nudge.py", "--apply")
    report = configure(home, *args)
    merged = report["merged_settings"]["hooks"]["UserPromptSubmit"][0]["hooks"]
    expect(merged[:-1] == entries and merged[-1]["command"] == base, merged)
    expect(len(report["warnings"]) == len(commands) and "unmanaged" in report["warnings"][0], report)
    removed = configure(home, *args, "--remove", "--remove-env")
    expect(removed["merged_settings"] == config and json.loads(path.read_bytes()) == config, removed)


@case
def configure_wrappers_and_scopes():
    home = Path(TMP).resolve() / "configure-wrappers"
    home.mkdir()
    path = home / "settings.json"
    script = "python3 -I -- ~/.claude/hooks/./needs_me_surface.py"
    entries = [dict(type="command", command=prefix + script)
               for prefix in ("env -u X ", "env --unset X env -i ", "env --ignore-environment X=Y ",
                              "env --unset=X -- env X=Y ")]
    scoped = {"matcher": "startup", "hooks": [entries[0]]}
    env = {"SESSION_HOOKS_LANG": "zh", "NEEDS_ME_PATH": "~/list"}
    config = {"env": env, "hooks": {"SessionStart": [scoped], "UserPromptSubmit": [{"hooks": entries}]}}
    path.write_text(json.dumps(config))
    args = ("--settings", path, "--hooks", "needs-me")
    report = configure(home, *args)
    changes = report["changes"]
    expect(len(changes["removed"]) == 3 and changes["updated"] == ["UserPromptSubmit/needs-me"], report)
    expect(changes["added"] == ["SessionStart/needs-me"], report)
    expect(any(all(s in w for s in ("SessionStart", "startup", "overlap")) for w in report["warnings"]), report)
    expect(report["merged_settings"]["hooks"]["SessionStart"][0] == scoped, report)
    removal = (*args, "--remove", "--remove-env")
    expect(configure(home, *removal)["merged_settings"] == {"env": env, "hooks": {"SessionStart": [scoped]}}, config)
    del config["hooks"]["SessionStart"]
    path.write_text(json.dumps(config))
    expect(configure(home, *removal)["merged_settings"] == {}, config)
    entries[0]["command"] += "; true"
    path.write_text(json.dumps(config))
    expect(configure(home, *removal)["merged_settings"]["env"] == env, config)


@case
def configure_prefixes_and_home_paths():
    home = Path(TMP).resolve() / "configure-prefix"
    binary = home / "venv/bin/python3"
    spaced = home / "with spaces/python3"
    for executable in (binary, spaced):
        executable.parent.mkdir(parents=True)
        executable.symlink_to(sys.executable)
    for prefix, expected in (("~/venv/bin/python3 -I", [str(binary), "-I"]),
                             ("/usr/bin/env /usr/bin/python3", ["/usr/bin/env", "/usr/bin/python3"]),
                             (str(spaced), [str(spaced)]), (shlex.quote(str(spaced)) + " -I", [str(spaced), "-I"])):
        args = ("--python-bin", prefix, "--hooks-dir", HOOKS, "--checklist", EXAMPLE)
        result = configure(home, *args, "--apply")
        command = result["merged_settings"]["hooks"]["Stop"][0]["hooks"][0]["command"]
        expect(shlex.split(command) == expected + [str(HOOKS / "archive_readiness_nudge.py")], command)
        configure(home, *args, "--check")
        doctor("--strict", env={"HOME": str(home)})
    for flag in ("--hooks-dir", "--checklist"):
        for value in ("$HOME", "${HOME}", "$HOME/hooks", "${HOME}/list"):
            configure(home, flag, value, code=2)
    configure(home, "--python-bin", "python3 -c", code=2)


@case
def configure_validates_before_mutation():
    home = Path(TMP).resolve() / "configure-structure"
    home.mkdir()
    path = home / "settings.json"
    entry = dict(type="command", command="python3 ~/.claude/hooks/session_title_nudge.py")
    invalid = [{"env": {key: value}} for key, value in
               (("SESSION_HOOKS_LANG", 7), ("NEEDS_ME_PATH", None), ("OTHER", False), ("NEEDS_ME_PATH", " "))]
    for group in ({"matcher": None, "hooks": [entry]}, {"matcher": 1, "hooks": [entry]}, {"hooks": []},
                  {"hooks": [42]}, {"hooks": [{}]}, {"hooks": [dict(entry, timeout=False)]},
                  {"hooks": [dict(entry, command=" ")]}):
        invalid.append({"hooks": {"UserPromptSubmit": [group]}})
    for config in invalid:
        raw = json.dumps(config).encode()
        path.write_bytes(raw)
        for mode in ("--check", "--apply"):
            configure(home, "--settings", path, "--remove", mode, code=2)
        expect(path.read_bytes() == raw and list(home.iterdir()) == [path], config)


@case
def configure_bounds_formatted_settings():
    home = Path(TMP).resolve() / "configure-limits"
    home.mkdir()
    path = home / "settings.json"
    for raw in (b'{"x":' + b'[' * 64 + b']' * 64 + b'}',
                b'{"x":[' + b'0,' * 180000 + b'0]}',
                b'{"x":"' + b'a' * (1024 * 1024 - 100) + b'"}'):
        path.write_bytes(raw)
        for mode in ((), ("--check",), ("--apply",)):
            configure(home, "--settings", path, *mode, code=2)
        expect(path.read_bytes() == raw and list(home.iterdir()) == [path], path)


@case
def configure_ascii_output():
    home = Path(TMP).resolve() / "configure-ascii"
    for fmt in ("json", "merged-json", "text", "markdown"):
        for mode in ([], ["--apply"]):
            checklist = "~/中文-" + fmt
            proc = subprocess.run([sys.executable, LAB / "scripts/configure.py", "--format", fmt,
                                   "--checklist", checklist, *mode], capture_output=True, timeout=10,
                                  env=dict(os.environ, HOME=str(home), PYTHONIOENCODING="ascii"))
            expect(proc.returncode == 0 and not proc.stderr, proc)
            if fmt.endswith("json"):
                data = json.loads(proc.stdout)
                merged = data.get("merged_settings", data)
                expect(merged["env"]["NEEDS_ME_PATH"] == checklist, data)
            else:
                expect(checklist in proc.stdout.decode(), proc)
            if mode:
                expect(json.loads((home / ".claude/settings.json").read_bytes())["env"]["NEEDS_ME_PATH"] == checklist, proc)


@case
def configure_concurrent_apply():
    import fcntl

    home = Path(TMP).resolve() / "configure-concurrent"
    home.mkdir()
    path = home / "settings.json"
    path.write_text("{}")
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        processes = [subprocess.Popen([sys.executable, LAB / "scripts/configure.py", "--settings", path,
                                       "--apply", "--hooks", hook, "--json"], stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, env=dict(os.environ, HOME=str(home)))
                     for hook in ("title", "archive", "needs-me")]
        time.sleep(0.4)
        expect(all(p.poll() is None for p in processes) and path.read_text() == "{}", processes)
    finally:
        os.close(fd)
    for proc in processes:
        out, err = proc.communicate(timeout=10)
        expect(proc.returncode == 0 and json.loads(out)["applied"] and not err, (out, err))
    configure(home, "--settings", path, "--check")
    expect(len(list(home.glob("settings.json.bak.*"))) == 3, path)


# ---------- checklist (all content and dates below are synthetic) ----------

CHECKLIST = LAB / "scripts/checklist.py"


def checklist_cli(path, *args, code=0, env=None, fmt="json"):
    command = [sys.executable, CHECKLIST, *map(str, args)]
    if fmt:
        index = command.index("--") if "--" in command else len(command)
        command[index:index] = ["--format", fmt]
    proc = subprocess.run(command, cwd=LAB, capture_output=True, text=True, timeout=10,
                          env={"HOME": str(path.parent), "NEEDS_ME_PATH": str(path),
                               "PYTHONUTF8": "1", **(env or {})})
    expect(proc.returncode == code and "Traceback" not in proc.stderr, (args, proc.stderr, proc.stdout[:500]))
    options = command[:command.index("--")] if "--" in command else command
    json_mode = ("--json" in options or "--format=json" in options or
                 any(pair == ("--format", "json") for pair in zip(options, options[1:])))
    if code == 2:
        if json_mode:
            data = json.loads(proc.stdout)
            expect(not proc.stderr and data["ok"] is False and data["error"] and data["exit_code"] == 2, proc)
            return data
        expect("usage:" in proc.stderr and not proc.stdout, proc)
        return
    expect(not proc.stderr, proc.stderr)
    if not json_mode:
        return proc.stdout
    data = json.loads(proc.stdout)
    expect(data["schema_version"] == 1 and data["checklist"] == str(path), data)
    expect(data["mode"] in ("apply", "check", "dry-run") and isinstance(data["changed"], bool), data)
    expect(isinstance(data["diff"], str) and type(data["items_affected"]) is int, data)
    expect(data["ok"] == (code == 0 or ("--check" in args and data["changed"])), data)
    return data


@case
def checklist_create_and_formats():
    home = Path(TMP).resolve() / "checklist-create"
    home.mkdir()
    path = home / "needs-me.md"
    args = ("add", "Synthetic  A", "--source", "sample")
    preview = checklist_cli(path, "--json", *args, fmt=None)
    expect(preview["command"] == "add" and preview["created"] and not preview["applied"], preview)
    expect("--- /dev/null" in preview["diff"] and "+- [ ] Synthetic  A Source: sample" in preview["diff"], preview)
    checklist_cli(path, *args, "--check", code=1)
    for fmt in ("text", "markdown"):
        output = checklist_cli(path, *args, "--create", fmt=fmt)
        expect("@@" in output and ("\x60\x60\x60diff" in output) == (fmt == "markdown"), output)
    expect(not list(home.iterdir()), home)
    expect("--create" in checklist_cli(path, *args, "--apply", code=1)["error"], path)
    expect(not path.exists(), path)
    data = checklist_cli(path, "--apply", *args, "--create", "--checklist", path,
                         env={"NEEDS_ME_PATH": ""})
    expect(data["backup"] is None and data["applied"] and path.stat().st_mode & 0o777 == 0o600, data)
    expect(path.read_bytes() == b"- [ ] Synthetic  A Source: sample\n", path)
    for mode in ("--apply", "--check"):
        data = checklist_cli(path, "add", "Synthetic  A", "--source-marker", "来源：", "--source", "B", mode)
        expect(data["status"] == "duplicate" and not data["changed"] and not data["backup"], data)
    expect(not list(home.glob("*.bak.*")), home)


@case
def checklist_fingerprints_and_resolve():
    home = Path(TMP).resolve() / "checklist-parity"
    home.mkdir()
    path = home / "list"
    raw = b"\xef\xbb\xbf# Synthetic\r\n- [ ] A  B   Origin: old\r\n- [ ] A B\r\n"
    path.write_bytes(raw)
    env = needs_env(path, "checklist-parity/seen")
    env["NEEDS_ME_SOURCE_MARKERS"] = " Origin:||经由 "
    duplicate = checklist_cli(path, "add", "A  B", "--source", "new", env=env)
    expect(duplicate["status"] == "duplicate", duplicate)
    added = checklist_cli(path, "add", "合成", "--source", "new", "--source-marker", "经由",
                          "--apply", "--no-backup", env=env)
    expect(path.read_bytes() == raw + "- [ ] 合成 经由 new\r\n".encode() and added["backup"] is None, added)
    before = path.read_bytes() + b"- [ ] A  B Origin: other"
    path.write_bytes(before)
    ids = [item["fingerprint"] for item in inspected(home, env=env)["checklist"]["items"]]
    context = ctx_of(run("needs_me_surface.py", {"hook_event_name": "SessionStart"}, env))
    expect(len(ids) == 3 and all(f"[{fp}]" in context for fp in ids), context)
    expect((ids[0], ids[2]) == (duplicate["fingerprint"], added["fingerprint"]), ids)
    args = ("resolve", ids[0][:8].upper(), ids[2], ids[0], "--note", "OK", "--now", "0",
            "--source-markers", "Origin:|经由")
    preview = checklist_cli(path, *args)
    expect(preview["matched_lines"] == [2, 4, 5] and preview["items_affected"] == 3, preview)
    checklist_cli(path, *args, "--check", code=1)
    expect(before == path.read_bytes(), path)
    done = checklist_cli(path, *args, "--apply")
    expect(Path(done["backup"]).read_bytes() == before and done["diff"] == preview["diff"], done)
    expected = ("\ufeff# Synthetic\r\n- [x] A  B   Origin: old [resolved 1970-01-01: OK]\r\n- [ ] A B\r\n"
                "- [x] 合成 经由 new [resolved 1970-01-01: OK]\r\n- [x] A  B Origin: other [resolved 1970-01-01: OK]")
    expect(path.read_bytes() == expected.encode(), path.read_bytes())
    expect(inspected(home, env=env)["checklist"]["open_count"] == 1, path)


@case
def checklist_prefix_errors_and_indentation():
    import hashlib

    home = Path(TMP).resolve() / "checklist-prefix"
    home.mkdir()
    path = home / "list"
    prefixes = {}
    for i in range(10000):
        line = f"- [ ] Synthetic {i}"
        fp = hashlib.sha256(line.encode()).hexdigest()[:16]
        if fp[:4] in prefixes:
            first, other = prefixes[fp[:4]]
            break
        prefixes[fp[:4]] = (line, fp)
    nested = "  - [ ] Synthetic nested"
    nested_id = hashlib.sha256(nested.encode()).hexdigest()[:16]
    raw = f"{first}\n{line}\n{nested}\r\n".encode()
    path.write_bytes(raw)
    for bad in ("abc", "xyz1", "0" * 17, "0" * 16, fp[:4]):
        error = checklist_cli(path, "resolve", other, bad, "--apply", code=1)["error"]
        if bad == fp[:4]:
            expect("ambiguous" in error and fp in error and other in error, error)
        expect(path.read_bytes() == raw and not list(home.glob("*.bak.*")), path)
    checklist_cli(path, "resolve", nested_id, "--apply", code=1)
    expect(path.read_bytes() == raw, path)


@case
def checklist_dedupe_and_archive():
    home = Path(TMP).resolve() / "checklist-move"
    home.mkdir()
    path = home / "list.md"
    target = home / "list.archive.md"
    keep = b"\xef\xbb\xbf# Synthetic\r\n\r\n<!-- sample -->\n- [ ] A Source: one\r\n  - [ ] A\r\n- [ ]\r\n"
    done = b"- [X] B\r\n- [x] A"
    raw = keep + b"- [ ] A Source: two\r\n- [ ] A\n" + done
    path.write_bytes(raw)
    for command in ("dedupe", "archive"):
        checklist_cli(path, command)
        checklist_cli(path, command, "--check", code=1)
        expect(list(home.iterdir()) == [path] and path.read_bytes() == raw, path)
    data = checklist_cli(path, "dedupe", "--apply")
    removed = data["removed"]
    expect([(r["line"], r["text"]) for r in removed] == [(7, "A Source: two"), (8, "A")], data)
    expect(removed[0]["fingerprint"] == removed[1]["fingerprint"] and path.read_bytes() == keep + done, data)
    checklist_cli(path, "dedupe", "--check")
    data = checklist_cli(path, "archive", "--date", "2030-01-02", "--apply")
    expect(data["items_affected"] == 2 and Path(data["backup"]).read_bytes() == keep + done, data)
    expect(data["archive"] == str(target) and path.read_bytes() == keep, data)
    expect(target.read_bytes() == b"## Archived 2030-01-02\r\n\r\n" + done + b"\r\n", target.read_bytes())
    checklist_cli(path, "archive", "--check")
    path.write_bytes(keep + done)
    custom = home / "other.md"
    custom.write_bytes(b"\xef\xbb\xbf# Synthetic")
    checklist_cli(path, "archive", "--archive", custom, "--apply", "--no-backup", "--now", "0")
    expect(custom.read_bytes() == b"\xef\xbb\xbf# Synthetic\n\n## Archived 1970-01-01\n\n- [X] B\n- [x] A\n", custom)
    expect(len(list(home.glob("*.bak.*"))) == 2, home)


@case
def checklist_invalid_inputs():
    home = Path(TMP).resolve() / "checklist-invalid"
    home.mkdir()
    path = home / "list"
    raw = b"- [ ] Synthetic\n"
    path.write_bytes(raw)
    fp = checklist_cli(path, "add", "Synthetic")["fingerprint"]
    for args in (("add", " "), ("add", "a\rb"), ("add", "a\n- [ ] extra"), ("add", "a\x1bb"),
                 ("add", "a", "--source", "a\u2028b"), ("add", "a", "--source", "x", "--source-marker", "bad"),
                 ("resolve", fp, "--note", "a\nb"), ("archive", "--date", "2030-02-30"), ("archive", "--now", "nan")):
        checklist_cli(path, *args, "--apply", code=1)
        expect(path.read_bytes() == raw, args)
    for args in (("--apply", "dedupe", "--check"), ("dedupe", "--json"), ("add", "x", "--no-backup")):
        checklist_cli(path, *args, fmt="text", code=2)
    checklist_cli(path, "dedupe", env={"NEEDS_ME_PATH": ""}, code=2)
    many = raw * 2000
    path.write_bytes(many)
    data = checklist_cli(path, "resolve", fp, "--note", "合成" * 100, "--apply", code=1)
    expect("262144" in data["error"] and path.read_bytes() == many, data)
    for raw in (b"\xff", b"x" * 262145, b"x" * 262140):
        path.write_bytes(raw)
        checklist_cli(path, "add", "合成", "--apply", code=1)
        expect(path.read_bytes() == raw, path)


@case
def checklist_links_and_special_files():
    home = Path(TMP).resolve() / "checklist-links"
    home.mkdir()
    path = home / "list"
    raw = b"- [x] Synthetic\n"
    path.write_bytes(raw)
    link = home / "link"
    link.symlink_to(path)
    alias = home / "alias"
    os.link(path, alias)
    pipe = home / "pipe"
    os.mkfifo(pipe)
    for target in (path, alias, link, pipe):
        checklist_cli(path, "archive", "--archive", target, "--apply", code=1)
    for target in (link, pipe):
        checklist_cli(target, "add", "A", "--apply", code=1)
    other = home / "other"
    other.write_bytes(raw)
    (home / "other.lock").symlink_to(home / "missing")
    checklist_cli(other, "add", "A", "--apply", code=1)
    expect(other.read_bytes() == raw, other)
    expect(path.read_bytes() == raw and not (home / "missing").exists(), home)


@case
def checklist_backup_link_and_replace_failure():
    home = Path(TMP).resolve() / "checklist-failure"
    home.mkdir()
    path = home / "list"
    path.write_bytes(b"- [x] Synthetic\n")
    with patch.object(sys, "path", [str(LAB / "scripts"), *sys.path]):
        module = runpy.run_path(str(CHECKLIST))
    with patch.object(sys, "argv", ["checklist.py", "archive", "--apply", "--checklist", str(path)]):
        args = module["arguments"]()
    backup = home / "list.bak.synthetic"
    backup.symlink_to(path)
    execute = module["execute"]
    try:
        module["single_line"]("A\0B", "text")
    except ValueError:
        pass
    else:
        raise AssertionError("NUL accepted")
    with patch.dict(execute.__globals__, datetime=Mock()) as namespace:
        namespace["datetime"].now.return_value.strftime.return_value = ".bak.synthetic"
        try:
            execute(args, {})
        except ValueError as exc:
            expect("symlink" in str(exc), exc)
        else:
            raise AssertionError("backup symlink accepted")
    args.no_backup = True
    with patch.object(os, "replace", side_effect=OSError("synthetic failure")):
        try:
            execute(args, {})
        except OSError as exc:
            expect(str(exc) == "synthetic failure", exc)
        else:
            raise AssertionError("expected failed archive write")
    expect(not (home / "list.archive").exists() and not list(home.glob(".checklist-*")), home)
    expect(backup.is_symlink() and path.read_bytes() == b"- [x] Synthetic\n", home)


@case
def checklist_concurrent_add():
    home = Path(TMP).resolve() / "checklist-concurrent"
    home.mkdir()
    path = home / "list"
    path.write_bytes(b"")
    processes = [subprocess.Popen([sys.executable, CHECKLIST, "add", f"Synthetic {i}", "--apply", "--json"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env={"HOME": str(home), "NEEDS_ME_PATH": str(path)})
                 for i in (0, 1, 2, 0, 1, 2)]
    for proc in processes:
        out, err = proc.communicate(timeout=10)
        expect(proc.returncode == 0 and json.loads(out)["ok"] and not err, (out, err))
    expect(sorted(path.read_text().splitlines()) == [f"- [ ] Synthetic {i}" for i in range(3)], path)
    expect(len(list(home.glob("*.bak.*"))) == 3, path)


@case
def checklist_markdown_context():
    path = Path(TMP).resolve() / "context.md"
    sample = "- [ ] Synthetic\n- [ ] Synthetic\n- [x] Synthetic example\n"
    hidden = ("```inline```\n ````md\n```\n" + sample + "````\n~~~\n<!--\n" + sample +
              "~~~~\nintro <!-- a --> <!--\n~~~\n" + sample + "-->\n")
    path.write_text(hidden)
    fp = checklist_cli(path, "add", "Synthetic")["fingerprint"]
    checklist_cli(path, "resolve", fp, "--apply", code=1)
    for cmd in ("dedupe", "archive"):
        expect(not checklist_cli(path, cmd, "--apply")["changed"], cmd)
    path.write_text(hidden + sample)
    for cmd in (("dedupe",), ("resolve", fp), ("archive",)):
        checklist_cli(path, *cmd, "--apply")
        expect(path.read_text().startswith(hidden), cmd)
    expect(path.read_text() == hidden, path)
    for opening in ("~~~", "<!--"):
        path.write_text(opening + "\n" + sample)
        checklist_cli(path, "add", "Synthetic", "--apply", code=1)


@case
def checklist_parent_guard():
    path = Path(TMP).resolve() / "parent.md"
    for cmd, parent in (("dedupe", "- [ ] Synthetic"), ("archive", "- [X] Synthetic")):
        for child in ("  - [ ] Synthetic child", "\n\tSynthetic continuation"):
            raw = f"- [ ] Synthetic\n{parent}\n{child}\n"
            path.write_text(raw)
            error = checklist_cli(path, cmd, "--apply", code=1)["error"]
            expect("line 2" in error and "indented" in error and path.read_text() == raw, error)
    expect(not path.with_suffix(".archive.md").exists(), path)


@case
def checklist_usage_and_locale():
    path = Path(TMP).resolve() / "usage.md"
    for args in (("--json", "archive", "--now", "bogus"), ("add", "-x", "--json"),
                 ("--format=json", "--apply", "dedupe", "--check"), ("--format", "json", "unknown"),
                 ("resolve", "abcd", "--bad", "ffff", "--json"), ("--json",)):
        checklist_cli(path, *args, fmt=None, code=2)
    expect("+- [ ] -x" in checklist_cli(path, "add", "--", "-x")["diff"], path)
    checklist_cli(path, "add", "--bad", "--", "--json", fmt=None, code=2)
    error = checklist_cli(path, "add", "合成", code=2,
                          env={"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"})["error"]
    expect("PYTHONUTF8=1" in error, error)
    for args in (("--now", "inf"), ("--now", "-1"), ("--date", "２０３０-01-02"), ("--date", "2030-13-01")):
        path.write_bytes(b"")
        checklist_cli(path, "archive", *args, code=1)


@case
def checklist_output_delivery():
    path = Path(TMP).resolve() / "delivery.md"
    path.write_bytes(b"#" * 100000)
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    with os.fdopen(write_fd, "wb") as broken:
        proc = subprocess.run([sys.executable, CHECKLIST, "add", "Synthetic", "--checklist", path,
                               "--apply", "--json"], stdout=broken, stderr=subprocess.PIPE, timeout=10)
    expect(proc.returncode == 0 and not proc.stderr and path.read_bytes().endswith(b"- [ ] Synthetic\n"), proc)
    with patch.object(sys, "path", [str(LAB / "scripts"), *sys.path]):
        main_fn = runpy.run_path(str(CHECKLIST))["main"]
    import errno
    import io

    full = Mock(closed=False)
    full.buffer.write.side_effect = OSError(errno.ENOSPC, "synthetic full disk")
    full.fileno.side_effect = OSError()
    stderr = io.StringIO()
    argv = ["checklist.py", "--checklist", str(path), "dedupe"]
    with patch.multiple(sys, argv=argv, stdout=full, stderr=stderr):
        expect(main_fn() == 1 and "output delivery failed" in stderr.getvalue(), stderr.getvalue())
    with open(path) as closed:
        pass
    for stream in (None, closed):
        for args, code in ((["dedupe"], 0), (["resolve", "0000"], 1)):
            argv = ["checklist.py", "--checklist", str(path), *args]
            with patch.multiple(sys, argv=argv, stdout=stream, stderr=stream):
                expect(main_fn() == code, argv)


@case
def checklist_recovery_and_archive_limits():
    path = Path(TMP).resolve() / "recovery.md"
    target = path.with_suffix(".archive.md")
    path.write_bytes(b"- [ ] Synthetic\n")
    target.write_bytes(b"\xff")
    checklist_cli(path, "archive", "--apply")
    checklist_cli(path, "archive", "--archive", path, code=1)
    expect(target.read_bytes() == b"\xff", target)
    item = b"- [ ] Synthetic " + b"A" * 140000 + b"\n"
    path.write_bytes(item * 2)
    checklist_cli(path, "dedupe", "--apply")
    expect(path.read_bytes() == item, path)
    path.write_bytes(item * 2 + b"- [x] Synthetic\n")
    history = b"#" * 300000
    target.write_bytes(history)
    data = checklist_cli(path, "archive", "--apply")
    expect("262144" in data["warning"] and "####" not in data["diff"], data["warning"])
    expect(path.read_bytes() == item * 2 and target.read_bytes().startswith(history + b"\n"), target)
    with target.open("wb") as stream:
        stream.truncate(32 * 1024 * 1024 + 1)
    checklist_cli(path, "archive", "--apply")
    path.write_bytes(b"- [x] Synthetic")
    expect("33554432" in checklist_cli(path, "archive", code=1)["error"], target)
    with path.open("wb") as stream:
        stream.truncate(4 * 1024 * 1024 + 1)
    for cmd in ("archive", "dedupe"):
        expect("4194304" in checklist_cli(path, cmd, code=1)["error"], path)


@case
def checklist_markers_and_endings():
    path = Path(TMP).resolve() / "endings.md"
    args = ("add", "Synthetic", "--source", "demo")
    error = checklist_cli(path, *args, "--source-markers", "our|Source:", code=1)["error"]
    expect("fingerprint" in error, error)
    fp = checklist_cli(path, *args, env={"NEEDS_ME_SOURCE_MARKERS": ""})["fingerprint"]
    for marker in ("A\u2028|Source:", "Source:\r", "\x1b", "A\x85"):
        checklist_cli(path, *args, "--source-markers", marker, code=2)
    for ending in ("\r", "\u2028", "\u2029", "\x85", "\x1c"):
        path.write_bytes(b"\xef\xbb\xbf")
        checklist_cli(path, *args, "--apply")
        raw = path.read_bytes()[:-1] + ending.encode()
        path.write_bytes(raw)
        data = checklist_cli(path, "resolve", fp, "--note", "OK", "--apply")
        expect("No newline" not in data["diff"] and " (resolved: OK)" in data["diff"], data)
        checklist_cli(path, "add", "Synthetic next", "--apply")
        expect(path.read_bytes().endswith((ending + "- [ ] Synthetic next" + ending).encode()), path)


@case
def checklist_dates_and_intermixed_flags():
    path = Path(TMP).resolve() / "dates.md"
    path.write_bytes(b"- [ ] Synthetic A\n- [ ] Synthetic B\n")
    a, b = [checklist_cli(path, "add", "Synthetic " + name)["fingerprint"] for name in "AB"]
    for opt, value, stamp in (("--date", "2030-01-02", "2030-01-02"), ("--now", "0", "1970-01-01")):
        data = checklist_cli(path, "resolve", a[:6], "--json", b, opt, value, fmt=None)
        expect(data["diff"].count(f" [resolved {stamp}]") == 2, data)
    checklist_cli(path, "--json", "resolve", a, "--date", "2030-01-02", b, "--note", "OK", "--apply", fmt=None)
    expect(path.read_text().count(" [resolved 2030-01-02: OK]") == 2, path)
    checklist_cli(path, "resolve", a, code=1)


@case
def checklist_hardlinks_and_modes():
    path = Path(TMP).resolve() / "links.md"
    target = path.with_suffix(".archive.md")
    path.write_bytes(b"- [x] Synthetic\n")
    target.write_bytes(b"# Synthetic\n")
    path.chmod(0o640)
    target.chmod(0o604)
    alias = path.with_suffix(".alias")
    for doc in (path, target):
        os.link(doc, alias)
        checklist_cli(path, "archive")
        expect("hard link" in checklist_cli(path, "archive", "--apply", code=1)["error"], doc)
        expect(doc.samefile(alias), alias)
        alias.unlink()
    checklist_cli(path, "archive", "--apply")
    expect(path.stat().st_mode & 0o777 == 0o640 and target.stat().st_mode & 0o777 == 0o604, path)


@case
def checklist_publication_order():
    import errno
    import io
    import stat

    path = Path(TMP).resolve() / "order.md"
    target = path.with_suffix(".archive.md")
    with patch.object(sys, "path", [str(LAB / "scripts"), *sys.path]):
        main_fn = runpy.run_path(str(CHECKLIST))["main"]
    replace = os.replace
    sync = os.fsync

    def publish(src, dst, **kwargs):
        events.append(dst)
        if fail_second and dst == path.name:
            raise OSError("synthetic second replacement failure")
        replace(src, dst, **kwargs)

    def flush(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            events.append("sync")
            if sync_error:
                raise OSError(sync_error, "synthetic sync error")
        else:
            sync(fd)

    argv = ["checklist.py", "archive", "--checklist", str(path), "--apply", "--json"]
    for fail_second, sync_error in ((True, None), (False, errno.EINVAL), (False, errno.EBADF), (False, errno.EIO)):
        events = []
        path.write_bytes(b"- [x] Synthetic\n")
        output = io.StringIO()
        with patch.multiple(sys, argv=argv, stdout=output), patch.multiple(os, replace=publish, fsync=flush):
            code = main_fn()
        data = json.loads(output.getvalue())
        expect(data["archive_written"] and b"Synthetic" in target.read_bytes(), data)
        expected = [target.name, "sync"]
        if sync_error != errno.EIO:
            expected.append(path.name)
            if not fail_second:
                expected.append("sync")
        expect(events == expected, events)
        if fail_second or sync_error == errno.EIO:
            expect(code == 1 and not data["applied"] and "duplicates" in data["error"] and path.read_bytes(), data)
        else:
            expect(code == 0 and data["applied"] and not path.read_bytes(), data)


@case
def checklist_shared_archive():
    home = Path(TMP).resolve() / "shared"
    home.mkdir()
    archive = home / "archive.md"
    processes = []
    for i in range(3):
        path = home / str(i)
        path.write_text(f"- [x] Synthetic {i}\n")
        processes.append(subprocess.Popen([sys.executable, CHECKLIST, "archive", "--archive", archive,
                                           "--checklist", path, "--apply", "--json"],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE))
    for proc in processes:
        out, err = proc.communicate(timeout=10)
        expect(proc.returncode == 0 and json.loads(out)["applied"] and not err, (out, err))
    expect(all(archive.read_text().count(f"Synthetic {i}") == 1 for i in range(3)), archive)


CLOSEOUT = LAB / "scripts" / "closeout.py"


def closeout(*args, data=b"", code=0, lang="zh", cwd=None):
    proc = subprocess.run([sys.executable, CLOSEOUT, *args], input=data, capture_output=True,
                          cwd=cwd or TMP, env=dict(os.environ, SESSION_HOOKS_LANG=lang), timeout=10)
    expect(proc.returncode == code and b"Traceback" not in proc.stderr, proc)
    return proc.stdout.decode()


@case
def closeout_phrases():
    phrases = ["待确认", "待定", "回头再说", "回头再看", "稍后处理", "晚点再说", "剩余", "之后再说",
               "有待确认", "待跟进", "后续再", "TBD", "to be confirmed", "to be decided",
               "will confirm later", "follow up later", "remaining", "do it later", "later maybe",
               "check later", "revisit later", "we'll revisit", "we’ll revisit", "will revisit", "deal with … later"]
    text = "\n".join(phrases).replace("剩余", "剩余 3 条").replace("TBD", "tBd")
    report = json.loads(closeout("--json", "--text", text, code=1))
    expect(report["version"] == 1 and len(report["inputs"]) == 1, report)
    expect(set(phrases) <= set(report["phrases"]), report)
    expect(report["summary"]["dangling"] == len(phrases), report)
    for i, (phrase, item) in enumerate(zip(phrases, report["findings"]), 1):
        expect(item["line"] == i and item["phrase"].lower() == phrase.lower(), item)
        expect(item["classification"] == "dangling" and item["input"] in report["inputs"], item)
    extra = json.loads(closeout("--phrase", "defer?", "--phrase", "另议", "--json",
                                "--text", "Defer? 另议 TBD deferred bilateral", code=1))
    expect(extra["summary"]["dangling"] == 3 and "另议" in extra["phrases"], extra)


@case
def closeout_context():
    text = "> 待确认\n````md\n剩余\n```\ncheck later\n````\n~~~\nTBD\n~~~\n``x`待定`` and `check later`"
    report = json.loads(closeout("--json", data=text.encode()))
    expect(report["summary"] == dict(ignored_code=5, ignored_quote=1, landed=0, negated=0, dangling=0), report)
    out = closeout("-", "--include-quotes", "--strict", data=text.encode(), code=1)
    expect("汇总" in out and "-:1 [dangling] 待确认" in out, out)
    out = closeout("--text", "```TBD``` check later", code=1)
    expect("ignored_code=1" in out and "dangling=1" in out, out)
    negated = ["没有待确认", "无待定", "不存在剩余", "不再回头再看", "没什么待跟进", "没待定",
               "NO remaining", "not TBD", "nothing remaining", "without any TBD"]
    landed = ["next_action", "inbox", "任务卡", "已落到", "已写入", "已记录", "落到", "不做了",
              "不做", "recorded in", "Tracked In", "added to"]
    text = "\n".join(negated + ["待确认 " + marker for marker in landed])
    report = json.loads(closeout("--strict", "--text", text, "--json"))
    expect(report["summary"]["landed"] == len(landed), report)
    expect(report["summary"]["negated"] == len(negated), report)
    expect(report["findings"][0]["phrase"] == "待确认", report)
    out = closeout("--text", "没有，待确认 `check later` TBD", lang="en", code=1)
    expect("Summary" in out and "dangling=2" in out and "ignored_code=1" in out, out)
    expect("汇总" in closeout("--lang", "zh", lang="en"), out)



def check_findings(text, expected, *options):
    report = json.loads(closeout("--json", "--text", text, *options, code=int("dangling" in expected)))
    expect([f["classification"] for f in report["findings"]] == expected, report)


@case
def closeout_destinations():
    denied = ["待确认，尚未写入任务卡。", "TBD (not tracked in inbox)", "待确认；尚未建立任务卡",
              "待确认尚未建立任务卡", "待确认，未记录到任务卡", "待确认，没有落到任务卡",
              "待确认没写进任务卡", "TBD not in inbox", "TBD isn't recorded in next_action",
              "TBD is still open. `inbox` is a field name.", "TBD `inbox`", "待确认 `已写入任务卡`",
              "TBD. Inbox is empty.", "待确认。已记录日志"]
    check_findings("\n".join(denied), ["dangling"] * len(denied))
    for boundary in "。！？；.!?;":
        check_findings("待确认 任务卡" + boundary + "TBD" + boundary + "待定已记录",
                       ["landed", "dangling", "landed"])
    check_findings("待确认，已写入任务卡\nTBD recorded in `next_action`\n待定，不做了", ["landed"] * 3)


@case
def closeout_negations():
    yes = ["没有待确认", "无剩余", "没有待确认事项", "没有任何剩余", "没有任何的待确认",
           "No tasks remaining", "No items remaining", "nothing remaining", "none remaining",
           "without any TBD"]
    no = ["没有完成剩余工作", "没有处理剩余问题", "没有，待确认", "not completed remaining work",
          "no: TBD", "no tasks TBD", "some items remaining", "no items; remaining", "`no` TBD"]
    check_findings("\n".join(yes), ["negated"] * len(yes))
    check_findings("\n".join(no), ["dangling"] * len(no))


@case
def closeout_containers():
    check_findings("    ~~~\n\nTBD", ["dangling"])
    check_findings("   ~~~\nTBD\n    ~~~\n待定\n~~~\n待确认", ["ignored_code"] * 2 + ["dangling"])
    check_findings("> ~~~\n> example\n\n待确认", ["dangling"], "--include-quotes")
    check_findings("- > TBD\n1. > later\n> > 待定", ["ignored_quote"] * 3, "--phrase", "later")
    check_findings("- > TBD\n1. > later\n> > 待定", ["ignored_quote"] * 2)
    check_findings("1. > TBD\n- > 待定", ["dangling"] * 2, "--include-quotes")
    check_findings("> > ~~~\n> > TBD\n> > ~~~", ["ignored_code"], "--include-quotes")
    check_findings("> > ~~~\n> > TBD\n> 待定", ["ignored_code", "dangling"], "--include-quotes")
    check_findings("- ~~~\n  TBD\n  ~~~\n\n待确认", ["ignored_code", "dangling"])
    check_findings("1. > ~~~\n   > TBD\n- 待定", ["ignored_code", "dangling"], "--include-quotes")
    for n in range(4):
        check_findings("\\" * n + "`TBD\\`", ["dangling" if n % 2 else "ignored_code"])


@case
def closeout_english():
    check_findings("They completed the remaining work two days later.\nsee you later\nélater lateré\néTBD TBDé", [])
    check_findings("élater lateré later", ["dangling"], "--phrase", "later")
    check_findings("we'll revisit\nwill revisit\nrevisit later\ndeal with the example later\n"
                   "do it later\nlater maybe\ncheck later\n中文TBD示例\nThey haven't completed the remaining work",
                   ["dangling"] * 9)


@case
def closeout_streams():
    expect(json.loads(closeout("--json", "-", "-", code=2))["exit_code"] == 2, "duplicate stdin")
    limit = 4 * 1024 * 1024
    expect(not json.loads(closeout("--json", data=b"x" * limit))["findings"], "size boundary")
    expect("4 MiB" in json.loads(closeout("--json", data=b"x" * (limit + 1), code=2))["error"], "oversize")
    if os.name != "posix":
        return
    for initial, eof in [(b"", False), (b"done\n", False), (b"no TBD", True)]:
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as source, os.fdopen(writer, "wb", buffering=0) as sink:
            os.set_blocking(reader, False)
            sink.write(initial)
            if eof:
                sink.close()
            proc = subprocess.run([sys.executable, CLOSEOUT, "--json"], stdin=source,
                                  capture_output=True, timeout=10)
            report = json.loads(proc.stdout)
            expect(not proc.stderr and proc.returncode == (0 if eof else 2), proc)
            expect(report["summary"]["negated"] == 1 if eof else report["exit_code"] == 2, report)

    for drain in (True, False):
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as source, os.fdopen(writer, "wb") as sink:
            os.set_blocking(writer, False)
            with subprocess.Popen([sys.executable, CLOSEOUT, "--json", "--text", "no TBD\n" * 1000],
                                  stdout=sink, stderr=subprocess.PIPE) as proc:
                sink.close()
                if drain:
                    time.sleep(0.2)
                    report = json.loads(source.read())
                    expect(len(report["findings"]) == report["summary"]["negated"] == 1000, report["summary"])
                _, err = proc.communicate(timeout=10)
                if drain:
                    expect(proc.returncode == 0 and not err, err)
                else:
                    expect(proc.returncode == 2 and b"output stalled" in err and b"Traceback" not in err, err)


@case
def closeout_filenames():
    home = Path(TMP) / "option-files"
    home.mkdir()
    for name in ("--help", "--text=TBD", "--json"):
        report = json.loads(closeout("--json", "--", name, cwd=home, code=2))
        expect(name in report["error"] and report["exit_code"] == 2, report)
        expect(not closeout("--", name, cwd=home, code=2), name)
        (home / name).write_text("Synthetic example")
        expect(json.loads(closeout("--json", "--", name, cwd=home))["inputs"] == [name], name)
    if hasattr(os, "mkfifo"):
        os.mkfifo(home / "fifo")
        expect("regular file" in json.loads(closeout("--json", "fifo", cwd=home, code=2))["error"], home)


@case
def closeout_safe_output():
    controls = "\x01\x1b\x7f\x9b\u202e\u2066\u200b"
    name = controls + "file"
    proc = subprocess.run([sys.executable, CLOSEOUT, name], cwd=TMP, capture_output=True, timeout=10)
    expect(proc.returncode == 2 and not proc.stdout, proc)
    (Path(TMP) / name).write_text("TBD " + controls + "示例")
    out = closeout("--phrase", controls, name, code=1)
    for value in (out, proc.stderr.decode()):
        for c in controls:
            expect(c not in value and ascii(c)[1:-1] in value, repr(value))
    expect("示例" in out and "TBD" in out, out)
    for token in ('Bearer "SYNTHETIC"', "Bearer 'SYNTHETIC'", "sk-" + "SYNTHETIC" * 2):
        for options in ([], ["--json"]):
            out = closeout("--phrase", token, "--text", "TBD Authorization: " + token, *options, code=1)
            expect("SYNTHETIC" not in out and "TBD" in out and "***" in out, out)
            if options:
                report = json.loads(out)
                expect(report["findings"][-1]["phrase"] == report["phrases"][-1] == "*" * len(token), out)


@case
def closeout_read_only():
    import hashlib

    home = Path(TMP) / "closeout"
    home.mkdir()
    (home / "a").write_bytes(b"Remaining in inbox")
    (home / "b").write_bytes("合成示例\n回头再说".encode())
    (home / "alias").symlink_to("b")

    def snapshot():
        return {p.name: (p.lstat().st_mode, p.lstat().st_ino, os.readlink(p) if p.is_symlink() else None,
                         hashlib.sha256(p.read_bytes()).digest()) for p in home.iterdir()}

    before = snapshot()
    report = json.loads(closeout("a", "--json", "alias", "-", data=b"no TBD", cwd=home, code=1))
    expect(snapshot() == before, home)
    expect(report["inputs"] == ["a", "alias", "-"], report)
    expect([(f["input"], f["line"]) for f in report["findings"]] == [("a", 1), ("alias", 2), ("-", 1)], report)
    (home / "broken").symlink_to("absent")
    (home / "invalid").write_bytes(b"\xff")
    (home / "large").write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    for name in ("absent", "invalid", "broken", "large", "."):
        report = json.loads(closeout("--json", "a", name, code=2, cwd=home))
        expect(report["error"] and report["exit_code"] == 2, report)
    closeout("-", data=b"\xff", code=2)
    closeout("--phrase", " ", code=2)
    closeout("--unknown", code=2)


@case
def closeout_redaction_and_help():
    for token in ("sk-" + "x" * 160, "ghp_" + "x" * 20, "AKIA" + "X" * 16,
                  "Bearer " + "x" * 20, "-----BEGIN " + "RSA PRIVATE KEY-----"):
        report = json.loads(closeout("--json", "--text", token + " TBD", code=1))
        excerpt = report["findings"][0]["excerpt"]
        expect(token[-10:] not in excerpt and "TBD" in excerpt and len(excerpt) <= 120, excerpt)
    expect("--phrase" in closeout("--help"), "missing help")
    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as pipe:
        proc = subprocess.run([sys.executable, CLOSEOUT, "--text", "TBD"], cwd=TMP,
                              stdout=pipe, stderr=subprocess.PIPE, timeout=10)
        expect(proc.returncode == 1 and not proc.stderr, proc)
    if os.name == "posix":
        env = dict(os.environ, TERM="xterm")
        env.pop("NO_COLOR", None)
        for arg in ("--help", "--text=TBD", "--text=done"):
            proc = subprocess.run(["bash", "-c", 'exec "$@" >&-', "bash", sys.executable, CLOSEOUT, arg],
                                  cwd=TMP, env=env, capture_output=True, timeout=10)
            expect(proc.returncode == 2 and b"output stream unavailable" in proc.stderr, proc)


def main():
    global TMP
    with tempfile.TemporaryDirectory() as tmp:
        TMP = tmp
        for fn in CASES:
            fn()
            print(f"ok  {fn.__name__}")
    print(f"SESSION_HOOKS_TESTS_OK {len(CASES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
