#!/usr/bin/env python3
import argparse
import hashlib
import json
import math
import os
import re
import string
import sys
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from fractions import Fraction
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


def delivery_key(event, typed=False):
    revision = event["source_revision"]
    if isinstance(revision, Decimal):
        revision = int(revision)
    return ((event["dedupe_key"], type(revision), revision) if typed
            else (event["dedupe_key"], str(revision)))


def is_duplicate(event, seen, typed=False):
    identity = delivery_key(event, typed)
    duplicate = identity in seen
    seen.add(identity)
    return duplicate


def process_event(raw, check=False, seen=None, include_event=False, decision_mode=False):
    try:
        event = json.loads(raw, parse_float=Decimal, parse_constant=reject_constant,
                           object_pairs_hook=policy_object if decision_mode else None)
        # Escaped lone surrogates cannot be emitted as UTF-8.
        if "\\u" in raw:
            json.dumps(event, ensure_ascii=False, default=str).encode("utf-8")
    except json.JSONDecodeError as exc:
        if decision_mode and exc.pos == len(raw) and raw.lstrip(" \t\r\n").startswith("{"):
            return {"status": INVALID, "errors": ["json"], "incomplete": True}
        return {"status": INVALID, "errors": ["json"]}
    except (ValueError, InvalidOperation, RecursionError, MemoryError):
        return {"status": INVALID, "errors": ["json"]}
    errors = validate_event(event)
    if decision_mode and not errors:
        errors = decision_event_errors(event)
    if errors:
        return {"status": INVALID, "errors": errors}
    if check:
        return {"status": VALID}
    duplicate = seen is not None and is_duplicate(event, seen)
    result = event_result(event, duplicate)
    if include_event:
        result["event"] = event
    return result


def batch_results(path, include_event=False, number_utf8=False, seen=None, number_read=False):
    if seen is None:
        seen = set()
    number = 0
    try:
        # Defer UTF-8 errors to the offending line even when the reader reads ahead.
        with open(path, encoding="utf-8", errors="surrogateescape") as stream:
            for number, line in enumerate(stream, 1):
                if not line.isascii():
                    line.encode("utf-8")
                if line.strip():
                    yield {"line": number, **process_event(line, seen=seen, include_event=include_event)}
    except UnicodeEncodeError:
        error = {"status": INVALID, "errors": ["utf8"]}
        if number_utf8:
            error["line"] = number
        yield error
    except OSError:
        error = {"status": INVALID, "errors": ["read"]}
        if number_read:
            error["line"] = number + 1
        yield error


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


CHANGES = ("new", "resolved", "escalated", "deescalated", "changed", "unchanged")


# Match the same calendar and clock forms on every supported Python version.
TIMESTAMP = re.compile(
    r"(?P<year>\d{4})(?P<dash>-?)(?P<month>\d{2})(?P=dash)(?P<day>\d{2})"
    r"(?:[T ](?P<hour>\d{2})(?P<colon>:?)(?P<minute>\d{2})"
    r"(?:(?P=colon)(?P<second>\d{2})(?:[.,](?P<fraction>\d{1,6}))?)?"
    r"(?:Z|(?P<sign>[+-])(?P<zh>[01]\d|2[0-3])(?::?(?P<zm>[0-5]\d))?)?)?",
    re.ASCII,
)


def utc_time(stamp):
    match = TIMESTAMP.fullmatch(stamp)
    if not match:
        return None
    parts = match.groupdict("0")
    offset = timedelta(hours=int(parts["zh"]), minutes=int(parts["zm"]))
    zone = timezone(-offset if parts["sign"] == "-" else offset)
    try:
        instant = datetime(int(parts["year"]), int(parts["month"]), int(parts["day"]),
                           int(parts["hour"]), int(parts["minute"]), int(parts["second"]),
                           int(parts["fraction"].ljust(6, "0")), tzinfo=zone)
        return instant.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def sla_limits(args, parser):
    def hours(value):
        try:
            number = Decimal(value)
        except (ValueError, InvalidOperation):
            parser.error("expected a number of SLA hours")
        if not number.is_finite() or not 0 < float(number) < math.inf:
            parser.error("SLA hours must be positive and finite")
        return Fraction(number)

    limits = dict.fromkeys(SEVERITIES, hours(args.sla_hours))
    seen = set()
    for overrides in args.sla_hours_by_severity:
        for pair in overrides.split(","):
            severity, sep, value = pair.strip().partition("=")
            if not sep or severity not in limits:
                parser.error("expected severity=hours in --sla-hours-by-severity")
            if severity in seen:
                parser.error("duplicate severity in --sla-hours-by-severity: " + severity)
            seen.add(severity)
            limits[severity] = hours(value)
    return limits


def attention_snapshot(path, side, report):
    items = {}
    for result in batch_results(0 if path == "-" else path, include_event=True, number_utf8=True):
        if "errors" in result:
            report["status"] = "invalid"
            issue = dict(input=side, errors=result["errors"])
            if "line" in result:
                report["invalid"].append(dict(issue, line=result["line"]))
            if "line" not in result or result["errors"] == ["utf8"]:
                report["errors"].append(issue)
            continue
        # Revisions are opaque. Only the first delivery of each revision counts.
        if result["reason"] == "duplicate":
            continue
        event = result["event"]
        key = event["dedupe_key"]
        if result["outcome"] == "SUPPRESS":
            items.pop(key, None)
            continue
        decision = event.get("decision", {})
        items[key] = dict(dedupe_key=key, task_ref=event["task_ref"], outcome=result["outcome"],
                          severity=event["severity"], occurred_at=event["occurred_at"],
                          summary=event["summary"], gate_id=decision.get("gate_id", ""),
                          question=decision.get("question", ""))
    return items


def change_category(old, current):
    if old is None:
        return "new"
    if current is None:
        return "resolved"
    if old["outcome"] != current["outcome"]:
        return "escalated" if current["outcome"] == "ACTION_REQUIRED" else "deescalated"
    if old["severity"] != current["severity"]:
        increased = SEVERITIES.index(current["severity"]) > SEVERITIES.index(old["severity"])
        return "escalated" if increased else "deescalated"
    if any(old[k] != current[k] for k in ("summary", "gate_id", "question")):
        return "changed"
    return "unchanged"


MICROSECOND = timedelta(microseconds=1)
HOUR_US = 3_600_000_000


def display_hours(hours):
    value = float(hours)
    return round(value, 6) or value


