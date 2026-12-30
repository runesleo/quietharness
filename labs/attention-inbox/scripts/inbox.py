#!/usr/bin/env python3
import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from decimal import Decimal, InvalidOperation

KINDS = {"decision_required", "blocked", "failure", "risk_alert", "completion", "info"}
SEVERITIES = ("low", "medium", "high", "critical")
EVIDENCE_TYPES = {"artifact", "receipt", "log", "diff", "url", "other"}
VALID = "ATTENTION_EVENT_VALID"
INVALID = "ATTENTION_EVENT_INVALID"
REQUIRED = {
    "schema_version", "event_id", "task_ref", "source", "owner", "kind",
    "severity", "summary", "occurred_at", "dedupe_key", "source_revision"
}


def load_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def has_length(value):
    return isinstance(value, str) and len(value) > 0


def valid_evidence(item):
    return (
        isinstance(item, dict)
        and item.keys() <= {"type", "ref", "label"}
        and isinstance(item.get("type"), str)
        and item["type"] in EVIDENCE_TYPES
        and has_length(item.get("ref"))
        and isinstance(item.get("label", ""), str)
    )


def validate_decision(decision):
    if not isinstance(decision, dict) or not isinstance(decision.get("required"), bool):
        return ["decision"]
    errors = []
    if decision.keys() - {"required", "gate_id", "question", "allowed_actions"}:
        errors.append("decision.unknown")
    for key in ("gate_id", "question"):
        if key in decision and not isinstance(decision[key], str):
            errors.append("decision." + key)
    actions = decision.get("allowed_actions", [])
    if not isinstance(actions, list) or not all(map(has_length, actions)) or len(set(actions)) != len(actions):
        errors.append("decision.allowed_actions")
    return errors


def validate_event(event):
    if not isinstance(event, dict):
        return ["object"]
    errors = []
    missing = sorted(REQUIRED - event.keys())
    if missing:
        errors.append("missing=" + ",".join(missing))
    if event.keys() - REQUIRED - {"decision", "evidence"}:
        errors.append("unknown")
    if isinstance(event.get("schema_version"), bool) or event.get("schema_version") != 1:
        errors.append("schema_version")
    for key, choices in (("kind", KINDS), ("severity", SEVERITIES)):
        if not isinstance(event.get(key), str) or event[key] not in choices:
            errors.append(key)
    for key in ("event_id", "task_ref", "source", "owner", "summary", "occurred_at", "dedupe_key"):
        if key in event and not nonempty(event[key]):
            errors.append(key)
    if nonempty(event.get("summary")) and len(event["summary"]) > 500:
        errors.append("summary")
    revision = event.get("source_revision")
    if "source_revision" in event and not (
        type(revision) in (str, int)
        # Preserve the previous finite range, but test integrality before rounding.
        or isinstance(revision, Decimal) and math.isfinite(revision) and revision == revision.to_integral_value()
    ):
        errors.append("source_revision")
    if "decision" in event:
        errors.extend(validate_decision(event["decision"]))
    evidence = event.get("evidence", [])
    if not isinstance(evidence, list) or not all(map(valid_evidence, evidence)):
        errors.append("evidence")
    return errors


def concrete_decision(event):
    decision = event.get("decision") or {}
    if decision.get("required") is not True:
        return False
    if not nonempty(decision.get("gate_id")):
        return False
    if not nonempty(decision.get("question")):
        return False
    actions = decision.get("allowed_actions")
    return isinstance(actions, list) and len(actions) > 0 and all(isinstance(a, str) and a.strip() for a in actions)


def classify(event):
    if concrete_decision(event):
        return "ACTION_REQUIRED", "concrete_decision"

    if event.get("kind") == "risk_alert" and event.get("severity") in {"high", "critical"}:
        return "RISK_ALERT", "meaningful_risk"

    if event.get("kind") == "failure" and event.get("severity") in {"high", "critical"}:
        return "RISK_ALERT", "meaningful_failure"

    if event.get("kind") == "completion":
        return "SUPPRESS", "routine_completion"

    if event.get("kind") in {"blocked", "decision_required"}:
        return "SUPPRESS", "no_concrete_user_decision"

    return "SUPPRESS", "no_attention_needed"


