#!/usr/bin/env python3
"""Synthetic-fixture tests for the chat exporters. Python 3 stdlib only; never reads your real chats."""
import sys

sys.dont_write_bytecode = True

import base64
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import common  # noqa: E402
import export_claude  # noqa: E402
import export_codex  # noqa: E402
import export_cursor  # noqa: E402
import export_grok  # noqa: E402
import search  # noqa: E402
from test_audit import test_audit  # noqa: E402
from test_dossier import test_cleaner, test_dossier  # noqa: E402
from test_stats import test_stats  # noqa: E402
from test_timeline import test_timeline  # noqa: E402
from test_structured_readers import test_structured_readers

KEY = "sk-" + "a" * 30


def expect(condition, message):
    if not condition:
        raise AssertionError(message)


def run(module, argv):
    with contextlib.redirect_stdout(io.StringIO()):
        expect(module.main(argv) == 0, f"{module.__name__} exited non-zero")


def only_md(dest):
    files = list(dest.rglob("*.md"))
    expect(len(files) == 1, f"expected one markdown file in {dest}, got {len(files)}")
    return files[0].read_text()


def jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n")



def fake_pem(kind, newline="\n"):
    """Not a real key: tiny base64-encoded plain text, assembled at runtime."""
    return newline.join((
        "-----" + "BEGIN " + kind + "-----",
        "QUJDREVGRw==",
        "SElKS0w=",
        "-----" + "END " + kind + "-----",
    ))


def test_redaction(tmp):
    # All private-key labels use complete BEGIN/END delimiters and short PEM lines.
    for kind in ("PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY",
                 "DSA PRIVATE KEY", "OPENSSH PRIVATE KEY", "ENCRYPTED PRIVATE KEY"):
        text = "Intro\n" + fake_pem(kind) + "\nOutro"
        expect(common.redact(text) == "Intro\n<REDACTED_PRIVKEY>\nOutro",
               f"PEM {kind}: redact only the key block, retain surrounding text")

    crlf = "Before\r\n" + fake_pem("ENCRYPTED PRIVATE KEY", "\r\n") + "\r\nAfter"
    expect(common.redact(crlf) == "Before\r\n<REDACTED_PRIVKEY>\r\nAfter",
           "PEM: CRLF-encoded key must be redacted")

    separate = fake_pem("RSA PRIVATE KEY") + "\nkeep between\n" + fake_pem("RSA PRIVATE KEY")
    expect(common.redact(separate) == "<REDACTED_PRIVKEY>\nkeep between\n<REDACTED_PRIVKEY>",
           "PEM: separately redact adjacent keys without consuming other messages")

    orphan = "-----" + "BEGIN RSA PRIVATE KEY-----\nexample only\n"
    expect(common.redact(orphan + "keep\n" + fake_pem("RSA PRIVATE KEY")) ==
           orphan + "keep\n<REDACTED_PRIVKEY>",
           "PEM: unpaired example must not swallow a later complete key")

    ordinary = ("普通聊天不应消失。\n多行说明继续保留。\n"
                "-----BEGIN PUBLIC KEY-----\nQUJDREVGRw==\n-----END PUBLIC KEY-----")
    expect(common.redact(ordinary) == ordinary,
           "normal multiline text and public keys must be preserved")

    api = KEY + "\n" + "ghp_" + "b" * 30 + "\nAPI_KEY=fictional-value"
    expect(common.redact(api) ==
           "<REDACTED_APIKEY>\n<REDACTED_GHTOKEN>\nAPI_KEY=<REDACTED>",
           "existing API-key, GitHub-token and assignment redaction must remain")


def make_claude(path):
    jsonl(path, [
        {"type": "user", "sessionId": "s1", "timestamp": "2026-10-01T00:00:00Z", "cwd": "/w",
         "message": {"content": "<system-reminder>injected</system-reminder>How do I ship?"}},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "hidden"},
                                                      {"type": "text", "text": f"Use the key {KEY}"}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "tool noise"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text":
                                                               "Then run tests.\n" + fake_pem("RSA PRIVATE KEY") + "\nDone."}]}},
    ])


def test_claude(tmp):
    make_claude(tmp / "src/proj/s1.jsonl")
    run(export_claude, ["--src", str(tmp / "src"), "--dest", str(tmp / "out")])
    text = only_md(tmp / "out")
    expect("How do I ship?" in text and "Then run tests." in text and "Done." in text,
           "claude: user prompt and both replies kept")
    expect("<REDACTED_PRIVKEY>" in text and "QUJDREVGRw==" not in text,
           "claude: PEM blocks must be removed before writing Markdown")
    for dropped in ("injected", "hidden", "tool noise", "subagent", KEY):
        expect(dropped not in text, f"claude: {dropped!r} should not be exported")
    # Watermark: an unchanged rerun writes nothing.
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        export_claude.main(["--src", str(tmp / "src"), "--dest", str(tmp / "out")])
    expect("0 written" in out.getvalue(), "claude: unchanged session must not be rewritten")
    md = next((tmp / "out").glob("*.md"))
    expect(md.stat().st_mode & 0o077 == 0, "claude: exported file must be owner-only")
    expect((tmp / "out").stat().st_mode & 0o077 == 0, "claude: export dir must be owner-only")


