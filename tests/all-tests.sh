#!/usr/bin/env bash
# Every suite in one command (ADR 0087, amendment 2026-12-02, "all suites").
# Usage: tests/all-tests.sh   (from anywhere; it runs from the checkout root)
#
# Phase 1 runs the unit suite (one process per module), bootstrap-env-tests.sh
# and rule-usage-tests.sh at the same time. Phase 2 runs guard-tests.sh alone:
# its timed cases (a crafted command under 8 s, a hanging adapter killed under
# 10 s) must not share the machine with the other suites. Every suite runs, even
# after one fails. Each suite's output goes to its own log; a summary line per
# suite is printed, then the full log of every suite that failed.
# Exit 0 if every suite exits 0, else 1.
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" || exit 1
cd "$REPO" || exit 1
LOGS=$(mktemp -d -t all-tests.XXXXXX) || exit 1
trap 'rm -rf "$LOGS"' EXIT

suite() { # suite <name>: run one suite, writing its output to $LOGS/<name>.log and its exit code to .rc
  local start=$SECONDS rc
  case "$1" in
    unit)        env -u TRIMTAB_INSTANCE python3 tests/trimtab/parallel_suite.py ;;
    bootstrap)   tests/bootstrap-env-tests.sh ;;
    rule-usage)  tests/rule-usage-tests.sh ;;
    guard)       tests/guard-tests.sh hooks ;;
    *)           echo "unknown suite: $1"; false ;;
  esac > "$LOGS/$1.log" 2>&1
  rc=$?
  printf '%s %s\n' "$rc" "$((SECONDS - start))" > "$LOGS/$1.rc"
}

started=$SECONDS
echo "phase 1: unit, bootstrap, rule-usage (together)"
suite unit & suite bootstrap & suite rule-usage &
wait
echo "phase 2: guard (alone)"
suite guard

failed=()
for name in unit bootstrap rule-usage guard; do
  if [[ -s "$LOGS/$name.rc" ]]; then
    read -r rc secs < "$LOGS/$name.rc"
  else
    rc="none" secs="?"  # the suite never recorded an exit: a failure, never a pass
  fi
  last=$(tail -n 1 "$LOGS/$name.log" 2>/dev/null)
  printf '%-10s exit=%-4s %4ss  %s\n' "$name" "$rc" "$secs" "$last"
  [[ "$rc" == 0 ]] || failed+=("$name")
done

for name in "${failed[@]}"; do
  printf '\n===== FAILED: %s =====\n' "$name"
  cat "$LOGS/$name.log" 2>/dev/null || echo "(no log)"
done

echo
if (( ${#failed[@]} == 0 )); then
  echo "ALL SUITES PASS in $((SECONDS - started))s"; exit 0
fi
echo "${#failed[@]} SUITE(S) FAILED: ${failed[*]} ($((SECONDS - started))s)"; exit 1
