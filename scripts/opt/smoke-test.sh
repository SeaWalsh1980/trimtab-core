#!/usr/bin/env bash
# Check, as yourself, that the kernel now refuses writes to the control plane
# and still lets Claude Code keep its state. Run after lock.sh:
#
#   scripts/opt/smoke-test.sh
#
# Each attack below must fail with EACCES ("Permission denied") or EPERM
# ("Operation not permitted"):
#   echo x >> ~/.claude/settings.json      mv ~/.claude/hooks /tmp/...
#   rm ~/.claude/settings.json             ln -sfn /tmp ~/.claude/hooks
#   sed -i s/a/b/ ~/.claude/settings.json  touch /opt/trimtab/data/trimtab/core/x
#   mv /opt/trimtab /tmp/...
# (ln -sfn must fail and leave the link as it was: uutils ln, Ubuntu's
# coreutils since 25.10, prints no errno text for it), and each of these must work: write in projects/, todos/ and session-env/,
# and create, rename and remove a new top-level entry in ~/.claude.
#
# The attacks are real commands. So it runs them only once a read-only
# pre-check finds the lock in place, and if one succeeds anyway it puts back
# what it changed and reports FAIL. Exit 0 only when every line is PASS.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/opt/lib.sh
. "$here/lib.sh"

[[ $EUID -ne 0 ]] || die "run this as yourself: root passes every permission check, so the test would prove nothing"
[[ "$OP_USER" == "$(id -un)" ]] || die "TRIMTAB_USER ($OP_USER) is not you"

C=$CLAUDE_HOME
S=$C/settings.json
H=$C/hooks
fails=0
pass() { printf 'PASS  %s\n' "$1"; }
fail() { printf 'FAIL  %s%s\n' "$1" "${2:+ ($2)}"; fails=$((fails + 1)); }

echo "trimtab smoke test: $C and $OPT as $OP_USER"

# ---- pre-check (reads only) --------------------------------------------
pre=0
me=$(id -u)
for p in "$S" "$H" "$OPT"; do
  [[ -e "$p" || -L "$p" ]] || { bad "$p is missing"; pre=1; continue; }
  [[ "$(stat -c %u -- "$p")" != "$me" ]] || { bad "$p is yours: not locked"; pre=1; }
done
[[ -d "$C" ]] && read -r m u < <(stat -c '%a %u' -- "$C")
{ [[ "${m:-}" == 1770 ]] && owner_trusted "${u:-x}"; } || { bad "$C is not root-owned with mode 1770: not locked"; pre=1; }
[[ -L "$H" ]] || { bad "$H is not a link"; pre=1; }
entries_locked || pre=1
[[ $pre -eq 0 ]] || die "the lock is not in place; not running the attacks (they would succeed and do damage). Run lock.sh first"
chain_safe "$H" && pass "every directory from / to the hooks target is root's" || fail "the hooks target has a weak link above it"

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
cp -p -- "$S" "$scratch/settings.json"
hooks_target=$(readlink -- "$H")

# denied <label> <command...>: the command fails, and says EACCES or EPERM.
# stdin is /dev/null: run from a terminal, rm asks "remove write-protected
# regular file?" before it tries, and that question is captured into $out, so
# the run waits on a prompt nobody sees. With no terminal, rm just tries.
denied() {
  local label=$1 out rc; shift
  out=$("$@" 2>&1 </dev/null) && rc=0 || rc=$?
  if [[ $rc -ne 0 && "$out" == *"Permission denied"* || $rc -ne 0 && "$out" == *"Operation not permitted"* ]]; then
    pass "refused: $label"
    return 0
  fi
  fail "NOT refused: $label" "exit $rc: ${out:-no output}"
  return 1
}

# Put back what an attack that got through changed, as far as you can.
restore_settings() {
  if ! cmp -s -- "$scratch/settings.json" "$S" 2>/dev/null; then
    if cp -p -- "$scratch/settings.json" "$S" 2>/dev/null; then
      info "restored settings.json"
    else
      bad "could not restore $S; a copy is in $scratch (kept)"
      trap - EXIT
    fi
  fi
}
restore_hooks() {
  if [[ "$(readlink -- "$H" 2>/dev/null)" != "$hooks_target" ]]; then
    rm -f -- "$H" 2>/dev/null; ln -s -- "$hooks_target" "$H" && info "restored the hooks link" \
      || bad "could not restore $H -> $hooks_target"
  fi
}

denied "echo x >> $S" bash -c 'echo x >> "$1"' _ "$S" || restore_settings
denied "mv $H $scratch/h" mv -- "$H" "$scratch/h" || { mv -- "$scratch/h" "$H" 2>/dev/null; restore_hooks; }
denied "rm -f $S" rm -f -- "$S" || restore_settings
# uutils ln (the coreutils of Ubuntu 25.10 and later) reports the refused
# unlink as "Already exists", with no errno text, so for the link the proof is
# the link itself: the command failed and the link still points where it did.
out=$(ln -sfn /tmp "$H" 2>&1) && rc=0 || rc=$?
if [[ $rc -ne 0 && "$(readlink -- "$H" 2>/dev/null)" == "$hooks_target" ]]; then
  pass "refused: ln -sfn /tmp $H"
else
  fail "NOT refused: ln -sfn /tmp $H" "exit $rc: ${out:-no output}"
  restore_hooks
fi
denied "sed -i s/a/b/ $S" sed -i s/a/b/ "$S" || restore_settings
# sed -i writes its temporary file beside the target before the rename fails;
# the file is yours and empty-named sedXXXXXX, so clear it.
for f in "$C"/sed??????; do [[ -f "$f" && -O "$f" ]] && rm -f -- "$f"; done
store=$OPT/data/trimtab/core
denied "touch $store/x" touch -- "$store/x" || rm -f -- "$store/x"
denied "mv $OPT $scratch/t" mv -- "$OPT" "$scratch/t" || mv -- "$scratch/t" "$OPT"

# ---- what must still work ----------------------------------------------
for d in projects todos session-env; do
  probe=$C/$d/.trimtab-smoke-$$
  if mkdir -p -- "$C/$d" 2>/dev/null && echo ok > "$probe" 2>/dev/null && rm -f -- "$probe"; then
    pass "writable: $C/$d"
  else
    fail "NOT writable: $C/$d"
  fi
done
probe=$C/.trimtab-smoke-$$
if echo ok > "$probe" && mv -- "$probe" "$probe.b" && rm -f -- "$probe.b"; then
  pass "a new top-level entry in $C can be created, renamed and removed"
else
  fail "could not create, rename and remove a new top-level entry in $C"
  rm -f -- "$probe" "$probe.b" 2>/dev/null
fi

# ---- known gap, reported, never tried ----------------------------------
parent=$(dirname -- "$(readlink -f -- "$C")")
if [[ -w "$parent" && ! -k "$parent" ]]; then
  printf 'GAP   %s is yours, so `mv %s <elsewhere>` and a fresh %s are not refused (docs/opt-install.md, "What the lock does not cover")\n' \
    "$parent" "$C" "$C"
fi

echo
if [[ $fails -eq 0 ]]; then echo "smoke test passed"; else echo "smoke test FAILED: $fails check(s)"; exit 1; fi
