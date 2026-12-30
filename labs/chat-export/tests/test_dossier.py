"""Only synthetic archive data, selectors, credentials and timestamps."""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "dossier.py"


def test_dossier(tmp_path):
    tmp = tmp_path.resolve()
    if str(SCRIPT.parent) not in sys.path:
        sys.path.insert(0, str(SCRIPT.parent))
    import common
    import dossier

    root = tmp / "archive"
    root.mkdir()

    def cli(*args, code=0):
        result = subprocess.run([sys.executable, str(SCRIPT), "--dest", "archive", *args],
                                cwd=tmp, capture_output=True, encoding="utf-8", timeout=10)
        assert result.returncode == code, result.stderr
        if code:
            assert not result.stdout and "error:" in result.stderr and "Traceback" not in result.stderr
        return result

    def report(*args):
        return json.loads(cli("--format", "json", *args).stdout)

    def ids(*args):
        return [s["session_id"] for s in report(*args)["sessions"]]

    def snapshot():
        return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest() if p.is_file() else None)
                for p in [root, *root.rglob("*")]}

    title = "Topic\n# [bad](demo) <img>\x07\u202e"
    turns = [{"user": "Alpha\n# Heading\n````\n```\n````", "assistant": ["ok\x1b\x85\u2066"]},
             {"user": "Next", "assistant": ["Beta"]},
             {"user": "x" * 60001, "assistant": ["skipped"]}]
    first = root / "one.md"
    first.write_text(common.render("cursor-cli", "first", turns, title=title, cwd="/synthetic/project",
                                   timestamp="2030-01-01T23:59:59.999999999Z", source_file="/demo/raw.db"))
    (root / "two.md").write_text(common.render("codex-thread", "second", [], title="alpha",
                                              timestamp="2030-01-02"))
    (root / "three.md").write_text(common.render("claude", "third", []))
    (root / "invalid.md").write_bytes(b"\xff")
    (tmp / "alias").symlink_to(root)
    os.link(first, tmp / "hard")
    (tmp / "dangling").symlink_to(tmp / "missing")
    (tmp / "link").symlink_to(first)
    os.mkfifo(root / "pipe.md")
    (root / "folder.md").mkdir()
    before = snapshot()
    assert ids("--max-sessions", "0") == ["second", "first", "third"]
    assert ids("topic", "alpha", "BETA", "--cwd", "missing", "--cwd", "PROJ") == ["first"]
    assert ids("--regex", "a.ph.", "--source", "CURSOR,grok", "--source", "codex") == ["second", "first"]
    mixed = report("topic", "--query", "Alpha", "--query", "Beta")
    assert mixed["filters"]["query_count"] == 3 and len(mixed["sessions"]) == 1
    assert not ids("--query", "Alpha", "missing") and not ids("Alpha", "--query", "missing")
    assert ids("--query", "Beta") == ["first"]
    assert ids("--case-sensitive", "Alpha") == ["first"] and not ids("a.ph.")
    assert ids("--since", "2030-01-01", "--until", "2030-01-01") == ["first"]
    assert ids("--session", "first", "--session", "three.md") == ["first", "third"]
    assert not ids("--session", "fir")
    limited = report("--max-sessions", "1", "--session", "unknown", "--session", "first",
                     "--session", "second")
    assert limited["summary"] == dict(sessions_matched=2, sessions_included=1, turns_included=0,
                                      truncated_sessions=0, skipped_files=1,
                                      warnings=dict(unknown_sessions=1, invalid_or_unreadable_files=1))
    assert limited["schema_version"] == 1 and limited["generated_at"].endswith("+00:00")
    selected = report("Beta", "--max-turns", "1", "--include-paths")
    session, = selected["sessions"]
    assert session["path"] == "one.md" and session["truncated"] and len(session["turns"]) == 1
    assert selected["summary"]["truncated_sessions"] == 1 and session["turns"][0]["assistant"] == "ok"
    full = report("--session", "one.md")
    assert full["sessions"][0]["turns"][-1] == dict(turn=3, skipped=True, user="", assistant="")
    for private in ("source_file", "raw.db", "one.md", "/synthetic", str(root), "'path'"):
        assert private not in str(full)
    md = cli("Topic").stdout
    assert r"Topic \# \[bad\]\(demo\) \<img\>" in md
    assert "\n    # Heading\n    ````\n    ```" in md and "### Turn 3 (skipped)" in md
    assert not any(c in md for c in "\x07\x1b\x85\u202e\u2066")
    for args in (("--since", "2030-02-30"), ("--until", "bad"), ("--regex", "["),
                 ("--root", "alias"), ("--root", "missing"), ("--max-turns", "-1"),
                 ("--max-sess", "1"), ("--source", ",")):
        cli(*args, code=2)

    dest = tmp / "bundle"
    assert not cli("--out", dest).stdout
    old = dest.stat()
    assert old.st_mode & 0o777 == 0o600 and dest.read_text().startswith("# Conversation Dossier")
    cli("--out", dest, code=2)
    assert dest.stat().st_ino == old.st_ino
    cli("--out", dest, "--force", "--format", "json")
    assert dest.stat().st_ino != old.st_ino and json.loads(dest.read_text())["sessions"]
    for unsafe in ("link", "hard", "dangling", ".", "archive/new", "archive/one.md", "alias/new",
                   "missing/out"):
        cli("--force", "--out", unsafe, code=2)
    assert (tmp / "dangling").is_symlink() and (tmp / "link").is_symlink()
    assert snapshot() == before
    with mock.patch.object(dossier.os, "replace", side_effect=OSError("synthetic")):
        args = mock.Mock(root=root, out=str(tmp / "failed"), force=False)
        try:
            dossier.write_output(args, set(), b"demo")
        except OSError:
            pass
        else:
            raise AssertionError("expected rename failure")
    assert not list(tmp.glob(".dossier-*")) and not (tmp / "failed").exists()

    saved = dest.read_bytes(), dest.stat().st_ino, dest.stat().st_mtime_ns
    real_fdopen = os.fdopen

    def fail_write(fd, mode):
        stream = real_fdopen(fd, mode)

        def partial(data):
            stream.write(data[:2])
            raise OSError("synthetic write failure")

        proxy = mock.MagicMock()
        proxy.__enter__.return_value.write.side_effect = partial
        proxy.__exit__.side_effect = stream.__exit__
        return proxy

    with mock.patch.object(dossier.os, "fdopen", fail_write):
        try:
            dossier.write_output(SimpleNamespace(root=root, out=str(dest), force=True), set(), b"demo")
        except OSError as error:
            assert "synthetic write failure" in str(error)
        else:
            raise AssertionError("expected write failure")
    assert saved == (dest.read_bytes(), dest.stat().st_ino, dest.stat().st_mtime_ns)
    assert not list(tmp.glob(".dossier-*"))
    assert not (tmp / "missing").exists() and snapshot() == before

    # No reader exists even before the child starts. Small reports fail on flush.
    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as sink:
        broken = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "--session", "third"],
                                stdout=sink, stderr=subprocess.PIPE, timeout=10)
    assert broken.returncode == 1 and not broken.stderr

    stamp = "2030-01-01T12:00:00.123456789+00:00"
    odd_text = "intro\r\n\t## Injected\r# Another\n\t~~~~~\n\t~~~\n\t" + chr(96) * 7
    partial = common.render("demo", "partial", [{"user": stamp, "assistant": [odd_text]}],
                            timestamp=stamp, title="Odd\tTitle\r## Injected")
    (root / "partial.md").write_text(partial + "\n## Turn 2\n\n**User:**\n\nunfinished")
    recovered = report("--mask-pii", "--session", "partial", "--session", "first")
    assert recovered["summary"]["warnings"]["incomplete_sessions"] == 1
    complete, incomplete = recovered["sessions"]
    assert not complete.get("incomplete") and incomplete["incomplete"]
    assert incomplete["timestamp"] == incomplete["turns"][0]["user"] == stamp
    assert len(incomplete["turns"]) == 1 and not incomplete["truncated"]
    note = cli("--session", "partial").stdout
    assert "Incomplete session" in note and "unfinished" not in note
    assert "\n    \t## Injected\n    # Another" in note and "\n    \t~~~~~" in note
    assert "\n    \t" + chr(96) * 7 in note and "\n## Injected" not in note

    google = "AIza" + "g" * 35
    npm = "npm_" + "n" * 36
    stripe = "sk_" + "live_" + "s" * 24
    jwt = "eyJ" + "h" * 12 + "." + "p" * 14 + "." + "q" * 16
    api = "sk-" + "a" * 30
    params = ("token", "api_key", "access_token", "password", "sig", "signature", "key", "secret")
    url = "https://demo:fiction@example.invalid/?" + "&".join(k + "=hidden" for k in params)
    email = "demo@example.invalid"
    phone = "+1 (202) 555-0100"
    pem = "-----" + "BEGIN PRIVATE KEY-----\nhidden-pem"
    payload = "\n".join([url + "&keep=yes", jwt, api, "ghp_" + "b" * 24, "AKIA" + "Q" * 16,
                         "xoxb-" + "z" * 20, "Bearer " + "k" * 25, "API_TOKEN=hidden",
                         "x" * 320, "TOKEN=<REDACTED>", "<REDACTED_APIKEY>", email, phone, pem])
    # Inject after render to exercise the second redaction pass on older archives.
    raw = common.render("demo", npm, [{"user": "INSERT", "assistant": ["reply"]}], title=google, cwd=stripe)
    (root / "raw.md").write_text(raw.replace("INSERT", payload))
    masked = cli("--format", "json", "--session", npm, "--session", api, "--mask-pii")
    for value in (jwt, api, google, npm, stripe, "hidden", "demo:fiction", email, phone, "x" * 300):
        assert value not in masked.stdout + masked.stderr
    counts = dict(google=1, npm=1, stripe=1, jwt=1, apikey=1, ghtoken=1, awskey=1, slack=1,
                  bearer=1, assignment=1, blob=1, privkey=1, email=1, phone=1, url_param=8, url_userinfo=1)
    assert json.loads(masked.stdout)["redaction"] == dict(enabled=True, mask_pii=True, counts=counts,
                                                        total=sum(counts.values()))
    assert "&keep=yes" in masked.stdout and "url_param=8" in masked.stderr
    assert email in cli("--session", npm).stdout
    unmasked = cli("--no-redact", "--mask-pii", "--session", npm)
    assert "WARNING" in unmasked.stderr and "DISABLED" in unmasked.stdout and api in unmasked.stdout
    assert not report("--no-redact")["redaction"]["enabled"]
    assert api not in cli("--max-turns", api, code=2).stderr
    odd = os.fsdecode(b"demo-\xff.md")
    (root / odd).write_text(common.render("demo", "odd", []))
    assert report("--include-paths", "--session", odd)["sessions"][0]["path"] == r"demo-\udcff.md"
    for index in range(12):
        name = f"batch-{index:02}"
        (root / (name + ".md")).write_text(common.render("batch", name, [], timestamp="2030-01-02"))
    batch = report("--source", "batch")
    assert batch["summary"]["sessions_matched"] == 12
    assert [s["session_id"] for s in batch["sessions"]] == [f"batch-{i:02}" for i in range(10)]

    adversarial = "TOKEN" * 25000 + "\n" + "eyJ" * 25000 + "\n" + "a." * 50000
    (root / "stress.md").write_text(raw.replace("INSERT", adversarial))
    final_snapshot = snapshot()
    cli("--mask-pii", "--session", "stress.md")
    assert snapshot() == final_snapshot


