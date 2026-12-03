#!/bin/sh
# Read-only prerequisite discovery; no model call, authentication or installation.
client= format=text
while [ "$#" -gt 0 ]; do
  case "$1" in
    --client)
      [ "$#" -ge 2 ] && [ -z "$client" ] || { printf '%s\n' 'Specify exactly one client.' >&2; exit 2; }
      case "$2" in claude|codex|cursor) client=$2 ;; *) printf '%s\n' 'Invalid client: choose claude, codex or cursor.' >&2; exit 2 ;; esac
      shift
      ;;
    --json) format=json ;;
    *) printf '%s\n' 'Usage: sh scripts/doctor.sh --client claude|codex|cursor [--json]' >&2; exit 2 ;;
  esac
  shift
done
case "$client" in
  claude|codex|cursor) ;;
  *) printf '%s\n' 'Choose one client: claude, codex or cursor.' >&2; exit 2 ;;
esac
exit_status=0
first=1
check() {
  name=$1; missing=$2; hint=$3
  if command -v "$name" >/dev/null 2>&1; then
    status=OK; owner=none; next='Continue to the project-scoped dry run.'
  else
    status=$missing; owner=user; next=$hint
    if [ "$missing" = BLOCKED ]; then
      [ "$exit_status" -ne 0 ] || exit_status=3
    else
      exit_status=1
    fi
  fi
  # All JSON fields are fixed, controlled strings without reserved characters.
  # Escape values before admitting dynamic text in a future version.
  if [ "$format" = json ]; then
    [ "$first" -eq 1 ] || printf ','
    printf '{"check":"%s","status":"%s","owner":"%s","next":"%s"}' "$name" "$status" "$owner" "$next"
  else
    printf '%s %s owner=%s next=%s\n' "$status" "$name" "$owner" "$next"
  fi
  first=0
}
[ "$format" != json ] || printf '{"scope":"prerequisite_discovery_only","checks":['
check git MISSING 'Stop and ask the user to install or locate Git; do not install it for them.'
check bash MISSING 'Stop and ask the user to install or locate Bash; do not install it for them.'
case "$client" in
  cursor) check cursor BLOCKED 'Confirm Cursor GUI availability with the user; CLI absence does not prove the app is missing.' ;;
  *) check "$client" MISSING 'Stop and ask the user to locate their existing client on PATH; do not install it for them.' ;;
esac
if [ "$format" = json ]; then
  printf '],"authentication_checked":false,"project_dry_run_checked":false}\n'
else
  printf '%s\n' 'Scope: prerequisite discovery only; authentication and project dry-run not checked.'
fi
exit "$exit_status"
