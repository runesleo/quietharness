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


def cli(command, *args, code=0):
    proc = subprocess.run([sys.executable, SCRIPT, command, *args], capture_output=True,
                          encoding="utf-8")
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
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "synthetic.json"
        test_inputs(path)
        test_schema(path, decision)
        test_schema_compatibility(path, decision)
        test_output_failures()
        test_streaming(path, completion)
        test_batch(path, decision, risk)

    print("ATTENTION_INBOX_TEST_OK")


if __name__ == "__main__":
    main()
