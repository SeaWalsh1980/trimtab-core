#!/usr/bin/env bash
# Hand the live install and the control plane to root, so the kernel refuses
# your writes to them. Run as yourself; it calls sudo for each step:
#
#   scripts/opt/lock.sh
#
#   1. chown -R root:root /opt/trimtab (and drop group and other write);
#   2. chown -h root:root the config directory's settings.json, CLAUDE.md,
#      hooks, bin, rules and output-styles, and recursively commands/, agents/
#      and skills/ with every link in them;
#   3. chown root:<your group> the config directory itself, mode 1770.
#
# The sticky bit is what makes step 3 work: you can still create entries in
# the config directory (group write), but you can no longer rename, replace or
# delete one you do not own. Without it, `mv` and `sed -i` would replace a
# root-owned file. Everything else in the directory stays yours.
#
# It refuses to lock while any link the install makes resolves outside
# /opt/trimtab: owning a link protects nothing if its target is yours.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/opt/lib.sh
. "$here/lib.sh"

echo "trimtab lock: $OPT and $CLAUDE_HOME (operator $OP_USER:$OP_GROUP)"

[[ -d "$OPT" && ! -L "$OPT" ]] || die "$OPT is not a directory; run opt-install.sh first"
[[ -d "$OPT/instance" ]] || die "$OPT/instance is missing; run opt-install.sh first"
[[ -d "$CLAUDE_HOME" && ! -L "$CLAUDE_HOME" ]] || die "$CLAUDE_HOME is not a real directory"
[[ -f "$CLAUDE_HOME/settings.json" && ! -L "$CLAUDE_HOME/settings.json" ]] \
  || die "$CLAUDE_HOME/settings.json is missing or a link"
check_links || die "not locking: some links resolve outside $OPT (see above)"

# 1. The install root.
priv chown -R -P -- "$ROOT_OWNER" "$OPT"
priv chmod -R go-w -- "$OPT"
priv chmod 0755 -- "$OPT"
ok "$OPT is root's"

# 2. The control plane in the config directory. Entries first, the directory
#    last, so a failure part way leaves the directory writable to you.
for n in "${SINGLE_ENTRIES[@]}"; do
  p=$CLAUDE_HOME/$n
  [[ -e "$p" || -L "$p" ]] || continue
  priv chown -h -- "$ROOT_OWNER" "$p"
done
for n in "${TREE_ENTRIES[@]}"; do
  p=$CLAUDE_HOME/$n
  [[ -d "$p" && ! -L "$p" ]] || continue
  priv chown -R -P -h -- "$ROOT_OWNER" "$p"
  priv chmod go-w -- "$p"
done
# settings.json is read by you, so it stays readable.
priv chmod 0644 -- "$CLAUDE_HOME/settings.json"
ok "settings.json, the links and commands/, agents/, skills/ are root's"

# 3. The config directory: root's, your group may create entries, sticky.
#    Its mode before the first lock is kept in $OPT/.unlocked-mode for
#    unlock.sh; a re-lock keeps the one already recorded.
before=$(stat -c %a -- "$CLAUDE_HOME")
if [[ "$before" != 1770 || ! -f "$OPT/.unlocked-mode" ]]; then
  [[ "$before" == 1770 ]] && before=775
  printf '%s\n' "$before" | priv tee -- "$OPT/.unlocked-mode" >/dev/null
  priv chmod 0644 -- "$OPT/.unlocked-mode"
fi
priv chown -- "${ROOT_OWNER%%:*}:$OP_GROUP" "$CLAUDE_HOME"
priv chmod 1770 -- "$CLAUDE_HOME"
ok "$CLAUDE_HOME is ${ROOT_OWNER%%:*}:$OP_GROUP, mode 1770"

# Read back what the kernel will enforce.
rc=0
for n in hooks bin rules; do
  [[ -e "$CLAUDE_HOME/$n" ]] || continue
  chain_safe "$CLAUDE_HOME/$n" || rc=1
done
[[ $rc -eq 0 ]] && ok "every directory from / to the hooks, bin and rules targets is root's"
if entries_locked; then ok "every protected entry, and everything under $OPT, is root's"; else rc=1; fi
read -r m u < <(stat -c '%a %u' -- "$CLAUDE_HOME")
[[ "$m" == 1770 ]] && owner_trusted "$u" || { bad "$CLAUDE_HOME is mode $m, uid $u"; rc=1; }
[[ $rc -eq 0 ]] || die "locked, but the read-back found a weak link (see above)"
ok "locked. Next: scripts/opt/smoke-test.sh"