def collect_diff(args, now, limits):
    report = dict(status="ok", now=now.isoformat(), invalid=[], errors=[])
    groups = CHANGES + ("overdue", "unknown_age")
    report.update({name: [] for name in groups})
    before = attention_snapshot(args.before, "before", report)
    after = attention_snapshot(args.after, "after", report)
    ordered = []
    for key in before.keys() | after.keys():
        old, current = before.get(key), after.get(key)
        category = change_category(old, current)
        item = current or old
        instant = utc_time(item["occurred_at"])
        age = Fraction(max(0, (now - instant) // MICROSECOND), HOUR_US) if instant else None
        rank = (-SEVERITIES.index(item["severity"]), -age if age is not None else 1, key)
        ordered.append((rank, category, item, age))
        if category in ("changed", "escalated", "deescalated"):
            item["previous"] = old

    for _, category, item, age in sorted(ordered):
        report[category].append(item)
        if category == "resolved":
            continue
        limit = limits[item["severity"]]
        item.update(age_hours=None if age is None else display_hours(age), sla_hours=float(limit),
                    overdue_hours=None if age is None else display_hours(max(0, age - limit)))
        if age is None:
            report["unknown_age"].append(item)
        elif age > limit:
            report["overdue"].append(item)
    report["counts"] = {name: len(report[name]) for name in groups + ("invalid",)}
    return report


MARKDOWN_ESCAPES = str.maketrans({c: "\\" + c for c in string.punctuation})


def print_diff(report, markdown):
    def field_value(value):
        return single_line(value).translate(MARKDOWN_ESCAPES) if markdown else value

    def describe(item):
        line = (f"[{item['severity']}] {item['outcome']} "
                f"task={field_value(item['task_ref'])} {field_value(item['summary'])}")
        for field in ("gate_id", "question"):
            if item[field]:
                line += f" {field}={field_value(item[field])}"
        return line

    heading = "## " if markdown else ""
    print(f"{heading}Attention diff ({report['status']}) at {report['now']}")
    for name in CHANGES + ("overdue", "unknown_age"):
        print(f"\n{heading}{name} ({len(report[name])})")
        for item in report[name]:
            line = "key=" + field_value(item["dedupe_key"])
            if name in CHANGES:
                if "previous" in item:
                    line += " " + describe(item["previous"]) + " ->"
                line += " " + describe(item)
            if name != "resolved":
                age = item["age_hours"]
                line += " age=unknown" if age is None else f" age={age}h"
                line += f" SLA={item['sla_hours']}h"
                if name == "overdue":
                    extra = item["overdue_hours"]
                    if extra >= 1e-6:
                        line += f" overdue={extra}h"
                    else:
                        line += f" overdue={extra * HOUR_US:g}µs" if extra else " overdue=<1µs"
            print("- " + single_line(line))
    for issue in report["invalid"]:
        print(issue["input"] + " " + format_result(issue))
    for issue in report["errors"]:
        if issue["errors"] != ["utf8"]:  # Already shown with its line number.
            print(issue["input"] + " " + format_result(issue))


def report_options(args, parser):
    if args.json:
        for fmt in args.format:
            if fmt != "json":
                parser.error("--json conflicts with --format " + fmt)
    output = "json" if args.json else (args.format or ["text"])[-1]
    now = datetime.now(timezone.utc) if args.now is None else utc_time(args.now)
    if now is None:
        parser.error("--now requires a valid date or timestamp with at most 6 fractional digits")
    return output, now


def diff(args, parser):
    if args.before == args.after == "-":
        parser.error("only one snapshot may read stdin")
    output, now = report_options(args, parser)
    report = collect_diff(args, now, sla_limits(args, parser))
    if output == "json":
        print(json.dumps(report, ensure_ascii=False))
    else:
        print_diff(report, output == "markdown")
    if report["status"] == "invalid":
        return 1
    return int(bool((args.fail_on_overdue and report["overdue"]) or
                    (args.fail_on_new and report["new"])))


BUCKETS = ("interrupt", "defer", "muted", "suppressed")
EXACT_MATCH = ("source", "owner", "task_ref", "dedupe_key", "gate_id", "kind", "severity", "outcome")
PREDICATES = {
    "mutes": {"source", "owner", "task_ref", "task_ref_prefix", "dedupe_key", "gate_id", "max_severity"},
    "rules": set(EXACT_MATCH) | {"task_ref_prefix", "min_severity"},
}
POLICY_ENUMS = {
    "action": ("interrupt", "defer", "suppress"), "outcome": ("ACTION_REQUIRED", "RISK_ALERT"),
    "kind": KINDS, "severity": SEVERITIES, "min_severity": SEVERITIES, "max_severity": SEVERITIES,
}
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
ZONE = re.compile(r"UTC|Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?")


def validate_quiet_hours(quiet):
    if not isinstance(quiet, dict) or quiet.keys() - {
        "start", "end", "timezone", "allow_severities", "allow_kinds"
    }:
        raise ValueError("quiet_hours object or unknown field")
    for key, pattern in (("start", CLOCK), ("end", CLOCK), ("timezone", ZONE)):
        value = quiet.get(key, "UTC" if key == "timezone" else None)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError("quiet_hours." + key)
    if quiet["start"] == quiet["end"]:
        raise ValueError("quiet_hours.start and end must differ")
    for key, choices in (("allow_severities", SEVERITIES), ("allow_kinds", KINDS)):
        values = quiet.get(key, [])
        if (not isinstance(values, list) or not all(nonempty(v) and v in choices for v in values)
                or len(set(values)) != len(values)):
            raise ValueError("quiet_hours." + key)


# Keep these character ranges in sync with the policy schema's $defs/text.
POLICY_FORBIDDEN = r"\u0000-\u001f\u007f-\u009f\ufeff"
POLICY_SPACES = r" \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
POLICY_TEXT = re.compile(
    rf"^[{POLICY_SPACES}]*[^{POLICY_FORBIDDEN}{POLICY_SPACES}][^{POLICY_FORBIDDEN}]*(?![\s\S])"
)


def policy_text(value):
    return isinstance(value, str) and POLICY_TEXT.fullmatch(value) is not None


def policy_integer(value):
    if type(value) is int:
        return True
    return isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value()


def policy_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def validate_policy(policy):
    if not isinstance(policy, dict) or policy.keys() - {
        "schema_version", "policy_name", "quiet_hours", "mutes", "rules", "max_interrupts"
    }:
        raise ValueError("expected object without unknown fields")
    if not policy_integer(policy.get("schema_version")) or policy["schema_version"] != 1:
        raise ValueError("schema_version must be 1")
    policy["schema_version"] = 1
    name = policy.get("policy_name", "default")
    if not policy_text(name) or len(name) > 120:
        raise ValueError("policy_name")
    limit = policy.get("max_interrupts", 1)
    if not policy_integer(limit) or limit < 1:
        raise ValueError("max_interrupts must be a positive integer")
    if "max_interrupts" in policy:
        # Check the JSON output digit limit before expanding exponent notation.
        digits = getattr(sys, "get_int_max_str_digits", lambda: 0)()
        if isinstance(limit, Decimal) and digits and limit.adjusted() >= digits:
            raise ValueError("max_interrupts too large to serialize")
        policy["max_interrupts"] = int(limit)
    if "quiet_hours" in policy:
        validate_quiet_hours(policy["quiet_hours"])
    for group, predicates in PREDICATES.items():
        entries = policy.get(group, [])
        if not isinstance(entries, list):
            raise ValueError(group + " must be an array")
        metadata = {"until"} if group == "mutes" else {"action", "channel"}
        seen = set()
        for index, entry in enumerate(entries):
            label = f"{group}[{index}]"
            if not isinstance(entry, dict) or entry.keys() - predicates - metadata - {"id", "reason"}:
                raise ValueError(label + " object or unknown field")
            if not entry.keys() & predicates:
                raise ValueError(label + " requires a predicate")
            if not policy_text(entry.get("id")) or entry["id"] in seen:
                raise ValueError(label + " missing, invalid or duplicate id")
            seen.add(entry["id"])
            if group == "rules" and "action" not in entry:
                raise ValueError(label + ".action required")
            for key, value in entry.items():
                if (not policy_text(value) or key in POLICY_ENUMS and value not in POLICY_ENUMS[key]
                        or key == "until" and utc_time(value) is None):
                    raise ValueError(label + "." + key)


def load_policy(path, parser):
    if path is None:
        return {"schema_version": 1}
    try:
        policy = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal,
                            parse_constant=reject_constant, object_pairs_hook=policy_object)
        json.dumps(policy, ensure_ascii=False, default=str).encode("utf-8")
    except OSError:
        parser.error("cannot read policy")
    except UnicodeError:
        parser.error("invalid policy utf8")
    except (ValueError, InvalidOperation, RecursionError, MemoryError):
        parser.error("invalid policy JSON")
    try:
        validate_policy(policy)
    except ValueError as exc:
        parser.error("invalid policy: " + str(exc))
    return policy


def zone_minutes(zone):
    if zone in ("UTC", "Z"):
        return 0
    digits = zone[1:].replace(":", "").ljust(4, "0")
    offset = int(digits[:2]) * 60 + int(digits[2:])
    return offset if zone[0] == "+" else -offset


def local_clock(quiet, now):
    minutes = now.hour * 60 + now.minute + zone_minutes(quiet.get("timezone", "UTC"))
    # Only the local clock matters, even near the limits of the calendar.
    return f"{minutes // 60 % 24:02}:{minutes % 60:02}"


def in_quiet_hours(quiet, now):
    if not quiet:
        return False
    clock = local_clock(quiet, now)
    start, end = quiet["start"], quiet["end"]
    return start <= clock < end if start < end else clock >= start or clock < end


def matches(item, rule):
    if any(item.get(key) != rule[key] for key in EXACT_MATCH if key in rule):
        return False
    return (item["task_ref"].startswith(rule.get("task_ref_prefix", ""))
            and SEVERITIES.index(rule.get("min_severity", "low")) <= SEVERITIES.index(item["severity"])
            <= SEVERITIES.index(rule.get("max_severity", "critical")))


def quiet_exemption(item, quiet):
    if quiet:
        if item["severity"] in quiet.get("allow_severities", ["critical"]):
            return "allow_severities"
        if item["kind"] in quiet.get("allow_kinds", []):
            return "allow_kinds"
    return None


def route_item(item, mutes, rules, quiet, trace=None):
    for mute in mutes:
        if matches(item, mute):
            item.update(matched_rule=mute["id"], reason=mute.get("reason", "muted_by_policy"))
            return "muted"
    for rule in rules:
        if not matches(item, rule):
            continue
        item["matched_rule"] = rule["id"]
        if "channel" in rule:
            item["channel"] = rule["channel"]
        action = rule["action"]
        default = {"suppress": "suppressed_by_policy", "defer": "deferred_by_policy",
                   "interrupt": item["reason"]}[action]
        item["reason"] = rule.get("reason", default)
        if trace is not None:
            trace["matched_rule"] = dict(id=rule["id"], action=action, channel=rule.get("channel"),
                                         reason=item["reason"])
        if action != "interrupt":
            return "suppressed" if action == "suppress" else "defer"
        break
    if quiet and not quiet_exemption(item, quiet):
        if trace is not None:
            trace["quiet_hours"]["applied"] = True
        item["reason"] = "quiet_hours"
        return "defer"
    return "interrupt"


def event_priority(item):
    instant = utc_time(item["occurred_at"])
    return (-SEVERITIES.index(item["severity"]), instant is None, instant, item["dedupe_key"])


def triage_priority(item):
    return (item["outcome"] != "ACTION_REQUIRED", *event_priority(item), item["event_id"])


STDIN_PATHS = ("-", "/dev/stdin")
STATS_LINE_LIMIT = 1024 * 1024


def input_lines(path, line_limit=None, *, strict=False, single_object=False):
    number = 0
    try:
        if path in STDIN_PATHS:
            buffer = getattr(sys.stdin, "buffer", None)
            if buffer is None or buffer.closed:
                yield {"line": 1, "errors": ["read"]}
                return
            reader = nullcontext(buffer)
        else:
            reader = open(path, "rb")
        with reader as stream:
            # Allow a full payload plus CRLF. Leave triage's line size unrestricted.
            size = line_limit + 2 if line_limit is not None else -1
            while raw := stream.readline(size):
                number += 1
                ending = 2 if raw.endswith(b"\r\n") else int(raw.endswith(b"\n"))
                if line_limit is not None and len(raw) - ending > line_limit:
                    if single_object:  # decide stops at the first input error.
                        yield {"line": number, "errors": ["line_too_long"]}
                        return
                    while raw and not raw.endswith(b"\n"):
                        raw = stream.readline(size)
                    yield {"line": number, "errors": ["line_too_long"]}
                    continue
                try:
                    line = raw.decode("utf-8")
                except UnicodeDecodeError:
                    yield {"line": number, "errors": ["utf8"]}
                    continue
                if single_object or line.strip(" \t\r\n" if strict else None):
                    yield {"line": number, "raw": line}
    except OSError:
        yield {"line": number + 1, "errors": ["read"]}


DECISION_EVENT_LIMIT = 1024 * 1024


def triage_results(path, line_limit=None, single_object=False, decision_mode=False):
    lines = input_lines(path, DECISION_EVENT_LIMIT if decision_mode else line_limit,
                        strict=decision_mode, single_object=single_object)
    first = True
    for row in lines:
        if "errors" in row:
            yield row
            continue
        raw = row["raw"]
        if single_object and not raw.strip(" \t\r\n"):
            continue
        result = process_event(raw, include_event=True, decision_mode=decision_mode)
        if single_object and first and result.get("incomplete"):
            # Only a syntax error at EOF can be repaired by appending lines.
            payload = bytearray(raw, "utf-8")
            # Recheck growing prefixes geometrically to avoid quadratic parsing.
            check_at = len(payload) + 1
            for rest in lines:
                if "errors" in rest:
                    yield rest
                    return
                payload.extend(rest["raw"].encode("utf-8"))
                if len(payload) > DECISION_EVENT_LIMIT:
                    yield {"line": row["line"], "errors": ["object_too_long"]}
                    return
                if len(payload) >= check_at:
                    result = process_event(payload.decode("utf-8"), include_event=True, decision_mode=True)
                    if "errors" in result and not result.get("incomplete"):
                        yield {"line": row["line"], **result}
                        return
                    check_at = len(payload) * 2
            result = process_event(payload.decode("utf-8"), include_event=True, decision_mode=True)
        yield {"line": row["line"], **result}
        first = False


def read_triage_inputs(paths, report, include=None, on_suppressed=None, line_limit=None,
                       single_object=False, decision_mode=False, history=None):
    suppress = on_suppressed or report["suppressed"].append
    seen = {} if history is not None else set()
    active = {}
    for raw_path in paths:
        path = os.fsencode(raw_path).decode("utf-8", errors="backslashreplace")
        stats = dict(input=path, raw_events=0, valid_events=0, duplicates=0, invalid=0)
        report["by_input"].append(stats)
        for result in triage_results(raw_path, line_limit, single_object, decision_mode):
            stats["raw_events"] += 1
            if "errors" in result:
                report["status"] = "invalid"
                stats["invalid"] += 1
                issue = dict(input=path, line=result["line"], errors=result["errors"])
                if result["errors"] == ["read"]:
                    stats["raw_events"] -= 1
                else:
                    report["invalid"].append(issue)
                if result["errors"] in (["utf8"], ["read"]):
                    report["errors"].append(issue)
                if single_object:
                    return {}
                continue
            stats["valid_events"] += 1
            event = result["event"]
            if include is not None and not include(event):
                continue
            source = event["source"]
            if source not in report["by_source"]:
                report["by_source"][source] = dict.fromkeys(("valid_events",) + BUCKETS, 0)
            report["by_source"][source]["valid_events"] += 1
            item = dict(event, input=path, line=result["line"], outcome=result["outcome"],
                        reason=result["reason"], gate_id=event.get("decision", {}).get("gate_id", ""))
            if history is not None:
                identity = delivery_key(event, decision_mode)
                duplicate = identity in seen
                history.append(item)
                if duplicate:
                    item["duplicate_of"] = seen[identity]
                else:
                    seen[identity] = location(item)
            else:
                duplicate = is_duplicate(event, seen, typed=decision_mode)
            if duplicate:
                item.update(outcome="SUPPRESS", reason="duplicate")
                stats["duplicates"] += 1
                suppress(item)
                continue
            key = item["dedupe_key"]
            if key in active:
                previous = active.pop(key)
                previous["reason"] = "superseded"
                if history is not None:
                    previous["superseded_by"] = location(item)
                suppress(previous)
            if item["outcome"] == "SUPPRESS":
                suppress(item)
            else:
                active[key] = item
    return active


def input_report():
    return dict(status="ok", by_input=[], by_source={}, invalid=[], errors=[], suppressed=[])


def apply_policy(report, active, policy, now, override, traces=None):
    quiet = policy.get("quiet_hours")
    limit = override if override is not None else policy.get("max_interrupts")
    report.update(now=now.isoformat(), policy=policy.get("policy_name", "default"),
                  quiet_hours_active=in_quiet_hours(quiet, now), max_interrupts=limit,
                  expired_mutes=[], interrupt=[], defer=[], muted=[])
    mutes = []
    for mute in policy.get("mutes", []):
        if "until" in mute and now >= utc_time(mute["until"]):
            report["expired_mutes"].append(mute)
        else:
            mutes.append(mute)
    for item in active.values():
        trace = None
        if traces is not None:
            exemption = quiet_exemption(item, quiet)
            trace = traces[item["dedupe_key"]] = dict(
                matched_rule=None, matched_mute=None, other_matching_rules=[],
                quiet_hours=dict(active=report["quiet_hours_active"], exempt=bool(exemption),
                                 exempt_reason=exemption, applied=False),
                interrupt_budget=dict(limit=limit, rank=None, overflow_deferred=False))
        bucket = route_item(item, mutes, policy.get("rules", []),
                            quiet if report["quiet_hours_active"] else None, trace)
        report[bucket].append(item)

    interrupts = report["interrupt"]
    interrupts.sort(key=triage_priority)
    if traces is not None:
        for rank, item in enumerate(interrupts, 1):
            traces[item["dedupe_key"]]["interrupt_budget"]["rank"] = rank
    if limit is not None:
        for item in interrupts[limit:]:
            if traces is not None:
                traces[item["dedupe_key"]]["interrupt_budget"]["overflow_deferred"] = True
            item["reason"] = "interruption_budget_exceeded"
            report["defer"].append(item)
        del interrupts[limit:]


def collect_triage(args, policy, now):
    report = input_report()
    active = read_triage_inputs(args.inputs, report)
    apply_policy(report, active, policy, now, args.max_interrupts)
    counts = dict(inputs=len(args.inputs), active_keys=len(active), expired_mutes=len(report["expired_mutes"]))
    for field in ("raw_events", "valid_events", "duplicates", "invalid"):
        counts[field] = sum(stats[field] for stats in report["by_input"])
    for bucket in BUCKETS:
        if bucket != "interrupt":
            report[bucket].sort(key=triage_priority)
        counts[bucket] = len(report[bucket])
        for item in report[bucket]:
            report["by_source"][item["source"]][bucket] += 1
    report["counts"] = counts
    valid = counts["valid_events"]
    report["noise_reduction_pct"] = percentage(valid - counts["interrupt"], valid)
    return report


def print_triage(report, markdown, include_suppressed):
    def display(value):
        value = single_line(value)
        return value.translate(MARKDOWN_ESCAPES) if markdown else value

    heading = "## " if markdown else ""
    print(f"{heading}Attention triage ({report['status']}) at {report['now']}")
    print(f"- policy={display(report['policy'])} quiet_hours_active={report['quiet_hours_active']} "
          f"max_interrupts={report['max_interrupts'] or 'unlimited'}")
    print("- " + " ".join(f"{key}={count}" for key, count in report["counts"].items()))
    print(f"- Noise reduction: {report['noise_reduction_pct']:.1f}%")
    for bucket in BUCKETS:
        if bucket == "suppressed" and not include_suppressed:
            continue
        print(f"\n{heading}{bucket.upper()} ({len(report[bucket])})")
        for item in report[bucket]:
            line = (f"[{item['severity']}] {item['outcome']} task={display(item['task_ref'])} "
                    f"source={display(item['source'])} {display(item['summary'])}")
            if item["outcome"] == "ACTION_REQUIRED":
                line += " question=" + display(item["decision"]["question"])
            for field in ("gate_id", "reason", "matched_rule", "channel"):
                if item.get(field):
                    line += f" {field}={display(item[field])}"
            print("- " + line)
    print(f"\n{heading}EXPIRED_MUTES ({len(report['expired_mutes'])})")
    for mute in report["expired_mutes"]:
        print(f"- Warning: {display(mute['id'])} expired at {display(mute['until'])}")
    for issue in report["invalid"]:
        print("- " + display(issue["input"]) + " " + format_result(issue))
    for issue in report["errors"]:
        if issue["errors"] == ["read"]:
            print("- " + display(issue["input"]) + " " + format_result(issue))


def validate_stdin(args, parser):
    decisions = getattr(args, "decisions", [])
    count = sum(path in STDIN_PATHS for path in args.inputs + decisions)
    if count > 1:
        parser.error("only one input may read stdin")
    if count and args.policy == Path("/dev/stdin"):
        if decisions:
            parser.error("--policy and inputs cannot share stdin")
        parser.error("--policy and event inputs cannot share stdin")


def triage(args, parser):
    if len(set(args.format)) > 1:
        parser.error("conflicting --format values")
    validate_stdin(args, parser)
    output, now = report_options(args, parser)
    report = collect_triage(args, load_policy(args.policy, parser), now)
    if output == "json":
        print(json.dumps(report, ensure_ascii=False, default=int))
    else:
        print_triage(report, output == "markdown", args.include_suppressed)
    return int(report["status"] == "invalid" or bool(args.fail_on_interrupt and report["interrupt"]))


def positive_integer(value):
    if not re.fullmatch("[0-9]+", value) or int(value) < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return int(value)


def add_review_options(review, nargs="+"):
    review.add_argument("inputs", nargs=nargs, help="JSONL paths in order, at most one - or /dev/stdin for stdin")
    review.add_argument("--policy", type=Path, metavar="FILE")
    review.add_argument("--now", metavar="ISO", help="reference time (default: current UTC)")
    review.add_argument("--max-interrupts", type=positive_integer, metavar="N")
    review.add_argument("--format", action="append", default=[], choices=("text", "markdown", "json"))
    review.add_argument("--json", action="store_true", help="alias for --format json")


def add_triage_parser(sub):
    review = sub.add_parser("triage", help="combine JSONL streams and apply a read-only inbox policy",
                            allow_abbrev=False)
    add_review_options(review)
    review.add_argument("--include-suppressed", action="store_true")
    review.add_argument("--fail-on-interrupt", action="store_true")
    return review


def add_stats_parser(sub):
    analyze = sub.add_parser("stats", help="measure attention noise and simulate policy impact",
                             allow_abbrev=False)
    analyze.epilog = "Both --now and --max-interrupts require --policy."
    add_review_options(analyze)
    analyze.add_argument("--since", metavar="ISO", help="inclusive lower bound on occurred_at")
    analyze.add_argument("--until", metavar="ISO", help="inclusive upper bound on occurred_at")
    analyze.add_argument("--tz", default="UTC", help="fixed offset for cadence (default: UTC)")
    analyze.add_argument("--top", type=positive_integer, default=10, help="ranked rows per table (default: 10)")
    return analyze


def percentage(count, total):
    return round(100 * count / total, 1) if total else 0.0


def count_rows(counts, field):
    return [{field: key, "count": count}
            for key, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))]


