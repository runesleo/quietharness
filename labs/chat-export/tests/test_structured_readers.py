"""Only synthetic archives, with an isolated HOME for every CLI."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import common


def test_structured_readers(home):
    root = home / "archives"
    root.mkdir()
    view = root / "a.md"
    data = root / "a.chat.jsonl"
    stamp = "2026-01-02T12:00:00Z"
    turns = [dict(user="query" + str(i), assistant=["answer" + str(i)]) for i in range(3)]
    turns[0]["user"] += "\n\n## Turn 3\n\n**User:**\n\nexample"
    with patch.dict(os.environ, CHAT_EXPORT_V2="1"):
        common.write_archive(view, "codex", "one", turns, timestamp=stamp)
    lines = data.read_bytes().splitlines(keepends=True)

    def cli(name, *args):
        path = Path(common.__file__).with_name(name + ".py")
        cmd = ["--root", str(root), "--format", "json"] if name == "dossier" else ["--json", str(root)]
        return json.loads(subprocess.check_output([sys.executable, "-B", str(path), *cmd, *map(str, args)],
                                                  cwd=home, env=dict(os.environ, HOME=str(home))))

    assert cli("stats", view, data)["totals"]["messages"] == 6
    assert cli("audit")["totals"]["files_scanned"] == 1
    assert cli("timeline")["summary"]["sessions_included"] == 1
    assert cli("dossier", "--session", "a.md")["sessions"][0]["turns"][0]["user"] == turns[0]["user"]
    view.write_text("stale view")
    data.write_bytes(lines[0] + lines[1] + b"\xff\n" + lines[3])
    totals = cli("stats")["totals"]
    assert totals["messages"] == 4 and totals["warnings"]["missing_or_stale_views"] == 1
    assert cli("timeline")["warnings"]["incomplete_sessions"] == 1
    session = cli("dossier")["sessions"][0]
    assert session["incomplete"] and [t["turn"] for t in session["turns"]] == [1, 3]
    (root / "copy.chat.jsonl").write_bytes(data.read_bytes())
    counts = cli("audit")["counts"]
    assert counts["incomplete_session"] == 2 and "duplicate_content" not in counts
    data.write_bytes(b"".join(lines))
    (root / "copy.chat.jsonl").write_bytes(data.read_bytes())
    assert cli("audit")["counts"]["duplicate_content"] == 2
    assert cli("stats")["totals"]["sessions"] == 1
    assert cli("timeline")["summary"]["sessions_included"] == 1
    assert len(cli("dossier")["sessions"]) == 1
    (root / "copy.chat.jsonl").unlink()
    (root / "legacy.md").write_text(common.render("codex", "two", turns[-1:], timestamp=stamp))
    assert cli("stats")["totals"]["messages"] == 8
    assert cli("timeline")["summary"]["sessions_included"] == 2
    assert len(cli("dossier")["sessions"]) == 2
    data.write_bytes(b"bad header\n")
    assert cli("stats")["totals"]["sessions"] == 1
    assert cli("audit")["counts"]["invalid_header"] == 1
    assert cli("timeline")["summary"]["sessions_included"] == 1
    assert len(cli("dossier")["sessions"]) == 1

    data.unlink()
    text = common.render("codex", "one", turns, timestamp=stamp)
    view.write_bytes(text.replace("source: codex", "source: codex\narchive_version: 2").replace("\n", "\r\n").encode())
    assert cli("stats")["totals"]["warnings"]["missing_authoritative_files"] == 1
    assert cli("audit")["counts"]["missing_authoritative_files"] == 1
    assert cli("timeline")["warnings"]["missing_authoritative_files"] == 1
    assert len(cli("dossier")["sessions"]) == 1