def make_codex(path):
    msg = lambda role, text: {"type": "response_item", "payload": {"type": "message", "role": role,  # noqa: E731
                                                                   "content": [{"type": "text", "text": text}]}}
    jsonl(path, [
        {"type": "session_meta", "payload": {"id": "sess-1", "cwd": "/w", "timestamp": "2026-10-01T00:00:00Z"}},
        msg("developer", "system prompt"),
        msg("user", "<environment_context>env</environment_context>Fix the bug"),
        msg("assistant", "Let me look first."),
        msg("assistant", "Final: the bug was an off-by-one."),
    ])


def test_codex_rollout_keeps_final_answer(tmp):
    make_codex(tmp / "sessions/rollout-2026-10-01-abcdef12.jsonl")
    run(export_codex, ["--src", str(tmp / "sessions"), "--no-threads", "--dest", str(tmp / "out")])
    text = only_md(tmp / "out")
    expect("Final: the bug was an off-by-one." in text, "codex: final answer after a progress note must survive")
    expect("system prompt" not in text and "env" not in text, "codex: scaffolding stripped")


def test_codex_thread_history(tmp):
    db = sqlite3.connect(tmp / "thread_history_1.sqlite")
    db.executescript(
        "CREATE TABLE thread_turns(thread_id, rollout_ordinal, started_at, first_user_item_id, final_agent_item_id);"
        "CREATE TABLE thread_items(thread_id, item_id, item_json);")
    db.execute("INSERT INTO thread_turns VALUES('t1', 1, 1790000000, 'u1', 'a1')")
    db.execute("INSERT INTO thread_items VALUES('t1', 'u1', ?)", (json.dumps({"text": "Plan the release"}),))
    db.execute("INSERT INTO thread_items VALUES('t1', 'a1', ?)", (json.dumps({"text": "Release plan: three steps"}),))
    db.commit()
    run(export_codex, ["--src", str(tmp / "none"), "--thread-db", str(tmp / "thread_history_1.sqlite"),
                       "--state-db", str(tmp / "missing.sqlite"), "--dest", str(tmp / "out")])
    text = only_md(tmp / "out")
    expect("Plan the release" in text and "Release plan: three steps" in text, "codex: thread history exported")