def policy_impact(args, policy, now, active, total):
    routed = {"suppressed": []}
    apply_policy(routed, active, policy, now, args.max_interrupts)
    rules, mutes = Counter(), Counter()
    for bucket in BUCKETS:
        hits = mutes if bucket == "muted" else rules
        hits.update(item["matched_rule"] for item in routed[bucket] if "matched_rule" in item)
    interrupts = len(routed["interrupt"])
    avoided = len(active) - interrupts
    return dict(policy_name=routed["policy"], evaluated_at=routed["now"],
                baseline_interrupts=len(active), policy_interrupts=interrupts,
                interrupts_avoided=avoided, interrupt_reduction_pct=percentage(avoided, len(active)),
                deferred=len(routed["defer"]), snoozed=len(routed["muted"]),
                policy_suppressed=len(routed["suppressed"]), expired_mutes=len(routed["expired_mutes"]),
                noise_reduction_pct=percentage(total - interrupts, total),
                by_rule=count_rows(rules, "id"), by_mute=count_rows(mutes, "id"))


def record_bucket(groups, field, key, interrupt):
    if key not in groups:
        groups[key] = {field: key, "total": 0, "interrupts": 0, "suppressed": 0}
    row = groups[key]
    row["total"] += 1
    row["interrupts" if interrupt else "suppressed"] += 1
    return row


