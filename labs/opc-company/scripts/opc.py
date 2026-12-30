#!/usr/bin/env python3
from __future__ import annotations
import argparse, hashlib, json, math, os, re, stat, sys
from pathlib import Path

VALID_STATUSES = {"active","waiting","monitoring","parked","archived"}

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
    suffix = "ERROR" if args.cmd in ("lint", "status") else "REJECT"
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


def cmd_status(args):
    company = Path(args.company)
    directory = company / "tasks"
    tasks = []
    try:
        if not company.is_dir():
            raise InputError(f"{args.company}:company_not_found")
        if not directory.is_dir():
            raise InputError(f"{args.company}:tasks_dir_not_found")
        paths = sorted(p for p in directory.iterdir() if p.name.endswith(".json"))
    except OSError as exc:
        raise InputError(f"{directory}:unreadable_json:{type(exc).__name__}") from None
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


def cmd_verify(args):
    task = read_json(args.task, "task_")
    receipt = read_json(args.receipt, "receipt_")
    errors = []
    if receipt.get("task_id") != task.get("id"): errors.append("task_id_mismatch")
    if receipt.get("outcome") == "completed":
        if not receipt.get("artifacts"): errors.append("missing_artifact")
        if not receipt.get("validation"): errors.append("missing_validation")
        if receipt.get("owner_writeback") is not True: errors.append("missing_owner_writeback")
        if task.get("downstream_requires_ack"):
            ack=receipt.get("downstream_ack")
            if not isinstance(ack, dict) or ack.get("status") not in ("ADOPTED","REJECTED","DEFERRED","DUPLICATE"): errors.append("missing_semantic_ack")
    if args.strict_proof:
        errors.extend(strict_proof_errors(args,task,receipt))
    if errors:
        return reject(args, errors)
    if args.strict_proof:
        scope = "local_artifacts_and_ack" if requires_handoff(args,task,receipt) else "local_artifacts_only"
        return emit(args, 0, ["OPC_VERIFY_PASS scope=" + scope], scope=scope)
    return emit(args, 0, ["OPC_VERIFY_PASS"], scope="declarations_only")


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