def test_cleaner(_tmp_path):
    import dossier

    args = SimpleNamespace(no_redact=False, mask_pii=True)

    def check(text, **counts):
        cleaner = dossier.Cleaner(args)
        result = cleaner.clean(text)
        assert cleaner.counts == counts, (cleaner.counts, counts)
        again = dossier.Cleaner(args)
        assert again.clean(result) == result and not again.counts
        return result

    begin = "-----" + "BEGIN RSA PRIVATE KEY-----"
    end = "-----" + "END RSA PRIVATE KEY-----"
    body = "Proc-Type: 4,ENCRYPTED\nDEK-Info: DEMO,00\n\n" + "Ab1/" * 16 + "\n\n  QQ=="
    orphan = begin + "\n" + body
    prose = "Keep this later conversation."
    assert check(orphan + "\n" + prose, privkey=1) == "<REDACTED_PRIVKEY>\n" + prose
    assert check(orphan + "\n" + prose + "\n" + end, privkey=1) == "<REDACTED_PRIVKEY>"
    assert check(orphan + "\n" + prose + "\n" + orphan, privkey=2).count(prose) == 1
    dates = "2030-01-01 2030-01-01T12:00:00.123456789+00:00 2030-01-01T12:00:00.987654321Z"
    assert check(dates + " call +1 (202) 555-0100", phone=1) == dates + " call <REDACTED_PHONE>"
    plain = "6 / 2 = 3 and/or a/b https://example.invalid/demo"
    assert check(plain) == plain
    assert check(r"/demo/a ~/demo/b C:\demo\c") == " ".join(["<ABSOLUTE_PATH>"] * 3)
    placeholders = """TOKEN=<REDACTED>, done. "api_key": "<REDACTED_APIKEY>", password: <REDACTED>!
Authorization: basic <REDACTED>. ?key=<REDACTED_URL_PARAM>;&token=<REDACTED>)"""
    assert check(placeholders) == placeholders
    secret = "sample" + "Value"
    nested = "API_TOKEN=https://demo:fiction@example.invalid/?key=" + secret
    assert check(nested, assignment=1) == "API_TOKEN=<REDACTED_ASSIGNMENT>"
    for pattern in ('"api_key": "{}"', "'token': '{}'", r'\"password\": \"{}\"',
                    "api_key: {}", "password: {}", '"api_key": "two words {}"'):
        assert secret not in check(pattern.format(secret), assignment=1)
    for scheme in ("ToKeN", "BASIC", "bEaReR"):
        category = "bearer" if scheme.lower() == "bearer" else "authorization"
        assert secret not in check("aUtHoRiZaTiOn: " + scheme + " " + secret, **{category: 1})
    url = "https://example.invalid/?a=1;token=" + secret + ";keep=yes"
    assert check(url, url_param=1).endswith("?a=1;token=<REDACTED_URL_PARAM>;keep=yes")

    def elapsed(n):
        text = "\n".join(s * n for s in ("TOKEN", "a.", "eyJ", '"token":"x",', begin,
                                         "Authorization: Basic ", "?a=1;token=x", "?token=x", "A+"))
        start = time.process_time()
        dossier.Cleaner(args).clean(text)
        return time.process_time() - start

    small = elapsed(1000)
    large = elapsed(4000)
    assert large < small * 9 + 0.05 and large < 5, (small, large)
