#!/usr/bin/env python3
"""Claude Code UserPromptSubmit hook: remind the model to retitle the session
when its main thread has moved on.

Long sessions keep the first auto-generated title ("Review a link") even after
the work has shifted to something else, so the session list stops being useful.
A rule in CLAUDE.md alone is a soft rule with no executor; this hook puts the
check in front of the model on the 2nd prompt, then at most once per interval.

It never renames anything itself. A hook only fires when you send a message,
so an idle session is not re-checked until your next prompt.

Python 3 standard library only.
"""
from __future__ import annotations

import json
import math
import os
import stat
import sys
import time
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


LANG = _env("SESSION_HOOKS_LANG", "en").lower()

TEXT = {
    "zh": {
        "desktop": 'set_session_title(session_id="self")',
        "bridge": "先用 get_session()（不带 id）拿本会话的 session_… id，再 set_session_title(<该 id>, 标题)"
                  "（这类会话不认 self）",
        "nudge": "【对话标题检查】本对话主线若已换（新对象/新任务成了主线，不是一次性插问），用 {how} "
                 "把标题改成 2–4 个关键词（多条并行用 · 分隔，最新的放前面）；用户手动起的标题先问再改。"
                 "没换就忽略，回复里不用提这条。",
    },
    "en": {
        "desktop": 'set_session_title(session_id="self")',
        "bridge": "call get_session() with no id to get this session's session_… id, then "
                  "set_session_title(<that id>, title) (these sessions do not accept \"self\")",
        "nudge": "[Session title check] If this session's main thread has changed (a new object or task "
                 "became the focus, not a one-off side question), use {how} to retitle it with 2-4 keywords "
                 "(separate parallel threads with \" · \", newest first). If the user named the session "
                 "themselves, ask before renaming. If nothing changed, ignore this and do not mention it.",
    },
}


def _text(key: str) -> str:
    return TEXT.get(LANG, TEXT["en"])[key]


def how_to_rename() -> str | None:
    override = _env("TITLE_NUDGE_TOOL_HINT")
    if override:
        return override
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "claude-desktop":
        return _text("desktop")
    if os.environ.get("CLAUDE_CODE_ENVIRONMENT_KIND") == "bridge":
        return _text("bridge")
    return None  # plain terminal session: no known title tool, stay silent


def main() -> None:
    if _env("TITLE_NUDGE_DISABLED") == "1":
        return
    how = how_to_rename()
    if not how:
        return
    sys.stdin.reconfigure(encoding="utf-8-sig")
    data = json.loads(sys.stdin.read() or "{}")
    if not isinstance(data, dict):
        return
    sid = str(data.get("session_id") or "").strip()
    if not sid or "/" in sid or sid.startswith("."):
        return
    state_dir = Path(
        _env("TITLE_NUDGE_STATE_DIR")
        or Path.home() / ".local/state/claude-session-hooks/title-nudge"
    ).expanduser()
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / f"{sid}.json"
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return  # follow regular state files through links, but skip pipes
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    prompts = int(state.get("prompts", 0)) + 1
    last = float(state.get("last_nudge", 0) or 0)
    now = time.time()
    try:
        first = int(_env("TITLE_NUDGE_FIRST", "2"))
    except ValueError:
        first = 2
    try:
        minutes = float(_env("TITLE_NUDGE_MINUTES", "60"))
    except ValueError:
        minutes = 60
    if not math.isfinite(minutes):
        minutes = 60
    due = prompts >= first and (last == 0 or now - last >= 60 * minutes)
    path.write_text(json.dumps({"prompts": prompts, "last_nudge": now if due else last}), encoding="utf-8")
    if due and sys.stdout is not None:
        with sys.stdout:  # close here so a failed flush cannot recur at interpreter shutdown
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": _text("nudge").format(how=how),
            }}, ensure_ascii=False))
    _cleanup(state_dir, now)


def _cleanup(state_dir: Path, now: float) -> None:
    """Forget sessions idle for a week. Best effort per file: another session may
    delete the same file concurrently, which must never affect the reminder."""
    for old in state_dir.glob("*.json"):
        try:
            if now - old.stat().st_mtime > 7 * 86400:
                old.unlink(missing_ok=True)
        except OSError:
            continue


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # never block the user's prompt
