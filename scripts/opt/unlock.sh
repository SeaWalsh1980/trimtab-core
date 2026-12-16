#!/usr/bin/env bash
# Reverse lock.sh: hand /opt/trimtab and the control plane back to you, so an
# update (or a rollback) can run. Run as yourself; it calls sudo for each step:
#
#   scripts/opt/unlock.sh
#
# The config directory goes back to you:<your group>, with the mode lock.sh
# recorded before it first locked (in /opt/trimtab/.unlocked-mode), else 0775,
# what it was on the dev machines; TRIMTAB_UNLOCKED_MODE overrides both.
# Nothing is moved, deleted or relinked: only owners and modes change.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/opt/lib.sh
. "$here/lib.sh"

recorded=$(cat -- "$OPT/.unlocked-mode" 2>/dev/null || true)
MODE=${TRIMTAB_UNLOCKED_MODE:-${recorded:-0775}}
[[ "$MODE" =~ ^0?[0-7]{3}$ ]] || die "TRIMTAB_UNLOCKED_MODE must be a plain octal mode such as 0775"

echo "trimtab unlock: $OPT and $CLAUDE_HOME (back to $OP_USER:$OP_GROUP)"
[[ -d "$CLAUDE_HOME" && ! -L "$CLAUDE_HOME" ]] || die "$CLAUDE_HOME is not a real directory"

# The directory first, so the entries below can be reached again as you.
priv chown -- "$OP_USER:$OP_GROUP" "$CLAUDE_HOME"
priv chmod "$MODE" -- "$CLAUDE_HOME"
ok "$CLAUDE_HOME is $OP_USER:$OP_GROUP, mode $MODE"

for n in "${SINGLE_ENTRIES[@]}"; do
  p=$CLAUDE_HOME/$n
  [[ -e "$p" || -L "$p" ]] || continue
  priv chown -h -- "$OP_USER:$OP_GROUP" "$p"
done
for n in "${TREE_ENTRIES[@]}"; do
  p=$CLAUDE_HOME/$n
  [[ -d "$p" && ! -L "$p" ]] || continue
  priv chown -R -P -h -- "$OP_USER:$OP_GROUP" "$p"
done
ok "settings.json, the links and commands/, agents/, skills/ are yours"

if [[ -d "$OPT" && ! -L "$OPT" ]]; then
  priv chown -R -P -- "$OP_USER:$OP_GROUP" "$OPT"
  ok "$OPT is yours"
else
  info "$OPT is not there; nothing to unlock under it"
fi
ok "unlocked. The kernel no longer protects the control plane: lock again when done"