def collect_stats(args, policy, now, since, until):
    offset = timedelta(minutes=zone_minutes(args.tz))
    sources, tasks, owners, days, hours = {}, {}, {}, {}, {}
    kinds, severities, gates, reasons = Counter(), Counter(), Counter(), Counter()
    keys = set()
    earliest = latest = None
    unknown = filtered_unknown = 0

    def include(event):
        nonlocal filtered_unknown
        stamp = utc_time(event["occurred_at"])
        if stamp is None:
            filtered_unknown += 1
            return False
        return (since is None or stamp >= since) and (until is None or stamp <= until)

    def record(item, interrupt=False):
        nonlocal earliest, latest, unknown
        keys.add(item["dedupe_key"])
        kinds[item["kind"]] += 1
        severities[item["severity"]] += 1
        action = interrupt and item["outcome"] == "ACTION_REQUIRED"
        if action:
            gates[item["gate_id"]] += 1
        if not interrupt:
            reasons[item["reason"]] += 1
        source = record_bucket(sources, "source", item["source"], interrupt)
        task = record_bucket(tasks, "task_ref", item["task_ref"], interrupt)
        record_bucket(owners, "owner", item["owner"], interrupt)
        source["action_required"] = source.get("action_required", 0) + action
        source["risk_alert"] = source["interrupts"] - source["action_required"]
        for row in (source, task):
            row["duplicates"] = row.get("duplicates", 0) + (item["reason"] == "duplicate")

        stamp = utc_time(item["occurred_at"])
        if stamp is None:
            unknown += 1
            return
        earliest = stamp if earliest is None else min(earliest, stamp)
        latest = stamp if latest is None else max(latest, stamp)
        try:
            local = stamp + offset
        except OverflowError:
            unknown += 1
            return
        record_bucket(days, "date", local.date().isoformat(), interrupt)
        record_bucket(hours, "hour", local.hour, interrupt)

    # Suppression is final immediately. Only surviving revisions count as interrupts.
    inputs = input_report()
    active = read_triage_inputs(args.inputs, inputs, include=include if since or until else None,
                                on_suppressed=record, line_limit=STATS_LINE_LIMIT)
    for item in active.values():
        record(item, interrupt=True)

    for group in (sources, tasks):
        for row in group.values():
            row["noise_rate_pct"] = percentage(row["suppressed"], row["total"])
    breakdowns = dict(
        by_source=sorted(sources.values(), key=lambda r: (-r["suppressed"], -r["total"], r["source"])),
        by_task=sorted(tasks.values(), key=lambda r: (-r["total"], -r["interrupts"], r["task_ref"])),
        by_owner=sorted(owners.values(), key=lambda r: (-r["total"], -r["interrupts"], r["owner"])),
        by_kind=count_rows(kinds, "kind"),
        by_severity=[dict(severity=s, count=severities[s]) for s in reversed(SEVERITIES) if severities[s]],
        by_gate=count_rows(gates, "gate_id"), suppression_reasons=count_rows(reasons, "reason"))
    peak = max((row["interrupts"] for row in hours.values()), default=0)
    cadence = dict(timezone=str(timezone(offset)).removeprefix("UTC") or "UTC",
                   by_day=[days[d] for d in sorted(days)], by_hour=[hours[h] for h in sorted(hours)],
                   peak_interrupt_hours=[h for h in sorted(hours) if peak and hours[h]["interrupts"] == peak],
                   unknown_timestamp_events=unknown)
    suppressed = sum(reasons.values())
    total = len(active) + suppressed
    actions = sum(gates.values())
    baseline = dict(action_required=actions, risk_alert=len(active) - actions, interrupts=len(active),
                    suppressed=suppressed, noise_reduction_pct=percentage(suppressed, total),
                    interruption_rate_pct=percentage(len(active), total))
    summary = dict(in_window_events=total, unique_keys=len(keys), duplicate_events=reasons["duplicate"],
                   superseded_events=reasons["superseded"], baseline=baseline,
                   window=dict(earliest_occurred_at=earliest and earliest.isoformat(),
                               latest_occurred_at=latest and latest.isoformat(),
                               unknown_timestamp_events=unknown + filtered_unknown))
    pilot = dict(distinct_sources=dict(count=len(sources), target=2, met=len(sources) >= 2),
                 meaningful_events=dict(count=len(active), target=5, met=len(active) >= 5),
                 decision_events=dict(count=actions, note="Phone completion cannot be inferred from the event log."))
    summary["window"].update(since=since and since.isoformat(), until=until and until.isoformat())
    rows = [dict(input=row["input"], raw_events=row["raw_events"], valid_events=row["valid_events"],
                 invalid_events=row["raw_events"] - row["valid_events"]) for row in inputs["by_input"]]
    breakdowns["by_input"] = rows
    summary["inputs"] = len(rows)
    for field in ("raw_events", "valid_events", "invalid_events"):
        summary[field] = sum(row[field] for row in rows)
    summary["filtered_out_by_window"] = summary["valid_events"] - total
    impact = policy_impact(args, policy, now, active, total) if args.policy else None
    return dict(status=inputs["status"], summary=summary, breakdowns=breakdowns, cadence=cadence,
                policy_impact=impact, pilot_readiness=pilot, invalid=inputs["invalid"], errors=inputs["errors"])


