"""Synthetic chat archives, timestamps and credentials only."""
import contextlib
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stats.py"


def test_stats(tmp_path):
    if str(SCRIPT.parent) not in sys.path:
        sys.path.insert(0, str(SCRIPT.parent))
    import common

    tmp = tmp_path.resolve()
    root = tmp / ".local/share/chat-export"
    sub = root / "nested"
    sub.mkdir(parents=True)
    empty = tmp / "empty"
    empty.mkdir()

    def cli(*args, code=0):
        result = subprocess.run([sys.executable, SCRIPT, *args], cwd=tmp, capture_output=True,
                                encoding="utf-8", env=dict(os.environ, HOME=str(tmp)), timeout=10)
        assert result.returncode == code, (args, result.stderr)
        if code:
            assert not result.stdout and "error:" in result.stderr and "Traceback" not in result.stderr
        return result.stdout

    def report(*args):
        return json.loads(cli("--json", *args))

    def snapshot():
        return {p: (p.lstat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest()
                    if not p.is_symlink() and p.is_file() else None) for p in [root, *root.rglob("*")]}

    def turn(user, answer):
        return dict(user=user, assistant=[answer])

    early = "2027-01-01T01:59:59.999999998+02:00"
    late = "2026-12-31T23:59:59.999999999Z"
    secret = "sk-" + "z" * 30
    hostile = "=x|[a]`<b>\nNext\x1b\u202e " + secret + " /synthetic/private"
    first = sub / "first.md"
    first.write_text(common.render("cursor-cli", "z", [
        turn("混合foo_bar42", "あカ한 café"), turn("solo", "  "), turn("x" * 60001, "ignored")
    ], timestamp=early, title=hostile))
    pair = [turn("uniqueBody", "reply")]
    for name, sid, source, stamp, title in (
        ("b", "b", "cursor-app", late, "+formula"),
        ("c", "a", "cursor-app", late, "-formula"),
        ("d", "a", "claude", late, "@formula"),
        ("e", "f", "claude", early, "  =formula"),
        ("f", "g", "claude", "2027-01-01", "plain"),
        ("g", secret, "claude", "invalid", "\tformula"),
    ):
        (root / (name + ".md")).write_text(common.render(source, sid, pair, timestamp=stamp, title=title))
    partial = common.render("claude", "partial", [turn("", "one two three")])
    (root / "partial.md").write_text(partial.replace("turns: 1", "turns: 2"))
    (root / "broken.md").write_text(partial.split("**Assistant:**")[0])
    (root / "bad.md").write_bytes(partial.encode() + b"\xff")
    (root / "link.md").symlink_to(first)
    (root / "loop").symlink_to(root)
    (tmp / "alias").symlink_to(root)
    (tmp / "outside").symlink_to(empty)
    (tmp / "dangling").symlink_to(tmp / "missing")
    os.link(first, tmp / "hard.md")
    os.mkfifo(tmp / "pipe")
    before = snapshot()

    raw = cli("--json")
    assert raw == cli(root, "--format", "json") == cli(root, first, first, tmp / "hard.md", "--json")
    data = json.loads(raw)
    assert data["schema_version"] == 1 and "generated_at" not in data and data["definitions"]
    for private in (secret, "/synthetic", "uniqueBody", "first.md", "broken.md", str(root), "\x1b", "\u202e"):
        assert private not in raw
    assert "<REDACTED_APIKEY>" in raw and "<ABSOLUTE_PATH>" in raw
    chars = len("混合foo_bar42あカ한 cafésolo")
    assert data["totals"] == dict(
        files_scanned=10, sessions=8, messages=16, user_messages=8, assistant_messages=8,
        words=23, chars=chars + 6 * len("uniqueBodyreply") + len("one two three"),
        skipped_turns=1, incomplete_sessions=1, undated_sessions=2, skipped_files=2,
        warnings=dict(symlinks=2, unreadable_entries=0, unreadable_directories=0,
                      incomplete_sessions=1, invalid_or_unreadable_files=2))
    assert list(data["by_source"]) == ["claude", "cursor-app", "cursor-cli"]
    assert data["by_source"]["cursor-cli"] == dict(
        sessions=1, messages=3, user_messages=2, assistant_messages=1, words=8, chars=chars,
        earliest=early, latest=early)
    assert data["by_source"]["cursor-app"]["sessions"] == 2
    assert data["date_range"] == dict(earliest=early, latest="2027-01-01")
    assert data["timeline"] == dict(group_by="month", buckets=[
        dict(period="2026-12", sessions=5, messages=11, words=16),
        dict(period="2027-01", sessions=1, messages=2, words=2)])
    assert report("--group-by", "week")["timeline"]["buckets"] == [
        dict(period="2026-W53", sessions=6, messages=13, words=18)]
    assert [r["period"] for r in report("--group-by", "day")["timeline"]["buckets"]] == [
        "2026-12-31", "2027-01-01"]
    assert report("--since", early, "--until", late)["totals"]["sessions"] == 5
    assert report("--since", late, "--until", "2026-12-31")["totals"]["sessions"] == 3
    assert report("--since", "2027-01-01")["totals"]["undated_sessions"] == 0
    assert report("--source", "CURSOR")["totals"]["sessions"] == 3
    assert report("--source", "cursor-cli,other", "--source", "none")["totals"]["sessions"] == 1
    top = report("--include-paths", "--no-titles")["top_sessions"]
    assert [r["path"] for r in top] == [
        "nested/first.md", "f.md", "c.md", "d.md", "b.md", "e.md", "g.md", "partial.md"]
    assert all("title" not in row and row["rank"] == i for i, row in enumerate(top, 1))
    assert top[-2]["timestamp"] is None and top[-2]["session_id"] == "<REDACTED_APIKEY>"
    assert report(first, "--include-paths")["top_sessions"][0]["path"] == "first.md"
    assert report("--top", "0")["top_sessions"] == []
    assert report("--top", "1")["top_sessions"] == data["top_sessions"][:1]
    assert report(empty)["totals"]["sessions"] == 0

    plain = cli()
    assert all(label in plain for label in ("Totals", "By source", "Timeline", "Top sessions", "Warnings"))
    md = cli("--format", "markdown")
    assert r"\=x\|\[a\]\`\<b\> Next" in md and "## By source" in md
    sheet = cli("--format", "csv")
    for output in (plain, md, sheet):
        assert not any(s in output for s in (secret, "/synthetic", "uniqueBody", "\x1b", "\u202e", "bad.md"))
    rows = list(csv.DictReader(io.StringIO(sheet)))
    assert {row["section"] for row in rows} == {"total", "source", "timeline", "top"}
    titles = [row["title"] for row in rows if row["section"] == "top"]
    assert titles[0].startswith("'=x") and set(titles[2:7]) == {
        "'-formula", "'@formula", "'+formula", "'  =formula", "' formula"}
    assert any(r["name"] == "messages" and r["value"] == "16" for r in rows)

    dest = tmp / "stats.json"
    assert not cli("--json", "--out", dest)
    assert dest.read_text() == raw and dest.stat().st_mode & 0o777 == 0o600
    for target in (dest, "dangling", "alias", "hard.md", "pipe", "empty", "outside/file",
                   root / "new", sub / "new", first, "missing/file"):
        cli(empty, root, "--out", target, code=2)
    assert dest.read_text() == raw and not list(empty.iterdir())
    for args in (("alias",), ("alias/nested",), (root / "link.md",), ("missing",), (dest,),
                 ("--top", "-1"), ("--since", "2027-02-29"), ("--until", "bad"),
                 ("--since", late, "--until", early), ("--json", "--format", "text")):
        cli(*args, code=2)
    assert snapshot() == before

    # Equal message counts put more words first, even with an older timestamp.
    odd = tmp / os.fsdecode(b"odd-\xff.md")
    odd.write_text(common.render("demo", "demo", [turn("more words", "here")], timestamp=early))
    row = report(root / "f.md", odd, "--include-paths")["top_sessions"][0]
    assert row["words"] == 3 and row["path"] == r"odd-\udcff.md"

    import stats

    # Direct files protect their parent without adding siblings to the scan.
    other = empty / "second.md"
    other.write_text(partial)
    (empty / "child").mkdir()
    for roots, target in (
        ((first,), sub / "report"), ((other,), empty / "child/report"),
        ((first, empty), sub / "report"), ((root, other), empty / "report"),
        ((other, root), empty / "report"), ((empty, first), sub / "report"),
    ):
        cli(*roots, "--out", target, code=2)
        assert not target.exists()
    assert report(first, empty)["totals"]["sessions"] == 2
    cli(root, "--out", tmp / "outside/child/report.json", code=2)
    assert not list((empty / "child").iterdir())
    assert dest.stat().st_nlink == 1

    def in_process(*args, code=0):
        output = io.BytesIO()
        with contextlib.redirect_stdout(types.SimpleNamespace(buffer=output, fileno=lambda: 1, flush=lambda: None)), contextlib.redirect_stderr(io.StringIO()):
            try:
                result = stats.main(["--json", *map(str, args)])
            except SystemExit as error:
                result = error.code
        assert result == code
        if not code:
            return json.loads(output.getvalue())

    real_link, real_open, real_stat = os.link, os.open, os.stat
    publish = tmp / "publish"
    publish.mkdir()
    target = publish / "report"

    def compete(src, dst, **kwargs):
        assert kwargs["src_dir_fd"] == kwargs["dst_dir_fd"] and not kwargs["follow_symlinks"]
        target.write_text("concurrent")
        real_link(src, dst, **kwargs)

    with mock.patch.object(os, "link", compete):
        in_process(first, "--out", target, code=2)
    assert list(publish.iterdir()) == [target] and target.read_text() == "concurrent"

    def substitute(src, dst, **kwargs):
        real_link(src, dst, **kwargs)
        # Substitute a different inode with the expected link count.
        (publish / dst).unlink()
        real_link(target, publish / dst)

    replacement = publish / "replacement"
    with mock.patch.object(os, "link", substitute):
        in_process(first, "--out", replacement, code=2)
    assert replacement.samefile(target) and not list(publish.glob(".stats-*"))

    # An alias need not have any lexical relationship to the archive.
    with stats.open_directory(publish) as fd:
        protected = {stats.identity(tmp.stat())}
        try:
            stats.check_ancestry(fd, protected)
        except ValueError:
            pass
        else:
            raise AssertionError("missed protected ancestor inode")

    moving = tmp / "moving"
    moving.mkdir()

    def relocate(name, flags, *args, **kwargs):
        fd = real_open(name, flags, *args, **kwargs)
        if flags & os.O_CREAT:
            moving.rename(empty / "moved")
        return fd

    with mock.patch.object(os, "open", relocate):
        in_process(other, "--out", moving / "report", code=2)
    assert not list((empty / "moved").iterdir())

    archive = tmp / "race"
    branch = archive / "branch"
    branch.mkdir(parents=True)
    (branch / "file.md").write_text(partial)
    (publish / "file.md").write_text(common.render("outside", "outside", pair))

    def swap(name, flags, *args, **kwargs):
        if name == "file.md":
            assert kwargs.get("dir_fd") is not None and flags & os.O_NOFOLLOW
            branch.rename(tmp / "original")
            branch.symlink_to(publish)
        return real_open(name, flags, *args, **kwargs)

    with mock.patch.object(os, "open", swap):
        safe = in_process(archive)
    assert branch.is_symlink() and list(safe["by_source"]) == ["claude"]

    branch.unlink()
    (tmp / "original").rename(branch)

    def swap_before_descent(name, flags, *args, **kwargs):
        if name == "branch":
            assert kwargs.get("dir_fd") is not None and flags & os.O_NOFOLLOW
            branch.rename(tmp / "original")
            branch.symlink_to(publish)
        return real_open(name, flags, *args, **kwargs)

    with mock.patch.object(os, "open", swap_before_descent):
        safe = in_process(archive)
    assert branch.is_symlink() and not safe["by_source"]

    def missing(name, *args, **kwargs):
        if name == "second.md" and kwargs.get("dir_fd") is not None:
            raise FileNotFoundError
        return real_stat(name, *args, **kwargs)

    with mock.patch.object(os, "stat", missing):
        totals = in_process(empty)["totals"]
    assert totals["files_scanned"] == totals["skipped_files"] == 1

    headers = tmp / "headers"
    headers.mkdir()
    title = 'quoted "demo": ---\n---\nnext'
    valid = common.render("demo", "demo", pair, title=title)
    (headers / "valid.md").write_text(valid)
    for i, line in enumerate(("---!\n## Turn 1\n**User:**\ntitle: leaked", "title: leaked",
                              "other: leaked", "## Turn 1", "**Assistant:**", "cwd:bad", "")):
        (headers / f"{i}.md").write_text(valid.replace("\n---\n", f"\n{line}\n---\n", 1))
    checked = report(headers)
    assert checked["totals"]["warnings"]["invalid_or_unreadable_files"] == 7
    assert checked["totals"]["sessions"] == 1 and "leaked" not in str(checked)
    assert checked["top_sessions"][0]["title"] == title.replace("\n", " ")

    privacy = tmp / "privacy"
    privacy.mkdir()
    email = "demo@example.test"
    sensitive = "密钥" + secret + " _" + secret + " pre" + secret + " " + email
    (privacy / (sensitive + ".md")).write_text(common.render(
        sensitive, sensitive, pair, title=sensitive + " path:/synthetic/My Folder/private.md"))
    (privacy / "space.md").write_text(common.render(
        "path:/synthetic/private", "/synthetic/My Folder/private.md", pair, title="/synthetic/My Folder/private.md"))
    raw = cli(privacy, "--json", "--include-paths")
    assert all(part not in raw for part in (secret, email, "synthetic", "Folder", "private.md"))
    masked = next(r for r in json.loads(raw)["top_sessions"] if r["path"] != "space.md")
    for field in ("session_id", "title", "source", "path"):
        assert "<REDACTED_EMAIL>" in masked[field] and masked[field].count("<REDACTED_APIKEY>") == 3
    selector = "AKIA" + "Z" * 16
    filtered = cli(root, "--source", selector + ",CLAUDE", "--source", "claude", "--json")
    filters = json.loads(filtered)["filters"]
    assert selector.lower() not in filtered.lower() and "source" not in filters and filters["source_count"] == 2

    collisions = tmp / "collisions"
    collisions.mkdir()
    for index, name in enumerate("babaac"):
        (collisions / f"{index}.md").write_text(common.render("token=" + name, name, pair))
    base = "token=<REDACTED_ASSIGNMENT>"
    labels = [base, base + " #2", base + " #3"]
    grouped = report(collisions)
    assert {k: v["sessions"] for k, v in grouped["by_source"].items()} == dict(zip(labels, (3, 2, 1)))
    assert all(row["source"] == labels["abc".index(row["session_id"])] for row in grouped["top_sessions"])
    for fmt in ("text", "markdown", "csv"):
        rendered = cli(collisions, "--format", fmt, "--top", "0").replace("\\", "")
        assert rendered.count(base) == 3 and all(label in rendered for label in labels)
    for limit in (0, 1, 4):
        limited = report(collisions, "--top", str(limit))
        assert limited["top_sessions"] == grouped["top_sessions"][:limit] and limited["totals"] == grouped["totals"]

    formulas = tmp / "formulas"
    formulas.mkdir()
    for prefix in ("\t", "\r", "  =", " +", " -", " @"):
        value = prefix + "formula"
        # Literal CR would split an unquoted header line.
        raw_field = value.replace("\r", "\t")
        (formulas / (value + ".md")).write_text(common.render(raw_field, raw_field, pair, title=value))
    rows = list(csv.DictReader(io.StringIO(cli(formulas, "--format", "csv", "--include-paths"))))
    top = [r for r in rows if r["section"] == "top"]
    assert len(top) == 6 and all(r[k].startswith("'") for r in top for k in ("source", "session_id", "title", "path"))
    assert all(r["source"].startswith("'") for r in rows if r["section"] == "source")

    body = "a\u0301b a\u093eb a\u20ddb ｶﾞﾅ 𠀀𰀀"
    unicode_file = tmp / "words.md"
    unicode_file.write_text(common.render("demo", "words", [turn(body, "")]))
    counts = report(unicode_file)["totals"]
    assert counts["words"] == 7 and counts["chars"] == len(body)
