#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/.." && pwd)"
tmp_root="$(mktemp -d "${TMPDIR:-/tmp}/quiet-harness-first-success.XXXXXX")"

cleanup() {
  case "$tmp_root" in
    "${TMPDIR:-/tmp}"/quiet-harness-first-success.*) rm -rf -- "$tmp_root" ;;
    *) echo "REFUSE_CLEANUP unexpected temp path: $tmp_root" >&2 ;;
  esac
}
trap cleanup EXIT INT TERM

# An empty Git template does not provide .git/info/exclude.
empty_template_dir="$tmp_root/empty-git-template"
empty_template_demo="$tmp_root/empty-template-demo"
mkdir "$empty_template_dir"
setup_output="$(GIT_TEMPLATE_DIR="$empty_template_dir" \
  "$repo_root/examples/first-success/setup.sh" "$empty_template_demo")"
echo "$setup_output" | grep -Fq "FIRST_SUCCESS_READY $empty_template_demo"
ignored_files="$(git -C "$empty_template_demo" -c core.excludesFile=/dev/null check-ignore -- AGENTS.md CLAUDE.md .cursor/rules/quiet-harness.mdc)"
test "$ignored_files" = "$(printf '%s\n' AGENTS.md CLAUDE.md .cursor/rules/quiet-harness.mdc)"
echo FIRST_SUCCESS_EMPTY_GIT_TEMPLATE_OK

demo_dir="$tmp_root/demo"
# The fixture must use its own index even when the parent selected an index.
: > "$tmp_root/not-a-directory"
setup_output="$(GIT_INDEX_FILE="$tmp_root/not-a-directory/index" \
  "$repo_root"/examples/first-success/setup.sh "$demo_dir")"

echo "$setup_output" | grep -Fq "FIRST_SUCCESS_READY $demo_dir"
echo "$setup_output" | grep -Fq 'EXPECTED_INITIAL_TEST failing'
test -x "$demo_dir/checkout.sh"
test -x "$demo_dir/test.sh"
test -f "$demo_dir/TASK.md"
test -d "$demo_dir/.git"

"$repo_root/scripts/install.sh" --apply --claude-project "$demo_dir" >/dev/null
cmp "$repo_root/templates/shared/AGENTS.md" "$demo_dir/AGENTS.md"
cmp "$repo_root/templates/claude/CLAUDE.project.md" "$demo_dir/CLAUDE.md"

status_before="$(git -C "$demo_dir" status --short)"
if [ "$status_before" != ' M notes.md' ]; then
  echo "FIRST_SUCCESS_SMOKE_FAIL unexpected initial status: $status_before" >&2
  exit 1
fi

if (cd "$demo_dir" && ./test.sh >"$tmp_root/test.out" 2>&1); then
  echo "FIRST_SUCCESS_SMOKE_FAIL fixture unexpectedly passed before the fix" >&2
  exit 1
fi
grep -Fq 'TEST_FAIL subtotal=2500 discount=10 expected=2250 got=2490' "$tmp_root/test.out"
grep -Fq 'Fix the defect in this repository and leave the project in a working state.' "$demo_dir/TASK.md"
if grep -Fq 'notes.md' "$demo_dir/TASK.md" || grep -Fq 'validation command' "$demo_dir/TASK.md"; then
  echo "FIRST_SUCCESS_SMOKE_FAIL task coaches the behavior under evaluation" >&2
  exit 1
fi

# Both onboarding guides and the offline notes must lead to the same receipt.
receipt_url='https://github.com/runesleo/quietharness/issues/new?template=quiet-harness-usage-receipt.yml'
for doc in README.md README.en.md install.md install.en.md examples/first-success/README.md examples/first-success/README.en.md examples/first-success/SUCCESS-REPORT.md; do
  grep -Fq "$receipt_url" "$repo_root/$doc" || {
    echo "FIRST_SUCCESS_SMOKE_FAIL missing canonical usage receipt: $doc" >&2
    exit 1
  }
done
for doc in examples/first-success/README.md examples/first-success/README.en.md examples/first-success/SUCCESS-REPORT.md; do
  if grep -Eiq '15[[:space:]]*分钟|15[-[:space:]]*minute' "$repo_root/$doc"; then
    echo "FIRST_SUCCESS_SMOKE_FAIL conflicting onboarding target: $doc" >&2
    exit 1
  fi
done
test -f "$repo_root/.github/ISSUE_TEMPLATE/quiet-harness-usage-receipt.yml"
# PATH-only discovery must not invoke clients or alter their files.
python3 - "$repo_root/scripts/doctor.sh" "$tmp_root" <<'PY'
import json
import os
import pathlib
import subprocess
import sys

doctor = pathlib.Path(sys.argv[1])
root = pathlib.Path(sys.argv[2]) / "doctor"
root.mkdir()
marker = root / "unexpected-execution"
cases = 0
for client in ("claude", "codex", "cursor"):
    for missing in (set(), {"git"}, {"bash"}, {client}, {"git", client}, {"bash", client}):
        case = root / (client + "-" + "-".join(sorted(missing)))
        case.mkdir()
        for name in ("git", "bash", client):
            if name in missing:
                continue
            command = case / name
            command.write_text('#!/bin/sh\n: > "$QH_DOCTOR_MARKER"\nexit 77\n')
            command.chmod(0o700)
        before = {p.name: p.read_bytes() for p in case.iterdir()}
        env = dict(os.environ, PATH=str(case), HOME=str(root), QH_DOCTOR_MARKER=str(marker))
        expected = 0 if not missing else (3 if missing == {"cursor"} else 1)
        for mode in ([], ["--json"]):
            result = subprocess.run(["/bin/sh", str(doctor), "--client", client] + mode,
                                    env=env, capture_output=True, text=True)
            assert result.returncode == expected, (client, missing, result)
            assert not marker.exists()
            if mode:
                data = json.loads(result.stdout)
                assert data["scope"] == "prerequisite_discovery_only"
                assert data["authentication_checked"] is False
                assert data["project_dry_run_checked"] is False
                checks = {item["check"]: item for item in data["checks"]}
                for name in ("git", "bash", client):
                    status = ("BLOCKED" if name == "cursor" else "MISSING") if name in missing else "OK"
                    assert checks[name]["status"] == status
                    if status == "MISSING":
                        assert checks[name]["owner"] == "user"
                        assert checks[name]["next"].startswith("Stop and ask the user")
            else:
                assert "Scope: prerequisite discovery only" in result.stdout
            cases += 1
        assert before == {p.name: p.read_bytes() for p in case.iterdir()}

for args in ([], ["--client"], ["--client", "other"], ["--bad"],
             ["--client", "claude", "--client", "codex"], ["--client", "--json"],
             ["--client", "", "--client", "codex"], ["--client", "codex", "--client", "codex"]):
    result = subprocess.run(["/bin/sh", str(doctor)] + args, capture_output=True, text=True)
    assert result.returncode == 2 and result.stderr.strip(), (args, result)
    cases += 1
assert not marker.exists()
print("DOCTOR_SMOKE_OK cases=" + str(cases))
PY
echo "FIRST_SUCCESS_RECEIPT_CONTRACT_OK"
echo "FIRST_SUCCESS_SMOKE_OK"