def print_stats(report, markdown, top):
    def heading(title):
        print(("\n## " if markdown else "\n") + title)

    def display(value):
        if not isinstance(value, str):
            return str(value)
        value = single_line(value)
        return value.translate(MARKDOWN_ESCAPES) if markdown else json.dumps(value, ensure_ascii=False)

    def fields(row):
        parts = []
        for key, value in row.items():
            if isinstance(value, (dict, list)) or value is None:
                continue
            rendered = f"{value:02}" if key == "hour" else display(value)
            parts.append(f"{key}={rendered}" + ("%" if key.endswith("_pct") else ""))
        return "  ".join(parts)

    def table(name, rows, ranked=False):
        shown = rows[:top] if ranked else rows
        heading(f"{name} ({len(shown)}/{len(rows)})")
        if markdown and shown:
            columns = list(shown[0])
            print()
            print("| " + " | ".join(columns) + " |")
            print("| " + " | ".join(["---"] * len(columns)) + " |")
        for row in shown:
            if markdown and "hour" in row:
                row = dict(row, hour=f"{row['hour']:02}")
            if markdown:
                print("| " + " | ".join(display(row[key]) for key in columns) + " |")
            else:
                print("- " + fields(row))

    print(("## " if markdown else "") + f"Attention stats ({report['status']})")
    summary = report["summary"]
    for keys in (("inputs", "raw_events", "valid_events", "invalid_events"),
                 ("filtered_out_by_window", "in_window_events", "unique_keys", "duplicate_events", "superseded_events")):
        print("- " + fields({key: summary[key] for key in keys}))
    print("- Window  " + fields(summary["window"]))
    heading("Baseline")
    print("- " + fields(summary["baseline"]))
    impact = report["policy_impact"]
    if impact:
        heading("Policy impact")
        for keys in (("policy_name", "evaluated_at"),
                     ("baseline_interrupts", "policy_interrupts", "interrupts_avoided", "interrupt_reduction_pct"),
                     ("deferred", "snoozed", "policy_suppressed", "expired_mutes", "noise_reduction_pct")):
            print("- " + fields({key: impact[key] for key in keys}))
        for name in ("by_rule", "by_mute"):
            table(name, impact[name], True)
    heading("Pilot readiness")
    for name, row in report["pilot_readiness"].items():
        print(f"- {name}  " + fields(row))
    for name, rows in report["breakdowns"].items():
        table(name, rows, name in {"by_source", "by_task", "by_owner", "by_gate", "suppression_reasons"})
    cadence = report["cadence"]
    heading("Cadence")
    peaks = ", ".join(f"{hour:02}" for hour in cadence["peak_interrupt_hours"])
    print("- " + fields(cadence) + "  peak_interrupt_hours=" + (peaks or "none"))
    for name in ("by_day", "by_hour"):
        table(name, cadence[name])
    issues = report["invalid"] + [issue for issue in report["errors"] if issue["errors"] == ["read"]]
    if issues:
        heading("Input errors")
        for issue in issues:
            print("- " + display(issue["input"]) + " " + format_result(issue))


def stats(args, parser):
    if len(set(args.format)) > 1:
        parser.error("conflicting --format values")
    validate_stdin(args, parser)
    if args.policy is None and (args.max_interrupts is not None or args.now is not None):
        parser.error("--max-interrupts and --now require --policy")
    output, now = report_options(args, parser)
    if not ZONE.fullmatch(args.tz):
        parser.error("--tz requires UTC, Z or a valid fixed offset")
    since = utc_time(args.since) if args.since is not None else None
    until = utc_time(args.until) if args.until is not None else None
    if args.since is not None and since is None:
        parser.error("invalid --since timestamp")
    if args.until is not None and until is None:
        parser.error("invalid --until timestamp")
    if since and until and since > until:
        parser.error("--since must not be later than --until")
    report = collect_stats(args, load_policy(args.policy, parser), now, since, until)
    if output == "json":
        print(json.dumps(report, ensure_ascii=True))
    else:
        print_stats(report, output == "markdown", args.top)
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


DECISION_FIELDS = ("event_id", "task_ref", "dedupe_key", "gate_id", "source_revision")
DECISION_REQUIRED = set(DECISION_FIELDS) | {"schema_version", "decision_id", "action", "decided_at"}
DECISION_OPTIONAL = {"actor", "note", "source", "owner", "channel"}


MAX_REVISION = 9007199254740991
SURROGATE = re.compile(r"[\ud800-\udfff]")


def decision_text(value):
    return policy_text(value) and not SURROGATE.search(value)


def decision_revision(value):
    return (type(value) is int and abs(value) <= MAX_REVISION) or decision_text(value)


def decision_event_errors(event):
    revision = event["source_revision"]
    errors = [] if decision_revision(revision) else ["source_revision"]
    if not concrete_decision(event):
        return errors
    gate = event["decision"]
    errors.extend(key for key in ("event_id", "task_ref", "dedupe_key") if not decision_text(event[key]))
    if not decision_text(gate["gate_id"]):
        errors.append("decision.gate_id")
    if not all(map(decision_text, gate["allowed_actions"])):
        errors.append("decision.allowed_actions")
    return errors


def validate_attention_decision(record):
    if not isinstance(record, dict):
        return ["object"]
    errors = []
    missing = DECISION_REQUIRED - record.keys()
    if missing:
        errors.append("missing=" + ",".join(sorted(missing)))
    if record.keys() - DECISION_REQUIRED - DECISION_OPTIONAL:
        errors.append("unknown")
    version = record.get("schema_version")
    if isinstance(version, bool) or version != 1:
        errors.append("schema_version")
    for key in sorted(record.keys() - {"schema_version"}):
        value = record[key]
        if key == "source_revision":
            if not decision_revision(value):
                errors.append(key)
            continue
        if not decision_text(value) or (key == "decided_at" and utc_time(value) is None):
            errors.append(key)
    return errors


def parse_decision(raw):
    try:
        record = json.loads(raw, parse_constant=reject_constant, object_pairs_hook=policy_object,
                            parse_float=Decimal)
        if r"\u" in raw:
            json.dumps(record, ensure_ascii=False, default=str).encode("utf-8")
    except (ValueError, InvalidOperation, RecursionError, MemoryError):
        return {"errors": ["json"]}
    errors = validate_attention_decision(record)
    return {"errors": errors} if errors else {"decision": record}


def make_decision(args, active):
    selectors = {key: getattr(args, key) for key in ("event_id", "dedupe_key", "task_ref", "gate_id")
                 if getattr(args, key) is not None}
    matches = [item for item in active.values() if item["outcome"] == "ACTION_REQUIRED"
               and all(item[key] == value for key, value in selectors.items())]
    if not matches:
        raise ValueError("no active ACTION_REQUIRED event matches the selectors and gate")
    if len(matches) > 1:
        raise ValueError("ambiguous target; specify a unique event or gate")
    event = matches[0]
    record = {key: event[key] for key in DECISION_FIELDS}
    if args.expected_revision is not None and args.expected_revision != str(record["source_revision"]):
        raise ValueError("revision_mismatch")
    allowed = event["decision"].get("allowed_actions")
    if allowed and args.action not in allowed:
        raise ValueError("disallowed_action; allowed actions: " + decision_display(allowed))
    stamp = args.decided_at
    if stamp is None:
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    record.update(schema_version=1, action=args.action, decided_at=stamp)
    for key in ("source", "owner"):
        if decision_text(event[key]):
            record[key] = event[key]
    for key in ("actor", "note", "channel"):
        if getattr(args, key) is not None:
            record[key] = getattr(args, key)
    identity = json.dumps(record, sort_keys=True, separators=(",", ":"))
    record["decision_id"] = args.decision_id if args.decision_id is not None else "dec-" + fingerprint(identity)
    errors = validate_attention_decision(record)
    if errors:
        raise ValueError("invalid fields: " + ", ".join(errors))
    return record