def event_result(event, duplicate=False):
    outcome, reason = ("SUPPRESS", "duplicate") if duplicate else classify(event)
    result = {
        "status": "ok", "outcome": outcome, "reason": reason,
        "event_id": event["event_id"], "task_ref": event["task_ref"],
    }
    if outcome == "ACTION_REQUIRED":
        result["gate_id"] = event["decision"]["gate_id"]
    elif outcome == "RISK_ALERT":
        result["severity"] = event["severity"]
    return result


def format_result(result):
    if "errors" in result:
        line = f"line={result['line']} " if "line" in result else ""
        return f"{INVALID} {line}{';'.join(result['errors'])}"
    if result["status"] == VALID:
        return VALID
    if result["outcome"] == "ACTION_REQUIRED":
        return f"ACTION_REQUIRED task={result['task_ref']} gate={result['gate_id']}"
    if result["outcome"] == "RISK_ALERT":
        return f"RISK_ALERT task={result['task_ref']} severity={result['severity']}"
    if result["reason"] == "duplicate":
        return f"SUPPRESS reason=duplicate event={result['event_id']}"
    return f"SUPPRESS reason={result['reason']}"


def render(event):
    return format_result(event_result(event))


def reject_constant(value):
    raise ValueError(value)


def process_event(raw, check=False, seen=None, include_event=False):
    try:
        event = json.loads(raw, parse_float=Decimal, parse_constant=reject_constant)
        # Escaped lone surrogates cannot be emitted as UTF-8.
        if "\\u" in raw:
            json.dumps(event, ensure_ascii=False, default=str).encode("utf-8")
    except (ValueError, InvalidOperation, RecursionError, MemoryError):
        return {"status": INVALID, "errors": ["json"]}
    errors = validate_event(event)
    if errors:
        return {"status": INVALID, "errors": errors}
    if check:
        return {"status": VALID}
    duplicate = False
    if seen is not None:
        revision = event["source_revision"]
        if isinstance(revision, Decimal):
            revision = int(revision)
        identity = (event["dedupe_key"], str(revision))
        duplicate = identity in seen
        seen.add(identity)
    result = event_result(event, duplicate)
    if include_event:
        result["event"] = event
    return result


def batch_results(path, include_event=False):
    seen = set()
    try:
        # Defer UTF-8 errors to the offending line even when the reader reads ahead.
        with open(path, encoding="utf-8", errors="surrogateescape") as stream:
            for number, line in enumerate(stream, 1):
                if not line.isascii():
                    line.encode("utf-8")
                if line.strip():
                    yield {"line": number, **process_event(line, seen=seen, include_event=include_event)}
    except UnicodeEncodeError:
        yield {"status": INVALID, "errors": ["utf8"]}
    except OSError:
        yield {"status": INVALID, "errors": ["read"]}


def batch(path, as_json):
    counts = {"ACTION_REQUIRED": 0, "RISK_ALERT": 0, "SUPPRESS": 0, "invalid": 0}
    summary = {"counts": counts}
    if as_json:
        print('{"results":[', end="")
    separator = ""
    for result in batch_results(path):
        counts[result.get("outcome", "invalid")] += 1
        if not as_json:
            print(format_result(result), flush=True)
        elif "line" in result:
            print(separator + json.dumps(result, ensure_ascii=False), end="", flush=True)
            separator = ","
        else:
            summary["errors"] = result["errors"]
    if as_json:
        summary["status"] = "invalid" if counts["invalid"] else "ok"
        print("]," + json.dumps(summary)[1:])
    return int(bool(counts["invalid"]))


def priority(item):
    # Normalize ISO offsets when possible. The schema also allows opaque timestamps.
    stamp = item["occurred_at"]
    try:
        instant = datetime.fromisoformat(stamp.removesuffix("Z"))
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        stamp = instant.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        pass
    return -SEVERITIES.index(item["severity"]), stamp, item["line"]


