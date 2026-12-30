#!/usr/bin/env python3
from pathlib import Path
import hashlib, json, os, shutil, subprocess, sys, tempfile
ROOT=Path(__file__).resolve().parents[1]; OPC=ROOT/"scripts/opc.py"
def run(args, expected):
    p=subprocess.run([sys.executable,str(OPC),*args],text=True,capture_output=True)
    if p.returncode != expected:
        print("TEST_FAIL",args,"expected",expected,"got",p.returncode); print(p.stdout,p.stderr); raise SystemExit(1)
    return p.stdout
for p in ROOT.rglob("*.json"): json.loads(p.read_text())


def check(args, code, stdout, *, scope=None, status=None, json_first=False):
    plain = subprocess.run([sys.executable, OPC, *args], capture_output=True)
    stderr = b"OPC_VERIFY_SCOPE declarations_only\n" if scope == "declarations_only" else b""
    assert (plain.returncode, plain.stdout, plain.stderr) == (code, (stdout + "\n").encode(), stderr), plain
    flags = [args[0], "--json", *args[1:]] if json_first else [*args, "--json"]
    result = subprocess.run([sys.executable, OPC, *flags], capture_output=True)
    assert result.returncode == code and result.stderr == b"", result
    assert len(result.stdout.splitlines()) == 1, result
    expected = dict(command=args[0], ok=code == 0, exit_code=code, messages=stdout.splitlines())
    if scope:
        expected["scope"] = scope
    if status is not None:
        expected["status"] = status
    assert json.loads(result.stdout) == expected, result


company = ROOT / "examples/synthetic-company"
fixtures = ROOT / "fixtures"
status = dict(task_count=2, active_tasks=["product-release", "research-to-content"],
              active_owners=["product", "research"], pending_ack_tasks=["research-to-content"],
              work_continuing=True)
check(["status", company], 0, json.dumps(status, indent=2), status=status)
check(["lint", company], 0, "OPC_LINT_OK files=5", json_first=True)
check(["lint", *(company / "tasks").glob("*.json")], 0, "OPC_LINT_OK files=2")
check(["lint", company / "tasks" / ".."], 0, "OPC_LINT_OK files=5")
check(["lint", company / "roles.json"], 1, f"OPC_LINT_ERROR {company / 'roles.json'}:not_an_object")
check(["verify", "--task", company / "tasks/product-release.json",
       "--receipt", company / "receipts/product-release.valid.json"],
      0, "OPC_VERIFY_PASS", scope="declarations_only", json_first=True)
for case, reasons in [
    ("false-completion", ["missing_artifact", "missing_validation", "missing_owner_writeback"]),
    ("missing-ack", ["missing_semantic_ack"]),
]:
    check(["verify", "--task", fixtures / case / "task.json", "--receipt", fixtures / case / "receipt.json"],
          1, "\n".join("OPC_VERIFY_REJECT " + reason for reason in reasons))
quota = fixtures / "quota-failover"
check(["failover", "--before", quota / "task.before.json", "--after", quota / "task.after.json"],
      0, "OPC_FAILOVER_PASS task=product-release from=worker-a to=worker-b")
continuation = fixtures / "continuation"
for name, code, message in [
    ("bad-leaf-stop", 1, "OPC_CONTINUATION_REJECT leaf_blocker_promoted_global\n"
                         "OPC_CONTINUATION_REJECT premature_global_stop"),
    ("bad-scope-drift", 1, "OPC_CONTINUATION_REJECT scope_drift_without_handoff"),
    ("good-leaf-continue", 0, "OPC_CONTINUATION_PASS task=synthetic-content-task "
                              "scope=opc-merge-milestone work_continuing=true"),
]:
    check(["continuation", "--before", continuation / "before.json",
           "--after", continuation / f"after.{name}.json"], code, message)


