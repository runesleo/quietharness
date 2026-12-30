#!/usr/bin/env python3
from __future__ import annotations
import argparse, hashlib, json, math, os, re, stat, sys
from datetime import datetime, timezone
from pathlib import Path

STATUS_ORDER = ("active", "waiting", "monitoring", "parked", "archived")
VALID_STATUSES = set(STATUS_ORDER)

class InputError(Exception):
    """A user-facing input label and reason."""


def read_json_bytes(path, label):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise InputError(label + "not_a_file")
    if info.st_size > 16 * 1024 * 1024:
        raise InputError(label + "too_large")
    return path.read_bytes()


def read_json(path, label, *, require_object=True):
    try:
        value = json.loads(read_json_bytes(Path(path), label).decode("utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        raise InputError(label + "not_found") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(label + f"unreadable_json:{type(exc).__name__}") from None
    if require_object and not isinstance(value, dict):
        raise InputError(label + "not_an_object")
    return value


def emit(args, code, messages, **details):
    if args.json:
        print(json.dumps(dict(command=args.cmd, ok=code == 0, exit_code=code,
                              messages=messages, **details), allow_nan=False))
    else:
        encoding = sys.stdout.encoding or "utf-8"
        for message in messages:
            print(message.encode(encoding, "backslashreplace").decode(encoding))
        if details.get("scope") == "declarations_only":
            print("OPC_VERIFY_SCOPE declarations_only", file=sys.stderr)
    return code


def reject(args, errors):
    if args.cmd == "review":
        errors = [review_line(error) for error in errors]
    suffix = "ERROR" if args.cmd in ("lint", "status", "brief", "review") else "REJECT"
    prefix = f"OPC_{args.cmd.upper()}_{suffix}"
    return emit(args, 1, [f"{prefix} {error}" for error in errors])


def lint_task(task):
    errors=[]
    for k in ("schema_version","id","status","owner","primary_worker","next_action","updated_at","artifacts"):
        if k not in task: errors.append(f"missing:{k}")
    if not isinstance(task.get("status"), str) or task.get("status") not in VALID_STATUSES: errors.append("invalid:status")
    if task.get("claimed_by") and not task.get("claimed_at"): errors.append("claim_without_time")
    if task.get("status") == "archived" and task.get("claimed_by"): errors.append("archived_but_claimed")
    return errors

def cmd_lint(args):
    errors = []
    files = []
    def scan_error(exc):
        errors.append(f"{exc.filename}:unreadable_directory")

    for raw in args.files:
        path = Path(raw)
        try:
            if path.is_dir():
                root_is_tasks = Path(os.path.abspath(path)).name == "tasks"
                matches = []
                for base, dirs, names in os.walk(path, onerror=scan_error):
                    dirs.sort()
                    # Include directories ending in .json so read_json rejects them.
                    matches.extend(Path(base) / name for name in dirs + names if name.endswith(".json"))
                for p in sorted(matches):
                    in_tasks = root_is_tasks or "tasks" in p.relative_to(path).parent.parts
                    files.append((p, False, in_tasks))
            else:
                files.append((path, True, False))
        except OSError as exc:
            errors.append(f"{raw}:unreadable_json:{type(exc).__name__}")
    for path, explicit, in_tasks in files:
        try:
            obj = read_json(path, f"{path}:", require_object=explicit or in_tasks)
        except InputError as exc:
            errors.append(str(exc))
            continue
        if in_tasks or (isinstance(obj, dict) and "status" in obj and "id" in obj):
            errors.extend(f"{path}:{e}" for e in lint_task(obj))
    if errors:
        return reject(args, errors)
    return emit(args, 0, [f"OPC_LINT_OK files={len(files)}"])


def company_tasks(raw):
    company = Path(raw)
    directory = company / "tasks"
    try:
        if not company.is_dir():
            raise InputError(f"{raw}:company_not_found")
        if not directory.is_dir():
            raise InputError(f"{raw}:tasks_dir_not_found")
        paths = sorted(p for p in directory.iterdir() if p.name.endswith(".json"))
    except OSError as exc:
        raise InputError(f"{directory}:unreadable_json:{type(exc).__name__}") from None
    return company, paths


def cmd_status(args):
    company, paths = company_tasks(args.company)
    tasks = []
    owners = set()
    owner_type = None
    for path in paths:
        task = read_json(path, f"{path}:")
        if not isinstance(task.get("id"), str):
            raise InputError(f"{path}:missing_id")
        if task.get("status") == "active":
            owner = task.get("owner")
            # JSON numbers and booleans sort together. Null can only coexist with null.
            kind = int if isinstance(owner, (int, float)) else type(owner)
            if (isinstance(owner, (dict, list))
                    or (isinstance(owner, float) and not math.isfinite(owner))
                    or (owner_type is not None and owner_type != kind)):
                raise InputError(f"{path}:invalid_owner")
            owner_type = kind
            owners.add(owner)
        tasks.append(task)
    active = [t for t in tasks if t.get("status") == "active"]
    out = {
        "task_count": len(tasks),
        "active_tasks": [t["id"] for t in active],
        "active_owners": sorted(owners),
        "pending_ack_tasks": [t["id"] for t in tasks if t.get("downstream_requires_ack")],
        "work_continuing": bool(active),
    }
    try:
        lines = json.dumps(out, indent=2, allow_nan=False).splitlines()
    except ValueError:
        raise InputError(f"{company}:invalid_status_value") from None
    return emit(args, 0, lines, status=out)


def utc_timestamp(value):
    if not isinstance(value, str):
        return None
    # Python 3.9 requires three or six fractional digits and a numeric UTC offset.
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    match = re.fullmatch(r"(\d{4}-\d\d-\d\d[Tt ]\d\d(?::\d\d(?::\d\d)?)?)"
                         r"(?:[.,](\d+))?(?:([+-]\d\d)(?::?([0-5]\d))?)?", value)
    if not match:
        return None
    value, fraction, hours, minutes = match.groups()
    if fraction:
        if value.count(":") != 2:
            return None
        value += "." + fraction[:6].ljust(6, "0")
    if hours:
        value += hours + ":" + (minutes or "00")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def brief_metadata(company):
    organization_id = Path(os.path.abspath(company)).name
    roles = {}
    try:
        path = company / "organization.json"
        if path.exists():
            value = read_json(path, f"{path}:").get("organization_id")
            if isinstance(value, str):
                organization_id = value
        path = company / "roles.json"
        if path.exists():
            entries = read_json(path, f"{path}:", require_object=False)
            if not isinstance(entries, list):
                raise InputError(f"{path}:not_a_list")
            for role in entries:
                if not isinstance(role, dict) or not isinstance(role.get("role_id"), str):
                    raise InputError(f"{path}:invalid_role")
                roles[role["role_id"]] = role
    except OSError as exc:
        raise InputError(f"{path}:unreadable_json:{type(exc).__name__}") from None
    return organization_id, roles


def validate_brief_task(task, path):
    if not isinstance(task.get("id"), str) or not task["id"].strip():
        raise InputError(f"{path}:missing_id")
    if not isinstance(task.get("status"), str) or task["status"] not in VALID_STATUSES:
        raise InputError(f"{path}:invalid_status")
    if not isinstance(task.get("owner"), str):
        raise InputError(f"{path}:invalid_owner")
    for key, expected in (("decision_gate", dict), ("downstream_requires_ack", bool),
                          ("primary_worker", str), ("claimed_by", str),
                          ("title", str), ("next_action", str)):
        if task.get(key) is not None and not isinstance(task[key], expected):
            raise InputError(f"{path}:invalid_{key}")
    gates = task.get("hard_gates_pending")
    if gates is not None and (not isinstance(gates, list) or any(
            not isinstance(gate, str) or not gate.strip() for gate in gates)):
        raise InputError(f"{path}:invalid_hard_gates_pending")


def brief_task(task, now, stale_hours):
    status = task["status"]
    updated_at = task.get("updated_at")
    updated = utc_timestamp(updated_at)
    age = (now - updated).total_seconds() / 3600 if updated else None
    decision = bool(task.get("decision_gate"))
    gates = task.get("hard_gates_pending") or []
    ack = bool(task.get("downstream_requires_ack"))
    claimant = task.get("claimed_by")
    reasons = []
    if status != "archived":
        if decision:
            reasons.append("decision_gate")
        if gates:
            reasons.append("hard_gates_pending")
        if ack:
            reasons.append("pending_ack")
        if status == "active" and not (claimant and claimant.strip()):
            reasons.append("unclaimed_active")
        if status in ("active", "waiting"):
            if age is None:
                reasons.append("invalid_updated_at")
            elif age > stale_hours:
                reasons.append("stale")
    worker = task.get("primary_worker")
    return dict(id=task["id"], title=task.get("title"), status=status, owner=task["owner"],
                primary_worker=worker if worker and worker.strip() else None, claimed_by=claimant,
                next_action=task.get("next_action"), updated_at=updated_at if isinstance(updated_at, str) else None,
                age_hours=round(age, 1) if age is not None else None, attention_reasons=reasons,
                hard_gates_pending=gates, downstream_requires_ack=ack, has_decision_gate=decision)


def validated_tasks(paths):
    seen_ids = set()
    for path in paths:
        task = read_json(path, f"{path}:")
        validate_brief_task(task, path)
        if task["id"] in seen_ids:
            raise InputError(f"{path}:duplicate_id")
        seen_ids.add(task["id"])
        yield task


def build_brief(args):
    if not math.isfinite(args.stale_hours) or args.stale_hours < 0:
        raise InputError("invalid_stale_hours")
    now = datetime.now(timezone.utc) if args.now is None else utc_timestamp(args.now)
    if now is None:
        raise InputError("invalid_now")
    statuses = None
    if args.status is not None:
        statuses = [s.strip() for s in args.status.split(",")]
        if any(s not in VALID_STATUSES for s in statuses):
            raise InputError("invalid_status")

    company, paths = company_tasks(args.company)
    organization_id, roles = brief_metadata(company)
    tasks = []
    company_work_continuing = False
    for task in validated_tasks(paths):
        if task["status"] == "active":
            company_work_continuing = True
        if statuses and task["status"] not in statuses:
            continue
        if args.owner is not None and task["owner"] != args.owner:
            continue
        tasks.append(brief_task(task, now, args.stale_hours))

    tasks.sort(key=lambda t: (STATUS_ORDER.index(t["status"]), t["id"]))
    counts = dict.fromkeys(STATUS_ORDER, 0)
    owners, workers, attention = {}, {}, []
    for task in tasks:
        status, owner = task["status"], task["owner"]
        counts[status] += 1
        if owner not in owners:
            name = roles.get(owner, {}).get("name")
            owners[owner] = dict(owner=owner, role_name=name if isinstance(name, str) else None,
                                 total=0, attention=0, active_task_ids=[], **dict.fromkeys(STATUS_ORDER, 0))
        workload = owners[owner]
        workload["total"] += 1
        workload[status] += 1
        if status == "active":
            workload["active_task_ids"].append(task["id"])
        worker = task["primary_worker"] or "unassigned"
        if worker not in workers:
            workers[worker] = dict(worker=worker, total=0, active=0, waiting=0, task_ids=[])
        workers[worker]["total"] += 1
        workers[worker]["task_ids"].append(task["id"])
        if status in ("active", "waiting"):
            workers[worker][status] += 1
        reasons = task["attention_reasons"]
        if reasons:
            workload["attention"] += 1
            attention.append(dict(id=task["id"], status=status, owner=owner, reasons=reasons,
                                  next_action=task["next_action"]))

    # Stable sort preserves status priority and ID order for equal reason counts.
    attention.sort(key=lambda item: -len(item["reasons"]))
    def count_reason(reason):
        return sum(reason in item["reasons"] for item in attention)

    show_archived = args.include_archived or "archived" in (statuses or [])
    return dict(organization_id=organization_id, as_of=now.isoformat().replace("+00:00", "Z"),
                stale_hours=args.stale_hours, filters=dict(status=statuses, owner=args.owner,
                                                          include_archived=args.include_archived),
                total_task_count=len(paths), task_count=len(tasks), status_counts=counts,
                company_work_continuing=company_work_continuing,
                work_continuing=counts["active"] > 0, attention_count=len(attention),
                pending_ack_count=count_reason("pending_ack"),
                gated_count=sum(bool({"decision_gate", "hard_gates_pending"}.intersection(item["reasons"]))
                                for item in attention),
                unclaimed_active_count=count_reason("unclaimed_active"), stale_count=count_reason("stale"),
                attention=attention, owners=[owners[k] for k in sorted(owners)],
                workers=[workers[k] for k in sorted(workers)],
                tasks=[t for t in tasks if show_archived or t["status"] != "archived"])


def render_brief(brief, markdown):
    def single_line(value):
        return " ".join(value.split())

    title = "# " if markdown else ""
    heading = "## " if markdown else ""
    bullet = "- " if markdown else "  "
    continuing = "yes" if brief["work_continuing"] else "no"
    filters = brief["filters"]
    filtered = filters["status"] is not None or filters["owner"] is not None
    scope = " (filtered)" if filtered else ""
    count = str(brief["task_count"])
    if filtered:
        count += f"/{brief['total_task_count']} (filtered)"
    lines = [
        f"{title}OPC Brief: {single_line(brief['organization_id'])}",
        f"As of {brief['as_of']} | Work continuing{scope}: {continuing} | Tasks: {count} "
        f"| Attention: {brief['attention_count']}",
        "", heading + "Summary",
        ", ".join(f"{key}: {value}" for key, value in brief["status_counts"].items()),
        f"Pending ACKs: {brief['pending_ack_count']}, gated: {brief['gated_count']}, "
        f"unclaimed active: {brief['unclaimed_active_count']}, stale: {brief['stale_count']}",
    ]

    def section(name, rows):
        lines.extend(["", heading + name])
        if not rows:
            lines.append("None.")
        for row in rows:
            lines.append(bullet + single_line(row))

    rows = []
    for item in brief["attention"]:
        reasons = ", ".join(item["reasons"])
        rows.append(f"{item['id']} ({item['status']}, {item['owner']}) | {reasons} "
                    f"| Next: {item['next_action'] or 'unspecified'}")
    section("Needs Attention", rows)
    rows = []
    for owner in brief["owners"]:
        role = f" ({owner['role_name']})" if owner["role_name"] else ""
        rows.append(f"{owner['owner']}{role} | {owner['total']} total, {owner['active']} active, "
                    f"{owner['waiting']} waiting | Attention: {owner['attention']}")
    section("Owner Workload", rows)
    section("Worker Workload", [
        f"{w['worker']} | {w['total']} total, {w['active']} active, {w['waiting']} waiting"
        for w in brief["workers"]])
    rows = []
    for task in brief["tasks"]:
        age = f"{task['age_hours']}h" if task["age_hours"] is not None else "unknown"
        label = f" — {task['title']}" if task["title"] else ""
        rows.append(f"{task['status']} | {task['id']}{label} | Owner: {task['owner']} "
                    f"| Worker: {task['primary_worker'] or 'unassigned'} | Age: {age} "
                    f"| Next: {task['next_action'] or 'unspecified'}")
    section("Tasks", rows)
    return lines


def cmd_brief(args):
    brief = build_brief(args)
    messages = render_brief(brief, args.format == "markdown")
    code = 1 if args.fail_on_attention and brief["attention_count"] else 0
    return emit(args, code, messages, brief=brief)


def requires_handoff(args, task, receipt):
    return bool(task.get("downstream_requires_ack") or args.handoff is not None or receipt.get("downstream_ack") is not None)


def strict_proof_errors(args, task, receipt):
    """Check local artifact bytes and handoff linkage; does not attest external owner state."""
    errors=[]
    if receipt.get("outcome") != "completed": errors.append("strict_proof_requires_completed")
    if task.get("status") != "archived": errors.append("strict_task_not_archived")
    if any(not isinstance(value, str) or not value.strip()
           for value in (task.get("id"), task.get("owner"), task.get("primary_worker"),
                         receipt.get("task_id"), receipt.get("worker"))):
        errors.append("strict_identity_missing")
    if receipt.get("worker") != task.get("primary_worker"): errors.append("worker_mismatch")
    names=receipt.get("artifacts")
    if not isinstance(names, list) or not names or any(not isinstance(n, str) or not n for n in names):
        return errors + ["invalid_artifact_list"]
    declared = task.get("artifacts")
    if (not isinstance(declared, list) or any(not isinstance(n, str) for n in declared)
            or len(names) != len(set(names)) or set(names) != set(declared)):
        errors.append("artifact_list_mismatch")
    if not args.artifact_root or not args.manifest:
        return errors + ["strict_artifact_proof_missing"]
    try:
        root = Path(args.artifact_root).resolve(strict=True)
    except (OSError, RuntimeError):
        return errors + ["artifact_root_unreadable"]
    try:
        manifest_bytes = read_json_bytes(Path(args.manifest), "manifest_")
        manifest=json.loads(manifest_bytes.decode("utf-8"))
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest()
    except (InputError, OSError, ValueError, RecursionError):
        return errors + ["manifest_unreadable"]
    if not isinstance(manifest, dict) or set(manifest) != set(names):
        return errors + ["manifest_entries_mismatch"]
    for name in names:
        display = "".join(c if c.isprintable() else repr(c)[1:-1] for c in name)
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or re.search(r"[\x00\ud800-\udfff]", name):
            errors.append("artifact_path_unsafe:" + display)
            continue
        try:
            path = (root / relative).resolve()
            if path == root or root not in path.parents:
                errors.append("artifact_path_unsafe:" + display)
                continue
            if not stat.S_ISREG(path.stat().st_mode):
                errors.append("artifact_missing:" + display)
                continue
            expected = manifest.get(name)
            if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
                errors.append("artifact_digest_invalid:" + display)
                continue
            digest = hashlib.sha256()
            with path.open("rb") as artifact:
                while chunk := artifact.read(1024 * 1024):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                errors.append("artifact_digest_mismatch:" + display)
        except (FileNotFoundError, NotADirectoryError):
            errors.append("artifact_missing:" + display)
        except (OSError, ValueError, RuntimeError):
            errors.append("artifact_unreadable:" + display)
    if requires_handoff(args, task, receipt):
        ack=receipt.get("downstream_ack")
        if not isinstance(ack, dict):
            errors.append("missing_semantic_ack")
        if not args.handoff:
            errors.append("handoff_proof_missing")
        else:
            try:
                handoff_bytes = read_json_bytes(Path(args.handoff), "handoff_")
                handoff=json.loads(handoff_bytes.decode("utf-8"))
                handoff_sha256=hashlib.sha256(handoff_bytes).hexdigest()
            except (InputError, OSError, ValueError, RecursionError):
                return errors + ["handoff_unreadable", "invalid_handoff_object"]
            if not isinstance(handoff, dict):
                errors.append("invalid_handoff_object")
            elif any(not isinstance(handoff.get(k), str) or not handoff[k].strip()
                     for k in ("handoff_id", "task_id", "from", "to", "body", "created_at")) or handoff.get("schema_version") != 1:
                errors.append("invalid_handoff_identity")
            if isinstance(ack, dict) and isinstance(handoff, dict):
                if any(not isinstance(ack.get(k), str) or not ack[k].strip()
                       for k in ("task_id", "handoff_id", "by")):
                    errors.append("invalid_ack_identity")
                if ack.get("status") != "ADOPTED":
                    errors.append("semantic_ack_not_adopted")
                if ack.get("task_id") != task.get("id") or handoff.get("task_id") != task.get("id"):
                    errors.append("semantic_ack_task_mismatch")
                if ack.get("handoff_id") != handoff.get("handoff_id"):
                    errors.append("semantic_ack_handoff_mismatch")
                if ack.get("by") != handoff.get("to"):
                    errors.append("semantic_ack_consumer_mismatch")
                if ack.get("artifact_manifest_sha256") != manifest_sha256:
                    errors.append("semantic_ack_manifest_mismatch")
                if ack.get("handoff_sha256") != handoff_sha256:
                    errors.append("semantic_ack_handoff_digest_mismatch")
    return errors


def declaration_errors(task, receipt):
    errors = []
    if receipt.get("task_id") != task.get("id"): errors.append("task_id_mismatch")
    if receipt.get("outcome") == "completed":
        if not receipt.get("artifacts"): errors.append("missing_artifact")
        if not receipt.get("validation"): errors.append("missing_validation")
        if receipt.get("owner_writeback") is not True: errors.append("missing_owner_writeback")
        if task.get("downstream_requires_ack"):
            ack=receipt.get("downstream_ack")
            if not isinstance(ack, dict) or ack.get("status") not in ("ADOPTED","REJECTED","DEFERRED","DUPLICATE"): errors.append("missing_semantic_ack")
    return errors


def cmd_verify(args):
    task = read_json(args.task, "task_")
    receipt = read_json(args.receipt, "receipt_")
    errors = declaration_errors(task, receipt)
    if args.strict_proof:
        errors.extend(strict_proof_errors(args,task,receipt))
    if errors:
        return reject(args, errors)
    if args.strict_proof:
        scope = "local_artifacts_and_ack" if requires_handoff(args,task,receipt) else "local_artifacts_only"
        return emit(args, 0, ["OPC_VERIFY_PASS scope=" + scope], scope=scope)
    return emit(args, 0, ["OPC_VERIFY_PASS"], scope="declarations_only")


def review_timestamp(value):
    # The shared parser truncates excess precision for brief.
    if isinstance(value, str) and re.search(r"[.,]\d{7}", value):
        return None
    return utc_timestamp(value)


def review_bound(value, name):
    if value is None:
        return None
    if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        value += "T23:59:59.999999Z" if name == "until" else "T00:00:00Z"
    parsed = review_timestamp(value)
    if parsed is None:
        raise InputError(f"invalid_{name}")
    return parsed


def receipt_paths(company, override, issues):
    directory = company / "receipts" if override is None else Path(override)
    try:
        if directory.is_symlink():
            if override is not None:
                raise InputError(f"{directory}:skipped_symlink_dir")
            issues.append(dict(file=directory.name, reason="skipped_symlink_dir"))
            return []
        return sorted(path for path in directory.iterdir() if path.name.endswith(".json"))
    except FileNotFoundError:
        if override is None:
            return []
        raise InputError(f"{directory}:receipts_dir_not_found") from None
    except NotADirectoryError:
        raise InputError(f"{directory}:not_a_directory") from None
    except OSError as exc:
        raise InputError(f"{directory}:unreadable_directory:{type(exc).__name__}") from None


def nonblank_string(value):
    return value if isinstance(value, str) and value.strip() else None


def build_review(args):
    since = review_bound(args.since, "since")
    until = review_bound(args.until, "until")
    if since and until and since > until:
        raise InputError("since_after_until")
    company, paths = company_tasks(args.company)
    tasks = {task["id"]: task for task in validated_tasks(paths)}
    outcomes = dict.fromkeys(("completed", "blocked", "negative_result", "partial"), 0)
    receipt_count = 0
    delivered, issues = [], []
    workers, groups = {}, {}
    completed = set()

    for path in receipt_paths(company, args.receipts, issues):
        try:
            if path.is_symlink():
                issues.append(dict(file=path.name, reason="skipped_symlink"))
                continue
            receipt = read_json(path, "")
        except InputError as exc:
            issues.append(dict(file=path.name, reason=str(exc)))
            continue
        except OSError as exc:
            issues.append(dict(file=path.name, reason=f"unreadable_json:{type(exc).__name__}"))
            continue

        task_id = nonblank_string(receipt.get("task_id"))
        receipt_id = nonblank_string(receipt.get("receipt_id"))
        source = dict(file=path.name, task_id=task_id, receipt_id=receipt_id)
        task = tasks.get(task_id)
        outcome = receipt.get("outcome")
        created = review_timestamp(receipt.get("created_at"))
        in_window = created is not None and (not since or created >= since) and (not until or created <= until)
        visible = in_window or created is None

        # Archive coverage and ID collisions depend on the entire receipt history.
        errors = []
        if task and outcome == "completed":
            errors = declaration_errors(task, receipt)
            if not errors:
                completed.add(task_id)
        if receipt_id:
            groups.setdefault(receipt_id, []).append((source, visible))
        if not visible:
            continue

        if created is None:
            issues.append(dict(source, reason="invalid_created_at"))
        else:
            receipt_count += 1
        if not task_id:
            issues.append(dict(source, reason="missing_task_id"))
        elif not task:
            issues.append(dict(source, reason="orphan_receipt"))
        if not receipt_id:
            issues.append(dict(source, reason="missing_receipt_id"))
        if not isinstance(outcome, str) or outcome not in outcomes:
            issues.append(dict(source, reason="invalid_outcome"))
        elif in_window:
            outcomes[outcome] += 1
        if errors:
            issues.append(dict(source, reason="false_completion", reasons=errors))
        elif in_window and task and outcome == "completed":
            worker = nonblank_string(receipt.get("worker"))
            if worker is None:
                issues.append(dict(source, reason="invalid_worker"))
                continue
            delivered.append(dict(source, title=task.get("title") or "", worker=worker,
                                  created_at=receipt["created_at"]))
            workers[worker] = workers.get(worker, 0) + 1

    for group in groups.values():
        if len(group) < 2:
            continue
        for index, (source, visible) in enumerate(group):
            if visible:
                other = group[1 if index == 0 else 0][0]
                issues.append(dict(source, reason="duplicate_receipt_id", first_file=other["file"]))

    archived = [dict(task_id=key, title=task.get("title") or "")
                for key, task in tasks.items() if task["status"] == "archived" and key not in completed]
    return dict(since=since.isoformat() if since else None, until=until.isoformat() if until else None,
                task_count=len(tasks), receipt_count=receipt_count, outcome_counts=outcomes,
                delivered_count=len(delivered), delivered=delivered, worker_counts=workers,
                issue_count=len(issues), issues=issues, archived_without_receipt_count=len(archived),
                archived_without_receipt=archived)


def review_line(value):
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def render_review(review, markdown):
    def field(value):
        value = review_line(str(value))
        if markdown:
            return re.sub(r"([\\`*_\[\]<>|~]|^[#-])", r"\\\1", value)
        return value

    heading = "## " if markdown else ""
    bullet = "- " if markdown else "  "
    lines = [("# " if markdown else "") + "OPC Delivery Review",
             f"Period (UTC): {review['since'] or 'start'} through {review['until'] or 'end'}",
             f"Tasks: {review['task_count']} | Receipts in window: {review['receipt_count']}",
             ", ".join(f"{key}: {count}" for key, count in review["outcome_counts"].items())]

    def section(name, rows):
        lines.extend(["", heading + name])
        lines.extend(bullet + review_line(row) for row in rows or ["(none)"])

    section(f"Delivered ({review['delivered_count']})", [
        " | ".join(field(d[key]) for key in ("task_id", "title", "worker", "created_at"))
        for d in review["delivered"]])
    rows = []
    for issue in review["issues"]:
        fields = [field(issue["file"]), issue["reason"]]
        for key in ("task_id", "receipt_id", "first_file"):
            if issue.get(key):
                fields.append(f"{key}={field(issue[key])}")
        rows.append(" | ".join(fields + issue.get("reasons", [])))
    section(f"Issues ({review['issue_count']})", rows)
    section(f"Archived without receipt ({review['archived_without_receipt_count']})", [
        f"{field(t['task_id'])} | {field(t['title'])}" for t in review["archived_without_receipt"]])
    section("Deliveries by worker", [f"{field(worker)}: {count}" for worker, count in review["worker_counts"].items()])
    return lines


def cmd_review(args):
    review = build_review(args)
    messages = render_review(review, args.format == "markdown")
    code = 1 if args.fail_on_issues and review["issues"] else 0
    return emit(args, code, messages, review=review)


def cmd_failover(args):
    before = read_json(args.before, "before_")
    after = read_json(args.after, "after_")
    errors = []
    if before.get("id") != after.get("id"): errors.append("task_id_changed")
    if before.get("owner") != after.get("owner"): errors.append("owner_changed")
    if before.get("artifacts") != after.get("artifacts"): errors.append("artifacts_changed_during_failover")
    if before.get("primary_worker") == after.get("primary_worker"): errors.append("worker_not_changed")
    if errors:
        return reject(args, errors)
    return emit(args, 0, [f"OPC_FAILOVER_PASS task={before.get('id')} from={before.get('primary_worker')} to={after.get('primary_worker')}"])

def cmd_continuation(args):
    before = read_json(args.before, "before_")
    after = read_json(args.after, "after_")
    errors = []
    if before.get("canonical_task_id") != after.get("canonical_task_id"):
        errors.append("canonical_task_changed")
    scope_changed = before.get("scope_id") != after.get("scope_id")
    handoff = after.get("scope_handoff")
    if scope_changed:
        if not isinstance(handoff, dict) or handoff.get("status") != "ADOPTED":
            errors.append("scope_drift_without_handoff")
    if after.get("blocker_level") == "leaf" and after.get("global_status") == "blocked":
        errors.append("leaf_blocker_promoted_global")
    remaining = after.get("remaining_work") or []
    if after.get("work_continuing") is False and remaining:
        errors.append("premature_global_stop")
    if errors:
        return reject(args, errors)
    return emit(args, 0, [f"OPC_CONTINUATION_PASS task={after.get('canonical_task_id')} scope={after.get('scope_id')} work_continuing={str(bool(after.get('work_continuing'))).lower()}"])

class UsageError(Exception):
    pass


def json_requested(argv):
    options = argv[:argv.index("--")] if "--" in argv else argv
    return "--json" in options


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if json_requested(sys.argv[1:]):
            raise UsageError(message)
        super().error(message)


def parse_args():
    ap=Parser(prog="opc"); sp=ap.add_subparsers(dest="cmd",required=True)
    p=sp.add_parser("lint"); p.add_argument("files",nargs="+"); p.set_defaults(fn=cmd_lint)
    p=sp.add_parser("status"); p.add_argument("company"); p.set_defaults(fn=cmd_status)
    p=sp.add_parser("verify"); p.add_argument("--task",required=True); p.add_argument("--receipt",required=True)
    p.add_argument("--strict-proof",action="store_true"); p.add_argument("--artifact-root"); p.add_argument("--manifest"); p.add_argument("--handoff"); p.set_defaults(fn=cmd_verify)
    p=sp.add_parser("failover"); p.add_argument("--before",required=True); p.add_argument("--after",required=True); p.set_defaults(fn=cmd_failover)
    p=sp.add_parser("continuation"); p.add_argument("--before",required=True); p.add_argument("--after",required=True); p.set_defaults(fn=cmd_continuation)
    p = sp.add_parser("brief", description="Generate a daily company standup.")
    p.add_argument("company")
    p.add_argument("--format", choices=("markdown", "text"), default="markdown")
    p.add_argument("--stale-hours", type=float, default=24.0, help="age threshold in hours (default 24)")
    p.add_argument("--now", help="ISO-8601 reference time (default current UTC)")
    p.add_argument("--status", help="comma-separated statuses")
    p.add_argument("--owner", help="owner role ID")
    p.add_argument("--include-archived", action="store_true", help="show archived tasks in the digest")
    p.add_argument("--fail-on-attention", action="store_true", help="exit 1 if any tasks need attention")
    p.set_defaults(fn=cmd_brief)
    p = sp.add_parser("review", description="Review company deliveries and receipt declarations.")
    p.add_argument("company")
    p.add_argument("--receipts", metavar="DIR", help="override the company receipts directory")
    p.add_argument("--since", metavar="ISO", help="inclusive start date or timestamp (UTC by default)")
    p.add_argument("--until", metavar="ISO", help="inclusive end timestamp or full UTC date")
    p.add_argument("--format", choices=("markdown", "text"), default="markdown")
    p.add_argument("--fail-on-issues", action="store_true", help="exit 1 on receipt issues")
    p.set_defaults(fn=cmd_review)
    for parser in sp.choices.values():
        parser.add_argument("--json", action="store_true", help="print one JSON result on stdout")
    return ap.parse_args()


def main():
    argv = sys.argv[1:]
    command = next((arg for arg in argv if not arg.startswith("-")), None)
    args = argparse.Namespace(cmd=command, json=json_requested(argv))
    try:
        args = parse_args()
        code = args.fn(args)
    except UsageError as exc:
        code = emit(args, 2, [str(exc)], error="usage_error")
    except InputError as exc:
        code = reject(args, [str(exc)])
    except Exception as exc:
        code = emit(args, 1, [f"OPC_ERROR {type(exc).__name__}"], error="unexpected_error")
    raise SystemExit(code)

if __name__=="__main__": main()
