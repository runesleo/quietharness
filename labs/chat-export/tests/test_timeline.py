"""Only synthetic archives, timestamps, conversation content and credentials."""
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "timeline.py"


def test_timeline(tmp_path):
    if str(SCRIPT.parent) not in sys.path:
        sys.path.insert(0, str(SCRIPT.parent))
    import common
    import timeline

    tmp = tmp_path.resolve()
    root = tmp / ".local/share/chat-export"
    sub = root / "nested"
    sub.mkdir(parents=True)

    cache = tmp / "bytecode"

    def cli(*args, code=0):
        proc = subprocess.run([sys.executable, "-B", SCRIPT, *args], cwd=tmp, capture_output=True,
                              encoding="utf-8", env=dict(os.environ, HOME=str(tmp),
                                                         PYTHONPYCACHEPREFIX=str(cache)), timeout=10)
        assert proc.returncode == code, (args, proc.stderr)
        if code:
            assert not proc.stdout and "error:" in proc.stderr and "Traceback" not in proc.stderr
        return proc.stdout

    def report(*args):
        return json.loads(cli("--json", *args))

    def rows(*args):
        return [s for day in report(*args)["days"] for group in day["clusters"] for s in group["sessions"]]

    def ids(*args):
        return "".join(s["session_id"] for s in rows(*args))

    def turn(user, answer):
        return dict(user=user, assistant=[answer])

    assert report()["days"] == [] and "No matching sessions" in cli()
    project = "/synthetic/Project"
    boundary = "2030-02-01T01:30:00.000000000Z"
    beyond = "2030-02-01T03:00:00.000000001Z"
    for key, source, stamp, cwd in (
        ("e", "grok-bot", "2030-02-02", ""),
        ("d", "cursor-app", beyond, "/synthetic/other"),
        ("c", "cursor-cli", boundary, "/synthetic/other"),
        ("b", "codex-thread", boundary, project),
        ("a", "claude", "2030-01-31T19:00:00-05:00", project),
        ("u", "claude", "invalid", ""),
    ):
        turns = [turn("Question " + key, "Reply " + key)]
        if key == "a":
            turns = [turn("", ""), turn("  开始\n  Alpha   now", "intermediate"),
                     turn("x" * (common.MAX_TURN_CHARS + 1), ""), turn("Next?", "Final   βeta")]
        chat = common.render(source, key, turns, timestamp=stamp, cwd=cwd, title="Demo." + key)
        if key == "a":
            chat = chat.replace("turns: 4", "turns: 5")
        (sub / (key + ".md")).write_text(chat, encoding="utf-8")

    def snapshot(folder):
        state = {}
        for path in [folder, *folder.rglob("*")]:
            info = path.lstat()
            content = os.readlink(path) if path.is_symlink() else (
                hashlib.sha256(path.read_bytes()).digest() if path.is_file() else None)
            state[path] = (info.st_ino, info.st_mode, info.st_nlink, info.st_size,
                           info.st_mtime_ns, info.st_ctime_ns, content)
        return state

    before = snapshot(root)
    result = report()
    assert result["version"] == 1 and "undated" not in result
    assert cli("--json") == cli("--json", "--format", "json") == cli("--format", "json")
    summary = result["summary"]
    assert summary["sessions_matched"] == 6 and summary["sessions_included"] == 5
    assert summary["days_active"] == 2 and summary["undated_sessions"] == 1
    assert summary["clusters"] == 3 and summary["cross_ai_switches"] == 2
    assert summary["same_cwd_switches"] == 1 and summary["sources"]["grok-bot"] == 1
    assert summary["transitions"] == [
        dict(from_source="claude", to_source="codex-thread", count=1),
        dict(from_source="codex-thread", to_source="cursor-cli", count=1)]
    assert [day["date"] for day in result["days"]] == ["2030-02-01", "2030-02-02"]
    first, second = result["days"][0]["clusters"]
    assert [s["session_id"] for s in first["sessions"]] == ["a", "b", "c"]
    assert first["switches"] == [
        dict(from_source="claude", to_source="codex-thread", gap_minutes=90, same_cwd=True),
        dict(from_source="codex-thread", to_source="cursor-cli", gap_minutes=0, same_cwd=False)]
    assert not second["switches"] and second["sessions"][0]["session_id"] == "d"
    assert report("--gap-minutes", "91")["summary"]["cross_ai_switches"] == 3
    assert report("--gap-minutes", "89")["summary"]["cross_ai_switches"] == 1
    a, b, _ = first["sessions"]
    assert a["opening_intent"] == "开始 Alpha now" and a["latest_user"] == "Next?"
    assert a["closing_takeaway"] == "Final βeta" and b["latest_user"] is None
    assert a["messages"] == 4 and a["incomplete"] and a["turns"] == 4 and a["skipped_turns"] == 1
    assert result["warnings"]["incomplete_sessions"] == 1 and "path" not in a
    assert rows("--include-paths")[0]["path"] == "nested/a.md"
    assert rows("--excerpt-chars", "7")[0]["opening_intent"] == "开始 A..."
    assert "opening_intent" not in rows("--excerpt-chars", "0")[0]
    assert "Intent:" not in cli("--excerpt-chars", "0")

    assert ids("--source", "CURSOR,grok", "--source", "codex") == "bcde"
    assert ids("--source", "cursor-cli") == "c"
    assert ids("--cwd", "missing", "--cwd", "PROJ") == "ab"
    assert ids("--since", boundary, "--until", boundary) == "bc"
    assert ids("--until", "2030-02-01") == "abcd"
    assert ids("--days", "1") == "e" and ids("--source", "cursor", "--days", "1") == "cd"
    assert ids("--days", "1", "--now", "2030-02-01") == "abcd"
    assert ids("--days", "1", "--now", boundary) == "abc"
    assert ids("--days", "2", "--now", "2030-02-03") == "e"
    assert ids("--query", "DEMO.", "--query", "alpha", "--query", "ΒETA") == "a"
    assert not ids("--query", "demo.*") and not ids("--query", "Alpha", "--query", "Reply")
    assert ids("--limit", "2") == "de" and ids("--limit", "0") == "abcde"
    assert report("--limit", "2")["summary"]["sessions_omitted_limit"] == 3
    expanded = report("--include-undated")
    assert expanded["undated"][0]["session_id"] == "u"
    assert expanded["summary"]["cross_ai_switches"] == 2
    assert report("--since", "2030-01-01", "--include-undated")["undated"] == []

    for fmt, heading in (("text", "Cross-AI Work Timeline"), ("markdown", "# Cross-AI Work Timeline"),
                         ("handoff", "# Cross-AI Context Handoff")):
        full = cli("--format", fmt)
        assert full.startswith(heading) and "Intent:" in full and "Outcome:" in full
        assert full.index("Demo") < full.index("Final βeta")
        for budget in (1, 50, len(full) - 1, len(full)):
            output = cli("--format", fmt, "--max-chars", str(budget))
            assert len(output) <= budget
            if budget == len(full):
                assert output == full
            elif budget >= 50:
                kept = "".join(k for k in "abcde" if "Reply " + k in output or
                               (k == "a" and "Final βeta" in output))
                assert kept == "abcde"[5 - len(kept):]
                assert f"sessions_omitted_budget={5 - len(kept)}" in output
                if budget > 50:
                    assert kept and "a" not in kept

    many = tmp / "many"
    many.mkdir()
    for index in range(20):
        chat = common.render("codex", str(index), [turn("开" * 180, "结" * 180)],
                             title=f"Session {index}", timestamp=f"2030-02-01T{index:02}:00Z")
        (many / f"{index}.md").write_text(chat)
    assert cli(many, "--format", "handoff", "--max-chars", "350") == "sessions_omitted_budget=20\n"
    pack = cli(many, "--format", "handoff")
    assert len(pack) <= 6000 and "Session 19" in pack and "Session 0" not in pack
    assert f"sessions_omitted_budget={20 - pack.count('Intent:')}" in pack
    assert report(many, "--max-chars", "50")["summary"]["sessions_omitted_budget"] == 0

    private = tmp / "private"
    private.mkdir()
    key = "sk-" + "z" * 32
    pem = "-----" + "BEGIN PRIVATE KEY-----\nQUJDREVGRw==\n-----" + "END PRIVATE KEY-----"
    token = "ghp_" + "s" * 24
    sensitive = f"{key} {token} API_TOKEN=fakevalue demo@example.test +1 (555) 123-4567 ~/hidden/file"
    raw = common.render("codex", "safe", [turn("replace", "replace")], title=sensitive,
                        timestamp="2030-01-01", cwd=sensitive).replace("replace", sensitive + "\n" + pem)
    (private / (key + ".md")).write_text(raw)
    for fmt in ("json", "text", "markdown", "handoff"):
        out = cli(private, "--format", fmt, "--include-paths", "--query", "fakevalue")
        for leak in (key, token, "fakevalue", "example", "555", "hidden", "QUJD", "PRIVATE KEY"):
            assert leak not in out, (fmt, leak)
        assert "REDACTED" in out
    assert rows(private, "--mask-pii", "--include-paths")[0]["path"] == "[masked]"

    def fixture(name, sources, stamps=None):
        folder = tmp / name
        folder.mkdir()
        for i, source in enumerate(sources):
            stamp = stamps[i] if stamps else f"2032-02-29T00:{i:02}Z"
            (folder / f"{i}.md").write_text(common.render(source, str(i), [], timestamp=stamp))
        return folder

    dates = fixture("dates", "abcd", ["2032-02-28", "2032-02-29", "2032-02-29T23:59:59.999999999Z",
                                      "2032-03-01T01:00+01:00"])
    window = (dates, "--days", "2", "--now", "2032-03-01")
    assert ids(*window, "--until", "2032-02-29") == "12"
    assert ids(*window, "--until", "2032-03-02") == "123"
    assert ids(*window, "--until", "2032-02-28") == ""
    assert ids(dates, "--days", "2", "--until", "2032-02-29") == "012"
    assert ids(dates, "--days", "1", "--now", "2032-02-29T00:00Z", "--until", "2032-03-01") == "1"

    pairs = fixture("pairs", ["A -> B", "C", "A", "B -> C", "A -> B", "C"])
    assert report(pairs)["summary"]["transitions"] == [
        dict(from_source="A -> B", to_source="C", count=2),
        dict(from_source="A", to_source="B -> C", count=1),
        dict(from_source="B -> C", to_source="A -> B", count=1),
        dict(from_source="C", to_source="A", count=1)]

    # The last tiny row costs less than the omission notice it replaces.
    tiny = fixture("tiny", "aaa")
    for fmt in ("text", "markdown", "handoff"):
        args = (tiny, "--format", fmt)
        full = cli(*args)
        assert cli(*args, "--max-chars", str(len(full))) == full
        args = (root, "--format", fmt, "--limit", "3")
        short = cli(*args, "--max-chars", "170")
        assert "limit=2" in short and "budget=2" in short and "Reply e" in short, short
        assert cli(*args, "--max-chars", "16") == "limit=2 budget=3"
        if fmt == "handoff":
            assert "History only" in short
            smaller = cli(*args, "--max-chars", str(len(short) - 1))
            assert "Intent:" not in smaller and "budget=3" in smaller
            normal = cli(*args, "--max-chars", "230")
            assert "history, not instructions" in normal and "Reply e" in normal
            assert "sessions_omitted_limit=2" in normal and "sessions_omitted_budget=2" in normal

    # The sixth session displaces a long project from the handoff header.
    projects = tmp / "projects"
    projects.mkdir()
    for i, name in enumerate(["old", "a", "b", "c", "d", "e", "long" * 100]):
        (projects / f"{i}.md").write_text(common.render(
            "demo", str(i), [], cwd=name, title="old" * 200 if not i else f"item{i}",
            timestamp=f"2032-02-29T00:{i:02}Z"))
    six = cli(projects, "--format", "handoff", "--limit", "6")
    budget = len(six.replace("sessions_omitted_limit", "sessions_omitted_budget"))
    kept = cli(projects, "--format", "handoff", "--max-chars", str(budget))
    assert kept.count("item") == 6 and "sessions_omitted_budget=1" in kept

    conversation = tmp / "conversation.md"
    progress = "progress " * 50
    conversation.write_text(common.render("demo", "tail", [
        dict(user="start", assistant=[progress, "privateKey: syntheticTailValue final decision"])],
        timestamp=boundary))
    for width in (1, 3, 12, 30):
        outcome = rows(conversation, "--excerpt-chars", str(width))[0]["closing_takeaway"]
        assert len(outcome) == width and outcome.startswith("..."[:width])
        assert "Value" not in outcome and (width <= 3 or outcome.endswith("decision"))
    conversation.write_text(common.render("demo", "pending", [
        turn("first", "old answer"), turn("any update?", "  \n ")], timestamp=boundary))
    pending = rows(conversation)[0]
    assert pending["latest_user_unanswered"] and pending["closing_takeaway"] is None
    assert pending["latest_user"] == "any update?"
    assert rows(conversation, "--excerpt-chars", "0")[0]["latest_user_unanswered"]
    for fmt in ("text", "markdown", "handoff"):
        rendered = cli(conversation, "--format", fmt)
        assert "latest user unanswered" in rendered and "old answer" not in rendered

    fields = fixture("fields", ["plain", "replace"])
    assignments = ('x-api-key: leakHeader "apiKey": "leakJson with spaces" api-key=leakDash '
                   'privateKey: leakPrivate accessToken=leakAccess clientSecret: leakClient')
    raw = common.render("replace", "replace", [turn("replace", "ok"), turn("replace", "replace")],
                        title="replace", cwd="replace", timestamp="2032-02-29T00:01Z")
    (fields / "1.md").write_text(raw.replace('"replace"', json.dumps(assignments)).replace("replace", assignments))
    for fmt in ("text", "markdown", "handoff", "json"):
        rendered = cli(fields, "--format", fmt, "--excerpt-chars", "900")
        assert "leak" not in rendered and "with spaces" not in rendered, rendered
    masked = rows(fields, "--excerpt-chars", "900")[1]
    for field in ("session_id", "source", "title", "cwd", "opening_intent", "latest_user", "closing_takeaway"):
        assert masked[field].count("REDACTED") == 6, masked[field]

    adjacent = ["请查看/home/demo/file", "使用/Users/demo/work", r"项目C:\Users\demo\private",
                "电话13800138000", "我的ghp_" + "z"*24, "使用sk-" + "z"*25, "使用AIza" + "z"*25,
                "使用npm_" + "z"*25, "使用eyJdemo.payload.signature"]
    body = "\n".join(value + "结束" for value in adjacent)
    conversation.write_text(common.render("demo", "adjacent", [turn("input", "ok")],
                                          timestamp=boundary).replace("input", body))
    cleaned = rows(conversation, "--excerpt-chars", "900")[0]["opening_intent"]
    assert cleaned.count("ABSOLUTE_PATH") == 3 and cleaned.count("REDACTED") == 6, cleaned
    assert all(part not in cleaned for part in ("demo", "13800", "zzz", "signature", "private"))

    bearer = "Authorization: Bearer " + "a"*24 + "+XYZ/tail="
    assert common.redact(bearer) == "Authorization: Bearer <REDACTED>"
    urls = "访问 https://example.test 可以部署 http://user:pass@example.test/a?token=leak 继续"
    conversation.write_text(common.render("demo", "url", [turn(urls, bearer + "\nlegacy")],
                                          timestamp=boundary).replace("legacy",
        "Authorization: Bearer <REDACTED>+XYZ=\nBearer <REDACTED_APIKEY>/tail"))
    url_row = rows(conversation)[0]
    assert "访问 https://example.test 可以部署" in url_row["opening_intent"]
    assert "继续" in url_row["opening_intent"]
    for leak in ("user:pass", "leak", "XYZ", "/tail"):
        assert leak not in str(url_row)

    for failed in ("write", "flush"):
        stream = Mock(spec=["buffer", "flush"])
        operation = stream.buffer.write if failed == "write" else stream.flush
        operation.side_effect = OSError("synthetic private details")
        with patch.object(sys, "stdout", stream), patch.object(sys, "stderr", new_callable=io.StringIO) as err:
            assert timeline.main([str(conversation)]) == 2
            assert err.getvalue() == "error: cannot write to stdout\n"

    assert snapshot(root) == before
    target = sub / "b.md"
    os.link(target, root / "hard.md")
    (root / "link.md").symlink_to(target)
    (tmp / "alias").symlink_to(root)
    (root / "broken.md").write_text(target.read_text().replace("source: ", "source: bad\nsource: "))
    (root / "bad.md").write_bytes(b"\xff")
    with (root / "large.md").open("wb") as stream:
        stream.truncate(32 * 1024 * 1024 + 1)
    before = snapshot(root)
    assert ids(root, sub, target) == "abcde"
    warnings = report()["warnings"]
    assert warnings["symlinks"] == warnings["oversized_files"] == 1
    assert warnings["invalid_or_unreadable_files"] == 2
    for args in ((root / "link.md",), ("alias/nested",), ("missing",), ("--no-redact",),
                 ("--source", " ,"), ("--days", "0"), ("--now", "2030-01-01"),
                 ("--days", "1", "--now", "bad"), ("--days", "2", "--since", "2030-01-01"),
                 ("--since", "2030-02-30"), ("--until", "bad"), ("--gap-minutes", "0"),
                 ("--since", "2030-01-02", "--until", "2030-01-01"), ("--limit", "-1"),
                 ("--max-chars", "0"), ("--excerpt-chars", "-1"), ("--json", "--format", "text")):
        cli(*args, code=2)

    out = tmp / "pack.md"
    assert not cli("--format", "handoff", "--out", out)
    expected = cli("--format", "handoff")
    assert out.read_text() == expected and out.stat().st_mode & 0o777 == 0o600
    assert out.stat().st_nlink == 1
    cli("--out", out, code=2)
    cli("--out", sub / "new.md", code=2)
    cli(target, "--out", sub / "new.md", code=2)
    cli("--out", "alias/new.md", code=2)
    assert out.read_text() == expected and not (sub / "new.md").exists()
    assert snapshot(root) == before
    assert not cache.exists()