def collect_digest(path, minimum, include_suppressed):
    counts = {"ACTION_REQUIRED": 0, "RISK_ALERT": 0, "SUPPRESS": 0, "invalid": 0, "filtered_out": 0}
    reasons = Counter()
    report = dict(status="ok", counts=counts, suppressed_by_reason=reasons,
                  action_required=[], risk_alerts=[], suppressed=[], invalid=[])
    for result in batch_results(0 if path == "-" else path, include_event=True):
        if "errors" in result:
            report["status"] = "invalid"
            counts["invalid"] += 1
            if "line" in result:
                report["invalid"].append(result)
            else:
                report["errors"] = result["errors"]
            continue

        event = result["event"]
        outcome = result["outcome"]
        if outcome == "SUPPRESS":
            reasons[result["reason"]] += 1
            group = report["suppressed"]
        elif SEVERITIES.index(event["severity"]) < SEVERITIES.index(minimum):
            counts["filtered_out"] += 1
            continue
        else:
            group = report["action_required" if outcome == "ACTION_REQUIRED" else "risk_alerts"]
        counts[outcome] += 1
        if outcome != "SUPPRESS" or include_suppressed:
            group.append(dict(event, line=result["line"], reason=result["reason"]))

    report["action_required"].sort(key=priority)
    report["risk_alerts"].sort(key=priority)
    return report


ANSI_CSI = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")


def single_line(value):
    value = ANSI_CSI.sub("", value)
    return "".join(c if c.isprintable() else " " for c in value).strip()


def print_digest(report, markdown):
    def display(value):
        line = single_line(value)
        return line.replace("`", "\\`") if markdown else line

    heading = "## " if markdown else ""
    detail = "  - " if markdown else "  "
    counts = report["counts"]
    if report["status"] == "ok" and not (report["action_required"] or report["risk_alerts"]):
        print(heading + "All clear")

    for outcome, items in (("ACTION_REQUIRED", report["action_required"]),
                           ("RISK_ALERT", report["risk_alerts"])):
        if not items:
            continue
        print(f"{heading}{outcome} ({len(items)})")
        for item in items:
            decision = item.get("decision", {})
            gate = f" gate={decision['gate_id']}" if outcome == "ACTION_REQUIRED" else ""
            print("- " + display(f"[{item['severity']}] task={item['task_ref']}{gate}"))
            print(detail + display(f"owner={item['owner']} source={item['source']} at={item['occurred_at']}"))
            if outcome != "ACTION_REQUIRED" or not decision["question"].startswith(item["summary"]):
                print(detail + display(item["summary"]))
            if outcome == "ACTION_REQUIRED":
                print(detail + "Question: " + display(decision["question"]))
                print(detail + "Actions: " + display(", ".join(decision["allowed_actions"])))
            for entry in item.get("evidence", []):
                label = entry.get("label", "")
                print(detail + "Evidence: " + display(f"{entry['type']} {entry['ref']} {label}"))
        print()

    print(f"{heading}Suppressed ({counts['SUPPRESS']})")
    for reason, count in sorted(report["suppressed_by_reason"].items()):
        print(f"- {reason}: {count}")
    for item in report["suppressed"]:
        print("- " + display(f"{item['reason']} task={item['task_ref']} {item['summary']}"))
    if counts["filtered_out"]:
        print(f"Filtered out: {counts['filtered_out']}")
    for invalid in report["invalid"]:
        print(format_result(invalid))
    if "errors" in report:
        print(format_result(report))


def digest(args):
    report = collect_digest(args.path, args.min_severity, args.include_suppressed)
    if args.json or args.format == "json":
        # Both numeric fields validated by process_event are integral.
        print(json.dumps(report, ensure_ascii=False, default=int))
    else:
        print_digest(report, args.format == "markdown")
    return int(report["status"] == "invalid")