def decision_display(value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if not encoded.isprintable():
        return json.dumps(value, separators=(",", ":"))
    return encoded


def decide(args):
    report = input_report()
    active = read_triage_inputs(args.inputs, report, single_object=True, decision_mode=True,
                               on_suppressed=lambda item: None)
    try:
        if report["status"] == "invalid":
            issue = (report["invalid"] or report["errors"])[0]
            raise ValueError(f"{decision_display(issue['input'])} line={issue['line']} " + ",".join(issue["errors"]))
        record = make_decision(args, active)
        encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        encoded.encode("utf-8")  # Reject undecodable command-line bytes in any output mode.
    except ValueError as exc:
        message = single_line(str(exc))
        if args.format == "json":
            print(json.dumps(dict(status="invalid", errors=[message]), ensure_ascii=False))
        else:
            print("ATTENTION_DECISION_INVALID " + message,
                  file=sys.stderr if args.format == "jsonl" else sys.stdout)
        return 1
    if args.format == "text":
        fields = {key: decision_display(value) for key, value in record.items()}
        print(single_line("DECISION_RECORDED id={decision_id} task={task_ref} gate={gate_id} "
                          "action={action} rev={source_revision}".format(**fields)))
    else:
        print(encoded)
    return 0


def decision_issue(record, event):
    if event is None:
        return "orphaned_decisions", "unknown_dedupe_key"
    if event["outcome"] != "ACTION_REQUIRED":
        return "orphaned_decisions", "not_action_required"
    if record["task_ref"] != event["task_ref"]:
        return "rejected_decisions", "task_ref_mismatch"
    if record["gate_id"] != event["gate_id"]:
        return "rejected_decisions", "gate_mismatch"
    rev, current = record["source_revision"], event["source_revision"]
    if type(rev) is not type(current) or rev != current:
        return "stale_decisions", "revision_mismatch"
    if record["event_id"] != event["event_id"]:
        return "stale_decisions", "event_id_mismatch"
    allowed = event["decision"].get("allowed_actions")
    if allowed and record["action"] not in allowed:
        return "rejected_decisions", "disallowed_action"
    return None


def read_decisions(paths, report):
    # Validated flat records compare independently of JSON field order.
    seen = {}
    repeats = Counter()
    for raw_path in paths:
        path = os.fsencode(raw_path).decode("utf-8", errors="backslashreplace")
        for row in input_lines(raw_path, strict=True):
            result = row if "errors" in row else parse_decision(row["raw"])
            if "errors" not in result:
                record = result["decision"]
                identity = record["decision_id"]
                if identity not in seen:
                    seen[identity] = record
                    continue
                if seen[identity] == record:
                    repeats[identity] += 1
                    continue
                result = {"errors": ["decision_id_reuse"]}
            report["status"] = "invalid"
            errors = result["errors"]
            issue = dict(input=path, line=row["line"], errors=errors)
            if errors != ["read"]:
                report["invalid_decisions"].append(issue)
            if errors in (["read"], ["utf8"]):
                report["errors"].append(issue)
    report["duplicate_count"] = sum(repeats.values())
    return seen, repeats


RECONCILE_GROUPS = ("pending", "resolved", "conflicted", "risk_alerts", "stale_decisions",
                    "rejected_decisions", "orphaned_decisions", "invalid_events", "invalid_decisions", "errors")


def reconcile_inputs(args, history=None):
    inputs = input_report()
    snapshot = {}
    suppressed_count = 0

    def suppressed(item):
        nonlocal suppressed_count
        suppressed_count += 1
        # Keep the latest quiet key for orphan reasons, without retaining delivery history.
        if item["reason"] not in ("duplicate", "superseded"):
            snapshot[item["dedupe_key"]] = item

    active = read_triage_inputs(args.inputs, inputs, on_suppressed=suppressed, decision_mode=True,
                                history=history)
    snapshot.update(active)
    report = {name: [] for name in RECONCILE_GROUPS}
    report.update(status=inputs["status"], invalid_events=inputs["invalid"], errors=inputs["errors"],
                  suppressed_count=suppressed_count, filtered_out=0)
    fresh = {}
    problems = {}
    decisions, repeats = read_decisions(args.decisions, report)
    for record in decisions.values():
        key = record["dedupe_key"]
        issue = decision_issue(record, snapshot.get(key))
        if issue:
            group, reason = issue
            detail = dict(record, reason=reason)
            report[group].append(detail)
            if group != "orphaned_decisions":
                problems.setdefault(key, {}).setdefault(group, []).append(detail)
        else:
            fresh.setdefault(key, []).append(record)

    def issue_priority(record):
        key = record["dedupe_key"]
        return event_priority(snapshot[key]) if key in snapshot else (1, True, None, key)

    for group in ("stale_decisions", "rejected_decisions", "orphaned_decisions"):
        report[group].sort(key=issue_priority)
    for item in sorted(active.values(), key=event_priority):
        key = item["dedupe_key"]
        if SEVERITIES.index(item["severity"]) < SEVERITIES.index(args.min_severity):
            report["filtered_out"] += 1
        elif item["outcome"] == "RISK_ALERT":
            report["risk_alerts"].append(item)
        elif key not in fresh:
            issues = problems.get(key, {})
            report["pending"].append(dict(item, stale_decisions=issues.get("stale_decisions", []),
                                          rejected_decisions=issues.get("rejected_decisions", [])))
        else:
            records = fresh[key]
            if len({r["action"] for r in records}) > 1:
                report["conflicted"].append(dict(item, decisions=records))
                continue
            latest = max(records, key=lambda r: utc_time(r["decided_at"]))
            report["resolved"].append(dict(
                item, action=latest["action"], decided_at=latest["decided_at"],
                decision_ids=[r["decision_id"] for r in records],
                actors=list(dict.fromkeys(r["actor"] for r in records if "actor" in r)),
                duplicate_count=sum(repeats[r["decision_id"]] for r in records)))
    report["counts"] = {name: len(report[name]) for name in RECONCILE_GROUPS}
    report["counts"].update(suppressed=report["suppressed_count"], filtered_out=report["filtered_out"])
    if history is not None:
        report["decision_traces"] = decision_traces(report, decisions, repeats)
    return report, active


def collect_reconciliation(args):
    report, _ = reconcile_inputs(args)
    return report


def print_reconciliation(report, markdown):
    heading = "## " if markdown else ""

    def line(value, indent=""):
        value = single_line(value)
        print(indent + "- " + (value.translate(MARKDOWN_ESCAPES) if markdown else value))

    show = decision_display

    def describe(record):
        return (f"id={show(record['decision_id'])} action={show(record['action'])} "
                f"actor={show(record.get('actor'))} at={show(record['decided_at'])}")

    print(f"{heading}Attention reconciliation ({report['status']})")
    print("- " + " ".join(f"{key}={count}" for key, count in report["counts"].items()))
    for group in RECONCILE_GROUPS:
        if not report[group]:
            continue
        print(f"\n{heading}{group.upper()} ({len(report[group])})")
        for row in report[group]:
            if "errors" in row:
                line(f"{show(row['input'])} line={row['line']} " + ", ".join(row["errors"]))
            elif "decision_id" in row:
                line(f"{row['reason']} key={show(row['dedupe_key'])} " + describe(row))
            else:
                line(f"[{row['severity']}] task={show(row['task_ref'])} key={show(row['dedupe_key'])} "
                     f"rev={show(row['source_revision'])} {show(row['summary'])}")
                if group == "risk_alerts":
                    continue
                line(f"gate={show(row['gate_id'])} {show(row['decision']['question'])}", "  ")
                if group == "resolved":
                    line(f"action={show(row['action'])} ids={show(row['decision_ids'])} "
                         f"actors={show(row['actors'])} at={show(row['decided_at'])} "
                         f"duplicates={row['duplicate_count']}", "  ")
                elif group == "conflicted":
                    for record in row["decisions"]:
                        line(describe(record), "  ")
                else:
                    line("allowed=" + show(row["decision"]["allowed_actions"]), "  ")
                    for record in row["stale_decisions"] + row["rejected_decisions"]:
                        line(f"{record['reason']} id={show(record['decision_id'])}", "  ")


FAIL_GROUPS = {"pending": "pending", "conflict": "conflicted", "stale": "stale_decisions",
               "rejected": "rejected_decisions"}


def reconcile(args):
    report = collect_reconciliation(args)
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, default=int))
    else:
        print_reconciliation(report, args.format == "markdown")
    return int(report["status"] == "invalid" or any(
        getattr(args, "fail_on_" + flag) and report[group] for flag, group in FAIL_GROUPS.items()))


def add_explain_parser(sub):
    audit = sub.add_parser("explain", help="audit a policy or trace event routing and decisions",
                           allow_abbrev=False)
    audit.epilog = "Supply event inputs, --policy for a static audit, or both. Filters only affect display."
    add_review_options(audit, nargs="*")
    audit.add_argument("--decisions", action="append", default=[], metavar="FILE")
    audit.add_argument("--warn-expiring-hours", default="24", metavar="H",
                       help="report mutes expiring within H hours (default 24, zero disables)")
    for flag, label in (("event-id", "ID"), ("dedupe-key", "KEY"), ("task-ref", "REF")):
        audit.add_argument("--" + flag, action="append", default=[], metavar=label)
    audit.add_argument("--only-changed", action="store_true", help="show policy or decision changes only")
    audit.add_argument("--fail-on-findings", action="store_true", help="exit 1 on policy warnings")
    audit.set_defaults(min_severity="low")
    return audit


