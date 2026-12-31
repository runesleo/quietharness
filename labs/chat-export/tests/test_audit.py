"""Only synthetic transcripts, paths, credentials, and timestamps."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit.py"


def test_audit(tmp_path):
    if str(SCRIPT.parent) not in sys.path:
        sys.path.insert(0, str(SCRIPT.parent))
    import audit
    import common

    tmp = tmp_path.resolve()
    root = tmp / ".local/share/chat-export"
    sub = root / "nested"
    sub.mkdir(parents=True)
    key = "sk-" + "z" * 30
    email = "fixture@example.invalid"
    values = [key, "0x" + "a" * 64, "ghp_" + "b" * 25, "github_pat_" + "c" * 24,
              "AKIA" + "D" * 16, "xoxb-" + "e" * 20, "f" * 25, "synthetic-value",
              "G" * 320, "QUJDREVGRw=="]
    private = [*values, email, "privateBody", "privateTitle", "hiddenName", str(tmp), "privateID"]

    def cli(*args, code=0):
        result = subprocess.run([sys.executable, SCRIPT, *args], cwd=tmp, capture_output=True,
                                encoding="utf-8", env=dict(os.environ, HOME=str(tmp)), timeout=10)
        assert result.returncode == code, (args, result.stderr)
        assert all(v not in result.stdout + result.stderr for v in private)
        if code == 2:
            assert not result.stdout and "error:" in result.stderr and "Traceback" not in result.stderr
        else:
            assert not result.stderr
        return result.stdout

    def report(*args, code=0):
        return json.loads(cli("--json", *args, code=code))

    def chat(sid="privateID", body="privateBody", source="cursor-cli", stamp="2030-01-01"):
        return common.render(source, sid, [dict(user=body, assistant=["reply"])],
                             title="privateTitle", timestamp=stamp)

    assert report()["totals"]["files_scanned"] == 0
    pem = "-----" + "BEGIN RSA PRIVATE KEY-----\n" + values[-1] + "\n-----END RSA PRIVATE KEY-----"
    payload = "\n".join([*values[1:6], "Bearer " + values[6], values[8], pem,
                         " ".join(k + "=" + values[7] for k in
                                  ("SECRET", "PASSWORD", "PRIVATE_KEY", "API_KEY", "APP_TOKEN")),
                         email, "/Users/hiddenName/x /home/hiddenName/y", r"C:\Users\hiddenName\z"])
    exposed = sub / "exposed.md"
    raw = chat().replace("cwd: ", "cwd: " + key).replace("privateBody", "privateBody\n" + payload)
    exposed.write_bytes(("\ufeff" + raw.replace("\n", "\r\n")).encode())
    expected = dict(apikey=1, hex_private_key=1, ghtoken=2, awskey=1, slack=1,
                    bearer=1, blob=1, pem_private_key=1, assignment=5)
    audit_result = report()
    assert audit_result["counts"] == expected, audit_result
    assert audit_result["totals"]["error"] == sum(expected.values())
    for finding in audit_result["findings"]:
        assert finding["path"].endswith("/exposed.md") and "nested" not in finding["path"] and finding["severity"] == "error"
        assert finding["line"] >= 1
        if finding["code"] == "apikey":
            assert finding["line"] == 6
        if finding["code"] == "pem_private_key":
            assert raw.splitlines()[finding["line"] - 1].startswith("-----BEGIN")
    assert report("--checks", "pii")["counts"] == dict(email=1, home_path=3)
    assert report("--checks", "integrity,secrets", "--checks", "pii")["counts"] == dict(
        expected, email=1, home_path=3)
    clean = root / "clean.md"
    clean.write_text(chat("clean", 'TOKEN="<REDACTED>" API_KEY=<REDACTED_APIKEY> '
                          'Authorization: Bearer <REDACTED> <REDACTED_PRIVKEY>'))
    assert not report(clean, "--check-pii", "--fail-on", "warn")["findings"]
    # Inject after rendering so exporter redaction cannot hide audit fixtures.
    sample = tmp / "sample.md"

    def check_body(body, checks="secrets"):
        sample.write_text(chat().replace("privateBody", body))
        return report(sample, "--checks", checks)["counts"]

    assert not check_body("the bearer of good news\nbearer token\nBearer <REDACTED>\n"
                          "Authorization: Bearer token")
    for value in ("Bearer " + "a1" * 10, 'Bearer "' + values[6] + '"',
                  '"Authorization: Bearer eyJdemo.payload.signature"',
                  "Authorization: Bearer 'eyJa.b.c'"):
        assert check_body(value) == {"bearer": 1}, value[:6]

    for label in ("PUBLIC KEY", "RSA PUBLIC KEY", "EC PUBLIC KEY", "OPENSSH PUBLIC KEY", "CERTIFICATE"):
        block = f"-----BEGIN {label}-----\n{values[8]}\n-----END {label}-----"
        assert not check_body(block), label
    assert check_body(block + "\n" + values[8]) == {"blob": 1}
    assert check_body(block.replace("CERTIFICATE", "PRIVATE KEY")) == {"pem_private_key": 1}
    assert check_body(block.split("-----END")[0]) == {"blob": 1}

    assert not check_body("https://example.invalid/home/page https://example.invalid/a/Users/name "
                          "https://example.invalid/~/page example.invalid/Users/name", "pii")
    for path in ("/Users/alice/project", "/home/bob/.ssh", r"C:\Users\alice\Documents", "~/project"):
        assert check_body(path, "pii") == {"home_path": 1}

    sample.write_text(chat().replace("turns: 1\n", ""))
    missing = report(sample, "--fail-on", "warn", code=1)
    assert missing["counts"] == {"missing_turns": 1}
    assert missing["findings"][0]["severity"] == "warn"
    for marker in ("**User:**", "**Assistant:**"):
        text = chat() + "\n" + marker + "\n"
        sample.write_text(text)
        result = report(sample, "--checks", "integrity")
        assert result["counts"] == {"role_order": 1}
        assert result["findings"][0]["line"] == len(text.splitlines())
    assert check_body("**User:**\nagain", "integrity") == {"role_order": 1}
    for fence in ("```", "~~~"):
        assert not check_body(f"{fence}md\n**User:**\n**Assistant:**\n{fence}", "integrity")

    sample.write_text(chat())
    output = io.BytesIO()
    with mock.patch.object(audit, "MAX_FILE_BYTES", sample.stat().st_size - 1), \
            contextlib.redirect_stdout(types.SimpleNamespace(buffer=output, flush=lambda: None)):
        assert audit.main([str(sample), "--json", "--fail-on", "error"]) == 1
    oversized = json.loads(output.getvalue())
    assert oversized["counts"] == {"oversized_file": 1}
    assert oversized["totals"]["files_scanned"] == 1 and oversized["totals"]["files_audited"] == 0

    messages = [('问"题', "first\nreply"), ("next", "回答")]
    turns = [dict(user=u, assistant=a) for u, a in messages]
    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
    expected_digest = hashlib.sha256(encoded).hexdigest()
    sha = mock.Mock(wraps=hashlib.sha256())
    with mock.patch.object(audit.hashlib, "sha256", return_value=sha):
        assert audit.transcript_digest(turns) == expected_digest
        assert sha.update.call_count >= 2 * len(turns)

    masked = root / (email + "-" + key + ".md")
    masked.write_text(chat("masked", "privateBody").replace("reply", "TOKEN=synthetic-value"))
    bare = tmp / (values[7] + ".md")
    bare.write_text(raw)
    assert all(f["path"] == "[masked]" for f in report(bare)["findings"])
    for fmt in ("text", "markdown", "json"):
        output = cli("--format", fmt, "--check-pii", "--include-paths")
        assert "nested/exposed" in output and "masked" in output and "assignment" in output
    assert report(exposed, "--include-paths")["findings"][0]["path"] == "exposed.md"
    for level in ("secret", "error", "warn"):
        assert report("--fail-on", level, code=1)["findings"]

    broken = tmp / "broken"
    broken.mkdir()
    fixtures = {
        "missing": chat("", source="", stamp=""),
        "date": chat(stamp="bad"),
        "empty": common.render("demo", "empty", [], timestamp="2030-01-01"),
        "partial": chat() + "\n## Turn 2\n**User:**\ncut",
        "zero": chat().split("**Assistant:**")[0],
        "repeat": chat() + "\n## Turn 1\n",
        "gap": chat().replace("Turn 1", "Turn 3"),
        "count": chat().replace("turns: 1", "turns: 2"),
        "skip": chat(body="x" * 60001),
        "header": chat().replace("cwd: ", "source: extra"),
        "notes": "invalid\n" + key,
    }
    for name, text in fixtures.items():
        (broken / (name + ".md")).write_text(text)
    (broken / "binary.md").write_bytes(b"\xff")
    errors = report(broken, "--checks", "integrity", "--fail-on", "secret")
    codes = {(f["path"], f["code"]) for f in errors["findings"]}
    for name, required in {
        "missing": "missing_session_id missing_source missing_timestamp",
        "date": "invalid_timestamp", "empty": "empty_session", "partial": "incomplete_session",
        "zero": "empty_session incomplete_session turn_count_mismatch",
        "repeat": "turn_sequence", "gap": "turn_sequence", "count": "turn_count_mismatch",
        "skip": "skipped_turn", "header": "invalid_header", "notes": "invalid_header",
        "binary": "invalid_utf8",
    }.items():
        assert all((name + ".md", code) in codes for code in required.split()), (name, codes)
    assert report(broken, "--checks", "secrets")["counts"] == {"apikey": 1}
    cli(broken, "--fail-on", "error", code=1)
    cli(broken / "empty.md", "--fail-on", "warn", code=1)
    cli(broken / "empty.md", "--fail-on", "error")
    clean.write_text(chat(body="~~~\n## Turn 9\n~~~"))
    assert not report(clean)["findings"]

    copies = tmp / "copies"
    copies.mkdir()
    late = "2030-01-01T23:59:59.999999999Z"
    (copies / "a.md").write_text(chat(stamp=late))
    (copies / "b.md").write_text(chat(body="different", stamp="2030-01-02"))
    (copies / "c.md").write_bytes(chat("alt", "  privateBody  ", "codex-thread").replace(
        "\n", "\r\n").encode())
    (copies / "d.md").write_text(chat(source="other", body="different again"))
    for sid in ("e", "f"):
        (copies / (sid + ".md")).write_text(common.render("demo", sid, [], timestamp="2030-01-01"))
    os.link(copies / "a.md", copies / "hard.md")
    dup = report(copies, copies / "a.md", copies, "--checks", "duplicates")
    assert dup["totals"]["files_scanned"] == 6
    assert dup["counts"] == {"duplicate_session": 2, "duplicate_content": 2}
    for code, paths in (("duplicate_session", {"a.md", "b.md"}), ("duplicate_content", {"a.md", "c.md"})):
        rows = [f for f in dup["findings"] if f["code"] == code]
        assert {f["path"] for f in rows} == paths and len({f["fingerprint"] for f in rows}) == 1
    assert report(copies, "--source", "CURSOR", "--source", "codex,grok", "--until",
                  "2030-01-01")["counts"] == {"duplicate_content": 2}
    assert report(copies, "--since", late, "--until", "2030-01-02T01:59:59.999999999+02:00")[
        "totals"]["files_audited"] == 1

    partial = copies / "partial.md"
    partial.write_text(chat("partial") + "\n## Turn 2\n**User:**\ncut")
    for checks in ("duplicates", "integrity,duplicates"):
        assert not report(copies / "a.md", partial, "--checks", checks)["counts"].get("duplicate_content")
        rows = report(copies, "--checks", checks)["findings"]
        assert {f["path"] for f in rows if f["code"] == "duplicate_content"} == {"a.md", "c.md"}
    partial.write_text(chat().replace("turns: 1", "turns: 2") +
                       "\n## Turn 2 (skipped: exceeds 60000 chars)\n")
    assert report(copies / "a.md", partial, "--checks", "duplicates")["counts"] == {"duplicate_session": 2}

    (root / "loop").symlink_to(root)
    (root / "link.md").symlink_to(exposed)
    (tmp / "alias").symlink_to(root)
    (root / "other.txt").write_text(key)
    def snapshot():
        return {p: (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() and not p.is_symlink() else None)
                for p in [root, *root.rglob("*")]}

    before = snapshot()
    totals = report()["totals"]
    assert totals["symlinks"] == 2 and totals["files_scanned"] == 3
    target = tmp / "report.json"
    assert not cli(root, "--json", "--out", target, "--fail-on", "secret", code=1)
    assert target.stat().st_mode & 0o777 == 0o600 and target.stat().st_nlink == 1
    saved = target.read_text()
    assert json.loads(saved) == report(root)
    (tmp / "link").symlink_to(target)
    for output in (target, root / "out", sub / "new", tmp / "link", tmp / "alias/new", tmp / "absent/out"):
        cli("--out", output, code=2)
    cli(exposed, "--out", sub / "out", code=2)
    assert saved == target.read_text()
    for args in [("alias",), ("alias/clean.md",), (root / "link.md",), (root / "other.txt",),
                 (key,), ("--checks", key), ("--checks", ""), ("--source", ","),
                 ("--until", "bad"), ("--since", "2031-01-01", "--until", "2030-01-01"),
                 ("--json", "--format", "markdown"), ("--format", key), ("--fail-on", key)]:
        cli(*args, code=2)

    real_open = os.open

    def denied(name, flags, *args, **kwargs):
        if name in ("clean.md", "nested"):
            assert kwargs.get("dir_fd") is not None and flags & os.O_NOFOLLOW
            raise PermissionError
        return real_open(name, flags, *args, **kwargs)

    with mock.patch.object(os, "open", denied), contextlib.redirect_stderr(io.StringIO()):
        output = io.BytesIO()
        with contextlib.redirect_stdout(types.SimpleNamespace(buffer=output, flush=lambda: None)):
            assert audit.main([str(root), "--json", "--fail-on", "error"]) == 1
            for paths in ([clean], [sub], [root, sub]):
                try:
                    audit.main(list(map(str, paths)))
                except SystemExit as error:
                    assert error.code == 2
                else:
                    raise AssertionError("unreadable top-level input accepted")
        totals = json.loads(output.getvalue())["totals"]
        assert totals["unreadable_directories"] == totals["unreadable_files"] == 1
    assert snapshot() == before