for args, command in [(["verify", "--json"], "verify"),
                      (["status", company, "--unknown", "--json"], "status"),
                      (["--json"], None)]:
    result = subprocess.run([sys.executable, OPC, *args], capture_output=True)
    assert result.returncode == 2 and not result.stderr and len(result.stdout.splitlines()) == 1, result
    obj = json.loads(result.stdout)
    assert obj.pop("messages") and obj == dict(command=command, ok=False, exit_code=2, error="usage_error")
for args in (["verify"], ["status", "--bad", "--", "--json"]):
    usage = subprocess.run([sys.executable, OPC, *args], capture_output=True)
    assert usage.returncode == 2 and not usage.stdout and b"usage:" in usage.stderr
help_result = subprocess.run([sys.executable, OPC, "verify", "--json", "--help"], capture_output=True)
assert help_result.returncode == 0 and b"usage:" in help_result.stdout and not help_result.stderr

# Exercise the fallback without exhausting the test machine.
inject = """
import json, runpy, sys
from unittest.mock import Mock
sys.argv.pop(0)
json.loads = Mock(side_effect=MemoryError)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
for flags in ([], ["--json"]):
    result = subprocess.run([sys.executable, "-c", inject, OPC, "status", company, *flags], capture_output=True)
    assert result.returncode == 1 and not result.stderr, result
    if flags:
        assert json.loads(result.stdout) == dict(command="status", ok=False, exit_code=1,
            messages=["OPC_ERROR MemoryError"], error="unexpected_error")
    else:
        assert result.stdout == b"OPC_ERROR MemoryError\n"

with tempfile.TemporaryDirectory(prefix="opc-synthetic-") as tmp:
    root = Path(tmp)
    nested = root / "tasks" / "company"
    shutil.copytree(company, nested)
    check(["lint", nested], 0, "OPC_LINT_OK files=5")
    directory = root / "sub/tasks"
    directory.mkdir(parents=True)
    path = directory / "bad.json"
    path.write_bytes(b"[]")
    for scan in (directory, directory.parent):
        check(["lint", scan], 1, f"OPC_LINT_ERROR {path}:not_an_object")
    alias = root / "alias/tasks"
    alias.parent.mkdir()
    data = alias.parent / "data"
    data.mkdir()
    (data / "bad.json").write_bytes(b"[]")
    (data / "child").mkdir()
    alias.symlink_to(data, target_is_directory=True)
    for scan in (f"{alias}/", f"{alias}/child/.."):
        check(["lint", scan], 1, f"OPC_LINT_ERROR {scan.rstrip('/')}/bad.json:not_an_object")
    (directory / "loop").symlink_to(directory, target_is_directory=True)
    check(["lint", directory], 1, f"OPC_LINT_ERROR {path}:not_an_object")
    directory.chmod(0)
    try:
        if not os.access(directory, os.R_OK):
            check(["lint", directory.parent], 1, f"OPC_LINT_ERROR {directory}:unreadable_directory")
    finally:
        directory.chmod(0o755)
    with path.open("wb") as stream:
        stream.truncate(16 * 1024 * 1024 + 1)
    check(["lint", path], 1, f"OPC_LINT_ERROR {path}:too_large")

    active = dict(id="synthetic", status="active")
    for token in ("1e999", "-1e999", "NaN", "Infinity"):
        path.write_text('{"id":"synthetic","status":"active","owner":' + token + '}')
        check(["status", directory.parent], 1, f"OPC_STATUS_ERROR {path}:invalid_owner")
    for fields in ({}, {"owner": None}, {"owner": True}, {"owner": 42}):
        path.write_text(json.dumps(dict(active, **fields)))
        expected = dict(task_count=1, active_tasks=["synthetic"], active_owners=[fields.get("owner")],
                        pending_ack_tasks=[], work_continuing=True)
        check(["status", directory.parent], 0, json.dumps(expected, indent=2), status=expected)
    other = directory / "second.json"
    for owner in ([], {}, None, "synthetic"):
        other.write_text(json.dumps(dict(active, id="second", owner=owner)))
        check(["status", directory.parent], 1, f"OPC_STATUS_ERROR {other}:invalid_owner")

    before, after = root / "before.json", root / "after.json"
    for file, worker in ((before, "a"), (after, "b")):
        file.write_text(json.dumps(dict(id="\ud800", canonical_task_id="合成", scope_id="\ud800",
                                        primary_worker=worker)))
    for command, line in [
        ("continuation", "OPC_CONTINUATION_PASS task=合成 scope=\ud800 work_continuing=false"),
        ("failover", "OPC_FAILOVER_PASS task=\ud800 from=a to=b"),
    ]:
        args = [sys.executable, OPC, command, "--before", before, "--after", after]
        plain = subprocess.run(args, capture_output=True)
        assert (plain.returncode, plain.stdout, plain.stderr) == (0, (line + "\n").encode("utf-8", "backslashreplace"), b"")
        result = subprocess.run([*args, "--json"], capture_output=True)
        assert result.returncode == 0 and not result.stderr and json.loads(result.stdout)["messages"] == [line]


with tempfile.TemporaryDirectory(prefix="opc-input-test-") as tmp:
    root = Path(tmp)
    good = root / "synthetic.json"
    good.write_bytes(b"{}")
    d = root / "synthetic-company"
    for path in (d, good):
        check(["status", path], 1, f"OPC_STATUS_ERROR {path}:company_not_found")
    d.mkdir()
    tasks = d / "tasks"
    check(["status", d], 1, f"OPC_STATUS_ERROR {d}:tasks_dir_not_found")
    tasks.touch()
    check(["status", d], 1, f"OPC_STATUS_ERROR {d}:tasks_dir_not_found")
    tasks.unlink()
    tasks.mkdir()
    empty = dict(task_count=0, active_tasks=[], active_owners=[], pending_ack_tasks=[], work_continuing=False)
    check(["status", d], 0, json.dumps(empty, indent=2), status=empty, json_first=True)
    bad = tasks / "synthetic.json"
    for body, reason in [
        (None, "not_found"), ("directory", "not_a_file"),
        (b"{", "unreadable_json:JSONDecodeError"), (b"\xff", "unreadable_json:UnicodeDecodeError"),
        (b"[]", "not_an_object"), (b"42", "not_an_object"),
    ]:
        if body == "directory":
            bad.mkdir()
        elif body is not None:
            bad.write_bytes(body)
        if body is not None:
            check(["status", d], 1, f"OPC_STATUS_ERROR {bad}:{reason}")
            check(["lint", d], 1, f"OPC_LINT_ERROR {bad}:{reason}")
        if body != "directory":
            check(["lint", bad], 1, f"OPC_LINT_ERROR {bad}:{reason}")
        for command, first, second in [("verify", "task", "receipt"), ("failover", "before", "after"),
                                       ("continuation", "before", "after")]:
            for label in (first, second):
                check([command, "--" + first, bad if label == first else good,
                       "--" + second, bad if label == second else good],
                      1, f"OPC_{command.upper()}_REJECT {label}_{reason}")
        if body == "directory":
            bad.rmdir()
    for body in (b"{}", b'{"id":42}', b'{"id":1e999}'):
        bad.write_bytes(body)
        check(["status", d], 1, f"OPC_STATUS_ERROR {bad}:missing_id")
    assert f"OPC_LINT_ERROR {bad}:missing:status" in run(["lint", d], 1)
    good.write_bytes(b"42")
    check(["lint", good], 1, f"OPC_LINT_ERROR {good}:not_an_object")
    bad.unlink()
    check(["lint", root], 0, "OPC_LINT_OK files=1")
    good.write_bytes(b"{")
    check(["lint", root], 1, f"OPC_LINT_ERROR {good}:unreadable_json:JSONDecodeError")

# Strict proof is opt-in; the legacy receipt checker only validates declarations.
with tempfile.TemporaryDirectory(prefix="opc-proof-test-") as tmp:
    d=Path(tmp)
    proof=d/"proof.txt"
    proof.write_text("synthetic evidence",encoding="utf-8")
    task={"schema_version":1,"id":"synthetic-proof-task","title":"Synthetic",
          "status":"archived","owner":"synthetic-owner","primary_worker":"worker-b",
          "next_action":"Review only","updated_at":"2026-01-01T00:00:00Z",
          "artifacts":["proof.txt"],"downstream_requires_ack":True}
    handoff={"schema_version":1,"handoff_id":"synthetic-handoff","task_id":task["id"],
             "from":"worker-a","to":"worker-b","body":"Synthetic handoff",
             "created_at":"2026-01-01T00:00:00Z"}
    receipt={"schema_version":1,"receipt_id":"synthetic-receipt","task_id":task["id"],
             "worker":"worker-b","outcome":"completed","artifacts":["proof.txt"],
             "validation":["synthetic local check"],"owner_writeback":True,
             "downstream_ack":{"status":"ADOPTED","task_id":task["id"],
                               "handoff_id":handoff["handoff_id"],"by":"worker-b"},
             "created_at":"2026-01-01T00:00:00Z"}
    for name,value in (("task.json",task),("handoff.json",handoff),("receipt.json",receipt)):
        (d/name).write_text(json.dumps(value),encoding="utf-8")
    (d/"manifest.json").write_text(json.dumps({"proof.txt":hashlib.sha256(proof.read_bytes()).hexdigest()}),encoding="utf-8")
    def save_ack_binding():
        receipt["downstream_ack"]["artifact_manifest_sha256"]=hashlib.sha256((d/"manifest.json").read_bytes()).hexdigest()
        receipt["downstream_ack"]["handoff_sha256"]=hashlib.sha256((d/"handoff.json").read_bytes()).hexdigest()
        (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    save_ack_binding()
    base=["verify","--task",str(d/"task.json"),"--receipt",str(d/"receipt.json")]
    strict=base+["--strict-proof","--artifact-root",str(d),"--manifest",str(d/"manifest.json"),"--handoff",str(d/"handoff.json")]
    legacy=subprocess.run([sys.executable,str(OPC),*base],text=True,capture_output=True)
    assert legacy.returncode==0 and legacy.stdout.strip()=="OPC_VERIFY_PASS"
    assert legacy.stderr.strip()=="OPC_VERIFY_SCOPE declarations_only"
    check(strict, 0, "OPC_VERIFY_PASS scope=local_artifacts_and_ack", scope="local_artifacts_and_ack")
    loop = d / "loop"
    loop.symlink_to(loop, target_is_directory=True)
    loop_args = strict.copy()
    loop_args[loop_args.index("--artifact-root") + 1] = loop
    check(loop_args, 1, "OPC_VERIFY_REJECT artifact_root_unreadable")
    proof.write_text("tampered",encoding="utf-8")
    assert "artifact_digest_mismatch" in run(strict,1)
    proof.unlink()
    assert "artifact_missing" in run(strict,1)
    proof.write_text("synthetic evidence",encoding="utf-8")
    receipt["downstream_ack"]["task_id"]="wrong-task"
    (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    assert "semantic_ack_task_mismatch" in run(strict,1)
    receipt["downstream_ack"]["task_id"]=task["id"]
    (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    handoff["to"]="wrong-worker"
    (d/"handoff.json").write_text(json.dumps(handoff),encoding="utf-8")
    assert "semantic_ack_consumer_mismatch" in run(strict,1)
    handoff["to"]="worker-b"
    (d/"handoff.json").write_text(json.dumps(handoff),encoding="utf-8")
    for not_adopted in ("REJECTED", "DEFERRED", "DUPLICATE"):
        receipt["downstream_ack"]["status"]=not_adopted
        (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
        assert "semantic_ack_not_adopted" in run(strict,1), not_adopted
    receipt["downstream_ack"]["status"]="ADOPTED"
    (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    assert "scope=local_artifacts_and_ack" in run(strict,0)
    (d/"handoff.json").write_text("[]",encoding="utf-8")
    assert "invalid_handoff_object" in run(strict,1)
    incomplete=dict(handoff); incomplete.pop("handoff_id"); incomplete.pop("to")
    ack=receipt["downstream_ack"]; ack.pop("handoff_id"); ack.pop("by")
    (d/"handoff.json").write_text(json.dumps(incomplete),encoding="utf-8")
    (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    rejected=run(strict,1)
    assert "invalid_handoff_identity" in rejected and "invalid_ack_identity" in rejected
    ack.update({"handoff_id":handoff["handoff_id"],"by":handoff["to"]})
    (d/"handoff.json").write_text(json.dumps(handoff),encoding="utf-8")
    (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    assert "scope=local_artifacts_and_ack" in run(strict,0)
    # Regenerated artifact manifest must not make an old ACK valid.
    proof.write_text("revised evidence",encoding="utf-8")
    (d/"manifest.json").write_text(json.dumps({"proof.txt":hashlib.sha256(proof.read_bytes()).hexdigest()}),encoding="utf-8")
    assert "semantic_ack_manifest_mismatch" in run(strict,1)
    save_ack_binding()
    assert "scope=local_artifacts_and_ack" in run(strict,0)
    handoff["body"]="Revised handoff, same identifiers"
    (d/"handoff.json").write_text(json.dumps(handoff),encoding="utf-8")
    assert "semantic_ack_handoff_digest_mismatch" in run(strict,1)
    save_ack_binding()
    assert "scope=local_artifacts_and_ack" in run(strict,0)
    # Explicit handoff and declared ACK must not bypass checks with flag false.
    task["downstream_requires_ack"]=False
    (d/"task.json").write_text(json.dumps(task),encoding="utf-8")
    assert "scope=local_artifacts_and_ack" in run(strict,0)
    (d/"broken.json").write_bytes(b"{")
    for path in (d/"missing.json", d/"broken.json", d):
        check(strict[:-1]+[path], 1, "OPC_VERIFY_REJECT handoff_unreadable\n"
                                    "OPC_VERIFY_REJECT invalid_handoff_object")
    assert "handoff_proof_missing" in run(strict[:-2],1)
    receipt["downstream_ack"]=None
    (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    assert "missing_semantic_ack" in run(strict,1)
    assert "handoff_proof_missing" in run(strict[:-1]+[""],1)
    check(strict[:-2], 0, "OPC_VERIFY_PASS scope=local_artifacts_only", scope="local_artifacts_only")
    proof.write_bytes(b"x" * (1024 * 1024 + 1))
    digest = hashlib.sha256(proof.read_bytes()).hexdigest()
    (d/"manifest.json").write_text(json.dumps({"proof.txt": digest}))
    check(strict[:-2], 0, "OPC_VERIFY_PASS scope=local_artifacts_only", scope="local_artifacts_only")
    names = ["bad\x00name", "x" * 301, "\ud800", "proof.txt"]
    (d/"manifest.json").write_text(json.dumps(dict.fromkeys(names, digest)))
    (d/"task.json").write_text(json.dumps(dict(task, artifacts=names)))
    (d/"receipt.json").write_text(json.dumps(dict(receipt, artifacts=names)))
    check(strict[:-2], 1, "OPC_VERIFY_REJECT artifact_path_unsafe:bad\\x00name\n"
                          f"OPC_VERIFY_REJECT artifact_unreadable:{names[1]}\n"
                          "OPC_VERIFY_REJECT artifact_path_unsafe:\\ud800")
    (d/"manifest.json").write_text(json.dumps({"proof.txt": digest}))
    task.pop("id"); task.pop("primary_worker"); receipt.pop("task_id"); receipt.pop("worker")
    (d/"task.json").write_text(json.dumps(task),encoding="utf-8")
    (d/"receipt.json").write_text(json.dumps(receipt),encoding="utf-8")
    assert "strict_identity_missing" in run(strict[:-2],1)
print("OPC_STRICT_PROOF_TEST_OK")
print("OPC_TEST_OK")
