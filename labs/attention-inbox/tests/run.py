#!/usr/bin/env python3
import importlib.util
import json
import os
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

    print("ATTENTION_INBOX_TEST_OK")


if __name__ == "__main__":
    main()