def routed_domain():
    # Enumerate the finite, correlated fields. A non-concrete decision can
    # still carry any gate_id, which read_triage_inputs retains even for risks.
    gate = dict(required=True, gate_id="gate", question="?", allowed_actions=["yes"])
    for kind in KINDS:
        for severity in SEVERITIES:
            for decision in ({}, gate):
                outcome, _ = classify(dict(kind=kind, severity=severity, decision=decision))
                if outcome != "SUPPRESS":
                    yield kind, severity, outcome


def predicate_domain(entry, domain):
    constraints = {key: entry[key] for key in ("kind", "severity", "outcome", "min_severity",
                                              "max_severity") if key in entry}
    return {(kind, severity, outcome) for kind, severity, outcome in domain
            if matches(dict(kind=kind, severity=severity, outcome=outcome, task_ref=""), constraints)}


def covers_text_fields(earlier, later):
    if any(field in earlier and earlier[field] != later.get(field)
           for field in ("source", "owner", "gate_id", "dedupe_key", "task_ref")):
        return False
    return later.get("task_ref", later.get("task_ref_prefix", "")).startswith(
        earlier.get("task_ref_prefix", ""))


def audit_policy(policy, now, hours, findings):
    quiet = policy.get("quiet_hours", {})
    clock = dict(configured=bool(quiet), active=in_quiet_hours(quiet, now),
                 timezone=quiet.get("timezone", "UTC"), local_clock=local_clock(quiet, now),
                 allow_severities=quiet.get("allow_severities", ["critical"] if quiet else []),
                 allow_kinds=quiet.get("allow_kinds", []))
    domain = list(routed_domain())
    for target in ("mute", "rule"):
        earlier = []
        for entry in policy.get(target + "s", []):
            def finding(code, message, severity="warning", **details):
                findings.append(dict(code=code, severity=severity, target_type=target,
                                     target_id=entry["id"], message=message, **details))

            until = utc_time(entry["until"]) if "until" in entry else None
            if until and until <= now:
                finding("expired_mute", "Mute expired at " + entry["until"])
            elif until and hours and (until - now) // MICROSECOND <= hours * HOUR_US:
                finding("expiring_mute", "Mute expires at " + entry["until"], "info")

            possible = predicate_domain(entry, domain)
            if "task_ref" in entry and not entry["task_ref"].startswith(entry.get("task_ref_prefix", "")):
                finding("unsatisfiable_" + target, "Task reference does not start with the required prefix")
                continue
            if not possible:
                if "severity" in entry and "min_severity" in entry and (
                        SEVERITIES.index(entry["severity"]) < SEVERITIES.index(entry["min_severity"])):
                    message = "Exact severity falls below min_severity"
                else:
                    message = "Only high or critical failures and risk alerts can produce RISK_ALERT"
                finding("unsatisfiable_rule", message)
                continue
            if until and until <= now:
                continue
            for prior, prior_domain, end in earlier:
                if end and (not until or end < until):
                    continue
                if possible <= prior_domain and covers_text_fields(prior, entry):
                    if target == "rule":
                        finding("shadowed_rule", "An earlier rule matches every eligible event",
                                shadowed_by=prior["id"])
                    else:
                        finding("redundant_mute", "An earlier mute covers the entire remaining window",
                                "info", shadowed_by=prior["id"])
                    break
            earlier.append((entry, possible, until))
    return clock


def location(item):
    return {key: item[key] for key in ("event_id", "input", "line")}


def decision_traces(report, decisions, repeats):
    traces = {}
    for group, status in (("pending", "pending"), ("resolved", "decided"), ("conflicted", "conflict"),
                          ("risk_alerts", "not_applicable")):
        for item in report[group]:
            trace = dict(status=status, records=[], issues=[])
            if group == "resolved":
                trace["decided_at"] = item["decided_at"]
            traces[item["dedupe_key"]] = trace

    reasons = {row["decision_id"]: row["reason"]
               for group in ("stale_decisions", "rejected_decisions", "orphaned_decisions")
               for row in report[group]}
    orphans = {}
    for identity, row in decisions.items():
        key = row["dedupe_key"]
        if key not in traces:
            traces[key] = dict(status="not_applicable", records=[], issues=[])
        trace = traces[key]
        record = {k: row[k] for k in DECISION_FIELDS + ("decision_id", "action", "decided_at")}
        record.update(actor=row.get("actor"), duplicate_count=repeats[identity], status="valid")
        if identity in reasons:
            reason = reasons[identity]
            orphan = trace["status"] == "not_applicable"
            record.update(reason=reason, status="orphaned" if orphan else
                          "stale" if reason == "revision_mismatch" else "rejected")
            trace["issues"].append(record)
            if orphan:
                orphans[identity] = record
        trace["records"].append(record)

    for trace in traces.values():
        valid = [r for r in trace["records"] if r["status"] == "valid"]
        trace.update(decision_ids=[r["decision_id"] for r in valid],
                     actions=list(dict.fromkeys(r["action"] for r in valid)),
                     actors=list(dict.fromkeys(r["actor"] for r in valid if r["actor"] is not None)),
                     duplicate_count=sum(r["duplicate_count"] for r in valid))
        if (trace["status"] == "pending" and trace["issues"]
                and all(r["reason"] == "revision_mismatch" for r in trace["issues"])):
            trace["status"] = "stale"
    report["orphaned_decisions"] = [orphans[r["decision_id"]] for r in report["orphaned_decisions"]]
    return traces


def route_traces(active, policy, now, override, report):
    routing = dict(suppressed=[])
    traces = {}
    apply_policy(routing, active, policy, now, override, traces)
    counts = {}
    for group in ("mutes", "rules"):
        counts[group] = {r["id"]: dict(id=r["id"], hit_count=0, shadowed_hit_count=0)
                         for r in policy.get(group, [])}
        report[group] = list(counts[group].values())
    expired = routing["expired_mutes"]
    expired_ids = {m["id"] for m in expired}
    for bucket in BUCKETS:
        for item in routing[bucket]:
            trace = traces[item["dedupe_key"]]
            trace.update(bucket="suppress" if bucket in ("muted", "suppressed") else bucket,
                         channel=item.get("channel"), reason=item["reason"],
                         skipped_expired_mutes=[m["id"] for m in expired if matches(item, m)])
            if "matched_rule" not in item:
                continue
            muted = bucket == "muted"
            group = "mutes" if muted else "rules"
            winner = item["matched_rule"]
            counts[group][winner]["hit_count"] += 1
            if muted:
                trace["matched_mute"] = dict(id=winner, reason=item["reason"])
            for entry in policy[group]:
                name = entry["id"]
                if name != winner and not (muted and name in expired_ids) and matches(item, entry):
                    counts[group][name]["shadowed_hit_count"] += 1
                    if not muted:
                        trace["other_matching_rules"].append(name)
    return traces


def event_trace(item, route, decision):
    identity = {key: item[key] for key in ("event_id", "task_ref", "dedupe_key", "source", "owner",
                                          "kind", "severity", "gate_id", "source_revision", "occurred_at",
                                          "input", "line")}
    outcome, reason = classify(item)
    if "duplicate_of" in item:
        stream = dict(state="duplicate", duplicate_of=item["duplicate_of"])
    elif "superseded_by" in item:
        stream = dict(state="superseded", superseded_by=item["superseded_by"])
    else:
        stream = dict(state="suppressed_base" if outcome == "SUPPRESS" else "active")
    trace = dict(identity=identity, base=dict(outcome=outcome, reason=reason), stream=stream)
    active = stream["state"] == "active"
    verdict = "interrupt" if active else "suppress"
    changed = False
    explanation = [{
        "concrete_decision": "A concrete decision is required",
        "meaningful_risk": "High or critical risk",
        "meaningful_failure": "High or critical failure",
        "routine_completion": "Routine completion",
        "no_concrete_user_decision": "No concrete decision was requested",
        "no_attention_needed": "No attention needed",
    }[reason]]
    if not active:
        if decision:
            trace["decision"] = decision
        if "duplicate_of" in stream:
            explanation.append("duplicate of " + stream["duplicate_of"]["event_id"])
        elif "superseded_by" in stream:
            explanation.append("superseded by " + stream["superseded_by"]["event_id"])
    else:
        if route:
            trace["policy"] = route
            verdict = route["bucket"]
            match = route["matched_mute"] or route["matched_rule"]
            changed = bool(match or verdict != "interrupt")
            if match:
                explanation.append(("mute " if route["matched_mute"] else "rule ") + match["id"])
            if route["quiet_hours"]["applied"]:
                explanation.append("deferred during quiet hours")
            elif route["interrupt_budget"]["overflow_deferred"]:
                explanation.append("deferred because the interrupt limit was reached")
            elif match:
                explanation.append({"interrupt": "interrupt now", "defer": "defer", "suppress": "suppress"}[verdict])
        if decision:
            trace["decision"] = decision
            if decision["status"] != "not_applicable":
                verdict = decision["status"]
                explanation.append({"decided": "decision recorded", "pending": "awaiting decision",
                                    "conflict": "decisions disagree", "stale": "decision is out of date"}[verdict])
    trace["final"] = dict(verdict=verdict, changed_by_policy=changed,
                          explanation=single_line(", ".join(explanation)))
    return trace