def fingerprint(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def adapted_event(args, task_ref, kind, summary, source, owner, evidence,
                  decision=None, occurred_at="unknown"):
    severity = {"decision_required": "medium", "blocked": "medium", "failure": "high"}
    event = dict(schema_version=1, task_ref=task_ref, kind=kind, summary=summary.strip()[:500],
                 source=args.source if args.source is not None else source,
                 owner=args.owner if args.owner is not None else owner,
                 severity=args.severity or severity.get(kind, "low"), occurred_at=occurred_at,
                 evidence=evidence, decision=decision or {"required": False})
    key = f"{args.adapter}:{task_ref}:{kind}"
    if args.adapter == "opc":
        for field in ("source", "owner"):
            event[field] = single_line(event[field])
        for entry in evidence:
            for field in ("ref", "label"):
                if field in entry:
                    entry[field] = single_line(entry[field])
        if decision:
            key += ":" + decision["gate_id"]
    # Source formats have no revision counter. Use a stable, JSON-safe snapshot number.
    # Moving or re-attributing a checklist item does not create a new decision.
    snapshot = fingerprint(key if args.adapter == "needs-me" else json.dumps(event, sort_keys=True))
    revision = int(snapshot[:13], 16) + 1
    event.update(dedupe_key=key, source_revision=revision, event_id=f"{key}:{snapshot}")
    errors = validate_event(event)
    if errors:
        raise ValueError("invalid " + ", ".join(errors))
    return event


def needs_me_events(args):
    raw = args.path.read_text(encoding="utf-8-sig")
    # Preserve physical line numbers when removing multi-line comments.
    raw = re.sub(r"<!--.*?(?:-->|$)", lambda m: "\n" * m[0].count("\n"), raw, flags=re.S)
    for number, line in enumerate(raw.split("\n"), 1):
        match = re.fullmatch(r"\s*- \[([ xX])\]\s*(.*)", line)
        if not match:
            continue
        checked = match[1] != " "
        if checked and not args.include_completed:
            continue
        text = match[2].strip()
        if not text:
            continue
        # Greedy question keeps earlier attribution markers in the decision.
        suffix = re.fullmatch(r"(.+)\s(?:Source:|来源：)\s*(.+)", text)
        source = "needs-me"
        if suffix:
            text, source = suffix[1].rstrip(), suffix[2]
        ref = fingerprint("- [ ] " + text)
        decision = None if checked else dict(required=True, gate_id=ref, question=text,
                                              allowed_actions=["approve", "reject", "defer"])
        evidence = [{"type": "artifact", "ref": f"{args.path.name}:{number}"}]
        yield adapted_event(args, ref, "completion" if checked else "decision_required",
                            text, source, "human", evidence, decision)


def artifact_ref(value):
    value = single_line(value)
    path = PureWindowsPath(value)
    if not path.name or path.name == "..":
        raise ValueError("invalid artifact")
    if path.anchor or ".." in path.parts or value.startswith("~") or "://" in value:
        return path.name
    return path.as_posix()


def gate_name(value, field):
    name = single_line(value) if isinstance(value, str) else ""
    if not name:
        raise ValueError(f"invalid {field}")
    return name


def opc_decisions(task, ref, summary):
    gate = task.get("decision_gate")
    pending = task.get("hard_gates_pending", [])
    if not isinstance(pending, list):
        raise ValueError("invalid hard_gates_pending")
    gates = {}
    if gate is not None:
        if isinstance(gate, str):
            gate = {"gate_id": gate}
        if not isinstance(gate, dict) or gate.keys() - {"gate_id", "question", "allowed_actions"}:
            raise ValueError("invalid decision_gate")
        gate_id = gate_name(gate.get("gate_id", ref), "decision_gate.gate_id")
        if not isinstance(gate.get("question", ""), str):
            raise ValueError("invalid decision_gate.question")
        actions = gate.get("allowed_actions", [])
        if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
            raise ValueError("invalid decision_gate.allowed_actions")
        gates[gate_id] = gate
    for value in pending:
        gates.setdefault(gate_name(value, "hard_gates_pending"), {})

    for gate_id, gate in gates.items():
        question = single_line(gate.get("question", "")) or f"Approve {gate_id} for {summary}?"
        actions = gate.get("allowed_actions", ["approve", "hold", "request_changes"])
        yield dict(required=True, gate_id=gate_id, question=question,
                   allowed_actions=list(map(single_line, actions)))


def opc_events(args, path):
    task = json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=reject_constant)
    if not isinstance(task, dict) or not all(nonempty(task.get(k)) for k in ("id", "status")):
        raise ValueError("expected OPC task with id and status")
    for field in ("title", "next_action", "updated_at", "owner", "primary_worker", "claimed_by"):
        if task.get(field) is not None and not isinstance(task[field], str):
            raise ValueError(f"invalid {field}")
    artifacts = task.get("artifacts", [])
    if not isinstance(artifacts, list) or not all(map(nonempty, artifacts)):
        raise ValueError("invalid artifacts")

    ref = PureWindowsPath(single_line(task["id"])).name.strip()
    if not ref or ref in {".", ".."}:
        raise ValueError("invalid id")
    summary = single_line(task.get("title") or task.get("next_action") or "") or ref
    source = task.get("primary_worker") or task.get("claimed_by") or "opc-company"
    owner = task.get("owner") or "opc"
    occurred_at = single_line(task.get("updated_at") or "unknown")
    evidence = [{"type": "artifact", "ref": artifact_ref(a)} for a in artifacts]
    decisions = list(opc_decisions(task, ref, summary))
    if decisions:
        for decision in decisions:
            yield adapted_event(args, ref, "decision_required", summary, source, owner,
                                evidence, decision, occurred_at)
    else:
        kind = {"blocked": "blocked", "failed": "failure", "completed": "completion",
                "done": "completion"}.get(task["status"].strip().lower(), "info")
        yield adapted_event(args, ref, kind, summary, source, owner, evidence, occurred_at=occurred_at)


