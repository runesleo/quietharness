#!/usr/bin/env python3
import errno, io, stat
import runpy
from unittest.mock import patch
from itertools import permutations
from pathlib import Path
import hashlib, json, os, shutil, subprocess, sys, tempfile
ROOT=Path(__file__).resolve().parents[1]; OPC=ROOT/"scripts/opc.py"
def run(args, expected):
    p=subprocess.run([sys.executable,str(OPC),*args],text=True,capture_output=True)
    if p.returncode != expected:
        print("TEST_FAIL",args,"expected",expected,"got",p.returncode); print(p.stdout,p.stderr); raise SystemExit(1)
    return p.stdout
for p in ROOT.rglob("*.json"): json.loads(p.read_text())


def check(args, code, stdout, *, scope=None, status=None, json_first=False, json_message=None):
    plain = subprocess.run([sys.executable, OPC, *args], capture_output=True)
    stderr = b"OPC_VERIFY_SCOPE declarations_only\n" if scope == "declarations_only" else b""
    assert (plain.returncode, plain.stdout, plain.stderr) == (code, (stdout + "\n").encode(), stderr), plain
    flags = [args[0], "--json", *args[1:]] if json_first else [*args, "--json"]
    result = subprocess.run([sys.executable, OPC, *flags], capture_output=True)
    assert result.returncode == code and result.stderr == b"", result
    assert len(result.stdout.splitlines()) == 1, result
    expected = dict(command=args[0], ok=code == 0, exit_code=code, messages=(json_message or stdout).splitlines())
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
                      (["brief", "--json"], "brief"),
                      (["brief", "--json", company, "--unknown"], "brief"),
                      (["brief", company, "--format", "html", "--json"], "brief"),
                      (["portfolio", company, "--top", "--json", "2"], "portfolio"),
                      (["portfolio", company, "--now", "--json", "2026-01-01T00:00Z"], "portfolio"),
                      (["portfolio", "--json"], "portfolio"),
                      (["portfolio", company, "--format", "html", "--json"], "portfolio"),
                      (["portfolio", "--json", company, "--top", "many"], "portfolio"),
                      (["review", "--json"], "review"),
                      (["review", company, "--format", "html", "--json"], "review"),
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
# All standup tasks and reference times below are synthetic.
now = "2026-01-02T09:00:00Z"


def check_brief(directory, *flags, code=0, timestamp=now):
    args = ["brief", directory, "--now", timestamp, *flags]
    plain = subprocess.run([sys.executable, OPC, *args], text=True, capture_output=True)
    assert plain.returncode == code and not plain.stderr, plain
    result = subprocess.run([sys.executable, OPC, *args, "--json"], text=True, capture_output=True)
    assert result.returncode == code and not result.stderr and len(result.stdout.splitlines()) == 1, result
    obj = json.loads(result.stdout)
    brief = obj.pop("brief")
    assert obj == dict(command="brief", ok=code == 0, exit_code=code, messages=plain.stdout.splitlines())
    return brief, plain.stdout


brief, markdown = check_brief(company)
assert markdown.startswith("# OPC Brief: synthetic-opc\nAs of " + now)
assert brief["as_of"] == now and brief["stale_hours"] == 24.0 and brief["work_continuing"]
assert brief["company_work_continuing"] and "Work continuing: yes | Tasks: 2 |" in markdown
assert brief["filters"] == dict(status=None, owner=None, include_archived=False)
assert brief["task_count"] == brief["total_task_count"] == 2
assert brief["pending_ack_count"] == brief["attention_count"] == 1 and brief["stale_count"] == 0
assert brief["attention"][0]["reasons"] == ["pending_ack"]
assert brief["owners"][0] == dict(owner="product", role_name="Product Owner", total=1, active=1,
    waiting=0, monitoring=0, parked=0, archived=0, attention=0, active_task_ids=["product-release"])
assert brief["workers"] == [dict(worker="worker-a", total=2, active=2, waiting=0,
                                task_ids=["product-release", "research-to-content"])]
assert "Product Owner" in markdown and "pending_ack" in markdown and "Age: 24.0h" in markdown
assert check_brief(company, "--fail-on-attention", code=1) == (brief, markdown)
same, text = check_brief(company, "--format", "text", timestamp="2026-01-02T17:00:00+08:00")
assert same == brief and "#" not in text and "\n- " not in text
for section in ("Summary", "Needs Attention", "Owner Workload", "Worker Workload", "Tasks"):
    assert "\n## " + section + "\n" in markdown and "\n" + section + "\n" in text
clean, output = check_brief(company, "--status", "active,waiting", "--owner", "product",
                            "--fail-on-attention", timestamp=now[:-1])
assert "Work continuing (filtered): yes | Tasks: 1/2 (filtered)" in output
excluded, output_text = check_brief(company, "--format", "text", "--owner", "other")
assert excluded["company_work_continuing"] and not excluded["work_continuing"]
assert "Work continuing (filtered): no | Tasks: 0/2 (filtered)" in output_text
assert clean["filters"] == dict(status=["active", "waiting"], owner="product", include_archived=False)
assert clean["task_count"] == 1 and clean["total_task_count"] == 2 and clean["as_of"] == now
assert "## Needs Attention\nNone." in output and "research" not in output
assert check_brief(company, "--stale-hours", "23.9")[0]["stale_count"] == 2
fractional, _ = check_brief(company, timestamp="2026-01-02T09:00:00.1Z")
assert fractional["as_of"] == "2026-01-02T09:00:00.100000Z" and fractional["stale_count"] == 2
assert check_brief(company, timestamp="2026-01-02T09:00:00.1000009Z")[0] == fractional
for flag, value, reason in [
    ("--status", "active,other", "invalid_status"), ("--status", "waiting,", "invalid_status"),
    ("--now", "2026-01-01T09.5Z", "invalid_now"),
    ("--now", "2026-01-01T09:30.5Z", "invalid_now"),
    ("--now", "bad", "invalid_now"), ("--now", "2026-02-30T09:00:00Z", "invalid_now"),
    ("--stale-hours", "-1", "invalid_stale_hours"), ("--stale-hours", "NaN", "invalid_stale_hours"),
    ("--stale-hours", "inf", "invalid_stale_hours"),
]:
    check(["brief", company, flag, value], 1, "OPC_BRIEF_ERROR " + reason)

with tempfile.TemporaryDirectory(prefix="opc-synthetic-brief-") as tmp:
    d = Path(tmp) / "synthetic"
    check(["brief", d], 1, f"OPC_BRIEF_ERROR {d}:company_not_found")
    d.mkdir()
    check(["brief", d], 1, f"OPC_BRIEF_ERROR {d}:tasks_dir_not_found")
    tasks = d / "tasks"
    tasks.mkdir()
    empty, output = check_brief(d, "--fail-on-attention")
    assert empty["organization_id"] == d.name and empty["task_count"] == 0
    assert not empty["company_work_continuing"]
    assert not empty["work_continuing"] and output.count("None.") == 4
    for name, body, reason in [
        ("organization", "[]", "not_an_object"), ("roles", "{}", "not_a_list"),
        ("roles", "[null]", "invalid_role"), ("organization", "{", "unreadable_json:JSONDecodeError"),
        ("roles", "[", "unreadable_json:JSONDecodeError"),
    ]:
        path = d / (name + ".json")
        path.write_text(body)
        check(["brief", d], 1, f"OPC_BRIEF_ERROR {path}:{reason}")
        path.unlink()
    organization = "  Synthetic\r\n##  Extra\tHeading "
    (d / "organization.json").write_text(json.dumps(dict(organization_id=organization)))
    for fmt, prefix in [("markdown", "# "), ("text", "")]:
        report, output = check_brief(d, "--format", fmt)
        assert report["organization_id"] == organization
        assert output.startswith(prefix + "OPC Brief: Synthetic ## Extra Heading\nAs of ")

    path = tasks / "first.json"
    path.mkdir()
    check(["brief", d], 1, f"OPC_BRIEF_ERROR {path}:not_a_file")
    path.rmdir()
    path.symlink_to("missing")
    check(["brief", d], 1, f"OPC_BRIEF_ERROR {path}:not_found")
    path.unlink()
    for body, reason in [("{", "unreadable_json:JSONDecodeError"), ("[]", "not_an_object")]:
        path.write_text(body)
        check(["brief", d], 1, f"OPC_BRIEF_ERROR {path}:{reason}")
    base = dict(id="a", status="active", owner="ops")
    for key, value, reason in [
        ("id", " ", "missing_id"), ("id", 1, "missing_id"), ("status", [], "invalid_status"),
        ("status", "other", "invalid_status"), ("owner", None, "invalid_owner"),
    ]:
        path.write_text(json.dumps({**base, key: value}))
        check(["brief", d, "--owner", "other"], 1, f"OPC_BRIEF_ERROR {path}:{reason}")

    invalid_fields = {
        "hard_gates_pending": ['"review"', '[""]', '["  "]', '[null]', '[1e999]',
                               '[true]', '[1]', '[1.5]', '["review", NaN]', 'false'],
        "decision_gate": ['true', '[]', '"review"', '0'],
        "downstream_requires_ack": ['"false"', '0', '1'],
        "primary_worker": ['false'], "claimed_by": ['[]'],
        "title": ['{}'], "next_action": ['1e999'],
    }
    def write_raw_field(key, raw):
        # Preserve numeric overflow literals through the CLI's JSON parser.
        path.write_text(json.dumps({**base, key: "placeholder"}).replace('"placeholder"', raw))

    for key, values in invalid_fields.items():
        for raw in values:
            write_raw_field(key, raw)
            check(["brief", d, "--owner", "other"], 1, f"OPC_BRIEF_ERROR {path}:invalid_{key}")

    path.write_text(json.dumps(dict(base, primary_worker=None, claimed_by=None, title=None,
                                    next_action=None, decision_gate=None, hard_gates_pending=None,
                                    downstream_requires_ack=None, updated_at=float("inf"))))
    nullable, _ = check_brief(d)
    assert nullable["tasks"][0]["updated_at"] is None
    assert nullable["attention"][0]["reasons"] == ["unclaimed_active", "invalid_updated_at"]
    duplicate = tasks / "second.json"
    duplicate.write_text(json.dumps(dict(base, owner="other", status="archived")))
    for flags in ([], ["--owner", "ops"], ["--status", "archived"]):
        check(["brief", d, *flags], 1, f"OPC_BRIEF_ERROR {duplicate}:duplicate_id")
    duplicate.unlink()

    samples = [
        dict(id="old", status="archived", decision_gate={"kind": "review"}, downstream_requires_ack=True),
        dict(id="p", status="parked", primary_worker="", decision_gate={}),
        dict(id="m", status="monitoring", hard_gates_pending=["review"], primary_worker="agent"),
        dict(id="w", status="waiting", updated_at="2026-01-01T09.5Z"),
        dict(id="b", status="active", claimed_by="agent"),
        dict(id="a", status="active", claimed_by="agent", updated_at="2026-01-01T08:59:59z"),
        dict(id="z", status="active", claimed_by=" ", decision_gate={"kind": "review"},
             hard_gates_pending=["review"], downstream_requires_ack=True, next_action="Check draft"),
    ]
    path.unlink()
    for index, sample in enumerate(samples):
        (tasks / f"{index}.json").write_text(json.dumps(dict(sample, owner="ops")))
    brief, output = check_brief(d, "--fail-on-attention", code=1)
    assert brief["status_counts"] == dict(active=3, waiting=1, monitoring=1, parked=1, archived=1)
    assert brief["task_count"] == 7 and brief["attention_count"] == 5 and brief["gated_count"] == 2
    assert brief["unclaimed_active_count"] == brief["pending_ack_count"] == brief["stale_count"] == 1
    assert [t["id"] for t in brief["attention"]] == ["z", "a", "b", "w", "m"]
    assert brief["attention"][0]["reasons"] == [
        "decision_gate", "hard_gates_pending", "pending_ack", "unclaimed_active", "invalid_updated_at"]
    assert brief["attention"][3]["reasons"] == ["invalid_updated_at"]
    assert [t["id"] for t in brief["tasks"]] == ["a", "b", "z", "w", "m", "p"]
    assert brief["tasks"][0]["age_hours"] == 24.0 and brief["tasks"][0]["attention_reasons"] == ["stale"]
    assert brief["tasks"][1]["age_hours"] is None and "Check draft" in output
    assert brief["owners"][0]["role_name"] is None and brief["owners"][0]["attention"] == 5
    assert [w["worker"] for w in brief["workers"]] == ["agent", "unassigned"]
    assert brief["workers"][1]["task_ids"] == ["a", "b", "z", "w", "p", "old"]
    full, _ = check_brief(d, "--include-archived")
    assert full["tasks"][-1]["id"] == "old" and full["tasks"][-1]["attention_reasons"] == []
    assert full["attention"] == brief["attention"] and full["filters"]["include_archived"]
    assert not brief["tasks"][-1]["has_decision_gate"]
    archived, output = check_brief(d, "--status", "archived", "--fail-on-attention")
    assert archived["company_work_continuing"]
    assert "Work continuing (filtered): no | Tasks: 1/7 (filtered)" in output
    assert archived["tasks"] == full["tasks"][-1:] and not archived["work_continuing"]

