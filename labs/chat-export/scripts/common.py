"""Shared pieces for the chat exporters: turn grouping, redaction, markdown rendering, watermark."""
import json
import os
import re
from pathlib import Path

# Exports are private conversations: every directory and file this process creates is owner-only.
os.umask(0o077)

DEST_ROOT = Path.home() / ".local/share/chat-export"

# A turn this large is almost always a pasted log or file; skip it rather than cut it mid-thought.
MAX_TURN_CHARS = 60_000

# Credentials are redacted before anything touches disk. Most specific patterns first.
REDACTIONS = [
    # Complete multi-line PEM private keys (RSA, EC, OpenSSH, PKCS#8, encrypted).
    # Stop at another BEGIN marker to avoid eating unrelated chat text.
    (re.compile(
        r"-----BEGIN (?P<kind>(?:[A-Z0-9-]+ )*PRIVATE KEY)-----"
        r"(?:(?!-----BEGIN (?:[A-Z0-9-]+ )*PRIVATE KEY-----)[\s\S])*?"
        r"-----END (?P=kind)-----"
    ), "<REDACTED_PRIVKEY>"),
    (re.compile(r"0x[a-fA-F0-9]{64}\b"), "<REDACTED_PRIVKEY>"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"), "<REDACTED_APIKEY>"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}"), "<REDACTED_GHTOKEN>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "<REDACTED_GHTOKEN>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<REDACTED_AWSKEY>"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "<REDACTED_SLACK>"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/-]{20,}=*"), r"\1 <REDACTED>"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:SECRET|PASSWORD|PRIVATE_KEY|API_KEY|TOKEN)[A-Z0-9_]*)\s*=\s*\S+"),
     r"\1=<REDACTED>"),
    (re.compile(r"[A-Za-z0-9+/]{300,}={0,2}"), "<REDACTED_BLOB>"),
]


def redact(text):
    for pattern, repl in REDACTIONS:
        text = pattern.sub(repl, text)
    return text


def group_turns(messages):
    """messages: [(role, text)] in order. A user text opens a turn; every reply until the next user text
    belongs to it. Keeping all replies matters: newer agents stream progress notes before the final answer."""
    turns, current = [], None
    for role, text in messages:
        text = (text or "").strip()
        if not text:
            continue
        if role == "user":
            if current and current["assistant"]:
                turns.append(current)
            current = {"user": text, "assistant": []}
        elif role == "assistant" and current is not None:
            current["assistant"].append(text)
    if current and current["assistant"]:
        turns.append(current)
    return turns


def render(source, session_id, turns, *, title="", timestamp="", cwd="", source_file=""):
    lines = [
        "---",
        f"session_id: {session_id}",
        f"source: {source}",
        f"title: {json.dumps(title or '', ensure_ascii=False)}",
        f"timestamp: {timestamp or ''}",
        f"cwd: {cwd or ''}",
        f"turns: {len(turns)}",
        f"source_file: {source_file}",
        "---",
        "",
        f"# {source} {title or str(session_id)[:8]}",
        "",
    ]
    for i, turn in enumerate(turns, 1):
        assistant = "\n\n".join(turn["assistant"])
        if len(turn["user"]) + len(assistant) > MAX_TURN_CHARS:
            lines.append(f"## Turn {i} (skipped: exceeds {MAX_TURN_CHARS} chars)\n")
            continue
        lines += [f"## Turn {i}", "", "**User:**", "", redact(turn["user"]), "",
                  "**Assistant:**", "", redact(assistant), ""]
    return "\n".join(lines)


def file_sig(*paths):
    """mtime+size of each existing path: cheap change detection for the watermark."""
    return ":".join(f"{p.stat().st_mtime_ns}/{p.stat().st_size}" for p in paths if p.exists())


class Watermark:
    """Per-source {key: signature} file so reruns only touch what changed."""

    def __init__(self, dest, full=False):
        self.path = dest / ".watermark.json"
        try:
            self.state = {} if full else json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            self.state = {}

    def unchanged(self, key, sig):
        return self.state.get(key) == sig

    def mark(self, key, sig):
        self.state[key] = sig

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.state, indent=0))
        # Tighten directories left world-readable by an earlier run; new ones already get 0700 from the umask.
        # Only the export dir itself and the default root; never a parent the user pointed --dest into.
        self.path.parent.chmod(0o700)
        if self.path.parent.parent == DEST_ROOT:
            DEST_ROOT.chmod(0o700)


def _private_replace(path, data):
    import tempfile
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def write_archive(path, source, session_id, turns, **metadata):
    """Opt in on new exports only. Never silently demote an existing v2 pair."""
    import hashlib
    sibling = path.with_suffix(".chat.jsonl")
    if os.environ.get("CHAT_EXPORT_V2") != "1" and not os.path.lexists(sibling):
        path.write_text(render(source, session_id, turns, **metadata), encoding="utf-8")
        return
    meta = {k: redact(str(metadata.get(k) or "")) for k in ("title", "timestamp", "cwd", "source_file")}
    source, session_id = redact(str(source)), redact(str(session_id))
    view = render(source, session_id, turns, **meta).replace("---\n", "---\narchive_version: 2\n", 1).encode()
    header = dict(meta, type="session", version=2, source=source, session_id=session_id,
                  turns=len(turns), view_sha256=hashlib.sha256(view).hexdigest())
    rows = [json.dumps(header, ensure_ascii=False)]
    for n, t in enumerate(turns, 1):
        answer = "\n\n".join(t["assistant"])
        row = dict(type="turn", turn=n)
        if len(t["user"]) + len(answer) > MAX_TURN_CHARS:
            row["skipped"] = True
        else:
            parts = [redact(part) for part in t["assistant"]]
            safe = redact(answer)
            # A secret may span streamed replies. Prefer whole-answer redaction.
            row.update(user=redact(t["user"]), assistant=parts if "\n\n".join(parts) == safe else [safe])
        rows.append(json.dumps(row, ensure_ascii=False))
    _private_replace(sibling, ("\n".join(rows) + "\n").encode())
    _private_replace(path, view)