def collect_explanation(args, policy, now, hours, filters):
    report = dict(status="ok", now=now.isoformat(), findings=[], events=[], orphaned_decisions=[],
                  duplicate_count=0, invalid=[], invalid_decisions=[], errors=[])
    if args.policy:
        report["policy"] = policy.get("policy_name", "default")
        report["quiet_hours"] = audit_policy(policy, now, hours, report["findings"])
    if not args.inputs:
        return report

    def selected(row):
        return all(not values or row[key] in values for key, values in filters.items())

    history = []
    decisions = {}
    latest = {}
    if args.decisions:
        inputs, active = reconcile_inputs(args, history)
        decisions = inputs["decision_traces"]
        latest = {item["dedupe_key"]: item for item in history if "duplicate_of" not in item}
        report["duplicate_count"] = inputs["duplicate_count"]
        report["orphaned_decisions"] = [r for r in inputs["orphaned_decisions"] if selected(r)]
        report.update(invalid=inputs["invalid_events"], invalid_decisions=inputs["invalid_decisions"])
    else:
        inputs = input_report()
        active = read_triage_inputs(args.inputs, inputs, history=history, line_limit=DECISION_EVENT_LIMIT)
        report["invalid"] = inputs["invalid"]
    report.update(status=inputs["status"], errors=inputs["errors"])
    routes = route_traces(active, policy, now, args.max_interrupts, report)
    for item in history:
        if not selected(item):
            continue
        key = item["dedupe_key"]
        decision = decisions.get(key) if latest.get(key) is item else None
        trace = event_trace(item, routes.get(key), decision)
        if args.only_changed and not (trace["final"]["changed_by_policy"] or
                                      trace["final"]["verdict"] in ("decided", "conflict", "stale", "expired")):
            continue
        report["events"].append(trace)
    return report


def print_explanation(report, markdown):
    def line(label, fields):
        parts = []
        for name, value in fields.items():
            if value is None or value == []:
                continue
            if isinstance(value, str):
                value = single_line(value)
            rendered = decision_display(int(value) if isinstance(value, Decimal) else value)
            parts.append(name + "=" + (rendered.translate(MARKDOWN_ESCAPES) if markdown else rendered))
        print("- " + label + " " + " ".join(parts))

    heading = "## " if markdown else ""
    print(f"{heading}Attention explanation ({report['status']}) at {report['now']}")
    if "policy" in report:
        line("Policy", dict(name=report["policy"]))
        line("Quiet hours", report["quiet_hours"])
    for group in ("findings", "mutes", "rules", "orphaned_decisions", "invalid", "invalid_decisions", "errors"):
        for row in report.get(group, []):
            line(group, row)
    for event in report["events"]:
        print()
        for step, fields in event.items():
            line(step, fields)


def explain(args, parser):
    filters = {key: set(getattr(args, key)) for key in ("event_id", "dedupe_key", "task_ref")}
    if not args.inputs:
        if not args.policy:
            parser.error("provide event inputs or --policy")
        if any(filters.values()) or args.only_changed or args.decisions:
            parser.error("event filters and --decisions require event inputs")
    if len(set(args.format)) > 1:
        parser.error("conflicting --format values")
    validate_stdin(args, parser)
    output, now = report_options(args, parser)
    if not re.fullmatch(r"[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", args.warn_expiring_hours):
        parser.error("--warn-expiring-hours requires a non-negative decimal number")
    try:
        hours = Decimal(args.warn_expiring_hours)
    except InvalidOperation:
        parser.error("--warn-expiring-hours requires a number")
    if not hours.is_finite() or hours < 0 or not math.isfinite(float(hours)):
        parser.error("--warn-expiring-hours must be non-negative and finite")
    # Compare exactly at the inclusive boundary. Windows that underflow a float
    # are below timestamp precision and need no expansion of tiny exponents.
    hours = Fraction(hours) if float(hours) > 0 else 0
    report = collect_explanation(args, load_policy(args.policy, parser), now, hours, filters)
    if output == "json":
        print(json.dumps(report, ensure_ascii=False, default=int))
    else:
        print_explanation(report, output == "markdown")
    return int(report["status"] == "invalid" or
               (args.fail_on_findings and any(f["severity"] == "warning" for f in report["findings"])))


class StoreOnce(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f"repeated option {option_string}")
        setattr(namespace, self.dest, self.const if self.nargs == 0 else values)


def add_decision_parsers(sub):
    emit = sub.add_parser("decide", help="emit one human decision to stdout", allow_abbrev=False)
    compare = sub.add_parser("reconcile", help="compare decisions with active events", allow_abbrev=False)
    for command, extra in ((emit, "jsonl"), (compare, "markdown")):
        command.add_argument("inputs", nargs="+", metavar="EVENTS", help="event paths or - for stdin")
        output = command.add_mutually_exclusive_group()
        output.add_argument("--format", choices=("text", "json", extra), action=StoreOnce)
        output.add_argument("--json", dest="format", action=StoreOnce, nargs=0, const="json")
    for flag in ("event-id", "dedupe-key", "task-ref", "gate-id", "expected-revision",
                 "actor", "note", "channel", "decided-at", "decision-id"):
        emit.add_argument("--" + flag, action=StoreOnce)
    emit.add_argument("--action", required=True, action=StoreOnce)
    compare.add_argument("--decisions", action="append", required=True, metavar="FILE")
    compare.add_argument("--min-severity", choices=SEVERITIES, action=StoreOnce)
    for flag in FAIL_GROUPS:
        compare.add_argument("--fail-on-" + flag, action="store_true")


class PlainFormatter(argparse.HelpFormatter):
    # Python 3.14 constructs formatters before applying the parser's color setting.
    def _set_color(self, color):
        super()._set_color(False)


class InboxParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        if sys.version_info >= (3, 14):
            kwargs.update(color=False, formatter_class=PlainFormatter)
        super().__init__(*args, **kwargs)

    def error(self, message):
        if sys.argv[1:2] in (["diff"], ["triage"], ["stats"], ["explain"]):
            self.exit(1, sys.argv[1] + ": " + single_line(message) + "\n")
        super().error(message)


def add_diff_parser(sub):
    compare = sub.add_parser("diff", help="compare two JSONL snapshots and show waiting times")
    compare.add_argument("before", help="JSONL path or - for stdin")
    compare.add_argument("after", help="JSONL path or - for stdin")
    compare.add_argument("--now", metavar="ISO", help="reference time (default: current UTC)")
    compare.add_argument("--sla-hours", default="24", metavar="H")
    compare.add_argument("--sla-hours-by-severity", action="append", default=[],
                         metavar="critical=H,high=H,medium=H,low=H")
    compare.add_argument("--format", action="append", default=[], choices=("text", "markdown", "json"))
    compare.add_argument("--json", action="store_true", help="alias for --format json")
    compare.add_argument("--fail-on-overdue", action="store_true")
    compare.add_argument("--fail-on-new", action="store_true")
    return compare


def main():
    parser = InboxParser(description="Reference Attention Inbox policy CLI")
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
    # Keep the original top-level usage in errors from existing commands.
    if len(sys.argv) < 2 or sys.argv[1] not in sub.choices:
        compare = add_diff_parser(sub)
        if sys.argv[1:2] != ["diff"]:
            review = add_triage_parser(sub)
            if sys.argv[1:2] != ["triage"]:
                analyze = add_stats_parser(sub)
                if sys.argv[1:2] != ["stats"]:
                    add_decision_parsers(sub)
                    if sys.argv[1:2] not in (["decide"], ["reconcile"]):
                        audit = add_explain_parser(sub)
    argv = sys.argv[1:]
    if argv[:1] == ["stats"]:
        # argparse otherwise treats a negative HH:MM offset as another option.
        for index, arg in enumerate(argv):
            if arg == "--":
                break
            if arg == "--tz" and index + 1 < len(argv) and ZONE.fullmatch(argv[index + 1]):
                argv[index:index + 2] = ["--tz=" + argv[index + 1]]
    args = parser.parse_args(argv)

    if args.command == "explain":
        return explain(args, audit)

    if args.command in ("decide", "reconcile"):
        args.format = args.format or "text"
        if args.command == "reconcile":
            args.min_severity = args.min_severity or "low"
        paths = args.inputs + getattr(args, "decisions", [])
        if sum(path in STDIN_PATHS for path in paths) > 1:
            parser.error("only one input may read stdin")
        if args.command == "decide":
            if all(getattr(args, key) is None for key in ("event_id", "dedupe_key", "task_ref")):
                parser.error("decide requires --event-id, --dedupe-key or --task-ref")
            return decide(args)
        return reconcile(args)

    if args.command == "stats":
        return stats(args, analyze)

    if args.command == "triage":
        return triage(args, review)

    if args.command == "diff":
        return diff(args, compare)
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