def findings(report):
    return sorted((item["reason"], item["file"]) for item in report["issues"])


def check_review(directory, *options, code=0):
    args = ["review", directory, *options]
    output = run(args, code)
    result = subprocess.run([sys.executable, OPC, "review", "--json", directory, *options],
                            text=True, capture_output=True)
    assert result.returncode == code and not result.stderr and len(result.stdout.splitlines()) == 1, result
    envelope = json.loads(result.stdout)
    review = envelope.pop("review")
    assert envelope == dict(command="review", ok=code == 0, exit_code=code, messages=output.splitlines())
    assert review["issue_count"] == len(review["issues"])
    assert review["delivered_count"] == len(review["delivered"]) == sum(review["worker_counts"].values())
    return review, output


review, output = check_review(company, "--fail-on-issues")
assert output.startswith("# OPC Delivery Review") and "## Issues (0)" in output
assert review["task_count"] == 2 and review["receipt_count"] == 1
assert review["worker_counts"] == {"worker-b": 1}
assert review["delivered"][0]["task_id"] == "product-release"
assert review["outcome_counts"] == dict(completed=1, blocked=0, negative_result=0, partial=0)
for options, reason in [
    (["--since", "2026-01-01T10:00:00.0000009Z", "--until", "2026-01-01T10:00:00.0000001Z"], "invalid_since"),
    (["--until", "2026-01-01T10:00:00,0000001+00:00"], "invalid_until"),
    (["--since", "bad"], "invalid_since"),
    (["--until", "2026-02-30"], "invalid_until"),
    (["--since", "2026-01-03", "--until", "2026-01-02"], "since_after_until"),
]:
    check(["review", company, *options], 1, "OPC_REVIEW_ERROR " + reason)