def make_cursor(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE cursorDiskKV(key, value)")
    db.execute("INSERT INTO cursorDiskKV VALUES('composerData:c1', ?)", (json.dumps({
        "name": "Refactor", "createdAt": 1790000000000, "lastUpdatedAt": 1,
        "fullConversationHeadersOnly": [{"bubbleId": "b1"}, {"bubbleId": "b2"}]}),))
    db.execute("INSERT INTO cursorDiskKV VALUES('bubbleId:c1:b1', ?)", (json.dumps(
        {"type": 1, "text": "<user_info>os</user_info><user_query>Rename the module</user_query>"}),))
    db.execute("INSERT INTO cursorDiskKV VALUES('bubbleId:c1:b2', ?)", (json.dumps({"type": 2, "text": "Renamed."}),))
    db.commit()
    db.close()


def test_cursor_app(tmp):
    make_cursor(tmp / "state.vscdb")
    run(export_cursor, ["--app-db", str(tmp / "state.vscdb"), "--cli-root", str(tmp / "none"),
                        "--dest", str(tmp / "out")])
    text = only_md(tmp / "out")
    expect("Rename the module" in text and "Renamed." in text and "user_info" not in text, "cursor: app chat exported")


def make_grok(path):
    name = "sand.client.slice.account.x.transcript.replicas.conv-1234abcd"
    blob = path / (base64.b32encode(name.encode()).decode().rstrip("=").lower() + ".blob")
    blob.parent.mkdir(parents=True)
    body = (json.dumps({"kind": "message", "role": "user", "content": "Question", "timestampMs": 1790000000000})
            + json.dumps({"kind": "send-message", "message": {"type": "text", "content": f"Answer {KEY}"},
                          "timestampMs": 1790000001000}))
    blob.write_bytes(b"\x00\x01header" + body.encode())


def test_grok(tmp):
    make_grok(tmp / "blobs")
    run(export_grok, ["--blob-dir", str(tmp / "blobs"), "--dest", str(tmp / "out")])
    text = only_md(tmp / "out")
    expect("Question" in text and "Answer" in text and KEY not in text, "grok: both sides exported, key redacted")


def test_export_all(tmp):
    script = Path(__file__).resolve().parents[1] / "scripts/export_all.py"
    home = tmp / "home"
    default = home / ".local/share/chat-export"
    root = tmp / "custom root"
    sources = ("claude", "codex", "cursor", "grok")
    fixture = home / ".claude/projects/demo/synthetic.jsonl"
    jsonl(fixture, [
        {"type": "user", "message": {"content": "Synthetic question"}},
        {"type": "assistant", "message": {"content": "Synthetic answer"}},
    ])

    def invoke(*args, code=0):
        proc = subprocess.run([sys.executable, "-B", str(script), *args], cwd=tmp,
                              env=dict(os.environ, HOME=str(home)), capture_output=True, text=True)
        expect(proc.returncode == code, f"{args}: exit {proc.returncode}, {proc.stderr}")
        return proc

    def snapshot():
        return {p: p.stat().st_mtime_ns for p in tmp.rglob("*")}

    before = snapshot()
    for flag in ("-h", "--help"):
        help_text = invoke(flag).stdout
        expect("usage:" in help_text and "--dest ROOT" in help_text, "missing wrapper help")
        expect(snapshot() == before, "help wrote files")
    for args in [("--unknown",), ("--dry-runn",), ("--dry",), ("--dest",),
                 ("--dest", ""), ("--dest", str(fixture)), ("--full=no",)]:
        proc = invoke(*args, code=2)
        expect("error:" in proc.stderr and not proc.stdout, f"{args}: expected usage error")
        expect(snapshot() == before, f"{args}: invalid arguments wrote files")

    lines = invoke("--dry-run").stdout.splitlines()
    expect(len(lines) == 4 and all(line.endswith("(dry run)") for line in lines),
           "dry run must reach every exporter")
    report = json.loads(invoke("--dry-run", "--json").stdout)
    expect(report == {"dry_run": True, "full": False, "dest": str(default),
                      "sources": {name: {"summary": line, "exit_code": 0}
                                  for name, line in zip(sources, lines)}}, "dry run JSON mismatch")
    expect(not default.exists(), "dry run created export directory")

    external = tmp / "external"
    external.mkdir()
    external.chmod(0o755)
    for link in [root, *(root / source for source in sources)]:
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(external, target_is_directory=True)
        before = snapshot()
        proc = invoke("--dest", str(root), code=2)
        expect("symlink" in proc.stderr and not proc.stdout, f"expected rejection of {link}")
        expect(snapshot() == before and not any(external.iterdir()), "symlink check came too late")
        expect(external.stat().st_mode & 0o777 == 0o755, "symlink target permissions changed")
        link.unlink()

    report = json.loads(invoke("--dest", "~/out", "--json").stdout)
    expect(report["dest"] == str(home / "out") and not (tmp / "~").exists(), "tilde not expanded")
    expect("Synthetic question" in only_md(home / "out/claude"), "missing export under HOME")

    lines = invoke("--dest", str(root)).stdout.splitlines()
    expect("Synthetic question" in only_md(root / "claude"), "missing synthetic chat")
    for source in sources:
        expect((root / source / ".watermark.json").is_file(), f"missing {source} watermark")
    expect("claude: 0 written" in invoke("--dest", str(root)).stdout, "watermark ignored")
    report = json.loads(invoke("--dest", str(root), "--full", "--json").stdout)
    expect(report["dest"] == str(root) and report["full"] and not report["dry_run"], "wrong JSON flags")
    expect([report["sources"][name]["summary"] for name in sources] == lines,
           "full export must process unchanged chats and reproduce text summaries")
    expect(not default.exists(), "custom destination wrote to default")

    expect(invoke().stdout.splitlines() == [line.replace(str(root), str(default)) for line in lines],
           "default text output or layout changed")
    store = home / ".cursor/chats/synthetic/demo/store.db"
    store.parent.mkdir(parents=True)
    store.write_bytes(b"synthetic corrupt database")
    partial = invoke("--dry-run", "--json")
    cursor = json.loads(partial.stdout)["sources"]["cursor"]
    expect(cursor["exit_code"] == 0 and "cli read error demo" in partial.stderr
           and cursor["stderr"] == partial.stderr, "missing Cursor CLI warning")

    (root / "cursor/.watermark.json").unlink()
    (root / "cursor/.watermark.json").mkdir()
    failed = invoke("--dest", str(root), "--json", code=1)
    cursor = json.loads(failed.stdout)["sources"]["cursor"]
    expect(cursor["exit_code"] != 0 and cursor["error"] and "cursor" in failed.stderr,
           "export failure must be reported")
    failed = invoke("--dest", str(root), code=1)
    expect("cursor: " in failed.stderr and "grok:" in failed.stdout, "must report failure and continue")


def invoke_search(home, *args, code=0):
    proc = subprocess.run([sys.executable, "-B", search.__file__, *args], cwd=home,
                          env=dict(os.environ, HOME=str(home)), capture_output=True, text=True)
    expect(proc.returncode == code, f"{args}: exit {proc.returncode}, {proc.stderr}")
    if code:
        expect("error:" in proc.stderr and not proc.stdout and "Traceback" not in proc.stderr,
               f"expected usage error for {args}")
    return proc.stdout


def test_search_roundtrip(home):
    make_claude(home / ".claude/projects/proj/s1.jsonl")
    make_codex(home / ".codex/sessions/rollout-2026-10-01-abcdef12.jsonl")
    make_cursor(home / export_cursor.APP_DB.relative_to(Path.home()))
    store = home / ".cursor/chats/sample/agent/store.db"
    store.parent.mkdir(parents=True)
    db = sqlite3.connect(store)
    db.executescript("CREATE TABLE meta(key, value); CREATE TABLE blobs(id, data);")
    meta = json.dumps({"latestRootBlobId": "ff", "name": "Synthetic CLI"}).encode().hex()
    db.execute("INSERT INTO meta VALUES('0', ?)", (meta,))
    db.execute("INSERT INTO blobs VALUES('ff', ?)", (bytes.fromhex("0102"),))
    for key, role, content in (("01", "user", "Inspect"), ("02", "assistant", "Checked")):
        blob = json.dumps({"role": role, "content": content}).encode()
        db.execute("INSERT INTO blobs VALUES(?, ?)", (key, blob))
    db.commit()
    db.close()
    make_grok(home / export_grok.BLOB_DIR.relative_to(Path.home()))
    script = Path(search.__file__).with_name("export_all.py")
    subprocess.run([sys.executable, "-B", str(script)], cwd=home, env=dict(os.environ, HOME=str(home)),
                   check=True, stdout=subprocess.PIPE)
    report = json.loads(invoke_search(home, "--json"))
    root = home / ".local/share/chat-export"
    expect(report["root"] == str(root) and report["stats"]["total_files_scanned"] == 5,
           "search should read default export directory and ignore watermarks")
    for source, question, answer in (("claude", "ship", "run tests"), ("codex", "fix", "off-by-one"),
                                     ("cursor-cli", "Inspect", "Checked"),
                                     ("cursor-app", "module", "Renamed."), ("grok-bot", "Question", "Answer")):
        result, = json.loads(invoke_search(home, "--format", "json", question, answer))["results"]
        expect(result["source"] == source and result["turns"] == 1, f"{source}: export round trip")
        expect(root / result["path"] == Path(result["absolute_path"]), "incorrect archive path")
        expect([m["role"] for m in result["matches"]] == ["user", "assistant"], "roles lost")
        expect(KEY not in str(result), "must search redacted Markdown only")


def test_search_turns(home):
    user = "提问\n````md\n## Turn 1\n```\n~~~\n**Assistant:**\n## Turn 2 (skipped: demo)\n`````"
    answer = "回复\n~~~\n## Turn 1\n## Turn 2\n**User:**\n**Assistant:**\n~~~~"
    second = "again\n## Turn 1\n**User:**\nagain"
    chat = common.render("claude", "demo", [
        {"user": user, "assistant": [answer]},
        {"user": second, "assistant": ["again"]},
    ])
    for newline in ("\r", "\r\n"):
        encoded = "\ufeff" + chat.replace("\n", newline)
        _, turns = search.parse_markdown(encoded)
        expect(len(turns) == 2 and turns[0]["user"] == user and turns[0]["assistant"] == answer
               and turns[1]["user"] == second, "fences, repeated headings or newline normalization")
    (home / "bom.md").write_bytes(encoded.encode())
    (home / "truncated.md").write_text(chat.rsplit("**Assistant:**", 1)[0])
    (home / "missing.md").write_text(chat.replace("**User:**", "unexpected\n**User:**", 1))
    (home / "count.md").write_text(chat.replace("turns: 2", "turns: 3"))
    (home / "empty.md").write_text(common.render("claude", "empty", []))
    report = json.loads(invoke_search(home, "--root", str(home), "--json"))
    counts = {r["path"]: r["turns"] for r in report["results"]}
    expect(counts == {"bom.md": 2, "truncated.md": 1, "missing.md": 1, "count.md": 2, "empty.md": 0}
           and report["stats"]["warnings"] == {"incomplete_sessions": 3}, "recovery and zero turns")
    matched = json.loads(invoke_search(home, "--root", str(home), "--json", "again"))
    expect(matched["stats"]["matched_turns"] == 3 and
           all([m["turn"] for m in r["matches"]] == [2, 2] for r in matched["results"]),
           "each recovered turn counts once across roles")


def gap_fixture():
    chat = common.render("codex", "demo", [
        {"user": "start", "assistant": ["alpha"]},
        {"user": "next", "assistant": ["beta"]},
        {"user": "onlyuser", "assistant": ["gamma"]},
    ])
    gap = chat[:chat.index("## Turn 2")] + chat[chat.index("## Turn 3"):]
    return chat, gap


def test_search_gap(home):
    chat, gap = gap_fixture()
    (home / "gap.md").write_text(gap)

    def hits(role, word):
        report = json.loads(invoke_search(home, "--root", str(home), "--json", "--role", role, word))
        expect(report["stats"]["warnings"] == {"incomplete_sessions": 1}, "gap warning")
        return [(m["turn"], m["snippet"]) for r in report["results"] for m in r["matches"]]

    expect(not hits("assistant", "onlyuser") and hits("user", "onlyuser") == [(3, "onlyuser")],
           "a missing turn must not move the next question into the previous reply")
    expect(hits("assistant", "alpha") == [(1, "alpha")] and hits("assistant", "gamma") == [(3, "gamma")],
           "recovered replies retain their original numbers and boundaries")

    answer = "alpha\n## Turn 9\nnotes\n~~~\n## Turn 7\n**User:**\n**Assistant:**\n~~~"
    question = "again\n## Turn 1\n**User:**\nagain"
    jump = gap.replace("alpha", answer).replace("onlyuser", question)
    jump = jump.replace("## Turn 3", "## Turn 5") + "\n## Turn 6 (skipped: demo)\n"
    warnings = Counter()
    meta, turns = search.parse_markdown(jump.replace("\n", "\r\n"), warnings)
    expect(warnings == {"incomplete_sessions": 1} and meta["skipped_turns"] == 1 and
           turns == [{"turn": 1, "skipped": False, "user": "start", "assistant": answer},
                     {"turn": 5, "skipped": False, "user": question, "assistant": "gamma"},
                     {"turn": 6, "skipped": True}], "gap despite matching count, fences and skipped turn")

    example = "alpha\n## Turn 99 (skipped: demo)\n## Turn 42\n**User:**\nq\n**Assistant:**\na"
    warnings = Counter()
    _, turns = search.parse_markdown(chat.replace("alpha", example), warnings)
    expect(not warnings and turns[0]["assistant"] == example and [t["turn"] for t in turns] == [1, 2, 3],
           "embedded examples must not displace the next sequential turn")


def test_search_gap_examples(home):
    chat, gap = gap_fixture()
    reply = "gamma\n## Turn 42\n**User:**\nquotedword\n**Assistant:**\nquotedreply"
    question = "onlyuser\n## Turn 9\n**User:**\nagain"

    def check(missing, word, example, queries):
        counts = {"incomplete_sessions": 1} if missing else {}
        expected = [
            dict(turn=n, skipped=False, user=q.replace(word, example), assistant=a.replace(word, example))
            for n, q, a in [(1, "start", "alpha"), (2, "next", "beta"), (3, "onlyuser", "gamma")]
            if not (missing and n == 2)
        ]
        for newline in ("\n", "\r\n"):
            text = (gap if missing else chat).replace(word, example).replace("\n", newline)
            warnings = Counter()
            _, turns = search.parse_markdown(text, warnings)
            expect(turns == expected and warnings == counts, f"embedded heading changed turns: {example!r}")
            (home / "demo.md").write_bytes(text.encode("utf-8"))
            for query in queries:
                for role in ("user", "assistant"):
                    output = invoke_search(home, "--root", str(home), "--json", "--role", role, query)
                    report = json.loads(output)
                    hits = [(m["turn"], m["role"]) for r in report["results"] for m in r["matches"]]
                    want = [(t["turn"], role) for t in expected if query in t[role]]
                    expect(report["stats"]["warnings"] == counts and hits == want,
                           f"wrong {role} hits or warning for {query!r} in {example!r}")

    # An unfinished example cannot borrow the real next turn's assistant marker.
    check(False, "alpha", "alpha\n\n## Turn 42\n\n**User:**\n\nquotedword",
          ("quotedword", "next", "onlyuser", "gamma"))
    # A recovered question can itself contain the next heading, even with a user marker.
    for suffix in ("notes", "**User:**\n\nagain"):
        check(True, "onlyuser", "onlyuser\n\n## Turn 4\n\n" + suffix, ("onlyuser", "gamma"))
    # Nor should a quoted heading displace the real start when a turn is missing.
    check(True, "alpha", "alpha\n\n## Turn 42\n\n**User:**\n\nquotedword",
          ("quotedword", "onlyuser"))
    for spacer in ("\n", "\n\n"):
        check(False, "gamma", reply.replace("\n", spacer), ("quotedword",))
        for number in (4, 9):
            example = question.replace("Turn 9", f"Turn {number}").replace("\n", spacer)
            check(True, "onlyuser", example, ("onlyuser", "again"))

    # Compact examples inside a larger jump are not competing blocks.
    for label in ("\n**User:**\nagain", " (skipped: demo)"):
        example = "onlyuser\n## Turn 4" + label
        text = gap.replace("## Turn 3", "## Turn 7").replace("onlyuser", example)
        warnings = Counter()
        _, turns = search.parse_markdown(text, warnings)
        expect(warnings == {"incomplete_sessions": 1} and [t["turn"] for t in turns] == [1, 7]
               and turns[0]["assistant"] == "alpha" and turns[1]["user"] == example
               and turns[1]["assistant"] == "gamma", "compact examples must stay in the question")


def test_search_ambiguity(home):
    _, gap = gap_fixture()
    gap = gap.replace("turns: 3", "turns: 5").replace("## Turn 3", "## Turn 5")
    marker = "\n\n## Turn 3\n\n**User:**\n\n"
    for word, example in (("onlyuser", "again"), ("alpha", "quotedword")):
        for newline in ("\n", "\r\n"):
            text = gap.replace(word, word + marker + example).replace("\n", newline)
            (home / "gap.md").write_bytes(text.encode())
            warnings = Counter()
            meta, turns = search.parse_markdown(text, warnings)
            expect(warnings == dict(incomplete_sessions=1, ambiguous_sessions=1, ambiguous_spans=1)
                   and meta["ambiguous"] and len(turns) == 1 and turns[0]["assistant"] == "alpha",
                   "preserve the unambiguous prefix only")
            for token in ("onlyuser", example, "gamma"):
                for role in ("all", "assistant", "user"):
                    data = json.loads(invoke_search(home, "--root", str(home), "--json",
                                                    "--role", role, token))
                    hits = [m for r in data["results"] for m in r["matches"]]
                    if role == "all":
                        expect(len(hits) == 1 and hits[0]["role"] == "unknown"
                               and hits[0]["turn"] is None and hits[0]["ambiguous"]
                               and hits[0]["candidate_turns"] == [3, 5], "searchable ambiguity")
                    else:
                        expect(not hits, "no guessed attribution")
    wrapped = gap.replace("onlyuser", "onlyuser\n~~~md" + marker + "again\n~~~")
    meta, turns = search.parse_markdown(wrapped)
    expect(not meta.get("ambiguous") and turns[1]["turn"] == 5 and "again" in turns[1]["user"],
           "fenced marker stays literal")
    duplicate = gap + marker.replace("Turn 3", "Turn 5") + "other\n\n**Assistant:**\n\nreply"
    meta, turns = search.parse_markdown(duplicate)
    expect(meta.get("ambiguous") and len(turns) == 1, "two complete competing turns")
    quoted = gap.replace("alpha", "alpha" + marker + "quotedword\n\n**Assistant:**\n\nquotedanswer")
    meta, turns = search.parse_markdown(quoted)
    expect([t["turn"] for t in turns] == [1, 5] and turns[0]["assistant"] == "alpha"
           and "quotedword" in turns.unknown[0][0] and turns[1]["user"] == "onlyuser",
           "an isolated complete example between two gaps has no reliable speaker")
    intact, _ = gap_fixture()
    example = "alpha" + marker.replace("Turn 3", "Turn 42") + "quotedword\n\n**Assistant:**\n\nquotedanswer"
    warnings = Counter()
    _, turns = search.parse_markdown(intact.replace("alpha", example), warnings)
    expect(not warnings and len(turns) == 3 and turns[0]["assistant"] == example,
           "complete out-of-range example in an intact archive")


def test_structured(home):
    view = home / "demo.md"
    path = home / "demo.chat.jsonl"
    marker = "\n\n## Turn 3\n\n**User:**\n\nquotedword\n\n**Assistant:**\n\nquotedanswer"
    turns = [dict(user="onlyuser" + marker, assistant=["progress", "gamma"]),
             dict(user="token " + KEY, assistant=["reply"]),
             dict(user="last", assistant=["alpha" + marker]),
             dict(user="x" * 60001, assistant=["neverwritten"])]
    with mock.patch.dict(os.environ, CHAT_EXPORT_V2="1"):
        common.write_archive(view, "demo", "synthetic", turns)
    rows = path.read_bytes().splitlines(keepends=True)
    expect(json.loads(rows[1])["assistant"] == ["progress", "gamma"], "reply boundaries")
    for f in (view, path):
        expect(not f.stat().st_mode & 0o077 and KEY not in f.read_text()
               and "neverwritten" not in f.read_text(), "private redacted skip")
    def query(role="all"):
        return json.loads(invoke_search(home, "--root", str(home), "--json", "--role", role, "quotedword"))
    def hits(data):
        return [(m["turn"], m["role"]) for r in data["results"] for m in r["matches"]]
    data = query()
    expect(data["stats"]["total_files_scanned"] == 1 and not data["stats"]["warnings"]
           and hits(data) == [(1, "user"), (3, "assistant")], "one session from two files")
    expect(hits(query("user")) == [(1, "user")] and hits(query("assistant")) == [(3, "assistant")],
           "embedded role labels are literal")
    for replacement in (b"", b"bad\n", b"\xff\n", rows[2] * 2):
        path.write_bytes(rows[0] + rows[1] + replacement + b"".join(rows[3:]))
        data = query()
        expect(data["stats"]["warnings"]["incomplete_sessions"] == 1 and
               hits(data) == [(1, "user"), (3, "assistant")], "independent records survive")
    path.write_bytes(b"broken\n")
    expect(not hits(query()), "no stale fallback")
    path.write_bytes(b"".join(rows))
    view.write_text("stale")
    expect(query()["stats"]["warnings"]["missing_or_stale_views"] == 1, "stale view")
    with mock.patch.dict(os.environ, CHAT_EXPORT_V2="1"):
        common.write_archive(view, "demo", "synthetic", turns)
    path.unlink()
    expect(query()["stats"]["warnings"]["missing_authoritative_files"] == 1, "missing authority")


def test_search_dates(home):
    early = "2026-10-02T01:59:59.999999998+02:00"
    late = "2026-10-01T23:59:59.999999999Z"
    for name, stamp in (("a", early), ("b", late)):
        (home / (name + ".md")).write_text(common.render("claude", name, [], timestamp=stamp))

    def report(*args):
        return json.loads(invoke_search(home, "--root", str(home), "--json", *args))

    both = report("--until", "2026-10-01")
    expect([r["session_id"] for r in both["results"]] == ["b", "a"] and
           both["stats"]["date_range"] == {"earliest": early, "latest": late}, "nanosecond ordering")
    expect(report("--until", early)["results"] == both["results"][1:] and
           report("--since", late)["results"] == both["results"][:1], "nanosecond boundaries")
    expect(search.parse_timestamp("2026-10-01T00:00:00.12Z")[1] == 120_000_000, "fraction padding")


def test_search_entries(home):
    broken = mock.Mock()
    broken.is_symlink.side_effect = OSError("synthetic")
    sibling = mock.Mock(path=str(home / "ok.md"))
    sibling.name = "ok.md"
    sibling.is_symlink.return_value = sibling.is_dir.return_value = False
    sibling.is_file.return_value = True
    warnings = Counter()
    with mock.patch.object(search.os, "scandir") as scan:
        scan.return_value.__enter__.return_value = [broken, sibling]
        expect(list(search.archive_files(home, warnings)) == [home / "ok.md"]
               and warnings == {"unreadable_entries": 1}, "entry error must preserve siblings")


def test_search_output(home):
    payload = "中文 ![diagram](demo) [link](demo) <b> ``code``\x1b[31m\x07"
    name = "demo\n# file.md"
    (home / name).write_text(common.render("claude", "demo", [
        {"user": payload, "assistant": ["x" * 30 + "complete" + "y" * 30]},
    ], title=payload, cwd="/demo/[test]\x07"))

    def cli(*args):
        return invoke_search(home, "--root", str(home), *args)

    digest = cli("--format", "markdown", "中文")
    expect(digest.count(r"\!\[diagram\]\(demo\) \[link\]\(demo\) \<b\> \`\`code\`\`") == 2
           and r"demo \# file\.md" in digest and r"/demo/\[test\]" in digest, "escaped Markdown")
    plain = cli("--format", "text", "中文")
    expect("中文" in plain and "demo # file.md" in plain and
           all(c.isprintable() or c == "\n" for c in plain), "terminal controls")
    raw, = json.loads(cli("--json", "中文"))["results"]
    expect(raw["title"] == raw["matches"][1]["snippet"] == payload and raw["path"] == name, "raw JSON")
    for width, expected in (("8", "complete"), ("0", "")):
        result, = json.loads(cli("--json", "--context-chars", width, "complete"))["results"]
        expect(result["matches"][0]["snippet"] == expected, "full match or empty snippet")


def test_search(home):
    root = home / "archive"
    root.mkdir()
    turns = [{"user": "部署 Alpha\n## Notes\n**bold**", "assistant": ["Beta\n**Assistant:**\n结论"]},
             {"user": "Gamma", "assistant": ["x" * (common.MAX_TURN_CHARS + 1)]},
             {"user": "Another", "assistant": ["Gamma here"]}]
    title = 'Demo "quoted"'
    chat = common.render("cursor-cli", "a", turns, title=title, timestamp="2026-10-01T00:00:00Z",
                         cwd="/demo/Project", source_file="demo.db")
    meta, parsed = search.parse_markdown(chat)
    expect(meta["title"] == title and meta["source_file"] == "demo.db" and parsed[1]["skipped"],
           "frontmatter or skipped turn lost")
    expect(parsed[0]["assistant"] == turns[0]["assistant"][0] and parsed[0]["user"] == turns[0]["user"],
           "only exact markers and first assistant should split sections")
    (root / "a.md").write_text(chat)
    for name, source, stamp, message in (
        ("b", "cursor-app", "2026-10-02T01:59:59.999999999+02:00", "alpha"),
        ("c", "grok-bot", "2026-10-01T00:00:00", "alpha alpha"),
        ("d", "claude", "", "other"),
        ("e", "codex", "invalid", "other"),
    ):
        body = common.render(source, name, [{"user": message, "assistant": ["Reply"]}],
                             timestamp=stamp, title="Plain")
        (root / (name + ".md")).write_text(body.replace('"Plain"', "Plain"))
    (root / "notes.md").write_text("# Notes")
    (root / "bad.md").write_bytes(b"\xff\x00")
    (root / "broken.md").write_text(chat.split("**Assistant:**")[0])
    (root / "binary.md").write_bytes(chat.encode() + b"\x00")
    external = home / "external"
    external.mkdir()
    (external / "extra.md").write_text(chat)
    (root / "linked").symlink_to(external, target_is_directory=True)
    (root / "loop").symlink_to(root, target_is_directory=True)
    (root / "outside.md").symlink_to(external / "extra.md")
    (root / "inside.md").symlink_to(root / "a.md")
    (home / "alias").symlink_to(root, target_is_directory=True)

    def snapshot():
        return {p: (p.lstat().st_mtime_ns, p.read_bytes() if not p.is_symlink() and p.is_file() else None)
                for p in home.rglob("*")}

    def cli(*args):
        return invoke_search(home, "--dest", "~/archive", *args)

    def report(*args):
        return json.loads(cli("--json", *args))

    def ids(*args):
        return "".join(r["session_id"] for r in report(*args)["results"])

    before = snapshot()
    stats = report("--stats")["stats"]
    expect(stats["matched_sessions"] == 5 and stats["total_turns"] == 7 and stats["skipped_turns"] == 1,
           "archive totals including skipped turns")
    expect(stats["warnings"]["symlinks"] == 4 and stats["skipped_files"] == 4, "unsafe or malformed files")
    expect(stats["date_range"]["latest"].startswith("2026-10-02") and stats["by_cwd"] == {"/demo/Project": 1},
           "archive date range and projects")
    expect(ids() == "bacde" and ids("alpha", "--limit", "0") == "bca", "sort by date, hits and id")
    limited = report("alpha", "--limit", "1")
    expect(limited["results"][0]["title"] == "Plain" and limited["stats"]["matched_sessions"] == 3
           and limited["stats"]["returned_sessions"] == 1, "limit must not shrink summary")
    expect(ids("alpha", "gamma") == "a" and ids("alpha", "quoted", "--role", "user") == ""
           and ids("alpha", "another") == "a" and not ids("alpha", "plain", "gamma"),
           "session-wide AND")
    expect(ids("Alpha", "--case-sensitive") == "a" and ids("a.ph.") == "" and ids("--regex", "a.ph.") == "bca",
           "case, literal and regex modes")
    expect(ids("--source", "claude,") == "d", "trailing source separator")
    expect(ids("--source", "CURSOR") == "ba" and ids("--source", "cursor-cli") == "a",
           "cursor alias and exact name")
    expect(ids("--source", "grok,claude", "--source", "codex") == "cde", "repeatable source aliases")
    expect(ids("--since", "2026-10-01", "--until", "2026-10-01") == "bac", "whole day and undated")
    expect(ids("--since", "2026-10-01T00:00:00.1Z") == "b" and
           ids("--until", "2026-10-01T02:00:00+02:00") == "ac" and
           ids("--until", "2026-10-01T00:00:00") == "ac", "Z, offset and naive inclusive bounds")
    expect(ids("--cwd", "missing", "--cwd", "PROJ") == "a", "cwd should match any substring")
    expect(ids("quoted", "--role", "all") == "a" and not ids("quoted", "--role", "user"), "title scope")
    expect(ids("部署", "--role", "user") == "a" and not ids("部署", "--role", "assistant"), "Unicode user")
    hit = report("结论", "--role", "assistant", "--context-chars", "4")["results"][0]["matches"][0]
    expect(hit["turn"] == 1 and "结论" in hit["snippet"] and len(hit["snippet"]) <= 4, "snippet window")
    filtered = report("--stats", "--source", "cursor", "--since", "2026-10-01", "--cwd", "demo", "Beta")
    expect(filtered["stats"]["by_source"] == {"cursor-cli": 1} and filtered["stats"]["matched_turns"] == 1
           and filtered["stats"]["total_turns"] == 3 and not filtered["results"], "filtered stats")
    expect("Turn 1 [user]: 部署" in cli("--format", "text", "部署") and "Sources:" in cli("--stats"), "text")
    digest = cli("--format", "markdown", "beta")
    expect(digest.startswith("# Chat Export Digest") and "## " + title in digest and
           "> Turn 1 [assistant]: Beta" in digest, "Markdown digest")
    expect("No matching sessions" in cli("nothing") and not report("nothing")["results"], "empty search")
    for args in (("--regex", "["), ("--since", "2026-02-30"), ("--until", "bad"),
                 ("--since", "2026-10-02", "--until", "2026-10-01"), ("--limit", "-1"),
                 ("--context-chars", "-1"), ("--root", "missing"), ("--root", "archive/a.md"),
                 ("--root", "alias"), ("--source", ""), ("--source", ","), ("--source", " , "),
                 ("--json", "--format", "markdown"), ("--format", "text", "--json")):
        invoke_search(home, "--root", str(root), *args, code=2)
    expect(snapshot() == before, "search changed archive, symlink targets or temporary home")


def main():
    expect(sys.dont_write_bytecode, "test runner must disable bytecode writes")
    for test in (test_redaction, test_claude, test_codex_rollout_keeps_final_answer, test_codex_thread_history,
                 test_cursor_app, test_grok, test_export_all, test_search_roundtrip, test_search,
                 test_search_turns, test_search_gap, test_search_gap_examples,
                 test_search_ambiguity, test_structured, test_search_dates, test_search_entries, test_search_output,
                 test_cleaner, test_dossier, test_stats, test_audit, test_timeline, test_structured_readers):
        with tempfile.TemporaryDirectory() as tmp:
            test(Path(tmp).resolve())
    print("CHAT_EXPORT_TEST_OK")


if __name__ == "__main__":
    main()
