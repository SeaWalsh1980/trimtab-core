#!/usr/bin/env bash
# Update the locked install: unlock, pull the instance, re-run its bootstrap
# with the same store, lock again. Close every Claude session first: while it
# runs, the control plane is yours, so a live session could write it. Run as
# yourself:
#
#   scripts/opt/update.sh [bootstrap options]
#
# It locks again on the way out whatever happened, including a failed pull or
# bootstrap, so a failure never leaves the control plane writable. If the lock
# itself refuses (a link left outside /opt/trimtab), it says so and exits 1:
# the install is then UNLOCKED until you fix it and run lock.sh.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/opt/lib.sh
. "$here/lib.sh"

[[ $EUID -ne 0 ]] || die "run this as yourself: git and bootstrap must not run as root"
inst=$OPT/instance
[[ -d "$inst/.git" ]] || die "$inst is not a clone; run opt-install.sh first"

relock() {
  local rc=$?
  trap - EXIT
  echo "locking again"
  if ! "$here/lock.sh"; then
    bad "THE INSTALL IS UNLOCKED: lock.sh refused (see above). Fix it, then run $here/lock.sh"
    exit 1
  fi
  # Managed settings name the hooks by their physical path, which changes with
  # the base snapshot: refresh them once locked, if they are installed
  # (docs/adr/0098-the-hooks-move-into-managed-settings.md).
  if [[ -e "$MANAGED_DIR/managed-settings.json" ]]; then
    echo "refreshing managed settings"
    if ! "$here/managed-settings.sh"; then
      bad "MANAGED SETTINGS ARE STALE: they may name the previous snapshot's hooks. Fix the cause, then run $here/managed-settings.sh"
      exit 1
    fi
  fi
  exit "$rc"
}

# Armed before unlocking: an unlock that stops part way (a failed chown, a
# Ctrl-C at a sudo prompt) is locked again too. Locking is idempotent.
trap relock EXIT
"$here/unlock.sh"

before=$(git -C "$inst" rev-parse --short HEAD)
git -C "$inst" pull --ff-only --quiet || die "git pull failed in $inst"
after=$(git -C "$inst" rev-parse --short HEAD)
if [[ "$before" == "$after" ]]; then ok "instance already at $after"; else ok "instance $before -> $after"; fi

echo "running $inst/bootstrap.sh with XDG_DATA_HOME=$OPT/data"
XDG_DATA_HOME=$OPT/data "$inst/bootstrap.sh" "$@" || die "bootstrap failed (see above)"
ok "updated"
# The EXIT trap locks.
