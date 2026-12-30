#!/usr/bin/env python3
import argparse
import json
import math
import sys
from decimal import Decimal, InvalidOperation

KINDS = {"decision_required", "blocked", "failure", "risk_alert", "completion", "info"}
SEVERITIES = {"low", "medium", "high", "critical"}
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


def process_event(raw, check=False, seen=None):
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
    if seen is not None:
        revision = event["source_revision"]
        if isinstance(revision, Decimal):
            revision = int(revision)
        identity = (event["dedupe_key"], str(revision))
        if identity in seen:
            return event_result(event, duplicate=True)
        seen.add(identity)
    return event_result(event)


def batch_results(path):
    seen = set()
    try:
        # Defer UTF-8 errors to the offending line even when the reader reads ahead.
        with open(path, encoding="utf-8", errors="surrogateescape") as stream:
            for number, line in enumerate(stream, 1):
                if not line.isascii():
                    line.encode("utf-8")
                if line.strip():
                    yield {"line": number, **process_event(line, seen=seen)}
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


def main():
    parser = argparse.ArgumentParser(description="Reference Attention Inbox policy CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "render", "batch"):
        p = sub.add_parser(name)
        p.add_argument("path")
        p.add_argument("--json", action="store_true", help="emit one UTF-8 JSON object")
    args = parser.parse_args()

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