with tempfile.TemporaryDirectory() as tmp:
    d = Path(tmp)
    tasks = d / "tasks"
    tasks.mkdir()
    path = tasks / "a.json"
    task = dict(id="synthetic-a", status="archived", title="Demo\nTitle\x1b", owner="ops",
                downstream_requires_ack=True)
    path.write_text("{")
    check(["review", d], 1, f"OPC_REVIEW_ERROR {path}:unreadable_json:JSONDecodeError")
    path.write_text("{}")
    check(["review", d], 1, f"OPC_REVIEW_ERROR {path}:missing_id")
    path.write_text(json.dumps(task))
    other = tasks / "b.json"
    other.write_text(json.dumps(task))
    check(["review", d], 1, f"OPC_REVIEW_ERROR {other}:duplicate_id")
    other.unlink()
    review, output = check_review(d, "--fail-on-issues")
    assert review["receipt_count"] == 0 and review["archived_without_receipt_count"] == 1
    assert "Demo Title" in output and "\x1b" not in output
    receipts = d / "alternate"
    for folder, reason in [(receipts, "receipts_dir_not_found"), (path, "not_a_directory")]:
        check(["review", d, "--receipts", folder], 1, f"OPC_REVIEW_ERROR {folder}:{reason}")
    receipts.mkdir()
    override = ["--receipts", receipts]

    def add(name, **fields):
        receipt = dict(task_id=task["id"], receipt_id=name, outcome="completed",
                       worker="Worker\r\nOne", created_at="2026-01-02T00:00:00Z")
        receipt.update(fields)
        (receipts / (name + ".json")).write_text(json.dumps(receipt))

    add("false")
    review, output = check_review(d, *override)
    assert review["archived_without_receipt_count"] == 1 and not review["delivered"]
    assert review["issues"][0]["reason"] == "false_completion"
    reasons = ["missing_artifact", "missing_validation", "missing_owner_writeback", "missing_semantic_ack"]
    assert review["issues"][0]["reasons"] == reasons and all(reason in output for reason in reasons)
    check(["verify", "--task", path, "--receipt", receipts / "false.json"], 1,
          "\n".join("OPC_VERIFY_REJECT " + reason for reason in reasons))
    proof = dict(artifacts=["demo"], validation=["ok"], owner_writeback=True,
                 downstream_ack={"status": "DEFERRED"})
    add("first", **proof)
    add("last", created_at="2026-01-02T23:59:59.999999Z", **proof)
    add("later", outcome="partial", created_at="2026-01-03T00:00:00Z")
    add("before", outcome="blocked", created_at="2026-01-02T00:30:00+01:00")
    add("negative", outcome="negative_result")
    review, output = check_review(d, *override, "--since", "2026-01-02", "--until", "2026-01-02",
                                  "--format", "text", "--fail-on-issues", code=1)
    assert review["receipt_count"] == 4 and review["worker_counts"] == {"Worker\r\nOne": 2}
    assert review["outcome_counts"] == dict(completed=3, blocked=0, negative_result=1, partial=0)
    assert "#" not in output and "\n- " not in output and "Worker One: 2" in output
    review, _ = check_review(d, *override, "--since", "2026-01-03", "--until", "2026-01-03T01:00+0100",
                             "--fail-on-issues")
    assert review["receipt_count"] == review["outcome_counts"]["partial"] == 1
    assert not review["delivered"] and not review["archived_without_receipt"]

    add("orphan", receipt_id="first", task_id="unknown", outcome="blocked")
    add("bad", task_id=[], receipt_id=" ", outcome={}, created_at="invalid")
    (receipts / "broken.json").write_text("{")
    (receipts / "array.json").write_text("[]")
    (receipts / "link.json").symlink_to(path)
    (receipts / "ignored.txt").write_text("{")
    snapshot = {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
    review, output = check_review(d, *override, "--fail-on-issues", code=1)
    assert snapshot == {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}
    assert review["receipt_count"] == 7 and review["delivered_count"] == 2

    assert findings(review) == sorted([
        ("false_completion", "false.json"), ("duplicate_receipt_id", "orphan.json"),
        ("duplicate_receipt_id", "first.json"), ("orphan_receipt", "orphan.json"),
        ("invalid_created_at", "bad.json"), ("missing_task_id", "bad.json"),
        ("missing_receipt_id", "bad.json"), ("invalid_outcome", "bad.json"),
        ("unreadable_json:JSONDecodeError", "broken.json"), ("not_an_object", "array.json"),
        ("skipped_symlink", "link.json"),
    ])
    assert "first_file=first.json" in output
    all_findings = findings(review)
    review, _ = check_review(d, *override, "--since", "2026-01-04")
    assert not review["receipt_count"]
    assert findings(review) == sorted(pair for pair in all_findings
                                      if pair[1] in ("bad.json", "broken.json", "array.json", "link.json"))

    default = d / "receipts"
    for target in (receipts, d / "missing"):
        default.symlink_to(target, target_is_directory=True)
        review, _ = check_review(d, "--fail-on-issues", code=1)
        assert findings(review) == [("skipped_symlink_dir", "receipts")]
        assert not review["receipt_count"] and review["archived_without_receipt_count"] == 1
        check(["review", d, "--receipts", default], 1, f"OPC_REVIEW_ERROR {default}:skipped_symlink_dir")
        default.unlink()

    receipts = default
    receipts.mkdir()
    inside, outside, invalid = "2026-01-02T00:00:00Z", "2026-01-01T00:00:00Z", "invalid"
    for dates in permutations((inside, outside, invalid)):
        expected = []
        for name, date in zip("abc", dates):
            add(name, receipt_id="same", created_at=date, **proof)
            if date != outside:
                expected.append(("duplicate_receipt_id", name + ".json", "b.json" if name == "a" else "a.json"))
            if date == invalid:
                expected.append(("invalid_created_at", name + ".json", None))
        review, _ = check_review(d, "--since", "2026-01-02")
        assert sorted((i["reason"], i["file"], i.get("first_file")) for i in review["issues"]) == sorted(expected)
        assert review["receipt_count"] == review["delivered_count"] == 1

    add("b", worker="  ", **proof)
    add("c", worker=42, **proof)
    (receipts / "a.json").write_text(json.dumps(dict(proof, task_id=task["id"], receipt_id="a",
                                                     outcome="completed", created_at=inside)))
    review, _ = check_review(d, "--fail-on-issues", code=1)
    assert findings(review) == [("invalid_worker", name + ".json") for name in "abc"]
    assert review["outcome_counts"]["completed"] == 3 and not review["delivered"]
    assert not review["archived_without_receipt"]

    add("a", created_at="2026-01-02T00:00:00.0000009Z", **proof)
    add("b", created_at="2026-01-02T00:00:00,0000001+0000", **proof)
    add("c", created_at=outside, **proof)
    review, _ = check_review(d, "--since", inside, "--until", inside)
    assert findings(review) == [("invalid_created_at", "a.json"), ("invalid_created_at", "b.json")]
    assert not review["receipt_count"] and not review["delivered"] and not sum(review["outcome_counts"].values())

    worker = r"- ![x](https://example.org) <b> *a_b* |`x`\end"
    escaped = r"\- !\[x\](https://example.org) \<b\> \*a\_b\* \|\`x\`\\end"
    path.write_text(json.dumps(dict(task, title="# [demo]")))
    add("a", worker=worker, **proof)
    add("b", outcome="blocked")
    add("c", outcome="partial")
    add("#[bad]", task_id="<unknown>", receipt_id="x_y", outcome="blocked")
    review, markdown = check_review(d)
    plain, output = check_review(d, "--format", "text")
    assert review == plain and review["worker_counts"] == {worker: 1}
    assert markdown.count(escaped) == 2 and worker not in markdown and output.count(worker) == 2
    assert r"\# \[demo\]" in markdown and "# [demo]" in output
    assert r"\#\[bad\].json | orphan_receipt | task_id=\<unknown\> | receipt_id=x\_y" in markdown


# Portfolio companies, tasks and timestamps are synthetic.
def check_portfolio(*args, code=0, timestamp=now):
    flags = ["portfolio", *args, "--now", timestamp]
    output = run(flags, code)
    result = subprocess.run([sys.executable, OPC, *flags, "--json"], capture_output=True)
    assert result.returncode == code and not result.stderr and len(result.stdout.splitlines()) == 1, result
    envelope = json.loads(result.stdout)
    report = envelope.pop("portfolio")
    assert envelope == dict(command="portfolio", ok=code == 0, exit_code=code, messages=output.splitlines())
    return report, output


def snapshot(root):
    def entry(path):
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        return path.lstat().st_mtime_ns, digest
    return {path.relative_to(root): entry(path) for path in [root, *root.rglob("*")]}


with tempfile.TemporaryDirectory(prefix="opc-synthetic-portfolio-") as tmp:
    root = Path(tmp)
    a, b, c, empty = (root / name for name in ("first", "beta", "gamma", "empty"))
    for directory in (a, b, c, empty):
        (directory / "tasks").mkdir(parents=True)
    (a / "organization.json").write_text(json.dumps(dict(organization_id="alpha")))
    title = "# [demo] | `draft`\n*next*\x1b[31m"

    def add_task(directory, name, status="active", **values):
        task = dict(id=name, status=status, owner="team", primary_worker="shared", claimed_by="agent",
                    updated_at="2026-01-01T09:00:00Z")
        task.update(values)
        path = directory / "tasks" / (name + ".json")
        path.write_text(json.dumps(task))
        return path

    add_task(a, "urgent", title=title, decision_gate={"kind": "demo"}, hard_gates_pending=["demo"],
             downstream_requires_ack=True, claimed_by=None, next_action="pick | one")
    add_task(a, "unknown", "waiting", updated_at="bad", primary_worker=None)
    add_task(a, "old", "archived", claimed_by=None, updated_at=None, downstream_requires_ack=True)
    add_task(b, "urgent", updated_at="2025-12-31T09:00:00Z")
    add_task(b, "older", "waiting", updated_at="2025-12-31T08:59:00Z", primary_worker="solo")
    add_task(c, "z", "monitoring", downstream_requires_ack=True, primary_worker="solo")
    add_task(c, "a", "parked", downstream_requires_ack=True, primary_worker="solo")
    before = snapshot(root)
    inputs = [c, a, b, str(a) + "/.", b, empty]
    report, markdown = check_portfolio(*inputs)
    assert markdown.startswith("# OPC Portfolio\n") and "shared across companies" in markdown
    assert report["company_count"] == 4 and report["duplicate_inputs"] == [str(a) + "/.", str(b)]
    assert report["task_count"] == 7 and report["work_continuing"] and report["as_of"] == now
    assert report["status_counts"] == dict(active=2, waiting=2, monitoring=1, parked=1, archived=1)
    assert report["pending_ack_count"] == 3 and report["attention_count"] == 6 and report["stale_count"] == 2
    assert report["gated_count"] == report["unclaimed_active_count"] == 1
    assert [(row["rank"], row["organization_id"]) for row in report["companies"]] == [
        (1, "beta"), (2, "alpha"), (3, "gamma"), (4, "empty")]
    for row in report["companies"]:
        reference, _ = check_brief(row["path"])
        for key in ("task_count", "status_counts", "attention_count", "pending_ack_count", "gated_count",
                    "unclaimed_active_count", "stale_count", "work_continuing"):
            assert row[key] == reference[key]
        assert [(t["id"], t["reasons"]) for t in row["attention"]] == [
            (t["id"], t["reasons"]) for t in reference["attention"]]
    blockers = report["top_blockers"]
    assert [(t["company"], t["id"]) for t in blockers] == [
        ("alpha", "urgent"), ("beta", "older"), ("beta", "urgent"),
        ("gamma", "a"), ("gamma", "z"), ("alpha", "unknown")]
    assert blockers[0]["title"] == title and blockers[-1]["age_hours"] is None
    assert blockers[0]["reasons"] == ["decision_gate", "hard_gates_pending", "pending_ack", "unclaimed_active"]
    assert blockers[0]["next_action"] == "pick | one" and blockers[0]["worker"] == "shared"
    assert r"\# \[demo\] \| \`draft\` \*next\* \[31m" in markdown and r"pick \| one" in markdown
    plain, output = check_portfolio(*inputs, "--format", "text")
    assert plain == report and output.startswith("OPC Portfolio\n") and "# [demo] | `draft` *next* [31m" in output
    assert "\x1b" not in output + markdown
    workers = {w["worker"]: w for w in report["workers"]}
    assert workers["shared"] == dict(worker="shared", companies=[f"alpha ({a})", f"beta ({b})"], total=3, active=2,
                                     waiting=0, attention=2, shared_across_companies=True)
    assert not workers["solo"]["shared_across_companies"] and workers["solo"]["waiting"] == 1
    assert workers[None]["attention"] == 1 and report["owners"][0]["shared_across_companies"]
    assert check_portfolio(*inputs, "--fail-on-attention", code=1) == (report, markdown)
    assert not check_portfolio(empty, "--fail-on-attention")[0]["work_continuing"]
    limited, _ = check_portfolio(*inputs, "--top", "2")
    assert limited["top_blockers"] == blockers[:2] and limited["companies"] == report["companies"]
    for flags in (["--json", "portfolio", a, b], ["portfolio", a, "--json", b], ["portfolio", "--json", a, b]):
        assert json.loads(run(flags, 0))["portfolio"]["company_count"] == 2
    assert check_portfolio(a, "--stale-hours", "23.9")[0]["stale_count"] == 1
    assert check_portfolio(b, "--fail-on-attention", timestamp="2026-01-01T08:59:00Z")[0]["attention_count"] == 0
    assert snapshot(root) == before

    mixed, _ = check_portfolio(a, "--top", "1", b)
    assert mixed["company_count"] == 2 and len(mixed["top_blockers"]) == 1
    aliases = [os.path.relpath(a), str(a) + "/"]
    assert check_portfolio(a, *aliases)[0]["duplicate_inputs"] == aliases
    assert run(["portfolio", "--", "--json"], 1) == "OPC_PORTFOLIO_ERROR \\--json:company_not_found\n"
    literal = json.loads(run(["portfolio", "--json", a, "--", "--top"], 1))
    assert literal["messages"] == ["OPC_PORTFOLIO_ERROR --top:company_not_found"]

    twins = [root / "east", root / "west"]
    for twin in twins:
        (twin / "tasks").mkdir(parents=True)
        (twin / "organization.json").write_text(json.dumps(dict(organization_id="same")))
        add_task(twin, "missing", primary_worker=None, owner=" ", claimed_by=None, title="&#x202E;")
        add_task(twin, "named", primary_worker="unassigned", claimed_by=None)
    combined, md = check_portfolio(*twins)
    assert "&#x202E;" not in md and "&amp;#x202E;" in md
    assert {item["worker"] for item in combined["top_blockers"]} == {None, "unassigned"}
    assert {item["path"] for item in combined["top_blockers"]} == set(map(str, twins))
    labels = [f"same ({twin})" for twin in twins]
    for key, name in (("worker", "unassigned"), ("owner", "team")):
        loads = {row[key]: row for row in combined[key + "s"]}
        assert loads[None]["active"] == 2 and not loads[None]["shared_across_companies"]
        assert loads[name]["active"] == 2 and loads[name]["shared_across_companies"]
        assert loads[name]["companies"] == labels
    for output in (md, check_portfolio(*twins, "--format", "text")[1]):
        assert "(unassigned)" in output and "unassigned |" in output
        for label in labels:
            assert label in output.split("Companies by attention")[0].replace(r"\_", "_")
        assert ", ".join(labels) in output.split("Worker load")[1].replace(r"\_", "_")

    add_task(a, "tie", "waiting", downstream_requires_ack=True)
    for i in range(6):
        add_task(c, "extra-" + str(i), "waiting", downstream_requires_ack=True)
    assert len(check_portfolio(a, b, c)[0]["top_blockers"]) == 10
    all_items = check_portfolio(a, b, c, "--top", "0")[0]["top_blockers"]
    assert len(all_items) == 13 and all_items[3]["company"] == "alpha" and all_items[4]["company"] == "gamma"
    for flag, value, reason in [("--now", "bad", "invalid_now"), ("--top", "-1", "invalid_top")] + [
            ("--stale-hours", v, "invalid_stale_hours") for v in ("-1", "-1e2", "nan", "inf", "-inf")]:
        check(["portfolio", a, flag, value], 1, "OPC_PORTFOLIO_ERROR " + reason)

    def check_path_error(inputs, path, reason):
        prefix = "OPC_PORTFOLIO_ERROR "
        escaped = str(path).replace("_", r"\_")
        check(["portfolio", *inputs], 1, f"{prefix}{escaped}:{reason}",
              json_message=f"{prefix}{path}:{reason}")

    invalid = root / "missing" / ".." / a.name
    for inputs in ([a, invalid], [invalid, a]):
        check_path_error(inputs, invalid, "company_not_found")
    link = "[demo](https://example.org)\x1b&#x202E;"
    check(["portfolio", link], 1,
          r"OPC_PORTFOLIO_ERROR \[demo\](https://example.org) &amp;#x202E;:company_not_found",
          json_message="OPC_PORTFOLIO_ERROR [demo](https://example.org) &#x202E;:company_not_found")

    bad = root / "bad"
    check_path_error([a, bad], bad, "company_not_found")
    bad.mkdir()
    check_path_error([a, bad], bad, "tasks_dir_not_found")
    (bad / "tasks").mkdir()
    path = add_task(bad, "first", owner=None)
    check_path_error([a, bad], path, "invalid_owner")
    path.write_text("{")
    check_path_error([a, bad], path, "unreadable_json:JSONDecodeError")
    add_task(bad, "first")
    duplicate = path.with_name("second.json")
    duplicate.write_bytes(path.read_bytes())
    check_path_error([a, bad], duplicate, "duplicate_id")
    duplicate.unlink()
    target = bad / "source"
    path.rename(target)
    alias = root / "alias"
    try:
        alias.symlink_to(bad, target_is_directory=True)
    except (OSError, NotImplementedError):
        pass
    else:
        path.symlink_to(target)
        before = snapshot(root)
        linked, _ = check_portfolio(bad, alias)
        assert linked["duplicate_inputs"] == [str(alias)] and linked["task_count"] == 1
        assert check_brief(bad)[0]["task_count"] == 1 and snapshot(root) == before
        target.unlink()
        check_path_error([a, bad], path, "not_found")
        target.symlink_to(path)
        check_path_error([a, bad], path, "unreadable_json:OSError")

# All audit records, tasks and reference times are synthetic.
def check_audit(directory, *flags, code=0):
    args = ["audit", directory, "--now", now, *flags]
    before = snapshot(directory)
    output = run(args, code)
    result = subprocess.run([sys.executable, OPC, *args, "--json"], capture_output=True)
    assert snapshot(directory) == before
    assert result.returncode == code and not result.stderr and len(result.stdout.splitlines()) == 1, result
    envelope = json.loads(result.stdout)
    report = envelope.pop("audit")
    assert envelope == dict(command="audit", ok=code == 0, exit_code=code, messages=output.splitlines())
    assert report["company"] == str(directory) and report["reference_time"] == now
    items = report["findings"]
    scopes = ["organization", "roles", "task", "receipt"]
    assert items == sorted(items, key=lambda f: (f["severity"] != "error", scopes.index(f["scope"]),
                                                f["subject"], f["code"], f["message"]))
    assert report["summary"]["finding_count"] == len(items)
    for severity in ("error", "warning"):
        assert report["summary"][severity + "_count"] == sum(i["severity"] == severity for i in items)
    for item in items:
        assert set(item) == {"severity", "code", "scope", "subject", "message", "remediation"}
        assert all(isinstance(v, str) and v for v in item.values())
    return report, output


def audit_codes(report):
    return [item["code"] for item in report["findings"]]


baseline, markdown = check_audit(company)
assert baseline["organization_id"] == "synthetic-opc" and baseline["health"] == "warnings_only"
assert baseline["stale_claim_hours"] == 24.0
assert baseline["summary"] == dict(error_count=0, warning_count=1, role_count=4, task_count=2,
                                   receipt_count=1, finding_count=1)
assert [(f["severity"], f["scope"], f["subject"], f["code"]) for f in baseline["findings"]] == [
    ("warning", "task", "product-release", "active_with_completed_receipt")]
assert markdown.startswith("# OPC Audit") and "## Errors (0)" in markdown and "## Warnings (1)" in markdown
assert check_audit(company, "--fail-on-warnings", code=1) == (baseline, markdown)
for flags in (["--json", "audit", company], ["audit", "--json", company]):
    assert json.loads(run([*flags, "--now", "2026-01-02T17:00:00+08:00"], 0))["audit"] == baseline
zero_limit, zero_output = check_audit(company, "--stale-claim-hours", "0")
assert audit_codes(zero_limit).count("stale_claim") == 2
assert json.dumps(zero_limit["stale_claim_hours"]) == "0.0" and "Claim limit: 0h" in zero_output
check(["audit", company, "--now", "bad"], 1, "OPC_AUDIT_ERROR invalid_now")
excess_precision = "2026-01-02T09:00:00.0000001Z"
check(["audit", company, "--now", excess_precision], 1, "OPC_AUDIT_ERROR invalid_now")
for value in ("nan", "inf", "-inf", "-1", "-1e2", "-0", "-0.0", "-1e-999", "1e999", "1__2", "-bad", "bad"):
    check(["audit", company, "--stale-claim-hours", value], 1, "OPC_AUDIT_ERROR invalid_stale_claim_hours")

for fmt in ("markdown", "text"):
    for value in ("23.999999", "23." + "9" * 32):
        report, output = check_audit(company, "--format", fmt, "--stale-claim-hours", value)
        assert f"Claim limit: {value}h" in output and audit_codes(report).count("stale_claim") == 2
assert "Claim limit: 24h" in markdown

with tempfile.TemporaryDirectory(prefix="opc-synthetic-audit-") as tmp:
    d = Path(tmp) / "synthetic-company"
    check(["audit", d], 1, f"OPC_AUDIT_ERROR {d}:company_not_found")
    d.mkdir()
    check(["audit", d], 1, f"OPC_AUDIT_ERROR {d}:tasks_dir_not_found")
    tasks, receipts = d / "tasks", d / "receipts"
    tasks.mkdir()
    empty, _ = check_audit(d)
    assert empty["organization_id"] is None
    assert audit_codes(empty) == ["missing_organization_file", "missing_roles_file"]
    org_path, roles_path = d / "organization.json", d / "roles.json"
    org = dict(schema_version=1, organization_id="synthetic-company", roles=["ops"])
    role = dict(schema_version=1, role_id="ops", name="Operations", owner="owner-a",
                responsibilities=["Check synthetic tasks"])
    task = dict(schema_version=1, id="task-1", owner="ops", status="active", artifacts=[],
                next_action="Check draft", primary_worker="worker-a", updated_at=now)
    first = tasks / "first.json"
    first.write_text(json.dumps(task))
    org_path.write_text(json.dumps(org))
    roles_path.write_text(json.dumps([role]))
    healthy, _ = check_audit(d, "--fail-on-warnings")
    assert healthy["health"] == "healthy" and healthy["findings"] == []
    assert healthy["summary"]["receipt_count"] == 0

    # One bad entry must not hide drift or invalidate a known task owner.
    roles_path.write_text(json.dumps([None, dict(role, role_id="extra")]))
    first.write_text(json.dumps(dict(task, owner="extra")))
    assert audit_codes(check_audit(d, code=1)[0]) == [
        "org_role_missing_definition", "invalid_role_entry", "undeclared_role_definition"]
    roles_path.write_text(json.dumps([role]))

    # Exactly 0.000013 hours rounds upward in binary floating point.
    for fraction, expected in (("953200", []), ("953199", ["stale_claim"])):
        first.write_text(json.dumps(dict(task, claimed_by="worker-a",
                                         claimed_at="2026-01-02T08:59:59." + fraction)))
        assert audit_codes(check_audit(d, "--stale-claim-hours", "0.000013")[0]) == expected
    old = "2026-01-01T08:59:59Z"
    for claimant in (None, " "):
        first.write_text(json.dumps(dict(task, claimed_by=claimant, claimed_at=old)))
        assert audit_codes(check_audit(d)[0]) == ["orphan_claim_timestamp"]
    first.write_text(json.dumps(dict(task, status="waiting", claimed_by="worker-a", claimed_at=old)))
    assert audit_codes(check_audit(d)[0]) == []

    # Each malformed field must independently produce an error.
    invalid_tasks = [dict(task, **{field: value}) for field, values in (
        ("schema_version", [True, 2]), ("id", [" "]), ("owner", [" "]), ("title", [None]),
        ("primary_worker", [" ", 1, False, [], {}]), ("claimed_by", [1, False, [], {}]),
        ("claimed_at", [1, False, [], {}]), ("next_action", [" ", None]),
        ("artifacts", ["file", [1]]), ("decision_gate", [1, "gate", [], False]),
        ("hard_gates_pending", [None, [1]]), ("downstream_requires_ack", [1, "false", None]),
    ) for value in values]
    for field in ("primary_worker", "next_action"):
        invalid_tasks.append({k: v for k, v in task.items() if k != field})
    for i, record in enumerate(invalid_tasks):
        if record["id"].strip():
            record["id"] = f"bad-{i}"
        (tasks / f"bad-{i}.json").write_text(json.dumps(record))
    first.write_text(json.dumps(dict(task, status="archived", primary_worker=42, claimed_by="worker-a",
                                     updated_at=excess_precision, claimed_at=excess_precision)))
    report, _ = check_audit(d, code=1)
    errors = [f for f in report["findings"] if f["severity"] == "error"]
    assert sum(f["code"] == "invalid_task_schema" for f in errors) == len(invalid_tasks) + 1
    assert [f["code"] for f in errors if f["subject"] == task["id"]] == [
        "archived_still_claimed", "invalid_task_schema", "invalid_timestamp", "invalid_timestamp"]
    for path in tasks.glob("bad-*.json"):
        path.unlink()
    first.write_text(json.dumps(task))

    org_path.write_text(json.dumps(dict(org, roles=["ops", "other", "ops"])))
    roles_path.write_text(json.dumps([role, role, dict(role, role_id="extra")]))
    drift, _ = check_audit(d, code=1)
    assert drift["health"] == "unhealthy"
    assert audit_codes(drift) == ["duplicate_org_role", "org_role_missing_definition",
                                  "duplicate_role_id", "undeclared_role_definition"]
    for fields in (dict(schema_version=True), dict(roles=[]), dict(roles=[{}]),
                   dict(organization_id=" "), dict(extra=True)):
        org_path.write_text(json.dumps(dict(org, **fields)))
        roles_path.write_text(json.dumps([None, dict(role, extra=True), dict(role, schema_version=True),
                                          dict(role, responsibilities=[" "]), dict(role, name="")]))
        codes = audit_codes(check_audit(d, code=1)[0])
        assert "invalid_organization_schema" in codes and codes.count("invalid_role_entry") == 5

    org_path.write_text(json.dumps(org))
    roles_path.write_text(json.dumps([role]))
    samples = [
        dict(id="task-1", status="waiting", claimed_by="worker-a", owner="other"),
        dict(id="task-2", claimed_at="2026-01-02T09:01:01Z", primary_worker=None, next_action=42),
        dict(id="task-3", claimed_at="2026-01-01T08:59:59Z", claimed_by="worker-b"),
        dict(id="task-4", status="archived", claimed_by="worker-a", decision_gate={}),
        dict(id="task-5", status="parked", claimed_at="bad", claimed_by="worker-a", updated_at=[]),
        dict(id="task-6", status=[], schema_version=True, artifacts=[1]),
        dict(id="task-7", claimed_by="worker-a", claimed_at="2026-01-02T09:01:00Z"),
    ]
    for i, fields in enumerate(samples):
        (tasks / f"sample-{i}.json").write_text(json.dumps(dict(task, **fields)))
    report, _ = check_audit(d, code=1)
    assert audit_codes(report) == [
        "claim_missing_timestamp", "duplicate_task_id", "unknown_task_owner", "invalid_task_schema",
        "archived_still_claimed", "claim_missing_timestamp", "invalid_timestamp", "invalid_timestamp",
        "invalid_task_schema", "invalid_task_status",
        "future_claim_timestamp", "missing_next_action", "orphan_claim_timestamp", "unassigned_active_task",
        "claim_worker_mismatch", "stale_claim", "archived_with_open_gates", "archived_without_valid_receipt"]
    for path in tasks.glob("sample-*.json"):
        path.unlink()

    receipts.mkdir()
    receipt = dict(schema_version=1, worker="worker-a", created_at=now,
                   receipt_id="receipt-1", task_id="task-1", outcome="completed",
                   artifacts=["synthetic.txt"], validation=["passed"], owner_writeback=True)
    proof = receipts / "proof.json"
    # Otherwise passing declarations cannot cover an archive with an invalid receipt.
    first.write_text(json.dumps(dict(task, status="archived")))
    invalid_receipts = [{k: v for k, v in receipt.items() if k != field} for field in receipt]
    invalid_receipts += [dict(receipt, **fields) for fields in (
        dict(schema_version=True), dict(receipt_id=" "), dict(task_id=" "), dict(worker=" "),
        dict(outcome="done"), dict(outcome=[]), dict(created_at="bad"), dict(created_at=excess_precision),
        dict(artifacts=[1]), dict(artifacts="file"), dict(validation=[False]), dict(validation="passed"),
        dict(owner_writeback=1), dict(downstream_ack=[]), dict(extra=True))]
    for record in invalid_receipts:
        proof.write_text(json.dumps(record))
        report, _ = check_audit(d, code=1)
        assert audit_codes(report) == ["invalid_receipt_schema", "archived_without_valid_receipt"], record
        assert report["findings"][0]["severity"] == "error"
    for outcome in ("blocked", "negative_result", "partial"):
        proof.write_text(json.dumps(dict(receipt, outcome=outcome)))
        assert audit_codes(check_audit(d)[0]) == ["archived_without_valid_receipt"]
    first.write_text(json.dumps(dict(task, status="archived", downstream_requires_ack=True)))
    proof.write_text(json.dumps(receipt))
    orphan = receipts / "orphan.json"
    orphan.write_text(json.dumps(dict(receipt, task_id="unknown")))
    report, output = check_audit(d, code=1)
    assert audit_codes(report) == ["duplicate_receipt_id", "invalid_completion_receipt",
                                   "archived_without_valid_receipt", "orphan_receipt"]
    assert "missing_semantic_ack" in report["findings"][1]["message"]
    orphan.unlink()
    duplicate = tasks / "duplicate.json"
    duplicate.write_text(json.dumps(task))
    assert audit_codes(check_audit(d, code=1)[0]) == [
        "duplicate_task_id", "invalid_completion_receipt", "active_with_completed_receipt",
        "archived_without_valid_receipt"]
    duplicate.unlink()
    proof.write_text(json.dumps(dict(receipt, downstream_ack={"status": "ADOPTED"})))
    assert check_audit(d)[0]["health"] == "healthy"
    alternate = d / "alternate"
    receipts.rename(alternate)
    assert check_audit(d, "--receipts", alternate)[0]["health"] == "healthy"
    for target, reason in [(first, "not_a_directory"), (receipts, "receipts_dir_not_found")]:
        check(["audit", d, "--receipts", target], 1, f"OPC_AUDIT_ERROR {target}:{reason}")
    for target in (alternate, d / "absent"):
        receipts.symlink_to(target, target_is_directory=True)
        report, _ = check_audit(d)
        assert audit_codes(report) == ["archived_without_valid_receipt", "skipped_symlink_dir"]
        assert report["summary"]["receipt_count"] == 0
        check(["audit", d, "--receipts", receipts], 1, f"OPC_AUDIT_ERROR {receipts}:skipped_symlink_dir")
        receipts.unlink()
    alternate.rename(receipts)
    for path in (org_path, roles_path, first, proof):
        target = path.with_suffix(".data")
        path.rename(target)
        path.symlink_to(target)
    report, _ = check_audit(d)
    assert audit_codes(report) == ["skipped_symlink_file"] * 4
    assert report["organization_id"] is None and report["summary"]["task_count"] == 0
    for path, body in ((org_path, "[]"), (roles_path, "{}"), (first, "{"), (proof, "null")):
        path.unlink()
        path.write_text(body)
    assert audit_codes(check_audit(d, code=1)[0]) == [
        "invalid_organization_json", "invalid_roles_json", "invalid_task_json", "invalid_receipt_json"]
    org_path.write_text(json.dumps(org))
    roles_path.unlink()
    proof.unlink()
    first.write_text(json.dumps(dict(task, id="# [demo]\n*task* | &", owner="<other>")))
    report, md = check_audit(d, code=1)
    plain, output = check_audit(d, "--format", "text", code=1)
    assert plain == report and audit_codes(report) == ["unknown_task_owner", "missing_roles_file"]
    assert r"\# \[demo\] \*task\* \| &amp;" in md and r"\<other\>" in md
    assert "# [demo] *task* | &" in output and "<other>" in output and "## " not in output


# Synthetic handoff records, labels, credentials and times only.
with tempfile.TemporaryDirectory(prefix="opc-handoff-") as tmp:
    root = Path(tmp)
    company = root / "company"
    receipts = company / "receipts"
    tasks = company / "tasks"
    flags = ["handoff", company, "--now", now]
    for reason in ("company_not_found", "tasks_dir_not_found"):
        assert run(flags, 1).startswith("OPC_HANDOFF_ERROR ")
        assert reason in run(flags + ["--format", "json"], 1)
        if not company.exists():
            company.mkdir()
    tasks.mkdir()
    receipts.mkdir()
    assert "Nothing to hand off" in run(flags + ["--fail-on-attention"], 0)
    for option, value in (("--now", "bad"), ("--recent-hours", "-1"), ("--stale-hours", "-2"),
                          ("--recent-hours", "inf"), ("--stale-hours", "nan")):
        result = json.loads(run(["handoff", company, option, value, "--json"], 1))
        assert not result["ok"] and result["messages"][0].startswith("OPC_HANDOFF_ERROR invalid_")
    assert json.loads(run(["handoff", "--format=json"], 2))["error"] == "usage_error"
    run(flags + ["--format", "bad"], 2)
    run(flags + ["--recent-hours", "bad"], 2)
    assert "--recent-hours" in run(["handoff", "--help"], 0)
    invalid = tasks / "invalid.json"
    for data, reason in (("{", "unreadable_json"), ("[]", "not_an_object"),
                         ('{"id":"x","owner":[],"status":"waiting"}', "invalid_owner")):
        invalid.write_text(data)
        assert reason in run(flags, 1)
    path = add_task(company, "task-a", next_action="finish", updated_at=now)
    invalid.write_bytes(path.read_bytes())
    assert "duplicate_id" in run(flags + ["--owner", "other"], 1)
    invalid.unlink()
    (company / "organization.json").write_text('{"organization_id":"demo"}')
    (company / "roles.json").write_text('[{"role_id":"team","name":"Team A"}]')
    edge = "2025-12-31T09:00:00Z"
    add_task(company, "w", "waiting", next_action="wait")
    add_task(company, "o", updated_at=edge, claimed_by=None, next_action="resume")
    add_task(company, "z", "waiting", updated_at="bad", decision_gate={"ask": "approve?"},
             downstream_requires_ack=True, next_action="pick *one*\n# [link](test)")
    add_task(company, "b", hard_gates_pending=["proof"], owner="other")
    add_task(company, "m", "monitoring", updated_at="2026-01-03T00:00:00Z")
    add_task(company, "p", "parked", updated_at="2025-12-31T08:59:59Z")
    add_task(company, "done", "archived", updated_at=now, downstream_requires_ack=True)
    for name, task_id, stamp in (("1", "o", edge), ("2", "b", now), ("3", "gone", now),
                                 ("4", "w", "2026-01-02T09:00:01Z"), ("5", "w", "2025-12-30T09:00:00Z"),
                                 ("6", "w", "bad")):
        (receipts / (name + ".json")).write_text(json.dumps(dict(
            schema_version=1, artifacts=[], owner_writeback=False,
            receipt_id=name, task_id=task_id, created_at=stamp, worker="tester",
            outcome="partial", validation=["tests passed"])))
    (receipts / "bad.json").write_text("{")
    (receipts / "link.json").symlink_to(receipts / "1.json")
    flags += ["--from", "Day", "--to", "Night"]
    before = snapshot(root)
    markdown = run(flags, 0)
    assert markdown == run(flags + ["--format", "markdown", "--fail-on-attention"], 1)
    assert r"pick \*one\* # \[link\]" in markdown and "## Not in flight" in markdown
    plain = run(flags + ["--format", "text"], 0)
    assert "##" not in plain and "pick *one* # [link]" in plain and "tests passed" in plain
    assert "1. b: (no next action) (other / agent)" in plain and "Do not treat" in plain
    output = run(flags + ["--json"], 0)
    assert output == run(flags + ["--format", "json"], 0)
    result = json.loads(output)
    packet = result.pop("handoff")
    assert result == dict(command="handoff", ok=True, exit_code=0, messages=markdown.splitlines())
    assert (packet["organization_id"], packet["generated_at"], packet["from"], packet["to"]) == (
        "demo", now, "Day", "Night")
    assert packet["attention_count"] == 3 and packet["redaction_count"] == 0
    for section, ids in (("open_decisions", ["b", "z"]), ("blocked_waiting", ["w", "z"]),
                         ("not_in_flight", ["m", "p"]), ("overdue", ["o", "z"]),
                         ("pending_ack", ["z"]), ("in_progress", ["b", "o", "task-a"]),
                         ("recent_changes", ["b", "done", "o", "task-a", "w"]),
                         ("next_actions", ["b", "z", "o", "w", "task-a"])):
        assert [t["id"] for t in packet[section]] == ids, section
    assert packet["next_actions"] == [
        dict(id="b", next_action=None, owner="other", worker="agent"),
        dict(id="z", next_action="pick *one* # [link](test)", owner="team", worker="agent"),
        dict(id="o", next_action="resume", owner="team", worker="shared"),
        dict(id="w", next_action="wait", owner="team", worker="agent"),
        dict(id="task-a", next_action="finish", owner="team", worker="agent")]
    assert packet["recent_changes"] == [
        dict(id=tid, status=status, updated_at=stamp, title=None)
        for tid, status, stamp in (("b", "active", "2026-01-01T09:00:00Z"), ("done", "archived", now),
                                   ("o", "active", edge), ("task-a", "active", now),
                                   ("w", "waiting", "2026-01-01T09:00:00Z"))]
    assert packet["open_decisions"][1]["decision_gate"] == {"ask": "approve?"}
    assert packet["overdue"][0]["age_hours"] == 48
    assert packet["overdue"][0]["attention_reasons"] == ["unclaimed_active", "stale"]
    assert "invalid_updated_at" in packet["overdue"][1]["attention_reasons"]
    assert packet["status_counts"] == dict(active=3, waiting=2, monitoring=1, parked=1, archived=1)
    assert packet["recent_receipts"] == [
        dict(file=name + ".json", task_id=tid, created_at=stamp, worker="tester",
             outcome="partial", validation=["tests passed"])
        for name, tid, stamp in (("1", "o", edge), ("2", "b", now), ("3", "gone", now))]
    assert packet["receipt_issues"] == [
        dict(file="3.json", task_id="gone", reason="orphan_task_id"),
        dict(file="6.json", task_id="w", reason="malformed"),
        dict(file="bad.json", reason="malformed")]
    assert packet["owners"] == [
        dict(owner="other", worker="agent", role_name=None, task_ids=["b"]),
        dict(owner="team", worker="agent", role_name="Team A", task_ids=["m", "p", "task-a", "w", "z"]),
        dict(owner="team", worker="shared", role_name="Team A", task_ids=["o"])]
    filtered = json.loads(run(flags + ["--owner", "other", "--recent-hours", "0", "--json"], 0))["handoff"]
    assert filtered["task_count"] == 1 and filtered["total_task_count"] == 8
    assert filtered["recent_changes"] == filtered["receipt_issues"] == []
    assert [r["task_id"] for r in filtered["recent_receipts"]] == ["b"]
    assert json.loads(run(flags + ["--stale-hours", "48", "--json"], 0))["handoff"]["overdue"][0]["id"] == "z"
    assert snapshot(root) == before
    dest = root / "packet"
    dest.write_text("old")
    previous = dest.stat().st_ino
    assert len(run(flags + ["--out", dest], 0).splitlines()) == 1
    assert dest.read_text() == markdown and dest.stat().st_ino != previous
    assert dest.stat().st_mode & 0o777 == 0o600
    confirmation = json.loads(run(flags + ["--out", dest, "--json"], 0))
    assert confirmation["out"] == str(dest)
    assert confirmation["messages"] == ["OPC_HANDOFF_WRITTEN " + str(dest)]
    assert dest.read_text() == output
    alias = root / "alias"
    alias.symlink_to(tasks, target_is_directory=True)
    link = root / "link"
    link.symlink_to(dest)
    before = snapshot(root)
    for target in (company / "new", alias / "new", path, root, link, root / "missing" / "new"):
        assert run(flags + ["--out", target], 1).startswith("OPC_HANDOFF_ERROR ")
    assert snapshot(root) == before

    external = root / "external.json"
    path.rename(external)
    path.symlink_to(external)
    before = snapshot(root)
    assert "unsafe_output" in run(flags + ["--out", external], 1)
    assert snapshot(root) == before
    module = runpy.run_path(str(OPC))
    write_packet = module["write_handoff"]
    for mask in (0o077, 0o000, 0o777):
        previous_mask = os.umask(mask)
        try:
            write_packet(company, dest, output)
        finally:
            os.umask(previous_mask)
        assert dest.stat().st_mode & 0o777 == 0o600
    hard = root / "hard"
    os.link(external, hard)
    for target in (hard, os.path.relpath(company) + "/../company/new"):
        assert "unsafe_output" in run(flags + ["--out", target], 1)
    assert not (company / "new").exists()
    assert hard.read_bytes() == path.read_bytes()
    before = snapshot(root)
    del before[Path(".")]  # Creating and removing a temp file changes the directory mtime.
    for operation in ("os.fchmod", "os.replace", "write"):
        with patch(operation if operation != "write" else "os.fdopen") as mocked:
            if operation == "write":
                mocked.return_value.__enter__.return_value.write.side_effect = OSError
            else:
                mocked.side_effect = OSError
            try:
                write_packet(company, dest, "replacement")
            except OSError:
                pass
            else:
                raise AssertionError(operation)
        assert {k: v for k, v in snapshot(root).items() if k != Path(".")} == before
    swapped = root / "swapped"
    def swap_target(fd, mode):
        swapped.symlink_to(dest)
    with patch("os.fchmod", side_effect=swap_target):
        try:
            write_packet(company, swapped, "replacement")
        except module["InputError"]:
            pass
        else:
            raise AssertionError("target swap ignored")
    assert swapped.is_symlink()
    swapped.unlink()
    assert {k: v for k, v in snapshot(root).items() if k != Path(".")} == before

    for option in ("--recent-hours", "--stale-hours"):
        for value in ("-inf", "-1e2", "-nan"):
            assert run(flags + [option, value], 1) == run(flags + [option + "=" + value], 1)
    unsafe = "password=alpha,beta\n\x1b[31m"
    for extra in ([], ["--format=json"], ["--format", "json"]):
        proc = subprocess.run([sys.executable, OPC, *flags, *extra, "--" + unsafe],
                              capture_output=True, text=True)
        assert proc.returncode == 2
        assert all(x not in proc.stdout + proc.stderr for x in ("alpha", "beta", "\x1b", "[31m"))
        if extra:
            assert json.loads(proc.stdout)["error"] == "usage_error" and not proc.stderr
        else:
            assert not proc.stdout and len(proc.stderr.split("error: ")[-1].splitlines()) == 1
    for command in ("lint", "status", "verify", "failover", "continuation", "brief", "review", "portfolio"):
        proc = subprocess.run([sys.executable, OPC, command, "--format", "json", "--unknown"],
                              capture_output=True)
        assert proc.returncode == 2 and not proc.stdout and b"usage:" in proc.stderr
    for extra in ([], ["--json"]):
        confirmation = run(flags + ["--out", root / unsafe] + extra, 0)
        assert all(x not in confirmation for x in ("alpha", "beta", "\x1b", "\\u001b"))
        assert len(confirmation.splitlines()) == 1
        if extra:
            data = json.loads(confirmation)
            assert data["messages"] == ["OPC_HANDOFF_WRITTEN " + data["out"]]

    os.mkfifo(invalid)
    assert "not_a_file" in run(flags, 1)
    invalid.unlink()
    with invalid.open("wb") as stream:
        stream.truncate(16 * 1024 * 1024 + 1)
    assert "too_large" in run(flags, 1)
    invalid.write_bytes(b"\xff")
    assert "UnicodeDecodeError" in run(flags, 1)
    for depth in (65, 550, 1500):
        invalid.write_text('{"decision_gate":' + '{"a":' * depth + '1' + '}' * (depth + 1))
        assert run(flags, 1) == "OPC_HANDOFF_ERROR nesting_too_deep\n"
    invalid.unlink()

    complete = dict(schema_version=1, receipt_id="demo", task_id="o", worker="tester",
                    outcome="completed", artifacts=["artifact"], validation=["passed"],
                    owner_writeback=True, created_at=now)
    probe = receipts / "probe.json"
    for field in complete:
        probe.write_text(json.dumps({k: v for k, v in complete.items() if k != field}))
        checked = json.loads(run(flags + ["--json"], 0))["handoff"]
        assert checked["recent_receipts"] == packet["recent_receipts"]
        assert checked["receipt_issues"] == packet["receipt_issues"] + [
            dict(file=probe.name, task_id=None if field == "task_id" else "o", reason="malformed")]
    for changes, reason in ((dict(schema_version=True), "malformed"), (dict(extra=True), "malformed"),
                            (dict(artifacts=[1]), "malformed"), (dict(owner_writeback=1), "malformed"),
                            (dict(task_id="z"), "false_completion"), (dict(validation=[]), "false_completion"),
                            (dict(owner_writeback=False), "false_completion")):
        probe.write_text(json.dumps(dict(complete, **changes)))
        checked = json.loads(run(flags + ["--json"], 0))["handoff"]
        assert checked["recent_receipts"] == packet["recent_receipts"]
        assert checked["receipt_issues"][-1]["reason"] == reason
    probe.write_text(json.dumps(dict(complete, worker="Bearer hidden", validation=["password=hidden"])))
    ordinary = ["review-release-documentation-draft", "review_release_documentation_draft_2026",
                "ab12" * 8, "aB0+" * 8]
    masked_ids = ["sk-synthetic-one", "sk-synthetic-two", "aZ9P3jWi48NHJxbA7Us0nMCQ85zYh1Lp"]
    for name in ordinary + masked_ids:
        add_task(company, name, decision_gate={"sk-b": "second", "sk-a": "first",
                                              "[redacted-key-1]": "literal", "normal": "retain"})
    checked = json.loads(run(flags + ["--json"], 0))["handoff"]
    expected = ordinary + ["[redacted]#" + hashlib.sha256(i.encode()).hexdigest()[:10] for i in masked_ids]
    gates = {item["id"]: item["decision_gate"] for item in checked["open_decisions"] if item["id"] in expected}
    assert gates == {i: {"[redacted-key-1]": "literal", "[redacted-key-2]": "first",
                         "[redacted-key-3]": "second", "normal": "retain"} for i in expected}
    assert checked["recent_receipts"][-1]["validation"] == ["password=[redacted]"]

    secrets = ["sk-demo123", "ghp_demo123", "github_pat_demo", "xoxb-demo", "AKIA1234567890123456",
               "https://demoUser:demoPass@example.invalid", "/" + "home/Demo Name/privateTail",
               "/" + "Users/Demo Name/privateTail", "C:" + r"\Users\Demo Name\privateTail"]
    assignments = [key + "=hidden,beta;gamma&delta" for key in ("password", "passwd", "secret", "token",
                                                               "api_key", "apikey", "private_key")]
    add_task(company, "secret-demo", decision_gate={"nested": [{"TOKEN": "hidden value"}],
             "samples": secrets + assignments}, title="🔑\ud800\n# attack",
             next_action='authorization: Bearer hidden "password": "hidden space"')
    for fmt in ("markdown", "text", "json"):
        masked = run(flags + ["--format", fmt], 0)
        assert all(secret not in masked for secret in secrets + masked_ids + [
            "hidden", "space", "\n# attack", "beta", "gamma", "delta", "demoUser", "demoPass",
            "Demo Name", "privateTail"])
        assert "redacted" in masked and "path" in masked
    assert json.loads(masked)["handoff"]["redaction_count"] >= len(secrets) + len(assignments) + 5

def init_result(args, code=0):
    proc = subprocess.run([sys.executable, OPC, *args], capture_output=True)
    assert proc.returncode == code and not proc.stderr and len(proc.stdout.splitlines()) == 1, proc
    result = json.loads(proc.stdout)
    assert result["command"] == "init" and result["exit_code"] == code and result["ok"] == (code == 0)
    assert result["messages"]
    if code:
        assert all(line.startswith("OPC_INIT_ERROR ") for line in result["messages"])
    else:
        assert result["init"]["self_check"] is True
        return result["init"]


# All example companies, tasks and timestamps here are synthetic.
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp).resolve()
    target = root / "nested" / "Sample Co"
    stamp = "2026-01-02T03:04:05Z"
    for readme in ("README.md", "README.en.md"):
        prefix = "python3 scripts/opc.py init demo-company"
        examples = [line for line in (ROOT / readme).read_text().splitlines() if line.startswith(prefix)]
        assert examples == [f"{prefix} --now {stamp}{suffix}" for suffix in ("", " --apply")]

    for fmt in ("markdown", "text"):
        spaced = root / "demo  co"
        output = run(["init", spaced, "--format", fmt], 0)
        assert next(line for line in output.splitlines() if line.startswith("target: ")).endswith("/demo  co")
        escaped = run(["init", root / "demo\nco", "--format", fmt], 0)
        assert (r"demo\\nco" if fmt == "markdown" else r"demo\nco") in escaped

    flags = ["init", target, "--now", stamp]
    preview = init_result(["--json", *flags])
    assert preview["mode"] == "dry-run" and not preview["applied"]
    assert preview["organization_id"] == "sample-co" and preview["target"] == str(target)
    assert preview["roles"] == ["ops", "product", "research", "content"]
    assert preview["starter_task_id"] == "first-milestone"
    assert preview["directories"] == ["tasks/", "receipts/"]
    assert preview == init_result(flags + ["--json"])
    assert run(flags, 0).startswith("# OPC init\nmode: dry-run")
    plain = run(flags + ["--format", "text"], 0)
    assert plain.startswith("OPC init\n") and "--apply" in plain and "tasks/first-milestone.json" in plain
    assert not list(root.iterdir())
    result = init_result(flags + ["--apply", "--json"])
    assert result == dict(preview, mode="apply", applied=True)
    assert {f["path"] for f in result["files"]} == {"organization.json", "roles.json", "tasks/first-milestone.json"}
    for folder in (target.parent, target, target / "tasks", target / "receipts"):
        assert folder.stat().st_mode & 0o777 == 0o700
    for item in result["files"]:
        info = (target / item["path"]).stat()
        assert info.st_mode & 0o777 == 0o600 and info.st_size == item["bytes"]
    assert not list((target / "receipts").iterdir())
    task = json.loads((target / "tasks/first-milestone.json").read_text())
    assert task == dict(schema_version=1, id="first-milestone", title="First company milestone",
                        status="active", owner="ops", primary_worker="worker-a", claimed_by=None,
                        claimed_at=None, next_action=task["next_action"], updated_at=stamp, artifacts=[],
                        decision_gate=None, hard_gates_pending=[], downstream_requires_ack=False)
    assert task["next_action"].strip()

    custom = root / "custom"
    custom.mkdir()
    custom.chmod(0o750)
    options = ["init", custom, "--org-id", "demo", "--roles", "qa_team,design-lead", "--worker", "worker-b",
               "--starter-task-id", "pilot", "--starter-task-title", "Synthetic pilot", "--starter-task-owner",
               "design-lead"]
    run(options, 0)
    assert not list(custom.iterdir())
    applied = run(options + ["--apply"], 0)
    assert "mode: apply" in applied
    assert "- tasks/pilot.json\n\nNext commands:\n```bash\npython3 " in applied
    assert applied.endswith("\n```\n")
    plain = run(["init", root / "plain", "--apply", "--format", "text"], 0)
    assert "```" not in plain and "Next commands:\n    python3 " in plain
    assert all("opc.py " + cmd in applied for cmd in ("lint", "status", "audit", "brief"))
    assert custom.stat().st_mode & 0o777 == 0o750
    assert json.loads((custom / "organization.json").read_text()) == dict(
        schema_version=1, organization_id="demo", roles=["qa_team", "design-lead"])
    roles = json.loads((custom / "roles.json").read_text())
    assert [role["owner"] for role in roles] == ["qa_team-owner", "design-lead-owner"]
    assert roles[1]["name"] == "Design Lead"
    task = json.loads((custom / "tasks/pilot.json").read_text())
    assert (task["id"], task["title"], task["owner"], task["primary_worker"]) == (
        "pilot", "Synthetic pilot", "design-lead", "worker-b")
    assert len(task["updated_at"]) == 20 and task["updated_at"].endswith("Z")

    empty = root / "empty"
    for option, value in (("--worker", "worker-a"), ("--starter-task-id", "first-milestone"),
                          ("--starter-task-title", "First company milestone"), ("--starter-task-owner", "ops"),
                          ("--now", stamp)):
        check(["init", empty, "--no-starter-task", option, value, "--apply"], 1,
              "OPC_INIT_ERROR starter_task_option_conflict")
        assert not empty.exists()
    result = init_result(["--json", "init", empty, "--no-starter-task", "--apply"])
    assert result["starter_task_id"] is None and len(result["files"]) == 2
    for folder in ("tasks", "receipts"):
        assert not list((empty / folder).iterdir())
    for workspace in (target, custom, empty):
        for cmd in ("lint", "status", "brief", "review", "audit", "handoff", "portfolio"):
            run([cmd, workspace] + (["--fail-on-warnings"] if cmd == "audit" else []), 0)

    occupied = root / "occupied"
    occupied.mkdir()
    marker = occupied / ".keep"
    marker.write_text("unchanged")
    real = root / "real"
    real.mkdir()
    link = root / "link"
    link.symlink_to(real)
    broken = root / "broken"
    broken.symlink_to(root / "missing")
    for dest in (occupied, marker, marker / "child", target, link, link / "child",
                 link / ".." / "unused", broken, root / "tasks"):
        init_result(["init", dest, "--json"], 1)
        init_result(["--json", "init", dest, "--apply"], 1)
    assert list(occupied.iterdir()) == [marker] and marker.read_text() == "unchanged"
    assert not list(real.iterdir()) and not (root / "missing").exists()
    assert not (root / "unused").exists()
    sibling = real / ".." / "sibling"
    assert init_result(["init", sibling, "--json"])["organization_id"] == "sibling"
    assert not sibling.exists()
    bad = root / "bad"
    for option, value in (("--org-id", ""), ("--org-id", "bad id"), ("--org-id", "bad/path"),
                          ("--roles", ""), ("--roles", "ops,ops"), ("--roles", "a,,b"),
                          ("--roles", "ops,QA"), ("--roles", "a" * 65), ("--worker", " "),
                          ("--starter-task-id", "../escape"), ("--starter-task-id", "x\\y"),
                          ("--starter-task-owner", "unknown"), ("--now", "2026-02-30T00:00Z"),
                          ("--now", "2026-01-01T00:00:00.1234567Z"), ("--format", "html")):
        init_result(["init", bad, "--json", "--apply", option, value], 1)
    init_result(["--json", "init"], 1)
    assert run(["init", bad, "--app"], 1).startswith("OPC_INIT_ERROR ")
    assert not bad.exists()
    module = runpy.run_path(str(OPC))
    for capability in ("O_DIRECTORY", "O_NOFOLLOW", "fchmod", "supports_dir_fd", "supports_fd"):
        with patch.object(os, capability, set() if capability.startswith("supports") else None):
            try:
                module["require_init_platform"]()
            except module["InputError"] as exc:
                assert str(exc) == "unsupported_platform"
            else:
                raise AssertionError(capability)
    script = "import os, runpy, sys; del os.O_NOFOLLOW; sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')"
    unsupported = subprocess.run([sys.executable, "-c", script, OPC, "init", bad, "--apply"], capture_output=True)
    assert unsupported.returncode == 1 and not unsupported.stderr and not bad.exists()
    assert unsupported.stdout == b"OPC_INIT_ERROR unsupported_platform\n"

    for dest in (real, bad / "child"):
        original_link = os.link

        def fail_second_link(src, dst, **kwargs):
            if dst == "organization.json":
                raise OSError("synthetic failure")
            return original_link(src, dst, **kwargs)

        with patch.object(os, "link", side_effect=fail_second_link):
            try:
                module["init_workspace"](dest, {"roles.json": b"[]", "organization.json": b"{}"}, True)
            except OSError as exc:
                assert str(exc) == "synthetic failure"
            else:
                raise AssertionError("expected rollback")
        assert not list(real.iterdir()) and not bad.exists()

    def concurrent_link(src, dst, **kwargs):
        (real / dst).write_text("keep")
        return original_link(src, dst, **kwargs)

    with patch.object(os, "link", side_effect=concurrent_link):
        try:
            module["init_workspace"](real, {"roles.json": b"[]"}, True)
        except FileExistsError:
            pass
        else:
            raise AssertionError("concurrent file replaced")
    assert list(real.iterdir()) == [real / "roles.json"]
    assert (real / "roles.json").read_text() == "keep"

