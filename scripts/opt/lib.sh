# Shared by the scripts in scripts/opt/. Sourced, never run.
#
# The live install sits in a root-owned tree, $OPT (default /opt/trimtab):
#   $OPT/instance   a clone of the instance repository; its bootstrap.sh is the shim
#   $OPT/data       XDG_DATA_HOME for every bootstrap run, so the base snapshots
#                   land in $OPT/data/trimtab/core/<sha>
# and the control plane in the config directory ($CLAUDE_HOME, default
# ~/.claude) links into it. lock.sh hands both to root; unlock.sh hands them
# back so an update can run. See docs/opt-install.md.
#
# Every privileged command goes through $SUDO, so the scripts run as the
# operator and ask for sudo only where they must. Variables, for tests:
#   SUDO               the prefix for privileged commands (default: sudo).
#                      Set it empty to run them directly.
#   TRIMTAB_OPT        the install root (default: /opt/trimtab)
#   CLAUDE_CONFIG_DIR  the config directory (default: ~/.claude), read the way
#                      Claude Code and bootstrap.sh read it
#   TRIMTAB_USER       the operator (default: the caller; under sudo, SUDO_USER)
# and, honoured only when TRIMTAB_OPT_TEST=1 (tests/opt-lock-tests.sh), never
# otherwise, because widening them would let the read-back and the smoke test
# pass on an install that is not root's:
#   TRIMTAB_TRUSTED_UIDS  owners accepted as "root" when checking the chain of
#                      directories above a protected path (default: 0). A test
#                      in a user namespace adds the overflow uid, which is how
#                      the real root shows there.
#   TRIMTAB_ROOT_OWNER the owner lock.sh gives the protected entries
#                      (default: root:root)
#   TRIMTAB_MANAGED_DIR where managed-settings.sh writes Claude Code's managed
#                      files (default: /etc/claude-code, the path Claude Code
#                      reads on Linux)

set -euo pipefail

ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; }
info() { printf '  \033[33m→\033[0m %s\n' "$1"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1" >&2; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$1" >&2; }
die()  { bad "$1"; exit 1; }

SUDO=${SUDO-sudo}
OPT=${TRIMTAB_OPT:-/opt/trimtab}
OPT=${OPT%/}
if [[ "${TRIMTAB_OPT_TEST:-}" == 1 ]]; then
  TRUSTED_UIDS=${TRIMTAB_TRUSTED_UIDS:-0}
  ROOT_OWNER=${TRIMTAB_ROOT_OWNER:-root:root}
  MANAGED_DIR=${TRIMTAB_MANAGED_DIR:-/etc/claude-code}
  warn "TEST MODE (TRIMTAB_OPT_TEST=1): trusted uids '$TRUSTED_UIDS', lock owner $ROOT_OWNER"
else
  for v in TRIMTAB_TRUSTED_UIDS TRIMTAB_ROOT_OWNER TRIMTAB_MANAGED_DIR; do
    [[ -z "${!v:-}" ]] || warn "$v is set in your environment and ignored: only the test honours it. Check where it came from (a shell profile?)"
  done
  TRUSTED_UIDS=0
  ROOT_OWNER=root:root
  MANAGED_DIR=/etc/claude-code
  [[ "$OPT" == /opt/trimtab ]] || warn "TRIMTAB_OPT is set: using $OPT, not /opt/trimtab"
  [[ "$SUDO" == sudo ]] || warn "SUDO is set: privileged steps run as '${SUDO:-(no prefix)}'"
fi

# priv <command...>: run a privileged command, echoing it first so the operator
# sees each step sudo is asked for.
priv() {
  printf '  \033[90m$ %s%s\033[0m\n' "${SUDO:+$SUDO }" "$*"
  ${SUDO:+$SUDO} "$@"
}

# The operator: the caller, or under sudo the user who called sudo. Root itself
# is never the operator: locking root's own config would protect nothing.
if [[ -n "${TRIMTAB_USER:-}" ]]; then
  OP_USER=$TRIMTAB_USER
elif [[ $EUID -eq 0 ]]; then
  OP_USER=${SUDO_USER:-}
  [[ -n "$OP_USER" && "$OP_USER" != root ]] \
    || die "run this as yourself (it calls sudo where it must), or set TRIMTAB_USER"
else
  OP_USER=$(id -un)
fi
id "$OP_USER" >/dev/null 2>&1 || die "no such user: $OP_USER"
OP_GROUP=$(id -gn "$OP_USER")

# The operator's config directory. Under sudo, HOME may be root's, so the home
# comes from the password database unless the caller names the directory.
if [[ -n "${CLAUDE_CONFIG_DIR:-}" ]]; then
  CLAUDE_HOME=$CLAUDE_CONFIG_DIR
elif [[ $EUID -eq 0 ]]; then
  op_home=$(getent passwd "$OP_USER" | cut -d: -f6)
  [[ -n "$op_home" ]] || die "cannot find $OP_USER's home directory"
  CLAUDE_HOME=$op_home/.claude
else
  CLAUDE_HOME=$HOME/.claude
fi
CLAUDE_HOME=${CLAUDE_HOME%/}

