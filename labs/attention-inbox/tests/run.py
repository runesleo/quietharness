#!/usr/bin/env python3
import importlib.util
import json
import os
import re
import select
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "inbox.py"
spec = importlib.util.spec_from_file_location("attention_inbox", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def load(name):
    return mod.load_json(str(ROOT / "fixtures" / name))


def expect(condition, message):
    if not condition:
        raise AssertionError(message)


VALID = "ATTENTION_EVENT_VALID"
INVALID = "ATTENTION_EVENT_INVALID"


def cli(command, *args, code=0, stdin=None):
    proc = subprocess.run([sys.executable, SCRIPT, command, *args], capture_output=True,
                          encoding="utf-8", input=stdin)
    expect(proc.returncode == code and not proc.stderr, f"{command} {args}: {proc}")
    if command == "stats" and ("--json" in args or "--format=json" in args):
        check_stats_counts(json.loads(proc.stdout))
    return proc.stdout


def check_output(command, path, text, data, code=0):
    actual = cli(command, path, code=code)
    expect(actual == text + "\n", f"{command} {path}: {actual!r}")
    for args in (("--json", path), (path, "--json")):
        raw = cli(command, *args, code=code)
        expect(json.loads(raw) == data, f"{command} {args}: {raw}")
        expect("合成" not in str(data) or "合成" in raw, "escaped UTF-8")


def test_fixtures():
    fixtures = ROOT / "fixtures"
    cases = [
        ("decision-required", "ACTION_REQUIRED task=synthetic-release gate=publish_release",
         "ACTION_REQUIRED", "concrete_decision", {"gate_id": "publish_release"}),
        ("internal-waiting", "SUPPRESS reason=no_concrete_user_decision",
         "SUPPRESS", "no_concrete_user_decision", {}),
        ("risk-alert", "RISK_ALERT task=synthetic-worker-health severity=high",
         "RISK_ALERT", "meaningful_risk", {"severity": "high"}),
        ("completion", "SUPPRESS reason=routine_completion", "SUPPRESS", "routine_completion", {}),
    ]
    for name, text, outcome, reason, extra in cases:
        path = fixtures / (name + ".json")
        event = load(path.name)
        check_output("check", path, VALID, {"status": VALID})
        check_output("render", path, text, {
            "status": "ok", "outcome": outcome, "reason": reason,
            "event_id": event["event_id"], "task_ref": event["task_ref"], **extra,
        })
    expect(cli("batch", fixtures / "events.jsonl") == (
        "ACTION_REQUIRED task=synthetic-release gate=publish_release\n"
        "SUPPRESS reason=duplicate event=evt-batch-2\n"
        "SUPPRESS reason=routine_completion\n"), "batch fixture changed")
    expect(cli("batch", ROOT / "examples" / "adapter-output.jsonl") == (
        "SUPPRESS reason=no_concrete_user_decision\n"
        "ACTION_REQUIRED task=task-456 gate=public_publish\n"), "adapter output changed")


def test_inputs(path):
    bad_bytes = path.with_suffix(".bin")
    bad_bytes.write_bytes(b"\xff")
    for target, reason in ((path, "read"), (path.parent, "read"), (bad_bytes, "utf8")):
        for command in ("check", "render", "batch"):
            data = {"status": INVALID, "errors": [reason]}
            if command == "batch":
                data.update(status="invalid", results=[], counts={
                    "ACTION_REQUIRED": 0, "RISK_ALERT": 0, "SUPPRESS": 0, "invalid": 1})
            check_output(command, target, f"{INVALID} {reason}", data, 1)

    event = load("completion.json")
    bad_bytes.write_bytes(json.dumps(event).encode() + b"\n{\n" + b"\n" * 9000 + b"\xff\n{}")
    check_output("batch", bad_bytes,
                 f"SUPPRESS reason=routine_completion\n{INVALID} line=2 json\n{INVALID} utf8", {
        "status": "invalid", "errors": ["utf8"],
        "results": [
            dict(line=1, status="ok", outcome="SUPPRESS", reason="routine_completion",
                 task_ref=event["task_ref"], event_id=event["event_id"]),
            dict(line=2, status=INVALID, errors=["json"]),
        ],
        "counts": {"ACTION_REQUIRED": 0, "RISK_ALERT": 0, "SUPPRESS": 1, "invalid": 2},
    }, 1)

    for raw, reason in (("{", "json"), ("[1,2]", "object"), ("NaN", "json"),
                        ('"\\ud800"', "json"), ("[" * 2000, "json")):
        path.write_text(raw, encoding="utf-8")
        for command in ("check", "render"):
            check_output(command, path, f"{INVALID} {reason}", {"status": INVALID, "errors": [reason]}, 1)


def test_schema(path, event):
    malformed = dict(event, severity=["high"], decision=dict(event["decision"], gate_id=["g"]))
    path.write_text(json.dumps(malformed), encoding="utf-8")
    for command in ("check", "render"):
        check_output(command, path, f"{INVALID} severity;decision.gate_id",
                     {"status": INVALID, "errors": ["severity", "decision.gate_id"]}, 1)

    cases = {
        "kind": [[], {}, "bad"], "severity": [["high"], {}, "bad"],
        "schema_version": [True], "source_revision": [{}, [], True, False, None, 1.5],
        "summary": ["", " ", "字" * 501], "decision": [None, [], {}, {"required": 1}],
        "evidence": [None, {}, [1], [{}], [{"type": "log"}], [{"ref": "x"}],
                     [{"type": [], "ref": "x"}], [{"type": "bad", "ref": "x"}],
                     [{"type": "log", "ref": ""}], [{"type": "url", "ref": 1}],
                     [{"type": "log", "ref": "x", "label": None}],
                     [{"type": "log", "ref": "x", "extra": 1}]],
    }
    rows = [(dict(event, extra=True), "unknown")]
    for field, values in cases.items():
        rows.extend(({**event, field: value}, field) for value in values)
    for field, values in {
        "gate_id": [["g"], None], "question": [["q"], 1],
        "allowed_actions": ["yes", [""], [1], [[]], ["yes", "yes"]], "unknown": [True],
    }.items():
        for value in values:
            decision = {**event["decision"], field: value}
            rows.append((dict(event, decision=decision), "decision." + field))
    path.write_text("\n".join(json.dumps(row) for row, _ in rows), encoding="utf-8")
    results = [{"line": n, "status": INVALID, "errors": [reason]}
               for n, (_, reason) in enumerate(rows, 1)]
    expected = "\n".join(f"{INVALID} line={n} {reason}" for n, (_, reason) in enumerate(rows, 1))
    check_output("batch", path, expected, {
        "status": "invalid", "results": results,
        "counts": {"ACTION_REQUIRED": 0, "RISK_ALERT": 0, "SUPPRESS": 0, "invalid": len(rows)},
    }, 1)


def test_batch(path, event, risk):
    event = dict(event, summary="字" * 500, task_ref="合成", source_revision="4")
    path.write_text(json.dumps(event), encoding="utf-8")
    check_output("check", path, VALID, {"status": VALID})
    action = dict(status="ok", outcome="ACTION_REQUIRED", reason="concrete_decision",
                  event_id=event["event_id"], task_ref="合成", gate_id="publish_release")
    text = "ACTION_REQUIRED task=合成 gate=publish_release"
    check_output("render", path, text, action)
    duplicate = dict(event, source_revision=4, event_id="synthetic-copy")
    lines = [json.dumps(event), "", json.dumps(duplicate), json.dumps(risk)]
    results = [
        dict(action, line=1),
        dict(line=3, status="ok", outcome="SUPPRESS", reason="duplicate",
             event_id="synthetic-copy", task_ref="合成"),
        dict(line=4, status="ok", outcome="RISK_ALERT", reason="meaningful_risk",
             event_id=risk["event_id"], task_ref=risk["task_ref"], severity="high"),
    ]
    text += "\nSUPPRESS reason=duplicate event=synthetic-copy\nRISK_ALERT task=synthetic-worker-health severity=high"
    counts = {"ACTION_REQUIRED": 1, "RISK_ALERT": 1, "SUPPRESS": 1, "invalid": 0}
    path.write_text("\n".join(lines), encoding="utf-8")
    check_output("batch", path, text, dict(status="ok", results=results, counts=counts))
    lines[1:2] = ["{", "[1,2]"]
    results[1:1] = [dict(line=2, status=INVALID, errors=["json"]),
                    dict(line=3, status=INVALID, errors=["object"])]
    for n, result in enumerate(results, 1):
        result["line"] = n
    counts["invalid"] = 2
    text = text.replace("\nSUPPRESS", f"\n{INVALID} line=2 json\n{INVALID} line=3 object\nSUPPRESS")
    path.write_text("\n".join(lines), encoding="utf-8")
    check_output("batch", path, text, dict(status="invalid", results=results, counts=counts), 1)


def test_schema_compatibility(path, event):
    spaced = dict(event, evidence=[{"type": "log", "ref": " "}],
                  decision=dict(event["decision"], allowed_actions=[" "]))
    path.write_text(json.dumps(spaced), encoding="utf-8")
    check_output("check", path, VALID, {"status": VALID})
    expect(cli("render", path) == "SUPPRESS reason=no_concrete_user_decision\n", "blank action")

    template = json.dumps(dict(event, summary="合成", source_revision="REV"))
    revisions = ["1", "1.0", "1e0", "1e3", "1000", "9007199254740992", "9007199254740993.0",
                 "1e-400", "1e999", "NaN", "Infinity"]
    path.write_text("\n".join(template.replace('"REV"', rev) for rev in revisions), encoding="utf-8")
    data = json.loads(cli("batch", path, "--json", code=1))
    expect([row["reason"] for row in data["results"][:7]] == [
        "concrete_decision", "duplicate", "duplicate", "concrete_decision", "duplicate",
        "concrete_decision", "concrete_decision"], "numeric revision dedupe")
    expect(data["results"][7]["errors"] == ["source_revision"], "tiny fractional revision")
    expect(data["counts"]["invalid"] == 4, "invalid revisions")
    lines = cli("batch", path, code=1).splitlines()
    expect(lines[5] == lines[6] == lines[0] and lines[0].startswith("ACTION_REQUIRED "), "rounded revision")


def test_streaming(path, event):
    if Path("/dev/stdin").exists():
        with subprocess.Popen([sys.executable, SCRIPT, "batch", "/dev/stdin"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            proc.stdin.write(json.dumps(event).encode() + b"\n")
            proc.stdin.flush()
            expect(select.select([proc.stdout], [], [], 5)[0], "batch waited for EOF")
            expect(proc.stdout.readline() == b"SUPPRESS reason=routine_completion\n", "pipe result")
            proc.stdin.close()
            expect(proc.wait(timeout=5) == 0, "pipe exit")

    if sys.platform.startswith("linux"):
        import resource

        def limit_memory():
            limit = 64 * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

        # The line fits in memory, but the decoded list does not.
        line = json.dumps(event).encode() + b"\n"
        path.write_bytes(b"[" + b"0.0," * 1_000_000 + b"\n" + line)
        for command in ("check", "render", "batch"):
            proc = subprocess.run([sys.executable, SCRIPT, command, path, "--json"],
                                  preexec_fn=limit_memory, capture_output=True)
            expect(proc.returncode == 1 and not proc.stderr, f"memory limit: {proc}")
            data = json.loads(proc.stdout)
            if command == "batch":
                expect(data["status"] == "invalid" and data["counts"]["invalid"] == 1
                       and data["results"][0] == dict(line=1, status=INVALID, errors=["json"])
                       and data["results"][1]["reason"] == "routine_completion", "batch recovery")
            else:
                expect(data == dict(status=INVALID, errors=["json"]), "single event recovery")

        # Keep the dedupe set small while the input exceeds the address space limit.
        line = json.dumps(event).encode().ljust(1024) + b"\n"
        with path.open("wb") as stream:
            for _ in range(64):
                stream.write(line * 1024)
        for flags in ([], ["--json"]):
            proc = subprocess.run([sys.executable, SCRIPT, "batch", path, *flags],
                                  preexec_fn=limit_memory, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE)
            expect(proc.returncode == 0 and not proc.stderr, f"large batch: {proc}")

        proc = subprocess.run([sys.executable, SCRIPT, "stats", path, "--json"],
                              preexec_fn=limit_memory, capture_output=True)
        expect(proc.returncode == 0 and not proc.stderr, proc)
        report = json.loads(proc.stdout)
        check_stats_counts(report)
        expect(report["summary"]["duplicate_events"] == 65535, report)

        # A single physical line larger than the address space must also be recoverable.
        with path.open("wb") as stream:
            for _ in range(65):
                stream.write(b" " * (1024 * 1024))
            stream.write(b"\n" + line)
        proc = subprocess.run([sys.executable, SCRIPT, "stats", path, "--json"],
                              preexec_fn=limit_memory, capture_output=True)
        expect(proc.returncode == 1 and not proc.stderr, proc)
        report = json.loads(proc.stdout)
        check_stats_counts(report)
        expect(report["summary"]["valid_events"] == 1 and report["summary"]["invalid_events"] == 1, report)


def test_output_failures():
    if os.name != "posix":
        return
    args = [SCRIPT, "batch", ROOT / "fixtures" / "events.jsonl"]
    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as pipe:
        proc = subprocess.run([sys.executable, *args], stdout=pipe, stderr=subprocess.PIPE)
        expect(proc.returncode in (0, 141, -13) and not proc.stderr, f"broken pipe: {proc}")

        proc = subprocess.run([sys.executable, SCRIPT, "diff", args[-1], args[-1]],
                              stdout=pipe, stderr=subprocess.PIPE)
        expect(proc.returncode == 141 and not proc.stderr, f"diff broken pipe: {proc}")

        proc = subprocess.run([sys.executable, SCRIPT, "explain", args[-1]],
                              stdout=pipe, stderr=subprocess.PIPE)
        expect(proc.returncode == 141 and not proc.stderr, f"explain broken pipe: {proc}")

        for command in ("check", "render", "batch"):
            proc = subprocess.run([sys.executable, SCRIPT, command, ROOT / "fixtures"],
                                  stdout=pipe, stderr=subprocess.PIPE)
            expect(proc.returncode in (1, 141) and not proc.stderr, f"invalid broken pipe: {proc}")

    proc = subprocess.run([sys.executable, *args], preexec_fn=lambda: os.close(1),
                          stderr=subprocess.PIPE)
    expect(proc.returncode == 1 and not proc.stderr, f"closed stdout: {proc}")
    if Path("/dev/full").exists():
        with open("/dev/full", "wb") as full:
            for flags in ([], ["-u"]):
                for command in (args, [SCRIPT, "check", ROOT / "fixtures" / "completion.json"]):
                    proc = subprocess.run([sys.executable, *flags, *command], stdout=full,
                                          stderr=subprocess.PIPE)
                    expect(proc.returncode == 1 and not proc.stderr, f"full stdout: {proc}")


def expect_error(*args, code=1):
    proc = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, encoding="utf-8")
    expect(proc.returncode == code and not proc.stdout and proc.stderr
           and "Traceback" not in proc.stderr, f"unclean failure: {proc}")
    if code == 1:
        expect(len(proc.stderr.splitlines()) == 1, "multi-line adapter error")


def test_digest(path, decision, risk):
    # Synthetic timestamps and tasks, with ties resolved by physical line.
    rows = []
    for event in (risk, decision):
        for severity, day in (("high", "02"), ("critical", "03"), ("high", "01"), ("high", "01")):
            rows.append(dict(event, severity=severity, occurred_at=f"2030-01-{day}",
                             dedupe_key=str(len(rows)), source_revision=1.0))
    rows[4].update(summary="合成\nline\x1b", owner="owner\rname", source="test\tworker",
                   evidence=[dict(type="diff", ref="change\nfile", label="合成\u2028label")],
                   decision=dict(decision["decision"], question="Ready\nnow?", allowed_actions=["yes\nplease"]))
    rows.extend([dict(rows[4], source_revision="1"), load("completion.json"),
                 load("internal-waiting.json"), dict(decision, severity="low", dedupe_key="low")])
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    raw = cli("digest", path, "--json")
    expect("合成" in raw and raw == cli("digest", "--format", "json", path)
           == cli("digest", "--json", path, "--format", "json"), "JSON alias")
    for fmt in ("text", "markdown"):
        expect_error("digest", path, "--json", "--format", fmt, code=2)
    data = json.loads(raw)
    expect(data["status"] == "ok" and not data["suppressed"] and not data["invalid"], "digest status")
    expect(data["counts"] == dict(ACTION_REQUIRED=5, RISK_ALERT=4, SUPPRESS=3, invalid=0,
                                  filtered_out=0), "digest counts")
    expect(data["suppressed_by_reason"] == dict(duplicate=1, routine_completion=1,
                                                 no_concrete_user_decision=1), "reasons")
    expect([x["line"] for x in data["action_required"]] == [6, 7, 8, 5, 12], "action order")
    expect([x["line"] for x in data["risk_alerts"]] == [2, 3, 4, 1], "risk order")
    expect(data["action_required"][3]["summary"] == rows[4]["summary"], "JSON content changed")
    filtered = json.loads(cli("digest", path, "--min-severity", "critical", "--include-suppressed", "--json"))
    expect(filtered["counts"] == dict(ACTION_REQUIRED=1, RISK_ALERT=1, SUPPRESS=3, invalid=0,
                                      filtered_out=7), "severity counts")
    expect([x["line"] for x in filtered["suppressed"]] == [9, 10, 11], "filter before dedupe")
    for flags in ((), ("--format", "markdown")):
        text = cli("digest", path, *flags, "--include-suppressed")
        expect(text.index("ACTION_REQUIRED") < text.index("RISK_ALERT") < text.index("Suppressed"),
               "digest priority")
        for value in ("合成 line", "owner=owner name", "source=test worker", "2030-01-02",
                      "gate=publish_release", "Ready now?", "yes please", "diff change file 合成 label",
                      "duplicate: 1", "routine_completion task=", risk["task_ref"], "[critical]"):
            expect(value in text, f"missing {value}")
        expect("\x1b" not in text and text.startswith("## ") == bool(flags), "digest format")

    path.write_text(json.dumps(rows[-1]), encoding="utf-8")
    expect("All clear" in cli("digest", path, "--min-severity", "medium"), "filtered quiet")
    path.write_bytes(b"\n{\n[]\n" + json.dumps(risk).encode() + b"\n\xff")
    data = json.loads(cli("digest", path, "--json", code=1))
    expect(data["status"] == "invalid" and data["errors"] == ["utf8"] and data["counts"]["invalid"] == 3
           and [x["line"] for x in data["invalid"]] == [2, 3] and data["risk_alerts"][0]["line"] == 4,
           "partial digest")
    text = cli("digest", path, "--min-severity", "critical", code=1)
    expect("All clear" not in text and "line=2 json" in text and "utf8" in text, "false all clear")
    expect(json.loads(cli("digest", path.parent, "--json", code=1))["errors"] == ["read"], "read error")


def adapted(*args):
    raw = cli("adapt", "--from", *args)
    events = [json.loads(line) for line in raw.splitlines()]
    for event in events:
        expect(mod.validate_event(event) == [], "invalid adapter output")
        expect(type(event["source_revision"]) is int and event["source_revision"] >= 1, "bad revision")
    return events


def test_checklist_digest(path):
    long_question = "Synthetic " + "a" * 510 + "?"
    path.write_text("- [ ] Source: change attribution?\n"
                    "- [ ] Review Source: A? Source: editor\n"
                    "- [ ] Review Source: B? Source: editor\n"
                    "- [ ] 合成问题 来源：示例\n"
                    "- [ ] " + long_question, encoding="utf-8")
    items = adapted("needs-me", path)
    expect([(e["decision"]["question"], e["source"]) for e in items] == [
        ("Source: change attribution?", "needs-me"), ("Review Source: A?", "editor"),
        ("Review Source: B?", "editor"), ("合成问题", "示例"), (long_question, "needs-me"),
    ], "only the final attribution suffix should be removed")
    expect(len({e["dedupe_key"] for e in items}) == 5, "distinct checklist decisions merged")
    path.write_text("\n".join(map(json.dumps, items)), encoding="utf-8")
    for fmt in ("text", "markdown"):
        text = cli("digest", path, "--format", fmt)
        expect("Question: " + long_question in text and text.count(long_question[:500]) == 1
               and text.count("Review Source: A?") == 1, "duplicate question summary")


def test_markdown(path, decision):
    fence = "\x1b[31m```synthetic\x1b[0m"
    event = dict(decision, summary=fence, owner=fence, evidence=[dict(type="log", ref=fence, label=fence)],
                 decision=dict(decision["decision"], question="Check " + fence))
    path.write_text(json.dumps(event), encoding="utf-8")
    text = cli("digest", path, "--format", "markdown")
    expect("```" not in text and "[31m" not in text and "[0m" not in text
           and text.count(r"\`\`\`synthetic") == 5, "unsafe Markdown fence or ANSI")
    expect(json.loads(cli("digest", path, "--json"))["action_required"][0]["summary"] == fence,
           "Markdown escaping changed JSON")


def test_opc_gates(path):
    task = dict(id="synthetic", status="active",
                decision_gate=dict(gate_id="review", question="Ready?", allowed_actions=["yes", "no"]),
                hard_gates_pending=["first", " review ", "first", "second"])
    path.write_text(json.dumps(task), encoding="utf-8")
    events = adapted("opc", path)
    expect(events == adapted("opc", path), "unstable gate events")
    expect([e["decision"]["gate_id"] for e in events] == ["review", "first", "second"]
           and all(e["kind"] == "decision_required" for e in events), "lost or repeated gates")
    expect(events[0]["decision"]["allowed_actions"] == ["yes", "no"]
           and [e["decision"]["question"] for e in events] ==
           ["Ready?", "Approve first for synthetic?", "Approve second for synthetic?"], "gate details")
    for field in ("dedupe_key", "event_id"):
        expect(len({e[field] for e in events}) == 3, "shared gate " + field)
    path.write_text("\n".join(map(json.dumps, events * 2)), encoding="utf-8")
    counts = json.loads(cli("batch", path, "--json"))["counts"]
    expect(counts["ACTION_REQUIRED"] == counts["SUPPRESS"] == 3, "gate deduplication")

    for field, values in (
        ("decision_gate", [False, 1, [], "", " ", {"gate_id": ""}, {"gate_id": False},
                           {"question": 0}, {"question": None}, {"allowed_actions": "yes"},
                           {"allowed_actions": [True]}, {"unexpected": "gate"}]),
        ("hard_gates_pending", [None, False, 1, "review", ["ok", ""], [True], ["\x1b[0m"]]),
    ):
        for value in values:
            path.write_text(json.dumps({**task, field: value}), encoding="utf-8")
            expect_error("adapt", "--from", "opc", path)


def test_opc_sanitizing(path):
    # All paths, task fields and timestamps here are synthetic.
    for prefix in ("/synthetic/folder/", "Z:\\synthetic\\folder\\"):
        task = dict(id=" " + prefix + "\x1b[32mtest\nitem\x1b[0m ", status="active",
                    owner="own\rer", primary_worker="\x9b31mworker", updated_at="synthetic\tstamp",
                    artifacts=[prefix + "proof\nfile\x1b[0m"], decision_gate="gate\nname")
        path.write_text(json.dumps(task), encoding="utf-8")
        item, = adapted("opc", path)
        expect(item["task_ref"] == item["summary"] == "test item" and "folder" not in json.dumps(item)
               and item["owner"] == "own er" and item["source"] == "worker"
               and item["occurred_at"] == "synthetic stamp" and item["evidence"][0]["ref"] == "proof file",
               "unsafe OPC fields")
        path.write_text(json.dumps(item), encoding="utf-8")
        expect(cli("batch", path) == "ACTION_REQUIRED task=test item gate=gate name\n", "unsafe batch")
    task.update(title="Synthetic\nsummary", decision_gate=dict(question="Ready\nnow?\x1b[0m"))
    path.write_text(json.dumps(task), encoding="utf-8")
    item, = adapted("opc", path, "--owner", "a\nb", "--source", "\x1b[31mtest")
    expect(item["owner"] == "a b" and item["source"] == "test" and item["summary"] == "Synthetic summary"
           and item["decision"]["question"] == "Ready now?", "unsafe override or question")


def test_adapters(path):
    checklist = ROOT.parent / "session-hooks/examples/needs-me.example.md"
    company = ROOT.parent / "opc-company/examples/synthetic-company"
    items = adapted("needs-me", checklist)
    expect(len(items) == 3 and items[0]["source"] == "weekly-cost-report"
           and items[0]["owner"] == "human" and items[0]["severity"] == "medium"
           and "Source:" not in items[0]["summary"] and items[0]["decision"]["allowed_actions"]
           == ["approve", "reject", "defer"] and all(map(mod.concrete_decision, items)), "checklist")
    expect(adapted("needs-me", checklist) == items, "unstable checklist")
    path.write_text("# Synthetic\n<!--\n- [ ] hidden\n-->\nnotes\n- [ ] " + "字" * 510
                    + "\n- [X] closed\n- [x] done\n", encoding="utf-8-sig")
    item, = adapted("needs-me", path)
    expect(len(item["summary"]) == 500 and item["source"] == "needs-me"
           and item["evidence"][0]["ref"] == path.name + ":6", "BOM/comments/line")
    full = adapted("needs-me", path, "--include-completed", "--source", "test", "--owner", "review",
                   "--severity", "critical")
    expect(len(full) == 3 and all(e["source"] == "test" and e["owner"] == "review"
                                  and e["severity"] == "critical" for e in full), "overrides")
    expect(all(e["kind"] == "completion" and e["decision"] == {"required": False}
               for e in full[1:]), "checked items")
    tasks = adapted("opc", company)
    expect([e["task_ref"] for e in tasks] == ["product-release", "research-to-content"]
           and tasks[0]["owner"] == "product" and tasks[0]["source"] == "worker-a", "OPC example")
    expect(adapted("opc", company / "tasks/product-release.json") == tasks[:1], "single task")

    folder = path.parent / "tasks"
    folder.mkdir()
    cases = [
        ("failed ", {}, "failure", "high"), (" Blocked ", {}, "blocked", "medium"),
        ("DONE", {}, "completion", "low"), (" Completed ", {}, "completion", "low"),
        ("active", {}, "info", "low"),
        ("blocked", dict(hard_gates_pending=["review"]), "decision_required", "medium"),
        ("active", dict(decision_gate=dict(gate_id="publish", question="Ready?"),
                        claimed_by="worker"), "decision_required", "medium"),
    ]
    for i, (status, fields, _, _) in reversed(list(enumerate(cases))):
        task = dict(id=f"synthetic-{i}", status=status, artifacts=[str(path), "docs/proof.txt"], **fields)
        (folder / f"{i}.json").write_text(json.dumps(task), encoding="utf-8")
    events = adapted("opc", path.parent)
    expect([(e["kind"], e["severity"]) for e in events] == [case[2:] for case in cases], "OPC mapping")
    expect(events[0]["owner"] == "opc" and events[0]["source"] == "opc-company"
           and events[-1]["source"] == "worker", "OPC fallback")
    expect(events[0]["evidence"] == [dict(type="artifact", ref=ref)
                                     for ref in (path.name, "docs/proof.txt")], "artifact privacy")
    expect(events[-2]["decision"]["gate_id"] == "review" and events[-1]["decision"] == dict(
        required=True, gate_id="publish", question="Ready?", allowed_actions=["approve", "hold", "request_changes"]),
        "OPC decisions")
    expect(all(e["decision"] == {"required": False} for e in events[:-2]), "false decision")

    if Path("/dev/stdin").exists():
        for source, target, command, stream, counts in (
            ("needs-me", checklist, "batch", "/dev/stdin", (3, 0, 1)),
            ("opc", path.parent, "digest", "/dev/stdin", (2, 1, 4)),
            ("needs-me", checklist, "digest", "-", (3, 0, 1)),
        ):
            with subprocess.Popen([sys.executable, SCRIPT, "adapt", "--from", source, target,
                                   "--include-completed"], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                result = subprocess.run([sys.executable, SCRIPT, command, stream, "--json"],
                                        stdin=proc.stdout, capture_output=True, timeout=10)
                expect(proc.wait(timeout=5) == result.returncode == 0 and not proc.stderr.read()
                       and not result.stderr, "adapter pipeline")
                data = json.loads(result.stdout)
                expect(tuple(data["counts"][k] for k in ("ACTION_REQUIRED", "RISK_ALERT", "SUPPRESS"))
                       == counts, "pipeline outcomes")

    for source in ("needs-me", "opc"):
        expect_error("adapt", "--from", source, path.parent / "missing")
        path.write_bytes(b"\xff")
        expect_error("adapt", "--from", source, path)
    for raw in ("{", "[]", "{}", '{"id":"test","status":"active","artifacts":[{}]}'):
        (folder / "z.json").write_text(raw, encoding="utf-8")
        expect_error("adapt", "--from", "opc", path.parent)


def test_diff(path, decision, risk, completion):
    # Synthetic snapshots and reference time.
    before, after = path.with_suffix(".before"), path.with_suffix(".after")
    args = ("diff", before, after, "--now", "2030-01-02T08:00:00+08:00")

    def write(target, rows):
        target.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def row(key, event=risk, **fields):
        return dict(dict(event, dedupe_key=key, source_revision=1,
                         occurred_at="2030-01-01T00:00:00Z"), **fields)

    def keys(name):
        return [item["dedupe_key"] for item in report[name]]

    write(before, [row("back", completion), row("gone"), row("done"), row("up"),
                   row("down", severity="critical"), row("ask"), row("alert", decision),
                   row("summary"), row("gate", decision), row("question", decision),
                   row("stable"), row("quiet", completion)])
    write(after, [
        row("new", occurred_at="2029-12-31T23:30:00"), row("back"),
        row("done"), row("done", completion, source_revision="next"), row("done", source_revision=1.0),
        row("up", severity="critical"), row("down"), row("ask", decision), row("alert"),
        row("summary", summary="合成\n`test`\x1b[31mred\x1b[0m\t"),
        row("gate", decision, decision=dict(decision["decision"], gate_id="other")),
        row("question", decision, decision=dict(decision["decision"], question="Ready?")),
        row("stable", completion, source_revision="z"), row("stable", source_revision="a",
            occurred_at="2030-01-01T08:00:00+08:00"), row("stable", completion, source_revision="a"),
        row("quiet", completion)])
    raw = cli(*args, "--json")
    report = json.loads(raw)
    expected = dict(new=["new", "back"], resolved=["done", "gone"], escalated=["up", "ask"],
                    deescalated=["alert", "down"], changed=["summary", "gate", "question"],
                    unchanged=["stable"], overdue=["new"], unknown_age=[])
    for group, names in expected.items():
        expect(keys(group) == names and report["counts"][group] == len(names), group)
    expect(report["status"] == "ok" and "合成" in raw, "UTF-8 report")
    expect(report["escalated"][1]["previous"]["outcome"] == "RISK_ALERT", "previous outcome")
    expect(report["new"][0]["age_hours"] == 24.5 and report["overdue"][0]["overdue_hours"] == .5,
           "default SLA")
    expect(report["unchanged"][0]["age_hours"] == 24, "offset boundary")
    expect(cli(*args, "--format", "json") == raw, "diff alias")
    expect(cli("diff", before, after, "--now", "2030-01-02T08:00:00.0+0800", "--json") == raw,
           "compact ISO offset")
    for flag in ("--fail-on-new", "--fail-on-overdue"):
        expect(cli(*args, "--json", flag, code=1) == raw, "full report on " + flag)
    text = cli(*args)
    markdown = cli(*args, "--format", "markdown")
    expect("合成 `test`red" in text and "overdue=0.5h" in text, text)
    expect("## changed (3)" in markdown and r"合成 \`test\`red" in markdown, markdown)
    expect(all(c not in text + markdown for c in ("\x1b", "\t", "[31m")), "unsafe diff")

    write(before, [])
    write(after, [row("unknown", occurred_at="unknown"), row("future", occurred_at="2031-01-01"),
                  row("critical", severity="critical", occurred_at="2030-01-01T22:00:00Z"),
                  row("high", occurred_at="2030-01-01T20:00:00Z"),
                  row("medium", decision, occurred_at="2030-01-01T18:00:00Z")])
    options = ("--sla-hours", "5", "--sla-hours-by-severity", "critical=1,high=4")
    report = json.loads(cli(*args, "--json", *options))
    expect(keys("new") == ["critical", "high", "future", "unknown", "medium"], "age ordering")
    expect(keys("overdue") == ["critical", "medium"] and keys("unknown_age") == ["unknown"], "SLA")
    expect(report["unknown_age"][0]["age_hours"] is None and report["new"][2]["age_hours"] == 0,
           "unknown and future")
    cli(*args, "--fail-on-new", *options, code=1)
    cli(*args, "--fail-on-overdue")
    cli("diff", after, after, "--now", "2030-01-02T00:00:00", "--fail-on-new")
    cli("diff", after, after, "--now", "2030-01-02T00:00:00Z", "--fail-on-overdue", *options, code=1)
    cli("diff", before, before, "--fail-on-overdue", "--fail-on-new")

    for bad in ("0", "-2", "nan", "inf", "1e999", "bad", ""):
        expect_error(*args, "--sla-hours", bad)
        expect_error(*args, "--sla-hours-by-severity", "medium=" + bad)
    for bad in ("high", "urgent=1", "low=2,"):
        expect_error(*args, "--sla-hours-by-severity", bad)
    expect_error("diff", before, after, "--now", "yesterday")
    expect_error("diff", before, after, "--now", "2030-01-02T08:00:00+08:70")
    expect_error(*args, "--json", "--format", "text")
    expect_error(*args, "--format", "csv")
    expect_error("diff", before)

    before.write_bytes(b"\n{\n")
    after.write_bytes(b"{}\n" + json.dumps(row("valid")).encode() + b"\n\xff")
    report = json.loads(cli(*args, "--json", "--fail-on-new", code=1))
    expect(report["status"] == "invalid" and keys("new") == ["valid"], "partial diff")
    expect([(i["input"], i["line"]) for i in report["invalid"]] ==
           [("before", 2), ("after", 1), ("after", 3)], "diff line numbers")
    expect(report["errors"] == [dict(input="after", errors=["utf8"])], "diff binary")
    report = json.loads(cli("diff", path.parent / "absent", path.parent, "--json", code=1))
    expect(report["errors"] == [dict(input=side, errors=["read"]) for side in ("before", "after")],
           "diff unreadable")


def test_legacy_usage():
    for command in ("check", "render", "batch", "digest", "adapt"):
        options = ["--from", "needs-me"] if command == "adapt" else []
        proc = subprocess.run([sys.executable, SCRIPT, command, *options, "input", "--bad"],
                              capture_output=True, encoding="utf-8")
        expect(proc.returncode == 2 and not proc.stdout and
               "{check,render,batch,digest,adapt}" in proc.stderr, proc.stderr)


def test_diff_boundaries(path, decision):
    # All events and times here are synthetic.
    empty = path.with_suffix(".empty")
    empty.write_bytes(b"")
    events = ROOT / "fixtures" / "events.jsonl"
    boundary = ("diff", empty, events, "--sla-hours", "0.011", "--fail-on-overdue", "--now")
    for fraction in ("599999", "6"):
        report = json.loads(cli(*boundary, "2026-10-06T14:10:39." + fraction + "Z", "--json"))
        expect(not report["overdue"], "at or below SLA")
    late = (*boundary, "2026-10-06T14:10:39.600001Z")
    expect("overdue=1µs" in cli(*late, code=1), "tiny overrun")
    expect(json.loads(cli(*late, "--json", code=1))["overdue"][0]["overdue_hours"] > 0,
           "rounded away positive excess")

    def write(rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    write([dict(decision, occurred_at="20300101T120000+0800")])
    args = ("diff", empty, path, "--now", "2030-01-03T00:00:00Z")
    report = json.loads(cli(*args, "--json", "--fail-on-overdue", code=1))
    expect(report["overdue"][0]["age_hours"] == 44, "basic timestamp")
    for stamp in ("20300103T080000+0800", "2030-01-03 08:00+08", "20300103",
                  "2030-01-02T23:30:00,000000-00:30"):
        expect(json.loads(cli("diff", empty, path, "--now", stamp, "--json")) == report, stamp)
    invalid = ["2030-01-01T00:00:00" + suffix for suffix in
               ("+01:60:00", "+01:60", "-0160", "+24", "-24:00", ".0000009Z", "z")]
    invalid += ["2030-W01-1", "2030-02-29", "2030-01-01X00:00:00", "20300101T12:0000"]
    write([dict(decision, dedupe_key=stamp, occurred_at=stamp) for stamp in invalid])
    report = json.loads(cli(*args, "--json", "--fail-on-overdue"))
    expect(len(report["unknown_age"]) == len(invalid), "unsupported event timestamps")
    for stamp in invalid:
        expect_error("diff", empty, path, "--now", stamp)

    value = r"\![x](url) <img> **a** _b_ | ~c~ &amp; `"
    literal = r"\\\!\[x\]\(url\) \<img\> \*\*a\*\* \_b\_ \| \~c\~ \&amp\; \`"
    write([dict(decision, dedupe_key=value, task_ref=value, summary=value,
                occurred_at="2030-01-03", decision=dict(decision["decision"],
                                                       gate_id=value, question=value))])
    expect(cli(*args, "--format", "markdown").count(literal) == 5, "literal Markdown fields")
    expect(cli(*args).count(value) == 5, "plain fields")
    raw = cli(*args, "--json")
    item = json.loads(raw)["new"][0]
    expect(all(item[k] == value for k in ("dedupe_key", "task_ref", "summary", "gate_id", "question")),
           "raw JSON fields")
    data = path.read_text(encoding="utf-8")
    expect(cli("diff", empty, "-", *args[3:], "--json", stdin=data) == raw, "after stdin")
    expect(cli("diff", "-", empty, *args[3:], stdin=data) ==
           cli("diff", path, empty, *args[3:]), "before stdin")
    expect_error("diff", "-", "-")
    override = "--sla-hours-by-severity"
    expect_error(*args, override, "medium=1,medium=2")
    expect_error(*args, override, "medium=1", override, "medium=2")
    for flags in (("--json", "--format", "text", "--format", "json"),
                  ("--format", "markdown", "--json", "--format=json"),
                  ("--format=json", "--format=text", "--json")):
        expect_error(*args, *flags)
    expect(cli(*args, "--format=json", "--json", "--format=json") == raw, "JSON aliases")


def test_triage(path, decision, risk, completion):
    # Synthetic inputs in delivery order, with a fixed synthetic reference time.
    policy = path.with_suffix(".policy")
    now = "2030-01-02T00:00:00Z"
    args = ("triage", path, "-", "--now", now)

    def write(rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def run_policy(*flags, stamp=now, **settings):
        policy.write_text(json.dumps(dict(schema_version=1, **settings)), encoding="utf-8")
        return json.loads(cli("triage", path, "--policy", policy, "--now", stamp, "--json", *flags))

    def keys(bucket):
        return [item["dedupe_key"] for item in report[bucket]]

    ask = dict(decision, dedupe_key="ask", source="worker-a", source_revision=1)
    alert = dict(risk, dedupe_key="alert", source="worker-a", source_revision="z")
    write([ask, alert])
    rows = [dict(completion, dedupe_key="ask", source="worker-b", source_revision=2),
            dict(ask, source="worker-b", source_revision=1.0),
            dict(alert, source="worker-b", source_revision="a", severity="critical")]
    stdin = "\n" + "\n".join(map(json.dumps, rows))
    raw = cli(*args, "--json", stdin=stdin)
    report = json.loads(raw)
    expect(report["counts"] == dict(inputs=2, raw_events=5, valid_events=5, duplicates=1,
                                    active_keys=1, interrupt=1, defer=0, muted=0, suppressed=4,
                                    invalid=0, expired_mutes=0), "cross-input counts")
    expect(report["noise_reduction_pct"] == 80 and keys("interrupt") == ["alert"], "effective state")
    item, = report["interrupt"]
    expect((item["input"], item["line"], item["severity"]) == ("-", 4, "critical"), "provenance")
    expect([s["valid_events"] for s in report["by_input"]] == [2, 3], "input stats")
    expect(report["by_source"]["worker-b"] == dict(valid_events=3, interrupt=1, defer=0,
                                                   muted=0, suppressed=2), "source stats")
    expect(cli(*args, "--format=json", stdin=stdin) == raw ==
           cli(*args, "--fail-on-interrupt", "--json", code=1, stdin=stdin), "interrupt exit")
    text = cli(*args, stdin=stdin)
    expect("SUPPRESSED" not in text and "80.0%" in text and "INTERRUPT (1)" in text, text)
    expect("reason=duplicate" in cli(*args, "--include-suppressed", stdin=stdin), "hidden duplicate")

    quiet = dict(start="23:00", end="08:00", timezone="+08:00")
    write([ask, alert, dict(alert, dedupe_key="urgent", severity="critical")])
    phone = dict(id="phone", action="interrupt", channel="phone", gate_id="publish_release")
    for zone in ("+08:00", "+0800", "+08"):
        report = run_policy(stamp="2030-01-01T15:00:00Z", quiet_hours=dict(quiet, timezone=zone), rules=[phone])
        expect(report["quiet_hours_active"] and keys("interrupt") == ["urgent"]
               and keys("defer") == ["ask", "alert"] and report["defer"][0]["channel"] == "phone"
               and all(i["reason"] == "quiet_hours" for i in report["defer"]), "overnight start")
    expect(not run_policy(quiet_hours=quiet)["quiet_hours_active"], "overnight end")
    report = run_policy(stamp="2030-01-01T23:59:59Z", quiet_hours=dict(quiet, allow_kinds=["decision_required"],
                                                                 allow_severities=[]))
    expect(keys("interrupt") == ["ask"], "kind only")
    for stamp, active in (("12:00", True), ("13:59", True), ("14:00", False)):
        report = run_policy(stamp="2030-01-01T" + stamp, quiet_hours=dict(start="12:00", end="14:00"))
        expect(report["quiet_hours_active"] == active, "daytime " + stamp)
    report = run_policy("--fail-on-interrupt", quiet_hours=dict(quiet, timezone="-00:30", allow_severities=[]))
    expect(not report["interrupt"], "negative offset")

    mute = dict(id="maintenance", source="worker-a", owner=alert["owner"], max_severity="high",
                task_ref_prefix="synthetic-", until="2030-01-02T08:00:01+08:00")
    expired = dict(id="old", source="worker-a", until="2030-01-02T08:00:00+08:00")
    write([ask, alert, dict(alert, dedupe_key="urgent", severity="critical"),
           dict(alert, dedupe_key="other", owner="synthetic-ops"),
           dict(alert, dedupe_key="log", source="worker-b")])
    rules = [phone, dict(id="log", action="suppress", dedupe_key="log"),
             dict(id="review", action="defer", min_severity="high", kind="risk_alert",
                  outcome="RISK_ALERT", reason="review later"),
             dict(id="fallback", source="worker-a", action="suppress")]
    report = run_policy(mutes=[expired, mute, dict(id="second", dedupe_key="alert")], rules=rules)
    expect(report["expired_mutes"] == [expired] and report["counts"]["expired_mutes"] == 1, "expiry")
    expect(keys("muted") == ["alert"] and report["muted"][0]["matched_rule"] == "maintenance"
           and report["muted"][0]["reason"] == "muted_by_policy", "first active mute")
    expect(keys("interrupt") == ["ask"] and report["interrupt"][0]["channel"] == "phone"
           and keys("defer") == ["urgent", "other"] and report["defer"][0]["reason"] == "review later"
           and keys("suppressed") == ["log"] and report["suppressed"][0]["reason"] == "suppressed_by_policy",
           "rule order or AND matching")
    text = cli("triage", path, "--policy", policy, "--now", now)
    expect("EXPIRED_MUTES (1)" in text and "old expired" in text and "MUTED (1)" in text, text)

    write([dict(alert, severity="critical"), dict(ask, dedupe_key="unknown", occurred_at="?"),
           dict(ask, dedupe_key="b", occurred_at="20300101"), dict(ask, dedupe_key="a", occurred_at="20300101"),
           dict(ask, dedupe_key="older", occurred_at="2030-01-01T00:00:00+01:00"),
           dict(ask, dedupe_key="high", severity="high", occurred_at="unknown")])
    report = run_policy(max_interrupts=2)
    expect(keys("interrupt") == ["high", "older"] and keys("defer") == ["a", "b", "unknown", "alert"]
           and all(i["reason"] == "interruption_budget_exceeded" for i in report["defer"])
           and report["noise_reduction_pct"] == 66.7, "budget order")
    report = run_policy("--max-interrupts", "5", max_interrupts=1)
    expect(keys("defer") == ["alert"], "budget override")

    value = "合成 <img> [x](url) **a**"
    summary = value + "\n\x1b[31m"
    write([dict(ask, summary=summary)])
    report = run_policy(policy_name=value, rules=[dict(phone, channel=value)])
    expect(report["interrupt"][0]["summary"] == summary, "raw JSON")
    markdown = cli("triage", path, "--policy", policy, "--format", "markdown")
    expect(markdown.startswith("## ") and "\x1b" not in markdown and "<img>" not in markdown
           and markdown.count(r"合成 \<img\> \[x\]\(url\) \*\*a\*\*") == 3, markdown)
    example = ROOT / "examples/policy.example.json"
    report = json.loads(cli("triage", ROOT / "fixtures/events.jsonl", "--policy", example, "--now", now, "--json"))
    expect(report["policy"] == "synthetic-ops" and report["interrupt"][0]["matched_rule"] == "release",
           "example policy")


def test_triage_errors(path, risk):
    policy = path.with_suffix(".policy")
    args = ("triage", path, "--policy", policy)
    quiet = dict(start="23:00", end="08:00")
    mute = dict(id="test", source="worker-a")
    rule = dict(mute, action="interrupt")
    path.write_text(json.dumps(risk), encoding="utf-8")
    policy.write_bytes(b'{"schema_version":1.0,"max_interrupts":2e0}')
    report = json.loads(cli(*args, "--format", "json", "--json"))
    expect(type(report["max_interrupts"]) is int and report["max_interrupts"] == 2, "integer policy")
    cli(*args, "--format", "text", "--format", "text")
    for raw in (
        b"{", b"{}", b"[]", b"\xff", b'{"schema_version":true}', b'{"schema_version":NaN}',
        b'{"schema_version":1,"max_interrupts":1,"max_interrupts":20}',
        b'{"schema_version":1,"rules":[{"id":"r","source":"a","action":"defer","action":"interrupt"}]}',
        b'{"schema_version":1,"mutes":[{"id":"m","source":"a","source":"b"}]}',
        b'{"schema_version":1,"max_interrupts":2.00000000000000000001}',
        b'{"schema_version":1,"max_interrupts":Infinity}',
    ):
        policy.write_bytes(raw)
        expect_error(*args)
    schema = json.loads((ROOT / "schema/inbox-policy.schema.json").read_text(encoding="utf-8"))
    expect(schema["$defs"]["text"]["pattern"] == mod.POLICY_TEXT.pattern, "policy text schema drift")
    for value in ("\ufeff", "\u0085", "\u001c", "\x7f", "\x00", "\n", "\t", "\r"):
        expect(not mod.policy_text(value) and not mod.policy_text("a" + value), "control in policy")
    expect(not mod.policy_text("\u00a0\u2003\u3000") and mod.policy_text("\u2003合成"), "policy spaces")
    for settings in (
        dict(policy_name="\x1b[31m"), dict(rules=[dict(rule, id="\x1b[31mreview")]),
        dict(mutes=[dict(id="mute", task_ref_prefix="\x00")]), dict(policy_name="\ufeff"),
        dict(rules=[dict(rule, reason="a\u0085")]), dict(mutes=[dict(mute, id="\u001c")]),
        dict(rules=[dict(rule, channel="a\tb")]),
        dict(max_interrupts=2.5), dict(max_interrupts=0.0), dict(max_interrupts=-1.0),
        dict(max_interrupts=False), dict(max_interrupts="2"),
        dict(extra=True), dict(policy_name=" "), dict(policy_name="x" * 121),
        dict(max_interrupts=0), dict(max_interrupts=True), dict(max_interrupts=1.5),
        dict(mutes=[mute, mute]), dict(rules=[rule, rule]), dict(mutes=[dict(id="blank")]),
        dict(rules=[dict(id="blank", action="interrupt")]), dict(rules=[mute]),
        dict(mutes=[rule]), dict(rules=[dict(rule, max_severity="high")]),
        dict(mutes=[dict(mute, until="2030-02-29")]), dict(mutes=[dict(mute, until="2030-01-01T01:01:01.1234567")]),
        dict(rules=[dict(rule, kind=[])]), dict(rules=[dict(rule, channel="")]),
        dict(rules=[dict(rule, action="send")]), dict(rules=[dict(rule, outcome="SUPPRESS")]),
    ):
        policy.write_text(json.dumps(dict(schema_version=1, **settings)), encoding="utf-8")
        expect_error(*args)
    for change in (dict(start="1:00"), dict(end="24:00"), dict(start="１２:00"), dict(start="08:00"),
                   dict(timezone="local"), dict(timezone="+24"), dict(timezone="-0160"), dict(extra=True),
                   dict(allow_kinds=["info", "info"]), dict(allow_severities=[{}])):
        policy.write_text(json.dumps(dict(schema_version=1, quiet_hours={**quiet, **change})), encoding="utf-8")
        expect_error(*args)
    expect_error("triage")
    expect_error("triage", "-", "-")
    for flags in (("--now", "bad"), ("--policy", path.parent), ("--format", "markdown", "--json"),
                  ("--format", "json", "--format", "text"), ("--json", "--format=text", "--format=json")):
        expect_error("triage", path, *flags)
    for value in ("0", "-1", "1.5", "1_0", "true"):
        expect_error("triage", path, "--max-interrupts", value)

    stream = b"\xff\n" + json.dumps(risk).encode() + b"\n"
    path.write_bytes(stream)
    for source in (path, "-"):
        proc = subprocess.run([sys.executable, SCRIPT, "triage", source, "--json"],
                              input=stream if source == "-" else None, capture_output=True)
        expect(proc.returncode == 1 and not proc.stderr, f"UTF-8 recovery: {proc}")
        report = json.loads(proc.stdout.decode("utf-8"))
        expect(report["invalid"] == [dict(input=str(source), line=1, errors=["utf8"])]
               and report["interrupt"][0]["line"] == 2 and report["counts"]["raw_events"] == 2,
               "lost event after invalid UTF-8")
    if os.name == "posix":
        filename = os.fsencode(path) + b"\xff"
        with open(filename, "wb") as output:
            output.write(stream)
        report = json.loads(cli("triage", filename, "--json", code=1))
        for group in ("by_input", "invalid", "errors", "interrupt"):
            expect(report[group][0]["input"] == str(path) + r"\xff", "escaped filename")
        for fmt in ("text", "markdown"):
            cli("triage", filename, "--format", fmt, code=1)
        expect_error("triage", path, "--policy", filename)

    path.write_bytes(b"\n{\n{}\n" + json.dumps(risk).encode() + b"\n\xff")
    report = json.loads(cli("triage", path, path.parent, "-", "--json", code=1, stdin=json.dumps(risk)))
    expect(report["status"] == "invalid" and report["counts"]["invalid"] == 4
           and report["counts"]["valid_events"] == 2 and report["counts"]["duplicates"] == 1
           and [i["line"] for i in report["invalid"]] == [2, 3, 5], "partial triage")
    expect(report["errors"] == [dict(input=str(path), line=5, errors=["utf8"]),
                                dict(input=str(path.parent), line=1, errors=["read"])], "input errors")
    expect(json.loads(cli("triage", "-", "--json", stdin="\n"))["noise_reduction_pct"] == 0.0, "empty")


def check_stats_counts(report):
    summary, groups, cadence = report["summary"], report["breakdowns"], report["cadence"]
    baseline = summary["baseline"]
    total = summary["in_window_events"]
    expect(summary["inputs"] == len(groups["by_input"]), summary)
    for field in ("raw_events", "valid_events", "invalid_events"):
        expect(summary[field] == sum(row[field] for row in groups["by_input"]), summary)
    for row in [summary] + groups["by_input"]:
        expect(row["raw_events"] == row["valid_events"] + row["invalid_events"], row)
    expect(summary["invalid_events"] == len(report["invalid"]), summary)
    expect(summary["valid_events"] == total + summary["filtered_out_by_window"], summary)
    expect(total == baseline["interrupts"] + baseline["suppressed"], summary)
    expect(baseline["interrupts"] == baseline["action_required"] + baseline["risk_alert"], summary)
    for field, numerator in (("interruption_rate_pct", baseline["interrupts"]),
                             ("noise_reduction_pct", baseline["suppressed"])):
        expect(baseline[field] == (round(100 * numerator / total, 1) if total else 0.0), baseline)
    for name in ("by_source", "by_task", "by_owner"):
        rows = groups[name]
        expect(sum(r["total"] for r in rows) == total, rows)
        for field in ("interrupts", "suppressed"):
            expect(sum(r[field] for r in rows) == baseline[field], rows)
        if name != "by_owner":
            expect(sum(r["duplicates"] for r in rows) == summary["duplicate_events"], rows)
    for field in ("action_required", "risk_alert"):
        expect(sum(r[field] for r in groups["by_source"]) == baseline[field], groups)
    for name, count in (("by_kind", total), ("by_severity", total), ("by_gate", baseline["action_required"]),
                        ("suppression_reasons", baseline["suppressed"])):
        expect(sum(r["count"] for r in groups[name]) == count, groups)
    reasons = {r["reason"]: r["count"] for r in groups["suppression_reasons"]}
    for reason in ("duplicate", "superseded"):
        expect(reasons.get(reason, 0) == summary[reason + "_events"], summary)
    for name in ("by_day", "by_hour"):
        expect(sum(r["total"] for r in cadence[name]) == total - cadence["unknown_timestamp_events"], cadence)
    for field in ("interrupts", "suppressed"):
        expect(sum(r[field] for r in cadence["by_day"]) == sum(r[field] for r in cadence["by_hour"]), cadence)
    for rows in (groups["by_source"], groups["by_task"], groups["by_owner"], cadence["by_day"], cadence["by_hour"]):
        for row in rows:
            expect(row["total"] == row["interrupts"] + row["suppressed"], row)
    impact = report["policy_impact"]
    if impact:
        avoided = impact["deferred"] + impact["snoozed"] + impact["policy_suppressed"]
        expect(impact["baseline_interrupts"] == baseline["interrupts"] == impact["policy_interrupts"] + avoided, impact)
        expect(impact["interrupts_avoided"] == avoided, impact)
        expect(sum(r["count"] for r in impact["by_mute"]) == impact["snoozed"], impact)
        expect(sum(r["count"] for r in impact["by_rule"]) <= baseline["interrupts"] - impact["snoozed"], impact)
        expect(impact["noise_reduction_pct"] == (round(100 * (total - impact["policy_interrupts"]) / total, 1)
                                                if total else 0.0), impact)
        count = baseline["interrupts"]
        expect(impact["interrupt_reduction_pct"] == (round(100 * avoided / count, 1) if count else 0.0), impact)


def test_stats_streams(path, decision):
    line = json.dumps(decision).encode()
    path.write_bytes(b"bad\n" + line)
    for alias in ("-", "/dev/stdin"):
        with path.open("rb", buffering=0) as stream:
            stream.seek(4)
            proc = subprocess.run([sys.executable, SCRIPT, "stats", alias, "--json"], stdin=stream,
                                  capture_output=True)
        expect(proc.returncode == 0 and not proc.stderr, proc)
        report = json.loads(proc.stdout)
        check_stats_counts(report)
        expect(report["summary"]["raw_events"] == 1, report)
        proc = subprocess.run([sys.executable, SCRIPT, "stats", alias, "--policy", "/dev/stdin"],
                              input=b"bad policy", capture_output=True)
        expect(proc.returncode == 1 and not proc.stdout and b"cannot share stdin" in proc.stderr, proc)
    path.write_bytes(line)
    if os.name == "posix":
        proc = subprocess.run([sys.executable, SCRIPT, "stats", path, "-", "--json"],
                              preexec_fn=lambda: os.close(0), capture_output=True)
        expect(proc.returncode == 1 and not proc.stderr, proc)
        report = json.loads(proc.stdout)
        check_stats_counts(report)
        expect(report["errors"] == [dict(input="-", line=1, errors=["read"])]
               and report["summary"]["baseline"]["interrupts"] == 1, report)

    limit = 1024 * 1024
    large = json.dumps(dict(decision, event_id="x" * limit)).encode()
    path.write_bytes(b" " * (limit + 1) + b"\n{" + b"x" * (3 * limit) + b"\n" + large + b"\n"
                     + line.ljust(limit) + b"\r\n" + line)
    report = json.loads(cli("stats", path, "--json", code=1))
    expect(report["invalid"] == [dict(input=str(path), line=i, errors=["line_too_long"]) for i in (1, 2, 3)]
           and report["summary"]["valid_events"] == 2 and report["summary"]["duplicate_events"] == 1, report)


def test_stats_revisions(path, decision, completion):
    # Synthetic revisions, gates and calendar boundaries.
    changed = dict(decision, source_revision=5, decision=dict(decision["decision"], gate_id="new"))
    closed = dict(decision, dedupe_key="closed")
    rows = [decision, changed, decision, closed, dict(completion, dedupe_key="closed")]
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    report = json.loads(cli("stats", path, "--json"))
    expect(report["breakdowns"]["by_gate"] == [dict(gate_id="new", count=1)]
           and report["summary"]["superseded_events"] == 2 and report["summary"]["duplicate_events"] == 1, report)
    for stamp, zone in (("9999-12-31T23:30:00Z", "+01"), ("0001-01-01T00:30:00Z", "-01")):
        report = json.loads(cli("stats", "-", "--tz", zone, "--json", stdin=json.dumps(dict(decision, occurred_at=stamp))))
        expect(report["cadence"]["unknown_timestamp_events"] == 1 and not report["cadence"]["by_hour"]
               and not report["cadence"]["by_day"], report)


def test_stats_escaping(path, decision):
    value = 'synthetic "\\ total=999  interrupts=999'
    row = dict(decision, source=value, owner=value, task_ref=value, decision=dict(decision["decision"], gate_id=value))
    policy = path.with_suffix(".policy")
    policy.write_text(json.dumps(dict(schema_version=1, policy_name=value,
                                      rules=[dict(id=value, action="interrupt", source=value)],
                                      mutes=[dict(id=value, dedupe_key="quiet")])), encoding="utf-8")
    path = path.with_name("synthetic total=999  interrupts=999")
    path.write_text(json.dumps(row) + "\n" + json.dumps(dict(row, dedupe_key="quiet")), encoding="utf-8")
    out = cli("stats", path, "--policy", policy)
    for field in ("source", "task_ref", "owner", "gate_id", "policy_name"):
        expect(field + "=" + json.dumps(value) in out, out)
    expect(out.count("- id=" + json.dumps(value)) == 2 and "input=" + json.dumps(str(path), ensure_ascii=False) in out, out)

    controls = "".join(map(chr, [*range(128, 160), 0x61c, 0x200e, 0x200f, *range(0x2028, 0x202f),
                                 *range(0x2066, 0x206a)]))
    source = "合成" + controls + value
    raw = cli("stats", "-", "--json", stdin=json.dumps(dict(decision, source=source)))
    expect(not any(c in raw for c in controls) and json.loads(raw)["breakdowns"]["by_source"][0]["source"] == source, raw)


def test_stats(path, decision, risk, completion):
    # Synthetic deliveries and timestamps straddling midnight at +08:00.
    first = "2030-01-01T15:00:00Z"
    last = "2030-01-02T00:00:00+08:00"
    ask = dict(decision, source="alpha", owner="one", task_ref="a", occurred_at=first)
    alert = dict(risk, source="beta", owner="two", task_ref="b", occurred_at=last)
    done = dict(completion, source="beta", owner="two", task_ref="b", occurred_at=last)
    older = dict(ask, source_revision=2)
    second = path.with_suffix(".jsonl")
    path.write_text("\n".join(map(json.dumps, [older, ask, done])), encoding="utf-8")
    second.write_text(json.dumps(alert), encoding="utf-8")
    replay = dict(ask, source="beta", source_revision=4.0)
    unknown = dict(done, kind="blocked", dedupe_key="unknown", occurred_at="unknown")
    stdin = "\n" + json.dumps(replay) + "\n" + json.dumps(unknown)
    args = ("stats", path, second, "-", "--tz", "+0800", "--top", "1")
    raw = cli(*args, "--json", stdin=stdin)
    expect(raw == cli(*args, "--format=json", stdin=stdin), "deterministic stats")
    result = json.loads(raw)
    summary = result["summary"]
    expect(result["status"] == "ok" and result["policy_impact"] is None, "baseline only")
    expect([summary[k] for k in ("inputs", "raw_events", "valid_events", "invalid_events",
                                 "in_window_events", "unique_keys", "duplicate_events", "superseded_events")]
           == [3, 6, 6, 0, 6, 4, 1, 1], summary)
    expect(summary["baseline"] == dict(action_required=1, risk_alert=1, interrupts=2, suppressed=4,
                                        noise_reduction_pct=66.7, interruption_rate_pct=33.3), summary)
    groups = result["breakdowns"]
    expect(groups["by_source"][0] == dict(source="beta", total=4, action_required=0, risk_alert=1,
                                           interrupts=1, suppressed=3, duplicates=1, noise_rate_pct=75.0), groups)
    expect([r["task_ref"] for r in groups["by_task"]] == ["a", "b"]
           and groups["by_task"][0]["duplicates"] == 1, groups)
    expect(groups["by_owner"][0] == dict(owner="one", total=3, interrupts=1, suppressed=2), groups)
    expect(groups["by_gate"] == [dict(gate_id="publish_release", count=1)], groups)
    expect(groups["by_kind"][0] == dict(kind="decision_required", count=3)
           and [r["severity"] for r in groups["by_severity"]] == ["high", "medium", "low"], groups)
    expect([r["reason"] for r in groups["suppression_reasons"]] ==
           ["duplicate", "no_concrete_user_decision", "routine_completion", "superseded"], groups)
    cadence = result["cadence"]
    expect(cadence["timezone"] == "+08:00" and cadence["peak_interrupt_hours"] == [0, 23]
           and cadence["unknown_timestamp_events"] == 1, cadence)
    expect(cadence["by_day"] == [dict(date="2030-01-01", total=3, interrupts=1, suppressed=2),
                                 dict(date="2030-01-02", total=2, interrupts=1, suppressed=1)], cadence)
    expect(cadence["by_hour"] == [dict(hour=0, total=2, interrupts=1, suppressed=1),
                                  dict(hour=23, total=3, interrupts=1, suppressed=2)], cadence)
    pilot = result["pilot_readiness"]
    expect(pilot["distinct_sources"] == dict(count=2, target=2, met=True)
           and pilot["meaningful_events"] == dict(count=2, target=5, met=False)
           and pilot["decision_events"]["count"] == 1 and "Phone" in pilot["decision_events"]["note"], pilot)
    for fmt in ("text", "markdown"):
        out = cli(*args, "--format", fmt, stdin=stdin)
        if fmt == "markdown":
            expect("## Baseline" in out and "| beta |" in out and "| alpha |" not in out
                   and "| duplicate |" in out and "| superseded |" not in out and "| 00 |" in out, out)
        else:
            expect('source="beta"' in out and 'source="alpha"' not in out and 'reason="duplicate"' in out
                   and 'reason="superseded"' not in out and "hour=00" in out and "hour=23" in out, out)

    window = json.loads(cli(*args, "--since", first, "--until", last, "--json", stdin=stdin))["summary"]
    expect(window["filtered_out_by_window"] == 1 and window["window"]["unknown_timestamp_events"] == 1
           and window["window"]["earliest_occurred_at"] == "2030-01-01T15:00:00+00:00"
           and window["window"]["latest_occurred_at"] == "2030-01-01T16:00:00+00:00", window)
    rows = [ask, dict(ask, occurred_at=last), dict(done, dedupe_key=ask["dedupe_key"],
                                                 occurred_at="2030-01-03")]
    point = json.loads(cli("stats", "/dev/stdin", "--since", last, "--until", last, "--tz", "-05:00",
                           "--json", stdin="\n".join(map(json.dumps, rows))))
    expect(point["summary"]["baseline"]["interrupts"] == 1 and point["summary"]["duplicate_events"] == 0
           and point["summary"]["filtered_out_by_window"] == 2
           and point["cadence"]["peak_interrupt_hours"] == [11], "window before deduplication")
    empty = json.loads(cli("stats", path, "--until", "2029-01-01", "--tz", "Z", "--json"))
    expect(empty["summary"]["baseline"]["noise_reduction_pct"] == 0.0
           and empty["cadence"]["timezone"] == "UTC" and not empty["cadence"]["peak_interrupt_hours"], empty)


def test_stats_policy(path, risk):
    # Synthetic policy and evaluation time.
    now = "2030-01-01T00:00Z"
    policy = path.with_suffix(".policy")
    rows = [dict(risk, dedupe_key=str(i), severity="high" if i == 2 else "critical") for i in range(5)]
    path.write_text("\n".join(map(json.dumps, rows + [rows[0]])), encoding="utf-8")
    settings = dict(schema_version=1, policy_name="synthetic", max_interrupts=2,
                    quiet_hours=dict(start="23:00", end="01:00"),
                    mutes=[dict(id="expired", source=risk["source"], until=now), dict(id="same", dedupe_key="0")],
                    rules=[dict(id="same", action="suppress", dedupe_key="1"),
                           dict(id="route", action="interrupt", source=risk["source"])])
    policy.write_text(json.dumps(settings), encoding="utf-8")
    args = (path, "--policy", policy, "--now", now)

    def snapshot():
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in path.parent.iterdir() if p.is_file()}

    before = snapshot()
    baseline = json.loads(cli("stats", *args, "--json"))
    expect(baseline["policy_impact"]["policy_interrupts"] == 2, baseline)
    report = json.loads(cli("stats", *args, "--max-interrupts", "1", "--json"))
    expect(report["pilot_readiness"]["meaningful_events"] == dict(count=5, target=5, met=True), report)
    impact = report["policy_impact"]
    expect(impact == dict(policy_name="synthetic", evaluated_at="2030-01-01T00:00:00+00:00",
                          baseline_interrupts=5, policy_interrupts=1, interrupts_avoided=4,
                          interrupt_reduction_pct=80.0, deferred=2, snoozed=1, policy_suppressed=1,
                          expired_mutes=1, noise_reduction_pct=83.3,
                          by_rule=[dict(id="route", count=3), dict(id="same", count=1)],
                          by_mute=[dict(id="same", count=1)]), impact)
    expect(report["summary"] == baseline["summary"] and report["breakdowns"] == baseline["breakdowns"], report)
    expect("Policy impact" in cli("stats", *args, "--format", "markdown"), "policy display")
    expect(snapshot() == before, "stats modified files")
    triage = json.loads(cli("triage", *args, "--max-interrupts", "1", "--json"))
    expect(impact["noise_reduction_pct"] == triage["noise_reduction_pct"]
           and impact["deferred"] == triage["counts"]["defer"], triage)

    policy.write_text('{"schema_version":1}', encoding="utf-8")
    impact = json.loads(cli("stats", *args, "--json"))["policy_impact"]
    triage = json.loads(cli("triage", *args, "--json"))
    expect(impact["policy_name"] == triage["policy"] == "default", impact)


def test_stats_errors(path, decision):
    missing = path.with_suffix(".missing")
    path.write_bytes(b"\n{\n{}\n\xff\n" + json.dumps(decision).encode())
    args = ("stats", path, missing, "-")
    result = json.loads(cli(*args, "--json", code=1, stdin="[]"))
    expect(result["status"] == "invalid" and result["summary"]["invalid_events"] == 4
           and result["summary"]["baseline"]["interrupts"] == 1, result)
    expect([(r["input"], r["line"]) for r in result["invalid"]] ==
           [(str(path), 2), (str(path), 3), (str(path), 4), ("-", 1)], result)
    expect(result["errors"] == [dict(input=str(path), line=4, errors=["utf8"]),
                                dict(input=str(missing), line=1, errors=["read"])], result)
    expect(result["breakdowns"]["by_input"][0] == dict(input=str(path), raw_events=4, valid_events=1,
                                                        invalid_events=3), result)
    text = cli(*args, code=1, stdin="")
    expect("line=4 utf8" in text and "line=1 read" in text, text)
    unsafe = "\x1b[31m[x](url)\n# <tag>|"
    row = dict(decision, source=unsafe, task_ref=unsafe, owner=unsafe, decision=dict(decision["decision"], gate_id=unsafe))
    for fmt in ("text", "markdown"):
        out = cli("stats", "-", "--format", fmt, stdin=json.dumps(row))
        expect("\x1b" not in out and "31m" not in out and "\n# <tag>" not in out, out)
        if fmt == "markdown":
            expect(r"\[x\]\(url\)" in out and "<tag>" not in out and r"\|" in out, out)
    for flag, value in (("--now", "2030-01-01"), ("--max-interrupts", "1")):
        proc = subprocess.run([sys.executable, SCRIPT, "stats", path, flag, value], capture_output=True)
        expect(proc.returncode == 1 and not proc.stdout and b"require --policy" in proc.stderr, proc)
    expect_error("stats")
    expect_error("stats", "-", "/dev/stdin")
    for flags in (("--now", "bad"), ("--since", "2030-02-29"), ("--until", "bad"),
                  ("--since", "2030-02-01", "--until", "2030-01-01"), ("--policy", missing),
                  ("--json", "--format", "text"), ("--format", "markdown", "--format", "json")):
        expect_error("stats", path, *flags)
    for zone in ("+24", "+00:60", "-2500", "utc", "Z\n", "+1"):
        expect_error("stats", path, "--tz", zone)
    for option in ("--max-interrupts", "--top"):
        for value in ("0", "-1", "true", "1.1"):
            expect_error("stats", path, option, value)
    policy = path.with_suffix(".policy")
    policy.write_text('{"schema_version":1,"max_interrupts":true}', encoding="utf-8")
    expect_error("stats", path, "--policy", policy)


def json_lines(*records):
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records)


def test_decide(path, event, risk, completion):
    fixture = ROOT / "fixtures/decision-required.json"
    base = ("--task-ref", event["task_ref"], "--action", "hold")
    fixed = (*base, "--expected-revision", "4", "--decided-at", "2030-02-03T01:02:03Z",
             "--actor", "合成审核人", "--note", "等一下", "--channel", "synthetic")
    raw = cli("decide", fixture, *fixed, "--format", "jsonl")
    record = json.loads(raw)
    expect(raw == json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n", raw)
    expect(record["source_revision"] == 4 and record["decision_id"].startswith("dec-")
           and record["actor"] == "合成审核人" and record["note"] == "等一下"
           and record["channel"] == "synthetic" and record["owner"] == event["owner"]
           and record["source"] == event["source"], record)
    expect(record == json.loads(cli("decide", "-", *fixed, "--json",
                                    stdin=fixture.read_text(encoding="utf-8"))), "unstable decision")
    expect(cli("decide", fixture, *fixed, "--decision-id", "synthetic-id") ==
           'DECISION_RECORDED id="synthetic-id" task="synthetic-release" gate="publish_release" action="hold" rev=4\n',
           "decision token")
    other = dict(event, dedupe_key="synthetic-alt", event_id="synthetic-alt", source_revision="rev-4",
                 decision=dict(event["decision"], gate_id="synthetic-other"))
    path.write_text(json_lines(other), encoding="utf-8")
    chosen = json.loads(cli("decide", fixture, path, *base, "--gate-id", "synthetic-other",
                            "--expected-revision", "rev-4", "--format=json"))
    expect(chosen["source_revision"] == "rev-4" and chosen["decided_at"].endswith("Z")
           and mod.utc_time(chosen["decided_at"]), chosen)
    expect("ambiguous" in cli("decide", fixture, path, *base, code=1), "ambiguous task")
    for flag, value in (("--action", "bad"), ("--gate-id", "wrong"), ("--expected-revision", "04"),
                        ("--decided-at", "2030-02-30"), ("--decision-id", " "), ("--actor", "a\n"),
                        ("--note", "\x7f"), ("--channel", "\ufeff"), ("--action", "hold\t")):
        options = base[:2] if flag == "--action" else base
        error = json.loads(cli("decide", fixture, *options, flag, value, "--json", code=1))
        expect(error["status"] == "invalid" and error["errors"], error)
        if flag == "--action":
            expect("approve_publish" in str(error), error)
    for replacement in (risk, completion):
        rows = json_lines(event, dict(replacement, dedupe_key=event["dedupe_key"], source_revision=5), event)
        cli("decide", "-", *base, stdin=rows, code=1)
    for args in (("--action", "hold"), ("--event-id", "x"), (*base, "-"), (*base, "--json", "--format=json")):
        expect_error("decide", "-", *args, code=2)
    expect_error("decide", fixture, *base, "--expected-revision", "3", "--format=jsonl")
    schema = mod.load_json(ROOT / "schema/inbox-decision.schema.json")
    policy = mod.load_json(ROOT / "schema/inbox-policy.schema.json")
    expect(schema["additionalProperties"] is False
           and schema["properties"]["decided_at"] == policy["$defs"]["mute"]["properties"]["until"]
           and set(schema["required"]) <= record.keys() <= schema["properties"].keys(), schema)
    expect(not mod.validate_attention_decision(record), record)
    for key in schema["required"]:
        expect(mod.validate_attention_decision({k: v for k, v in record.items() if k != key}), key)
    for key, value in (("source_revision", True), ("source_revision", " "), ("schema_version", True),
                       ("decided_at", "2030-01-01T24:00Z"), ("actor", "\x80"), ("extra", "x")):
        expect(mod.validate_attention_decision(dict(record, **{key: value})), key)


def test_reconcile(path, event, risk, completion):
    example = ROOT / "examples/decisions.example.jsonl"
    events = ROOT / "fixtures/events.jsonl"
    adapter = ROOT / "examples/adapter-output.jsonl"
    flags = ("--fail-on-conflict", "--fail-on-stale", "--fail-on-pending", "--fail-on-rejected")
    report = json.loads(cli("reconcile", events, adapter, "--decisions", example, "--json", *flags))
    expect([r["source_revision"] for r in report["resolved"]] == [1, "rev-3"]
           and report["suppressed_count"] == 3, report)
    path.write_text(json_lines(event, risk, completion), encoding="utf-8")
    before = path.read_bytes()
    decision = json.loads(cli("decide", path, "--dedupe-key", event["dedupe_key"], "--action", "hold",
                              "--decided-at", "2030-01-01", "--actor", "合成", "--json"))
    args = ("reconcile", path, "--decisions", "-")

    def review(*records, options=(), code=0):
        return json.loads(cli(*args, *options, "--json", stdin=json_lines(*records), code=code))

    second = dict(decision, decision_id="synthetic-second", actor="second", decided_at="20300102T000000Z")
    resolved = review(decision, decision, second)["resolved"][0]
    expect(resolved["action"] == "hold" and resolved["duplicate_count"] == 1
           and resolved["decision_ids"] == [decision["decision_id"], "synthetic-second"]
           and resolved["actors"] == ["合成", "second"] and resolved["decided_at"] == second["decided_at"], resolved)
    opposite = dict(second, action="approve_publish")
    conflict = review(decision, opposite, options=("--fail-on-conflict",), code=1)
    expect(conflict["conflicted"][0]["decisions"] == [decision, opposite] and not conflict["resolved"]
           and not conflict["pending"], conflict)
    markdown = cli(*args, "--format", "markdown", stdin=json_lines(decision, opposite))
    expect("## CONFLICTED" in markdown and "合成" in markdown and "hold" in markdown, markdown)
    stale = [dict(decision, source_revision="4"), dict(decision, event_id="old")]
    rejected = [dict(decision, task_ref="other", gate_id="wrong"), dict(decision, gate_id="wrong"),
                dict(decision, action="other")]
    orphans = [dict(decision, dedupe_key=key) for key in ("unknown", risk["dedupe_key"], completion["dedupe_key"])]
    bad = stale + rejected + orphans
    for index, row in enumerate(bad):
        row["decision_id"] = f"synthetic-bad-{index}"
    report = review(*bad)
    for group, reasons in (("stale_decisions", ["revision_mismatch", "event_id_mismatch"]),
                           ("rejected_decisions", ["task_ref_mismatch", "gate_mismatch", "disallowed_action"]),
                           ("orphaned_decisions", ["not_action_required", "not_action_required", "unknown_dedupe_key"])):
        expect([row["reason"] for row in report[group]] == reasons, report)
        if group != "orphaned_decisions":
            expect(report["pending"][0][group] == report[group], report)
    for flag, records in (("--fail-on-pending", []), ("--fail-on-stale", stale + [decision]),
                          ("--fail-on-rejected", rejected + [decision])):
        expect(review(*records, options=(flag,), code=1)["status"] == "ok", flag)
    filtered = review(options=("--min-severity", "high", "--fail-on-pending"))
    expect(filtered["filtered_out"] == 1 and filtered["counts"]["risk_alerts"] == 1, filtered)
    expect(review(options=("--min-severity", "critical"))["counts"]["filtered_out"] == 2, filtered)
    text = cli(*args, stdin=json_lines(*bad))
    expect("PENDING" in text and "revision_mismatch" in text and "RISK_ALERTS" in text, text)
    expect(path.read_bytes() == before, "event input changed")
    bumped = dict(event, source_revision=5, event_id="synthetic-new")
    more = [dict(event, dedupe_key=k, severity="critical", occurred_at=t)
            for k, t in (("c", "2030-01-02"), ("b", "2030-01-01"), ("a", "2030-01-01"))]
    saved = path.with_suffix(".decisions")
    saved.write_text(json_lines(decision), encoding="utf-8")
    report = json.loads(cli("reconcile", path, "-", "--decisions", saved, "--decisions", example,
                            "--json", stdin=json_lines(bumped, event, *more)))
    expect([r["dedupe_key"] for r in report["pending"]] == ["a", "b", "c", event["dedupe_key"]]
           and report["pending"][-1]["stale_decisions"][0]["reason"] == "revision_mismatch", report)
    expect(saved.read_text(encoding="utf-8") == json_lines(decision), "decision input changed")
    expect_error("reconcile", "-", "--decisions", "-", code=2)
    expect_error(*args, "--json", "--format", "json", code=2)
    expect_error("reconcile", path, code=2)


def test_decision_errors(path):
    events = (ROOT / "fixtures/events.jsonl").read_bytes()
    record = json.loads((ROOT / "examples/decisions.example.jsonl").read_bytes().splitlines()[0])
    decisions = path.with_suffix(".bad")
    missing = path.with_suffix(".absent")
    path.write_bytes(events + b"bad\n\xff\n")
    decisions.write_bytes(b"\n{\n\xff\n" + json_lines(dict(record, source_revision=True), record).encode())
    report = json.loads(cli("reconcile", path, missing, "--decisions", decisions, "--decisions", missing,
                            "--json", code=1))
    expect(report["status"] == "invalid" and len(report["resolved"]) == 1
           and [r["line"] for r in report["invalid_events"]] == [4, 5]
           and [r["line"] for r in report["invalid_decisions"]] == [2, 3, 4]
           and report["invalid_decisions"][-1]["errors"] == ["source_revision"]
           and report["invalid_decisions"][0]["input"] == str(decisions)
           and [r["errors"] for r in report["errors"]] == [["utf8"], ["read"]] * 2, report)
    for source in (path, missing):
        error = json.loads(cli("decide", source, "--event-id", record["event_id"], "--action", "hold",
                               "--json", code=1))
        expect(error["errors"], error)


def synthetic_decision(event, *options):
    return json.loads(cli("decide", "-", "--task-ref", event["task_ref"], "--action", "hold",
                          "--decided-at", "2030-01-01", "--json", *options, stdin=json_lines(event)))


def test_typed_snapshot(path, event, risk, completion):
    first = dict(event, source_revision=1)
    old = synthetic_decision(first)
    for replacement, group in ((completion, None), (risk, "risk_alerts"), (event, "pending")):
        latest = dict(replacement, dedupe_key=first["dedupe_key"], source_revision="1")
        rows = json_lines(first, latest, first, latest, first)
        path.write_text(rows, encoding="utf-8")
        args = ("decide", "-", "--task-ref", event["task_ref"], "--action", "hold", "--json")
        result = json.loads(cli(*args, stdin=rows, code=0 if group == "pending" else 1))
        report = json.loads(cli("reconcile", path, "--decisions", "-", "--json", stdin=json_lines(old)))
        expect(not report["resolved"] and report["suppressed_count"] == (4 if group else 5), report)
        if group:
            expect(report[group][0]["source_revision"] == "1", report)
        if group == "pending":
            expect(result["source_revision"] == "1" and report["stale_decisions"], report)
            matched = json.loads(cli("reconcile", path, "--decisions", "-", "--json", stdin=json_lines(result)))
            expect(matched["resolved"][0]["source_revision"] == "1", matched)
        else:
            expect(not report["pending"] and report["orphaned_decisions"], report)


def test_decision_identity(path, event):
    record = synthetic_decision(event)
    changes = dict(actor="synthetic", note="新", channel="合成", source="other", owner="other")
    for key, value in changes.items():
        if key in ("source", "owner"):
            other = synthetic_decision(dict(event, **{key: value}))
        else:
            other = synthetic_decision(event, "--" + key, value)
        expect(other["decision_id"] != record["decision_id"], other)
    second = dict(event, event_id="second", task_ref="second", dedupe_key="second")
    path.write_text(json_lines(event, second), encoding="utf-8")
    saved = path.with_suffix(".ids")
    saved.write_text(json_lines(record), encoding="utf-8")
    reused = dict(synthetic_decision(second), decision_id=record["decision_id"])
    changes.update(event_id="other", task_ref="other", dedupe_key="other", gate_id="other",
                   source_revision="4", action="approve_publish", decided_at="2030-01-02")
    incompatible = [dict(record, **{k: v}) for k, v in changes.items()] + [reused]
    report = json.loads(cli("reconcile", path, "--decisions", saved, "--decisions", "-", "--json",
                            stdin=json_lines(dict(reversed(list(record.items()))), *incompatible), code=1))
    expect(report["status"] == "invalid" and report["resolved"][0]["duplicate_count"] == 1
           and [r["task_ref"] for r in report["pending"]] == ["second"]
           and report["invalid_decisions"] == [dict(input="-", line=i+2, errors=["decision_id_reuse"])
                                               for i in range(len(incompatible))], report)


def test_decision_contract(path, event):
    schema = mod.load_json(ROOT / "schema/inbox-decision.schema.json")
    pattern = re.compile(schema["$defs"]["text"]["pattern"])
    bound = 9007199254740991
    expect(schema["properties"]["source_revision"]["anyOf"] ==
           [{"$ref": "#/$defs/text"}, dict(type="integer", minimum=-bound, maximum=bound)], schema)
    record = synthetic_decision(event)
    for value in (bound, -bound, 0, "1", "😀", bound+1, -bound-1, 1.0, float("inf"), float("nan"),
                  True, None, "\ud800", "a\udfff", "\x1c", " "):
        valid = value in ("1", "😀") or type(value) is int and abs(value) <= bound
        candidate = dict(record, source_revision=value)
        expect((not mod.validate_attention_decision(candidate)) == valid, repr(value))
        expect(("decision" in mod.parse_decision(json.dumps(candidate))) == valid, repr(value))
        if isinstance(value, str):
            expect(bool(pattern.fullmatch(value)) == valid, repr(value))
    for token in ("1.0", "1e0", "1e309", "NaN", "Infinity", "-Infinity"):
        raw = json.dumps(record).replace('"source_revision": 4', '"source_revision": ' + token)
        expect("errors" in mod.parse_decision(raw), token)
    for key in ("actor", "action", "task_ref", "note"):
        candidate = dict(record, **{key: "a\ud800"})
        expect(mod.validate_attention_decision(candidate) and "errors" in mod.parse_decision(json.dumps(candidate)), key)

    bad = [dict(event, **{key: "x\n"}) for key in ("event_id", "task_ref", "dedupe_key")]
    bad.extend(dict(event, source_revision=value) for value in ("", " ", 1.0, bound+1))
    bad.extend(dict(event, decision=dict(event["decision"], **fields)) for fields in
               (dict(gate_id="gate\t"), dict(allowed_actions=["hold", "bad\x7f"])))
    for item in bad:
        cli("decide", "-", "--event-id", item["event_id"], "--action", "hold", stdin=json_lines(item), code=1)
    path.write_text(json_lines(*bad), encoding="utf-8")
    report = json.loads(cli("reconcile", path, "--decisions", "-", "--json", stdin="", code=1))
    expect(len(report["invalid_events"]) == len(bad) and not report["pending"], report)
    for rev in (bound, -bound, "合成😀"):
        item = dict(event, source_revision=rev, source="source\n", owner="owner\ufeff")
        record = synthetic_decision(item)
        expect(not mod.validate_attention_decision(record) and "source" not in record and "owner" not in record,
               record)
        path.write_text(json_lines(item), encoding="utf-8")
        report = json.loads(cli("reconcile", path, "--decisions", "-", "--json", stdin=json_lines(record)))
        expect(report["resolved"][0]["source_revision"] == rev, report)


def test_decision_input(path, event):
    raw = json_lines(event)
    record = synthetic_decision(event)
    args = ("decide", "-", "--event-id", event["event_id"], "--action", "hold")
    limit = 1024 * 1024
    pretty = json.dumps(event, indent=2)
    cli(*args, stdin=pretty.ljust(limit))
    expect("object_too_long" in cli(*args, stdin=pretty.ljust(limit+1), code=1), "multiline cap")
    path.write_text(raw.rstrip().ljust(limit+1), encoding="utf-8")
    for command in (args, ("reconcile", path, "--decisions", "-")):
        expect("line_too_long" in cli(*command, stdin=path.read_text() if command == args else "", code=1),
               "event line cap")
    duplicates = [raw.replace('"event_id":', '"event_id":"other","event_id":'),
                  raw.replace('"required": true', '"required": false,"required": true')]
    for data in duplicates + ["\x1c\n" + raw, raw + "\x1c\n"]:
        cli(*args, stdin=data, code=1)
    path.write_text(" \t\r\n\x1c\n" + "".join(duplicates) + raw + "\x1c\n", encoding="utf-8")
    report = json.loads(cli("reconcile", path, "--decisions", "-", "--json", code=1,
                            stdin="\x1c\n" + json_lines(record) + "\x1c\n"))
    expect([r["line"] for r in report["invalid_events"]] == [2, 3, 4, 6]
           and [r["line"] for r in report["invalid_decisions"]] == [1, 3] and report["resolved"], report)
    for flag in ("event-id", "dedupe-key", "task-ref", "gate-id", "expected-revision", "action",
                 "actor", "note", "channel", "decided-at", "decision-id", "format"):
        value = "text" if flag == "format" else "x"
        extra = () if flag in ("event-id", "action") else ("--" + flag, value)
        expect_error(*args, *extra, "--" + flag + "=" + value, code=2)
    compare = ("reconcile", path, "--decisions", "-")
    for extra in (("--format=text", "--format=json"), ("--min-severity", "low", "--min-severity=high"),
                  ("--json", "--json")):
        expect_error(*compare, *extra, code=2)

    identity = "x action=approve_publish"
    actor = 'a,b "quoted"'
    output = cli(*args, "--decision-id", identity, stdin=raw)
    expect('id="x action=approve_publish" task=' in output and 'action="hold"' in output, output)
    path.write_text(raw, encoding="utf-8")
    output = cli(*compare, stdin=json_lines(dict(record, decision_id=identity, actor=actor)))
    expect('ids=["x action=approve_publish"]' in output and "actors=" + json.dumps([actor]) in output, output)
    expect('allowed=["approve_publish","hold"]' in cli(*compare, stdin=""), "ambiguous actions")


def test_decision_memory(path, event):
    if not sys.platform.startswith("linux"):
        return
    import resource

    def limit_memory():
        limit = 64 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

    record = synthetic_decision(event, "--note", "x" * 8192)
    block = json_lines(record).encode() * 128
    with path.open("wb") as stream:
        stream.write(b"{\n")
        for _ in range(65):
            stream.write(b" " * 65535 + b"\n")
        offset = stream.tell()
        for _ in range(65):
            stream.write(block)
    proc = subprocess.run([sys.executable, SCRIPT, "decide", path, "--task-ref", event["task_ref"],
                           "--action", "hold", "--json"], preexec_fn=limit_memory, capture_output=True)
    expect(proc.returncode == 1 and not proc.stderr and json.loads(proc.stdout)["status"] == "invalid", proc)
    with path.open("rb") as stream:
        stream.seek(offset)
        saved = path.with_suffix(".events")
        saved.write_text(json_lines(event), encoding="utf-8")
        proc = subprocess.run([sys.executable, SCRIPT, "reconcile", saved, "--decisions", "-", "--json"],
                              stdin=stream, preexec_fn=limit_memory, capture_output=True)
    expect(proc.returncode == 0 and not proc.stderr
           and json.loads(proc.stdout)["resolved"][0]["duplicate_count"] == 65 * 128 - 1, proc)


def test_policy_audit(path, decision, risk):
    # All policies, events, tasks and timestamps are synthetic.
    args = ("explain", "--policy", path, "--now", "2030-01-01", "--json")

    def audit(*flags, code=0, **policy):
        path.write_text(json.dumps(dict(schema_version=1, **policy)), encoding="utf-8")
        before = path.read_bytes()
        report = json.loads(cli(*args, *flags, code=code))
        expect(path.read_bytes() == before and not report["events"], report)
        return report

    soon = dict(id="short", source="test", until="2030-01-01T00:30Z")
    mutes = [dict(soon, id="expired", until="2030-01-01"), soon,
             dict(soon, id="long", until="2030-01-03"), dict(id="forever", source="test"),
             dict(id="covered", source="test", max_severity="low"),
             dict(id="bad", task_ref="x", task_ref_prefix="y")]
    report = audit("--fail-on-findings", mutes=mutes, code=1,
                   quiet_hours=dict(start="23:00", end="08:00", timezone="-01"))
    expect(report["quiet_hours"] == dict(configured=True, active=True, timezone="-01", local_clock="23:00",
                                         allow_severities=["critical"], allow_kinds=[]), report)
    expect([(f["code"], f["target_id"], f.get("shadowed_by")) for f in report["findings"]] == [
        ("expired_mute", "expired", None), ("expiring_mute", "short", None),
        ("redundant_mute", "covered", "forever"), ("unsatisfiable_mute", "bad", None)], report)
    info = audit("--warn-expiring-hours", ".5", "--fail-on-findings", mutes=[soon, dict(soon, id="same")])
    expect([f["severity"] for f in info["findings"]] == ["info"] * 3, info)
    equal = dict(soon, id="equal", until="2030-01-01T08:30+08:00")
    later = dict(soon, id="later", until="2030-01-01T00:30:01Z")
    findings = audit("--warn-expiring-hours", "5e-1", mutes=[soon, equal, later])["findings"]
    expect([(f["code"], f["target_id"]) for f in findings] ==
           [("expiring_mute", "short"), ("expiring_mute", "equal"), ("redundant_mute", "equal")], findings)
    for hours in ("0", ".49999999999999999999999999999999"):
        expect(not audit("--warn-expiring-hours", hours, mutes=[soon])["findings"], hours)
    expect(not audit("--fail-on-findings")["quiet_hours"]["configured"], "empty policy")

    def rule(name, **fields):
        return dict(id=name, action="defer", **fields)

    rules = [rule("severity", severity="medium", min_severity="high"),
             rule("kind", outcome="RISK_ALERT", kind="info"),
             rule("low-risk", outcome="RISK_ALERT", severity="low"),
             rule("prefix", task_ref="abc", task_ref_prefix="z"),
             rule("first", owner="test", min_severity="high", task_ref_prefix="syn"),
             rule("exact", owner="test", min_severity="high", task_ref_prefix="syn"),
             rule("nested", owner="test", severity="critical", task_ref_prefix="synthetic"),
             rule("task", owner="test", outcome="RISK_ALERT", task_ref="synthetic"),
             rule("partial", owner="test", task_ref="synthetic"),
             rule("different", owner="other", severity="high", task_ref="synthetic"),
             rule("critical", source="test", severity="critical"),
             rule("upper", source="test", min_severity="critical"),
             rule("specific", gate_id="a", dedupe_key="b", task_ref="x"),
             rule("broader", gate_id="a", dedupe_key="b", task_ref_prefix="x")]
    report = audit("--fail-on-findings", code=1, rules=rules)
    expect([f["target_id"] for f in report["findings"] if f["code"] == "unsatisfiable_rule"]
           == ["severity", "kind", "low-risk", "prefix"], report)
    expect([(f["target_id"], f["shadowed_by"]) for f in report["findings"] if f["code"] == "shadowed_rule"]
           == [("exact", "first"), ("nested", "first"), ("task", "first"), ("upper", "critical")], report)

    # classify checks concrete decisions before kind. Risks can retain a gate on an incomplete decision.
    rules = [rule("risk-gate", outcome="RISK_ALERT", gate_id="test")]
    rows = [dict(risk, decision=dict(required=False, gate_id="test"))]
    for kind in ("completion", "info", "risk_alert"):
        rules.append(rule(kind, outcome="ACTION_REQUIRED", kind=kind))
        rows.append(dict(decision, kind=kind, dedupe_key=kind))
    expect(not audit("--fail-on-findings", rules=rules)["findings"], "reachable predicates")
    report = json.loads(cli(*args, "-", stdin=json_lines(*rows)))
    expect([r["hit_count"] for r in report["rules"]] == [1] * 4, report)


def test_explain(path, decision, risk, completion):
    # Synthetic cross-file deliveries and policy clock.
    old = dict(decision, event_id="old", source_revision=1)
    replay = dict(old, event_id="replay")
    path.write_text(json_lines(old, completion), encoding="utf-8")
    policy = path.with_suffix(".policy")
    quiet = dict(start="22:00", end="08:00", allow_kinds=["failure"])
    mutes = [dict(id="expired", source="test", until="2030-01-01"),
             dict(id="mute", source="test"), dict(id="later", source="test")]
    rules = [dict(id="first", action="interrupt", channel="phone", gate_id="publish_release"),
             dict(id="second", action="defer", kind="decision_required"),
             dict(id="hide", action="suppress", dedupe_key="hidden")]
    policy.write_text(json.dumps(dict(schema_version=1, rules=rules, mutes=mutes, quiet_hours=quiet,
                                      max_interrupts=3)), encoding="utf-8")
    rows = json_lines(replay, decision, dict(risk, source="test", dedupe_key="mute"),
                      dict(risk, severity="critical", dedupe_key="critical"),
                      dict(risk, kind="failure", dedupe_key="failure"),
                      dict(risk, dedupe_key="hidden"), old)
    flags = (path, "-", "--policy", policy, "--now", "2030-01-01", "--max-interrupts", "1", "--json")
    report = json.loads(cli("explain", *flags, stdin=rows))
    triage = json.loads(cli("triage", *flags, stdin=rows))
    events = report["events"]
    expect([e["stream"]["state"] for e in events] ==
           ["superseded", "suppressed_base", "duplicate"] + ["active"] * 5 + ["duplicate"], events)
    expect(events[0]["stream"]["superseded_by"] == dict(input="-", line=2, event_id=decision["event_id"])
           and events[2]["stream"]["duplicate_of"] == dict(input=str(path), line=1, event_id="old")
           and events[-1]["stream"]["duplicate_of"] == events[2]["stream"]["duplicate_of"], events)
    expect(events[1]["base"]["reason"] == "routine_completion" and "policy" not in events[1]
           and events[2]["base"]["outcome"] == "ACTION_REQUIRED", events)
    for event in events:
        ident = event["identity"]
        bucket, item = next((bucket, row) for bucket in mod.BUCKETS for row in triage[bucket]
                            if (row["input"], row["line"]) == (ident["input"], ident["line"]))
        verdict = "suppress" if bucket in ("muted", "suppressed") else bucket
        expect(event["final"]["verdict"] == verdict, event)
        if "policy" in event:
            expect(event["policy"]["reason"] == item["reason"] and event["policy"]["bucket"] == verdict, event)
    ask, muted, critical, failure, hidden = [e["policy"] for e in events[3:8]]
    expect(ask["matched_rule"]["id"] == "first" and ask["other_matching_rules"] == ["second"]
           and ask["quiet_hours"]["applied"] and ask["channel"] == "phone", ask)
    expect(muted["matched_mute"]["id"] == "mute" and muted["skipped_expired_mutes"] == ["expired"]
           and not muted["quiet_hours"]["applied"] and not hidden["quiet_hours"]["applied"], muted)
    expect(critical["quiet_hours"]["exempt_reason"] == "allow_severities"
           and failure["quiet_hours"]["exempt_reason"] == "allow_kinds"
           and critical["interrupt_budget"]["rank"] == 1
           and failure["interrupt_budget"] == dict(rank=2, limit=1, overflow_deferred=True), failure)
    for group in ("rules", "mutes"):
        expect([r["shadowed_hit_count"] for r in report[group]] ==
               ([0, 1, 0] if group == "rules" else [0, 0, 1]), report)
    filtered = json.loads(cli("explain", *flags, "--only-changed", "--task-ref", risk["task_ref"],
                              "--dedupe-key", "critical", "--dedupe-key", "failure",
                              "--event-id", risk["event_id"], stdin=rows))
    expect(filtered["events"] == [events[6]] and filtered["rules"] == report["rules"], filtered)
    expect(json.loads(cli("explain", *flags, "--event-id", "old", stdin=rows))["events"]
           == [events[0], events[-1]], "history filter")


def test_explain_decisions(path, event, risk):
    record = synthetic_decision(event, "--actor", "synthetic-reviewer")
    path.write_text(json_lines(event, risk), encoding="utf-8")
    before = path.read_bytes()
    args = (path, "--decisions", "-", "--json")
    other = dict(record, decision_id="other", action="approve_publish")
    stale = dict(record, source_revision="4")
    for records, status, group in (([], "pending", "pending"), ([record, record], "decided", "resolved"),
                                   ([record, other], "conflict", "conflicted"), ([stale], "stale", "pending")):
        rows = json_lines(*records)
        compare = json.loads(cli("reconcile", *args, stdin=rows))
        ask, alert = json.loads(cli("explain", *args, stdin=rows))["events"]
        expect(compare[group][0]["event_id"] == ask["identity"]["event_id"]
               and ask["decision"]["status"] == ask["final"]["verdict"] == status
               and alert["decision"]["status"] == "not_applicable", ask)
        if status == "stale":
            expect(ask["decision"]["issues"][0]["reason"] == "revision_mismatch", ask)
        if status == "decided":
            expect(ask["decision"]["actors"] == ["synthetic-reviewer"]
                   and ask["decision"]["decision_ids"] == compare[group][0]["decision_ids"], ask)
        if status == "conflict":
            expect(ask["decision"]["actions"] == ["hold", "approve_publish"], ask)
        changed = json.loads(cli("explain", *args, "--only-changed", stdin=rows))
        expect(changed["events"] == ([ask] if records else []), changed)
    policy = path.with_suffix(".policy")
    policy.write_text(json.dumps(dict(schema_version=1, rules=[
        dict(id="later", action="defer", outcome="ACTION_REQUIRED", reason="quiet_hours")])), encoding="utf-8")
    saved = path.with_suffix(".decisions")
    saved.write_text(json_lines(record), encoding="utf-8")
    combined = json.loads(cli("explain", *args, "--decisions", saved, "--policy", policy,
                              stdin=json_lines(dict(record, decision_id="rejected", action="unknown"))))
    ask = combined["events"][0]
    expect(ask["final"]["verdict"] == "decided" and ask["policy"]["bucket"] == "defer"
           and not ask["policy"]["quiet_hours"]["applied"]
           and ask["decision"]["issues"][0]["reason"] == "disallowed_action", ask)
    expect(saved.read_text(encoding="utf-8") == json_lines(record), "explain changed decisions")
    expect(path.read_bytes() == before, "explain changed events")
    path.write_text(json_lines(event, dict(event, source_revision="4")), encoding="utf-8")
    typed = json.loads(cli("explain", *args, stdin=json_lines(record)))["events"]
    expect(typed[0]["stream"]["state"] == "superseded" and typed[1]["decision"]["status"] == "stale", typed)


def test_explain_orphans(path, event, completion, risk):
    # Synthetic revisions arrive across files. Replays must not reopen a closed key.
    key = event["dedupe_key"]
    first = dict(completion, dedupe_key=key, source_revision=1)
    last = dict(first, event_id="closed", source_revision=5)
    path.write_text(json_lines(first, event), encoding="utf-8")
    second = path.with_suffix(".next")
    second.write_text(json_lines(last, first, event, risk), encoding="utf-8")
    record = synthetic_decision(event)
    missing = dict(record, decision_id="missing", event_id="absent", dedupe_key="unknown",
                   task_ref="other", note="omit-me")
    alert = dict(record, decision_id="risk", dedupe_key=risk["dedupe_key"])
    rows = json_lines(record, missing, alert)
    args = (path, second, "--decisions", "-")

    def explain(*flags):
        return json.loads(cli("explain", *args, "--json", *flags, stdin=rows))

    report = explain()
    expected = json.loads(cli("reconcile", *args, "--json", stdin=rows))["orphaned_decisions"]
    orphans = report["orphaned_decisions"]
    expect([(r["decision_id"], r["reason"]) for r in orphans] ==
           [(r["decision_id"], r["reason"]) for r in expected] and len(orphans) == 3, report)
    events = report["events"]
    expect([e["stream"]["state"] for e in events] ==
           ["suppressed_base", "superseded", "suppressed_base", "duplicate", "duplicate", "active"], events)
    expect([e["stream"]["duplicate_of"]["line"] for e in events[3:5]] == [1, 2], events)
    expect([i for i, e in enumerate(events) if "decision" in e] == [2, 5], events)
    for i in (2, 5):
        expect(events[i]["decision"]["issues"][0]["reason"] == "not_action_required", events[i])
    expect(events[2]["final"]["verdict"] == "suppress" and "omit-me" not in str(report), report)
    for field in ("event_id", "task_ref", "dedupe_key"):
        result = explain("--" + field.replace("_", "-"), missing[field])
        expect(not result["events"] and [r["decision_id"] for r in result["orphaned_decisions"]]
               == ["missing"], result)
    filtered = explain("--event-id", "closed", "--dedupe-key", key)
    expect(filtered["events"] == [events[2]] and not filtered["orphaned_decisions"], filtered)
    expect(not explain("--task-ref", "other", "--dedupe-key", key)["orphaned_decisions"], report)
    for fmt in ("text", "markdown"):
        output = cli("explain", *args, "--format", fmt, stdin=rows).replace("\\_", "_")
        expect("orphaned_decisions" in output and "unknown_dedupe_key" in output
               and "not_action_required" in output and "omit-me" not in output, output)


def test_explain_records(path, event):
    event = dict(event, source_revision=1, source='a owner=other | "x"')
    path.write_text(json_lines(event), encoding="utf-8")
    one = dict(synthetic_decision(event), actor="first", decision_id="a", note="omit-me")
    two = dict(one, actor="second", decision_id="b", decided_at="2030-01-02")
    args = ("explain", path, "--decisions", "-")

    def trace(*records):
        result = json.loads(cli(*args, "--json", stdin=json_lines(*records)))
        return result["events"][0]

    ask = trace(two, one, one)
    route = ask["policy"]
    expect(route["bucket"] == "interrupt" and route["interrupt_budget"]["rank"] == 1
           and route["reason"] == "concrete_decision" and route["channel"] is None
           and not ask["final"]["changed_by_policy"] and ask["final"]["verdict"] == "decided", ask)
    decision = ask["decision"]
    expect(decision["actors"] == ["second", "first"] and decision["decided_at"] == two["decided_at"]
           and decision["duplicate_count"] == 1 and decision["records"][1]["duplicate_count"] == 1, decision)
    conflict = trace(one, dict(two, action="approve_publish"))["decision"]
    expect(conflict["status"] == "conflict" and "omit-me" not in str(conflict)
           and [(r["decision_id"], r["actor"], r["action"], r["decided_at"], r["source_revision"], r["status"])
                for r in conflict["records"]] == [("a", "first", "hold", one["decided_at"], 1, "valid"),
                                                  ("b", "second", "approve_publish", two["decided_at"], 1, "valid")],
           conflict)
    stale = dict(one, source_revision="1")
    bad = dict(two, action="unknown")
    for records in ((stale, bad), (bad, stale)):
        mixed = trace(*records)
        expect(mixed["final"]["verdict"] == mixed["decision"]["status"] == "pending"
               and {r["reason"] for r in mixed["decision"]["issues"]} ==
               {"revision_mismatch", "disallowed_action"}, mixed)
    expect(trace(dict(one, event_id="wrong"))["decision"]["status"] == "pending", one)
    reuse = json.loads(cli(*args, "--json", stdin=json_lines(one, dict(one, actor="other")), code=1))
    expect(reuse["invalid_decisions"][0]["errors"] == ["decision_id_reuse"]
           and reuse["events"][0]["decision"]["actors"] == ["first"], reuse)
    text = cli(*args, stdin=json_lines(stale))
    expect('source_revision=1 ' in text and '"source_revision":"1"' in text
           and 'source=' + json.dumps(event["source"]) + ' owner=' in text, text)
    md = cli(*args, "--format", "markdown", stdin=json_lines(stale))
    expect(r'\|' in md and r'\"1\"' in md and r'owner\=other' in md, md)
    path.write_text(json_lines(dict(event, source_revision="1")), encoding="utf-8")
    expect('source_revision="1" ' in cli("explain", path), "string revision lost")


def test_explain_ranking(path, risk):
    rows = json_lines(*(dict(risk, dedupe_key=k, occurred_at="unknown" if k in "ba" else risk["occurred_at"])
                        for k in "bzay"))
    events = json.loads(cli("explain", "-", "--json", stdin=rows))["events"]
    expect([e["policy"]["interrupt_budget"]["rank"] for e in events] == [4, 2, 3, 1], events)
    path.write_text(json.dumps(dict(schema_version=1, quiet_hours=dict(start="22:00", end="08:00"),
                                    rules=[dict(id="later", action="defer", dedupe_key="b")])), encoding="utf-8")
    events = json.loads(cli("explain", "-", "--policy", path, "--now", "2030-01-01", "--json", stdin=rows))["events"]
    route = events[0]["policy"]
    expect(route["quiet_hours"]["active"] and not route["quiet_hours"]["applied"]
           and route["reason"] == "deferred_by_policy" and route["bucket"] == "defer"
           and events[1]["policy"]["quiet_hours"]["applied"], events)


def test_explain_errors(path, risk):
    example = ROOT / "examples/policy.example.json"
    for flags in ((), ("--policy", example, "--event-id", "a"), ("-", "--decisions", "/dev/stdin"),
                  ("-", "-"), ("-", "--json", "--format", "text"), ("-", "--max-interrupts", "0"),
                  ("-", "--now", "bad"), ("-", "--warn-expiring-hours", "-1"),
                  ("-", "--policy", "/dev/stdin"), (path, "--decisions", "-", "--policy", "/dev/stdin"),
                  ("-", "--format", "markdown", "--format", "json"),
                  ("-", "--warn-expiring-hours", "nan"), ("-", "--warn-expiring-hours", "bad")):
        expect_error("explain", *flags)
    for value in ("1__2", "_1", "inf", "Infinity", "NaN", "１", "1_2"):
        expect_error("explain", "-", "--warn-expiring-hours", value)
    for flags in ((), ("--decisions", "-")):
        path.write_text(" " * (1024 * 1024 + 1) + "\n" + json_lines(risk), encoding="utf-8")
        report = json.loads(cli("explain", path, *flags, "--json", stdin="", code=1))
        expect(report["invalid"][0]["errors"] == ["line_too_long"]
               and report["events"][0]["identity"]["line"] == 2, report)
    report = json.loads(cli("explain", path.parent, "--decisions", path.parent, "--json", code=1))
    expect([r["errors"] for r in report["errors"]] == [["read"], ["read"]], report)
    path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
    expect_error("explain", "--policy", path)
    path.write_bytes(b"{\n\xff\n" + json_lines(risk).encode())
    data = json.loads(cli("explain", path, "--decisions", "-", "--json", code=1, stdin="{}\n"))
    expect([row["line"] for row in data["invalid"]] == [1, 2] and data["invalid_decisions"][0]["line"] == 1
           and data["events"][0]["identity"]["line"] == 3 and data["status"] == "invalid", data)
    rows = json_lines(dict(risk, source="合成\n\x1b[31m<img> [x](url)", source_revision=1.0))
    text = cli("explain", "-", stdin=rows)
    md = cli("explain", "/dev/stdin", "--format", "markdown", stdin=rows)
    expect("合成 <img>" in text and md.startswith("## ") and "\x1b" not in text + md
           and r"合成 \<img\> \[x\]\(url\)" in md, md)
    if os.name == "posix":
        env = dict(os.environ, TERM="xterm")
        env.pop("NO_COLOR", None)
        proc = subprocess.run([sys.executable, SCRIPT, "explain", "-", "--json"], env=env,
                              preexec_fn=lambda: os.close(0), capture_output=True)
        expect(proc.returncode == 1 and not proc.stderr and json.loads(proc.stdout)["errors"][0]["errors"]
               == ["read"], proc)


def main():
    decision = load("decision-required.json")
    waiting = load("internal-waiting.json")
    risk = load("risk-alert.json")
    completion = load("completion.json")

    for event in (decision, waiting, risk, completion):
        expect(mod.validate_event(event) == [], f"invalid fixture: {event['event_id']}")

    expect(mod.render(decision) == "ACTION_REQUIRED task=synthetic-release gate=publish_release", "decision should escalate")
    expect(mod.render(waiting) == "SUPPRESS reason=no_concrete_user_decision", "internal waiting must not masquerade as approval")
    expect(mod.render(risk) == "RISK_ALERT task=synthetic-worker-health severity=high", "high risk should surface")
    expect(mod.render(completion) == "SUPPRESS reason=routine_completion", "routine completion should stay quiet")

    fake = dict(decision)
    fake["decision"] = {"required": True, "gate_id": "publish_release", "question": "Publish?", "allowed_actions": []}
    expect(mod.render(fake) == "SUPPRESS reason=no_concrete_user_decision", "decision without actions is not concrete")

    test_fixtures()
    test_legacy_usage()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "synthetic.json"
        test_inputs(path)
        test_schema(path, decision)
        test_schema_compatibility(path, decision)
        test_output_failures()
        test_streaming(path, completion)
        test_batch(path, decision, risk)
        test_digest(path, decision, risk)
        test_checklist_digest(path)
        test_markdown(path, decision)
        test_opc_gates(path)
        test_opc_sanitizing(path)
        test_adapters(path)
        test_diff(path, decision, risk, completion)
        test_diff_boundaries(path, decision)
        test_triage(path, decision, risk, completion)
        test_triage_errors(path, risk)
        test_stats(path, decision, risk, completion)
        test_stats_policy(path, risk)
        test_stats_errors(path, decision)
        test_stats_streams(path, decision)
        test_stats_revisions(path, decision, completion)
        test_stats_escaping(path, decision)
        test_decide(path, decision, risk, completion)
        test_reconcile(path, decision, risk, completion)
        test_decision_errors(path)
        test_typed_snapshot(path, decision, risk, completion)
        test_decision_identity(path, decision)
        test_decision_contract(path, decision)
        test_decision_input(path, decision)
        test_decision_memory(path, decision)
        test_policy_audit(path, decision, risk)
        test_explain(path, decision, risk, completion)
        test_explain_decisions(path, decision, risk)
        test_explain_orphans(path, decision, completion, risk)
        test_explain_records(path, decision)
        test_explain_ranking(path, risk)
        test_explain_errors(path, risk)

    print("ATTENTION_INBOX_TEST_OK")


if __name__ == "__main__":
    main()