# Synthetic lifecycle records and reference times only.
def task_result(args, code=0, leading=False):
    flags = ["--json", "task", *args] if leading else ["task", *args, "--json"]
    proc = subprocess.run([sys.executable, OPC, *flags], capture_output=True)
    assert proc.returncode == code and not proc.stderr and len(proc.stdout.splitlines()) == 1, (flags, proc)
    result = json.loads(proc.stdout)
    assert result["command"] == "task" and result["ok"] == (code == 0) and result["exit_code"] == code
    if code == 1:
        assert all(line.startswith("OPC_TASK_REJECT ") for line in result["messages"]), result
    elif code == 2:
        assert result["error"] == "usage_error"
    return result


with tempfile.TemporaryDirectory(prefix="opc-synthetic-task-") as tmp:
    root = Path(tmp).resolve()
    workspace = root / "demo"
    run(["init", workspace, "--no-starter-task", "--apply"], 0)
    tasks, receipts = workspace / "tasks", workspace / "receipts"
    tasks.rmdir()
    receipts.rmdir()
    stamp = "2026-01-02T03:04:05Z"
    gate = dict(schema_version=1, gate_id="check", kind="human_approval", status="OPEN", evidence=["draft"])
    add = ["add", workspace, "--id", "demo", "--owner", "ops", "--next-action", "Draft"]
    update = ["update", workspace, "demo"]
    fail = ["failover", workspace, "demo", "--to-worker", "second"]
    receipt = ["receipt", workspace, "demo", "--receipt-id", "done", "--worker", "second", "--outcome"]
    completed = receipt + ["completed"]
    proof = ["--artifact", "report", "--validation", "Reviewed", "--owner-writeback"]
    task_file = tasks / "demo.json"
    receipt_file = receipts / "done.json"

    def reject_change(flags, reason="", code=1):
        original = snapshot(root)
        result = task_result([*flags, "--apply"], code)
        assert reason in " ".join(result["messages"]), result
        assert original == snapshot(root)
        return result["messages"]

    def apply_preview(flags, path):
        flags = [*flags, "--now", stamp]
        original = snapshot(root)
        preview = task_result(flags, leading=True)
        assert preview == task_result(flags)
        assert preview["mode"] == "dry-run" and not preview["applied"]
        assert preview["path"] == str(path) and preview["action"] == flags[0]
        output = run(["task", *flags], 0)
        assert output == "\n".join(preview["messages"]) + "\n" and str(path) in output
        field = "receipt" if flags[0] == "receipt" else "task"
        inode = path.stat().st_ino if path.exists() else None
        if inode is None:
            assert json.loads(output.split("\n", 1)[1]) == preview[field]
        else:
            assert "\n--- " in output and "\n+++ " in output and "\n@@ " in output
        assert original == snapshot(root)
        result = task_result([*flags, "--apply"])
        assert result["mode"] == "apply" and result["applied"]
        assert path.stat().st_ino != inode and path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700 and not list(path.parent.glob(".opc-*"))
        assert json.loads(path.read_text()) == preview[field] == result[field]
        return result[field]

    reject_change(add + ["--claim"], "claim_requires_worker")
    reject_change(add + ["--owner", "missing"], "unknown_task_owner")
    for bad_id in ("../outside", "", "a" * 65, ".hidden", "a/b"):
        reject_change(add + ["--id", bad_id], "invalid_task_id")
        reject_change(completed + ["--receipt-id", bad_id], "invalid_receipt_id")
    for flag, value in (("--worker", " "), ("--title", "\n"), ("--next-action", ""),
                        ("--artifact", "x\t"), ("--hard-gate", " "), ("--now", "yesterday"),
                        ("--now", "2026-01-01T00:00:00.1234567Z")):
        reject_change(add + [flag, value], "invalid_")
    for value in ("{", "[]", '{"reason":"check"}', json.dumps(dict(gate, extra=True)),
                  json.dumps(dict(gate, schema_version=True)), json.dumps(dict(gate, gate_id="")),
                  json.dumps(dict(gate, evidence=[1])), json.dumps(dict(gate, kind="other")),
                  json.dumps(dict(gate, status="other"))):
        reject_change(add + ["--decision-gate", value], "invalid_")
    reject_change(add + ["--app"], code=2)
    reject_change(add + ["--status", "archived"], code=2)
    for flags in (update + ["--title", "test"], fail, completed):
        reject_change(flags, "task_not_found")
    assert not tasks.exists() and not receipts.exists()

    # Closed stdout must fail before directory creation, even in JSON mode.
    for flags in (update, add + ["--json"], add + ["--apply"], add + ["--apply", "--json"]):
        proc = subprocess.run([sys.executable, OPC, "task", *flags], capture_output=True,
                              preexec_fn=lambda: os.close(1))
        assert proc.returncode == 1 and proc.stderr == b"OPC_OUTPUT_ERROR stdout_unavailable\n", proc
    assert not tasks.exists()
    closed = io.StringIO()
    closed.close()
    for stream in (None, closed, io.StringIO()):
        with patch.object(sys, "stdout", stream), patch.object(sys, "stderr", io.StringIO()) as err:
            if stream is not None and not stream.closed:
                with patch.object(stream, "write", side_effect=BrokenPipeError):
                    assert module["emit"](module["argparse"].Namespace(json=False), 0, ["result"]) == 1
            else:
                assert module["reject"](module["argparse"].Namespace(cmd="task", json=False), ["bad"]) == 1
            assert "stdout_unavailable" in err.getvalue()

    separators = "a\u2028b\u2029c"
    unicode_gate = json.dumps(dict(gate, evidence=[separators]))
    preview = task_result(add + ["--decision-gate", unicode_gate])
    assert json.loads("\n".join(preview["messages"][1:])) == preview["task"]
    first = apply_preview(add + ["--worker", "first", "--claim", "--artifact", "draft", "--hard-gate", "check",
                                 "--artifact", "draft", "--hard-gate", "check",
                                 "--downstream-requires-ack", "--decision-gate", json.dumps(gate)], task_file)
    assert first["artifacts"] == ["draft"] and first["hard_gates_pending"] == ["check"]
    for flags, reason in ((["--remove-artifact", "absent"], "artifact_not_found"),
                          (["--clear-hard-gate", "absent"], "hard_gate_not_found"),
                          (["--status", "active"], "no_effective_change"),
                          (["--add-artifact", "draft"], "no_effective_change"),
                          (["--add-hard-gate", "check"], "no_effective_change"),
                          (["--claim-by", "other"], "claim_worker_mismatch"),
                          (["--worker", "other"], "claim_worker_mismatch"),
                          (["--clear-worker"], "claim_worker_mismatch")):
        reject_change(update + flags, reason)
    original_task = task_file.read_bytes()
    task_file.write_text(json.dumps(dict(first, decision_gate={"extra": 1})))
    for flags in (update + ["--title", "Edit"], fail, receipt + ["partial"]):
        reject_change(flags, "invalid_decision_gate")
    assert task_result(update + ["--clear-decision-gate"])["task"]["decision_gate"] is None
    assert task_result(update + ["--decision-gate", unicode_gate])["task"]["decision_gate"]["evidence"] == [separators]
    legacy_task = dict(first, title="", artifacts=[""], hard_gates_pending=[""],
                       decision_gate=dict(gate, evidence=[separators]), claimed_by=None, claimed_at=None)
    task_file.write_text(json.dumps(legacy_task, ensure_ascii=False, indent=2))
    diff = task_result(update + ["--status", "waiting"])
    assert diff["task"]["title"] == "" and diff["task"]["artifacts"] == diff["task"]["hard_gates_pending"] == [""]
    diff = task_result(update + ["--decision-gate", json.dumps(dict(gate, evidence=[separators + "!"]))])
    for prefix in "+-":
        assert any(line.startswith(prefix) and separators in line for line in diff["messages"])
    reject_change(update + ["--release-claim"], "no_effective_change")
    for flag in ("--title", "--add-artifact", "--add-hard-gate"):
        reject_change(update + [flag, ""], "invalid_")
    repaired = task_result(update + ["--remove-artifact", "", "--clear-hard-gate", "", "--title", "Fixed"])["task"]
    assert repaired["artifacts"] == repaired["hard_gates_pending"] == [] and repaired["title"] == "Fixed"
    nested = "[" * 63 + "0" + "]" * 63
    task_file.write_text(json.dumps(dict(first, extra=json.loads(nested))))
    assert task_result(update + ["--title", "Boundary"])["ok"]
    task_file.write_text(json.dumps(dict(first, extra=[json.loads(nested)])))
    reject_change(fail, "nesting_too_deep")
    task_file.write_bytes(original_task)
    assert first["claimed_by"] == "first" and first["claimed_at"] == first["updated_at"] == stamp
    assert first["decision_gate"] == gate and first["downstream_requires_ack"]
    reject_change(add, "duplicate_task_id")
    reject_change(update, "no_mutation")
    reject_change(update + ["--status", "archived"], "archived_but_claimed")
    reject_change(update + ["--decision-gate", "{}"], "invalid_decision_gate")
    reject_change(update + ["--add-artifact", "draft", "--remove-artifact", "draft"], "conflicting")
    for conflict in (["--worker", "one", "--clear-worker"], ["--claim-by", "one", "--release-claim"],
                     ["--decision-gate", "{}", "--clear-decision-gate"],
                     ["--downstream-requires-ack", "--no-downstream-requires-ack"]):
        reject_change(update + conflict, code=2)
    reject_change(fail + ["--to-worker", "first"], "same_worker")
    reject_change(fail + ["--to-worker", " "], "invalid_")
    alternate = tasks / "alternate.json"
    task_file.rename(alternate)
    reject_change(add, "duplicate_task_id")
    shutil.copyfile(alternate, task_file)
    for flags in (update + ["--title", "test"], fail, completed):
        reject_change(flags, "duplicate_task_id")
    task_file.write_text(json.dumps(dict(first, id="different")))
    reject_change(add, "duplicate_task_id")
    task_file.unlink()
    updated = apply_preview(update + ["--title", "Report", "--worker", "drafting", "--claim-by", "drafting",
                                      "--remove-artifact", "draft", "--add-artifact", "report",
                                      "--clear-hard-gate", "check", "--add-hard-gate", "review",
                                      "--clear-decision-gate", "--status", "waiting"], alternate)
    assert updated["claimed_by"] == updated["primary_worker"] == "drafting"
    assert updated["artifacts"] == ["report"] and updated["hard_gates_pending"] == ["review"]
    assert updated["decision_gate"] is None and updated["title"] == "Report"
    released = task_result(update + ["--clear-worker", "--release-claim", "--no-downstream-requires-ack"])["task"]
    assert released["claimed_by"] is released["claimed_at"] is released["primary_worker"] is None
    assert released["downstream_requires_ack"] is False
    unclaimed = task_result(fail)["task"]
    assert unclaimed["claimed_by"] is unclaimed["claimed_at"] is None
    switched = apply_preview(fail + ["--claim", "--next-action", "Check report"], alternate)
    assert switched == dict(updated, primary_worker="second", claimed_by="second", claimed_at=stamp,
                            next_action="Check report")
    assert not task_file.exists()

    errors = reject_change(completed)
    assert [line.split()[-1] for line in errors] == [
        "missing_artifact", "missing_validation", "missing_owner_writeback", "missing_semantic_ack"]
    reject_change(completed + proof, "missing_semantic_ack")
    for ack in ("{", "[]", '{"status":"UNKNOWN"}', '{"status":NaN}'):
        reject_change(completed + proof + ["--downstream-ack", ack])
    reject_change(completed + proof + ["--no-owner-writeback"], code=2)
    for flag in ("--artifact", "--validation", "--worker"):
        reject_change(receipt + ["blocked", flag, " "], "invalid_")
    for outcome in ("blocked", "partial", "negative_result"):
        assert task_result(receipt + [outcome])["receipt"]["owner_writeback"] is False
    unknown_ack = ["--downstream-ack", '{"status":"UNKNOWN"}']
    assert task_result(receipt + ["partial"] + unknown_ack)["ok"]
    reject_change(completed + proof + unknown_ack, "missing_semantic_ack")
    ack_flags = completed + proof + ["--downstream-ack"]
    reject_change(ack_flags + [json.dumps(dict(status="ADOPTED", detail=json.loads(nested)))], "nesting_too_deep")
    boundary = dict(status="ADOPTED", detail=json.loads(nested[1:-1]))
    assert task_result(ack_flags + [json.dumps(boundary)])["receipt"]["downstream_ack"] == boundary
    for status in ("ADOPTED", "REJECTED", "DEFERRED", "DUPLICATE"):
        accepted = completed + proof + ["--downstream-ack", json.dumps(dict(status=status))]
        assert task_result(accepted)["receipt"]["downstream_ack"]["status"] == status
    assert not receipts.exists()
    task_snapshot = snapshot(tasks)
    done = apply_preview(completed + proof + ["--downstream-ack", '{"status":"ADOPTED"}'], receipt_file)
    assert task_snapshot == snapshot(tasks)
    schema = json.loads((ROOT / "schemas/receipt.schema.json").read_text())
    assert set(done) == set(schema["required"]) | {"downstream_ack"}
    assert done["created_at"] == stamp and done["owner_writeback"] is True
    reject_change(receipt + ["partial"], "duplicate_receipt_id")
    renamed = receipts / "renamed.json"
    receipt_file.rename(renamed)
    reject_change(receipt + ["partial"], "duplicate_receipt_id")
    receipt_file.write_text(json.dumps(dict(done, receipt_id="other")))
    reject_change(receipt + ["partial"], "duplicate_receipt_id")
    receipt_file.unlink()
    renamed.rename(receipt_file)
    # Policy changes check every matching completion regardless of filename.
    original_task = alternate.read_bytes()
    alternate.write_text(json.dumps(dict(switched, downstream_requires_ack=False)))
    enable = update + ["--downstream-requires-ack"]
    history = receipts / "history.json"
    historical = dict(done, receipt_id="earlier", downstream_ack=None)
    history.write_text(json.dumps(dict(historical, task_id="another")))
    assert task_result(enable)["ok"]
    history.write_text(json.dumps(dict(historical, outcome="partial")))
    assert task_result(enable)["ok"]
    history.write_text(json.dumps(historical))
    reason = "ack_policy_breaks_existing_receipt"
    assert reason in task_result(enable, 1)["messages"][0]
    reject_change(enable, reason)
    history.unlink()
    alternate.write_bytes(original_task)
    task_result(update + ["--release-claim", "--status", "archived", "--clear-hard-gate", "review",
                          "--now", stamp, "--apply"])
    for cmd in ("lint", "status", "brief", "review", "audit", "handoff", "portfolio"):
        options = {"review": ["--fail-on-issues"], "audit": ["--fail-on-warnings"]}.get(cmd, [])
        assert json.loads(run([cmd, workspace, "--json", *options], 0))["ok"]
    check(["verify", "--task", alternate, "--receipt", receipt_file], 0,
          "OPC_VERIFY_PASS", scope="declarations_only")

    for filename in ("organization.json", "roles.json"):
        path = workspace / filename
        original = path.read_bytes()
        path.write_text("[]" if filename == "roles.json" else "{}")
        reject_change(fail)
        path.write_bytes(original)
    for path, flags in ((workspace, fail), (workspace / "organization.json", fail),
                        (workspace / "roles.json", fail), (tasks, fail), (alternate, fail),
                        (receipts, receipt + ["partial"]), (receipt_file, receipt + ["partial", "--receipt-id", "new"])):
        moved = root / "original"
        path.rename(moved)
        path.symlink_to(moved)
        reject_change(flags)
        path.unlink()
        moved.rename(path)
    alias = root / "alias"
    alias.symlink_to(workspace)
    reject_change(["failover", alias / ".." / "demo", "demo", "--to-worker", "third"])
    reject_change(["add", root / "absent", *add[2:]])

    # Simulate a competing creation and a failed replacement after writing the temporary file.
    from contextlib import ExitStack
    with ExitStack() as handles:
        directory = module["open_dir"](handles, None, tasks)
        original = snapshot(tasks)
        for operation, previous in (("link", None), ("replace", alternate.stat()), ("fsync", alternate.stat())):
            failure = FileExistsError() if operation == "link" else OSError()
            with patch.object(os, operation, side_effect=failure), ExitStack() as rollback:
                try:
                    module["write_record"](directory, alternate.name, b"{}", rollback, previous)
                except OSError as exc:
                    assert exc is failure
                else:
                    raise AssertionError(operation)
            assert snapshot(tasks).keys() == original.keys()
            assert snapshot(tasks)[alternate.relative_to(tasks)] == original[alternate.relative_to(tasks)]

    # Observe directory entries at sync time for mkdir, link and replace.
    with ExitStack() as handles, ExitStack() as rollback:
        parent = module["open_dir"](handles, None, root)
        synced = []

        def observe_sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                synced.append((fd, sorted(os.listdir(fd))))

        with patch.object(os, "fsync", side_effect=observe_sync):
            directory = module["create_dir"](handles, rollback, parent, "published")
            target = root / "published" / "record.json"
            module["write_record"](directory, target.name, b"{}", rollback)
            module["write_record"](directory, target.name, b"[]", rollback, target.stat())
        assert synced == [(parent, sorted(os.listdir(root))), (directory, [target.name]), (directory, [target.name])]
        for number in (errno.EINVAL, errno.EBADF, errno.EPERM):
            with patch.object(os, "fsync", side_effect=OSError(number, "unsupported")):
                module["sync_directory"](directory)
        with patch.object(os, "fsync", side_effect=OSError(errno.EIO, "failed")):
            try:
                module["sync_directory"](directory)
            except module["InputError"] as exc:
                assert str(exc) == "directory_sync_failed"
            else:
                raise AssertionError("directory sync failure ignored")

legacy = subprocess.run([sys.executable, OPC, "unknown"], capture_output=True)
assert legacy.returncode == 2 and not legacy.stdout
usage = b" ".join(legacy.stderr.split())
assert b"usage: opc [-h]" in usage
assert b"{lint,status,verify,failover,continuation,brief,review,portfolio} ..." in usage

print("OPC_TEST_OK")
