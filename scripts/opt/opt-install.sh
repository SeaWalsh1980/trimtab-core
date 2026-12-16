#!/usr/bin/env bash
# Install the live trimtab from a separate checkout under /opt/trimtab, so the
# config directory stops linking into a working checkout. Run as yourself:
#
#   TRIMTAB_INSTANCE_URL=<instance clone URL> \
#   TRIMTAB_WORKING_CHECKOUT=<your working checkout of the instance> \
#     scripts/opt/opt-install.sh [bootstrap options, e.g. --no-timer]
#
# It asks sudo for two things only: to create /opt/trimtab and to hand it to
# you for the install. lock.sh later hands it to root. Then it clones the
# instance to /opt/trimtab/instance, copies machine.json from your working
# checkout if there is one, runs the instance's bootstrap with
# XDG_DATA_HOME=/opt/trimtab/data, and checks that every link in the config
# directory resolves under /opt/trimtab.
#
#   TRIMTAB_INSTANCE_URL  required: what to clone, with your own git
#                         credentials. The base names no deployment, so there
#                         is no default.
#   TRIMTAB_INSTANCE_REF  branch to check out (default: the remote's default)
#   TRIMTAB_WORKING_CHECKOUT  where machine.json is copied from, if set; the
#                         checkout the live install linked into until now
# and the variables lib.sh lists.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/opt/lib.sh
. "$here/lib.sh"

URL=${TRIMTAB_INSTANCE_URL:-}
REF=${TRIMTAB_INSTANCE_REF:-}
WORKING=${TRIMTAB_WORKING_CHECKOUT:-}

[[ $EUID -ne 0 ]] || die "run this as yourself, not as root: the clone and the install are yours until lock.sh"
[[ "$OP_USER" == "$(id -un)" ]] || die "TRIMTAB_USER ($OP_USER) is not you; the install runs as the operator"
command -v git >/dev/null || die "git is required"
[[ -n "$URL" || -d "$OPT/instance/.git" ]] || die "set TRIMTAB_INSTANCE_URL to the instance repository to clone"

echo "trimtab /opt install: $OPT for $OP_USER, config directory $CLAUDE_HOME"

# 1. sudo works (asks for the password once, up front).
if [[ -n "$SUDO" ]]; then
  command -v "${SUDO%% *}" >/dev/null || die "$SUDO is not installed"
  $SUDO -v || die "sudo is not available to you"
  ok "sudo works"
fi

# 2. The install root, yours for now.
if [[ -L "$OPT" ]]; then
  die "$OPT is a symlink; the install root must be a real directory"
elif [[ -d "$OPT" ]]; then
  owner=$(stat -c %U -- "$OPT")
  if [[ "$owner" != "$OP_USER" ]]; then
    die "$OPT exists and is $owner's: it looks locked. Run update.sh to update, or unlock.sh first"
  fi
  ok "$OPT exists and is yours"
else
  priv mkdir -p -- "$OPT"
  priv chown -- "$OP_USER:$OP_GROUP" "$OPT"
  priv chmod 0755 -- "$OPT"
  ok "created $OPT for $OP_USER"
fi
mkdir -p -- "$OPT/data"

# 3. The instance clone.
inst=$OPT/instance
if [[ -d "$inst/.git" ]]; then
  ok "$inst is already a clone ($(git -C "$inst" rev-parse --short HEAD)); left as is (update.sh pulls)"
elif [[ -e "$inst" ]]; then
  die "$inst exists and is not a git clone; move it away first"
else
  git clone --quiet ${REF:+--branch "$REF"} -- "$URL" "$inst" || die "could not clone $URL"
  ok "cloned the instance to $inst ($(git -C "$inst" rev-parse --short HEAD))"
fi
[[ -x "$inst/bootstrap.sh" ]] || die "$inst has no executable bootstrap.sh"

# Once locked, the instance is root's, and git refuses to read a repository
# another user owns ("dubious ownership"). The doctrine-drift SessionStart hook
# and the trimtab CLI read the instance's HEAD as you, so name it safe. This
# lets git read it; it grants no write.
if git -C "$inst" config --global --get-all safe.directory 2>/dev/null | grep -qxF -- "$inst"; then
  ok "git already treats $inst as safe"
else
  git -C "$inst" config --global --add safe.directory "$inst"
  ok "git treats $inst as safe (safe.directory in your global git config)"
fi

# 4. This machine's overlay (gitignored, so a clone has none).
if [[ -f "$inst/machine.json" ]]; then
  ok "machine.json already in $inst"
elif [[ -n "$WORKING" && -f "$WORKING/machine.json" ]]; then
  cp -- "$WORKING/machine.json" "$inst/machine.json"
  ok "copied machine.json from $WORKING"
  if grep -qF -- "$WORKING" "$inst/machine.json"; then
    warn "machine.json names $WORKING; check whether those paths should now name $inst"
  fi
else
  info "no machine.json in ${WORKING:-(TRIMTAB_WORKING_CHECKOUT not set)}; installing without a machine overlay"
fi

# 5. Bootstrap, with the store under the install root.
echo "running $inst/bootstrap.sh with XDG_DATA_HOME=$OPT/data"
XDG_DATA_HOME=$OPT/data "$inst/bootstrap.sh" "$@" || die "bootstrap failed (see above); nothing is locked"

# 6. Every link the install makes now resolves under the install root.
echo "checking the links in $CLAUDE_HOME"
check_links || die "some links do not resolve under $OPT (see above); do not lock until they do"
ok "installed. Next: open a new session, check /hooks, then run lock.sh"