# The entries lock.sh hands to root. Single entries are owned as themselves
# (chown -h: a link's own owner, never its target's); the per-entry directories
# are owned with everything in them.
SINGLE_ENTRIES=(settings.json CLAUDE.md hooks bin rules output-styles)
TREE_ENTRIES=(commands agents skills)
# The links bootstrap.sh makes that must resolve into $OPT.
REQUIRED_LINKS=(hooks bin rules CLAUDE.md)

# under_opt <path>: the path resolves to $OPT or below it, physically.
under_opt() {
  local t o
  t=$(readlink -f -- "$1" 2>/dev/null) || return 1
  o=$(readlink -f -- "$OPT" 2>/dev/null) || return 1
  [[ "$t" == "$o" || "$t" == "$o"/* ]]
}

# check_links: every link bootstrap makes in $CLAUDE_HOME resolves under $OPT.
# Prints one line per entry; returns 1 if any does not.
check_links() {
  local rc=0 n p
  for n in "${REQUIRED_LINKS[@]}" output-styles; do
    p=$CLAUDE_HOME/$n
    if [[ ! -L "$p" ]]; then
      if [[ " ${REQUIRED_LINKS[*]} " == *" $n "* ]]; then
        bad "$n is not a link"; rc=1
      fi
      continue
    fi
    if under_opt "$p"; then ok "$n -> $(readlink -- "$p")"
    else bad "$n -> $(readlink -- "$p"), which is not under $OPT"; rc=1; fi
  done
  for n in "${TREE_ENTRIES[@]}"; do
    p=$CLAUDE_HOME/$n
    if [[ -L "$p" ]]; then bad "$n/ is a link; bootstrap makes it a directory of links"; rc=1; continue; fi
    [[ -d "$p" ]] || continue
    local count=0 e
    for e in "$p"/* "$p"/.[!.]*; do
      [[ -e "$e" || -L "$e" ]] || continue
      if [[ -L "$e" ]]; then
        if under_opt "$e"; then count=$((count + 1))
        else bad "$n/${e##*/} -> $(readlink -- "$e"), which is not under $OPT"; rc=1; fi
      else
        info "$n/${e##*/} is your own entry, not a link; lock.sh makes it root's too"
      fi
    done
    ok "$n/: $count link(s), all under $OPT"
  done
  # Any other top-level link that leaves $OPT is not the install's, but say so:
  # it is part of what a session reads, and the lock does not cover it.
  for p in "$CLAUDE_HOME"/* "$CLAUDE_HOME"/.[!.]*; do
    [[ -L "$p" ]] || continue
    n=${p##*/}
    [[ " ${SINGLE_ENTRIES[*]} ${TREE_ENTRIES[*]} " == *" $n "* ]] && continue
    under_opt "$p" || info "$n -> $(readlink -- "$p") is a link the install did not make; it stays yours"
  done
  return $rc
}

# owner_trusted <uid>
owner_trusted() { [[ " $TRUSTED_UIDS " == *" $1 "* ]]; }

# entries_locked: settings.json, CLAUDE.md, every link the install makes,
# everything in commands/, agents/ and skills/, and everything under the
# install root, owned by root. Names the first entry that is not, per tree.
entries_locked() {
  local rc=0 n p uid path
  for n in "${SINGLE_ENTRIES[@]}"; do
    p=$CLAUDE_HOME/$n
    [[ -e "$p" || -L "$p" ]] || continue
    uid=$(stat -c %u -- "$p")
    owner_trusted "$uid" || { bad "$p is owned by uid $uid, not root"; rc=1; }
  done
  for p in "${TREE_ENTRIES[@]/#/$CLAUDE_HOME/}" "$OPT"; do
    [[ -d "$p" && ! -L "$p" ]] || continue
    while read -r uid path; do
      owner_trusted "$uid" || { bad "$path is owned by uid $uid, not root"; rc=1; break; }
    done < <(find "$p" -printf '%U %p\n')
  done
  return $rc
}

# chain_safe <path>: every directory from / down to <path>'s physical location
# is owned by root and writable by no one else, unless it has the sticky bit;
# <path> itself is owned by root. Prints the first weak link; returns 1 on it.
chain_safe() {
  local p uid mode gid
  p=$(readlink -f -- "$1") || { bad "$1 does not resolve"; return 1; }
  read -r uid gid mode < <(stat -c '%u %g %a' -- "$p")
  owner_trusted "$uid" || { bad "$p is owned by uid $uid, not root"; return 1; }
  p=$(dirname -- "$p")
  while :; do
    read -r uid gid mode < <(stat -c '%u %g %a' -- "$p")
    owner_trusted "$uid" || { bad "$p (above $1) is owned by uid $uid, not root"; return 1; }
    # Writable by group or others is safe only with the sticky bit, and a
    # group-writable directory is fine when the group is root's.
    if (( 8#$mode & 8#0002 )) && ! (( 8#$mode & 8#1000 )); then
      bad "$p (above $1) is writable by everyone and has no sticky bit"; return 1
    fi
    if (( 8#$mode & 8#0020 )) && ! (( 8#$mode & 8#1000 )) && [[ "$gid" != 0 ]]; then
      bad "$p (above $1) is writable by group $gid and has no sticky bit"; return 1
    fi
    [[ "$p" == / ]] && break
    p=$(dirname -- "$p")
  done
}