def adapt(args):
    try:
        if args.adapter == "needs-me":
            events = needs_me_events(args)
        elif args.path.is_dir():
            files = sorted(p for p in (args.path / "tasks").iterdir() if p.suffix == ".json")
            events = (event for path in files for event in opc_events(args, path))
        else:
            events = opc_events(args, args.path)
        # Validate the whole input before publishing any part of a snapshot.
        output = [json.dumps(event, ensure_ascii=False).encode("utf-8") for event in events]
    except OSError:
        error = "cannot read input"
    except UnicodeError:
        error = "invalid utf8"
    except (json.JSONDecodeError, RecursionError):
        error = "invalid JSON"
    except ValueError as exc:
        error = single_line(str(exc))
    else:
        for line in output:
            sys.stdout.buffer.write(line + b"\n")
        return 0
    print(f"adapt {args.adapter}: {error}", file=sys.stderr)
    return 1


def main():
    parser = argparse.ArgumentParser(description="Reference Attention Inbox policy CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "render", "batch"):
        p = sub.add_parser(name)
        p.add_argument("path")
        p.add_argument("--json", action="store_true", help="emit one UTF-8 JSON object")

    brief = sub.add_parser("digest", help="summarize a JSONL stream")
    brief.add_argument("path", help="JSONL path or - for stdin")
    brief.add_argument("--format", choices=("text", "markdown", "json"))
    brief.add_argument("--json", action="store_true", help="alias for --format json")
    brief.add_argument("--min-severity", choices=SEVERITIES, default="low")
    brief.add_argument("--include-suppressed", action="store_true")

    adapter = sub.add_parser("adapt", help="convert a checklist or OPC tasks to JSONL")
    adapter.add_argument("--from", dest="adapter", required=True, choices=("needs-me", "opc"))
    adapter.add_argument("path", type=Path)
    adapter.add_argument("--owner")
    adapter.add_argument("--source")
    adapter.add_argument("--severity", choices=SEVERITIES)
    adapter.add_argument("--include-completed", action="store_true", help="include checked checklist items")
    args = parser.parse_args()

    if args.command == "adapt":
        return adapt(args)
    if args.command == "digest":
        if args.json and args.format not in (None, "json"):
            brief.error("--json conflicts with --format " + args.format)
        return digest(args)

    if args.command == "batch":
        return batch(args.path, args.json)

    try:
        with open(args.path, encoding="utf-8") as stream:
            raw = stream.read()
    except UnicodeDecodeError:
        result = {"status": INVALID, "errors": ["utf8"]}
    except OSError:
        result = {"status": INVALID, "errors": ["read"]}
    else:
        result = process_event(raw, check=args.command == "check")

    print(json.dumps(result, ensure_ascii=False) if args.json else format_result(result))
    return int(result["status"] == INVALID)


def run():
    if sys.stdout is None:
        return 1
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        code = main()
        sys.stdout.flush()
        return code
    except OSError as error:
        # Prevent a second failed flush during interpreter shutdown.
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 141 if isinstance(error, BrokenPipeError) else 1


if __name__ == "__main__":
    sys.exit(run())
