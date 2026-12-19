#!/usr/bin/env bash
# Tests scripts/opt/ (opt-install, lock, unlock, update, smoke-test) without
# sudo and without touching the real /opt or ~/.claude.
#
# It runs in a private user namespace with its own mounts (unshare
# --map-auto --map-root-user --mount): the caller is "root" there, and uid 1000
# of the namespace (a subordinate uid outside it) plays the operator. So the
# ownership and sticky-bit checks are the kernel's own, as on a real machine.
# Inside, /tmp is a fresh tmpfs holding the sandbox (a throwaway HOME, the
# config directory at $HOME/claude-config, so bootstrap treats the run as a
# test and leaves the timer alone, and the install root at /tmp/sbx/opt/trimtab),
# and the real ~/.claude and /opt are remounted read-only, so a bug cannot
# reach them. The real root shows up as the overflow uid (65534) there, so
# TRIMTAB_TRUSTED_UIDS accepts it as root for the directories above /tmp.
#
# The instance is a fixture (tests/trimtab/instance_fixture.py) whose
# bootstrap.sh stands in for the shim: it copies this checkout into the store
# as the "snapshot" and runs its bootstrap.sh. So the real base installer runs,
# offline. To run against a real instance and the real shim instead (it
# fetches the pinned base from GitHub), set OPT_TEST_INSTANCE to a local clone
# of it.
#
# Needs unshare with --map-auto (util-linux 2.38+), newuidmap and a
# /etc/subuid range for the caller. Without them it prints SKIP and exits 0.
# Without PyYAML it runs against a stand-in for the base installer (NOTE below).
#
# OPT_TEST_REQUIRE=1 (CI sets it) turns both into failures: a missing user
# namespace fails instead of printing SKIP, and a missing PyYAML fails instead
# of falling back to the stand-in, so the run cannot pass without testing.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
require=${OPT_TEST_REQUIRE:-0}

if [[ "${1:-}" != --inner ]]; then
  if ! err=$(unshare --map-auto --map-root-user --mount true 2>&1); then
    if [[ "$require" == 1 ]]; then
      echo "FAIL  opt-lock tests: no user namespace with subordinate ids here, and OPT_TEST_REQUIRE=1"
      echo "      unshare said: $err"
      exit 1
    fi
    echo "SKIP  opt-lock tests: no user namespace with subordinate ids here"
    exit 0
  fi
  real_home=$HOME
  exec unshare --map-auto --map-root-user --mount \
    env OPT_TEST_REAL_HOME="$real_home" OPT_TEST_INSTANCE="${OPT_TEST_INSTANCE:-}" \
        OPT_TEST_REQUIRE="$require" \
    "$repo/tests/opt-lock-tests.sh" --inner
fi

# ---- inside the namespace, as its root -----------------------------------
[[ $EUID -eq 0 ]] || { echo "inner run is not root in its namespace" >&2; exit 1; }
for v in $(compgen -v HOOK_ALLOW_); do unset "$v"; done
unset TRIMTAB_INSTANCE CLAUDE_CONFIG_DIR XDG_DATA_HOME XDG_CONFIG_HOME XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS

# Belt and braces: nothing below may write the real control plane or /opt.
for p in "$OPT_TEST_REAL_HOME/.claude" "$OPT_TEST_REAL_HOME/.local/share/trimtab" /opt; do
  [[ -d "$p" ]] || continue
  mount --bind "$p" "$p" && mount -o remount,bind,ro "$p"
done
# A real instance clone must be copied in before /tmp is replaced.
if [[ -n "$OPT_TEST_INSTANCE" ]]; then
  real_src=$(mktemp -d -p /dev/shm opt-test.XXXXXX)
  git clone --quiet --bare -- "$OPT_TEST_INSTANCE" "$real_src/src.git"
fi
mount -t tmpfs tmpfs /tmp
chmod 1777 /tmp

OPUID=1000
OPNAME=$(id -un "$OPUID")
OPGROUP=$(id -gn "$OPUID")
SBX=/tmp/sbx
H=$SBX/home
C=$H/claude-config
OPT=$SBX/opt/trimtab
mkdir -p "$SBX" "$H" "$SBX/opt"
chmod 0755 "$SBX"
# The operator cannot read this checkout from inside the namespace (the real
# home is not theirs), so the scripts under test run from a root-owned copy.
SCRIPTS=$SBX/scripts/opt
mkdir -p "$SCRIPTS"
cp -- "$repo"/scripts/opt/* "$SCRIPTS/"
chmod -R a+rX "$SBX/scripts"

fails=0
pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1${2:+ ($2)}"; fails=$((fails + 1)); }
expect() { local label=$1; shift; if "$@"; then pass "$label"; else fail "$label"; fi; }

# The environment every script sees: the sandbox, no sudo.
common=(SUDO= TRIMTAB_OPT_TEST=1 TRIMTAB_OPT="$OPT" CLAUDE_CONFIG_DIR="$C" TRIMTAB_TRUSTED_UIDS="0 65534"
        PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8)
as_op()   { setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups \
              env -i -C "$H" HOME="$H" USER="$OPNAME" "${common[@]}" "$@"; }
as_root() { env -i HOME=/root "${common[@]}" TRIMTAB_USER="$OPNAME" "$@"; }

# ---- the instance source -------------------------------------------------
if [[ -n "$OPT_TEST_INSTANCE" ]]; then
  git clone --quiet --bare -- "$real_src/src.git" "$SBX/src.git"
  rm -rf -- "$real_src"
  echo "using a real instance (the shim fetches the pinned base from GitHub)"
else
  # The fixture instance, with a stand-in for the shim: the "snapshot" is a
  # copy of this checkout, put where the shim would put it, and the shim hands
  # over to its bootstrap.sh. Without PyYAML (the base installer refuses to run
  # without it) both the instance and the installer are stand-ins: a minimal
  # instance, and an installer that makes the same links and settings.json the
  # real one does. That tests these scripts, not bootstrap.sh; the run says so.
  work=$SBX/build
  mkdir -p "$work" "$SBX/base"
  tar -C "$repo" --exclude=.git -cf - . | tar -C "$SBX/base" -xf -
  # The scripts run with the PATH in `common` below, so ask its python3.
  syspy=$(PATH=/usr/local/bin:/usr/bin:/bin command -v python3 || true)
  if [[ -n "$syspy" ]] && "$syspy" -I -c 'import yaml' 2>/dev/null; then
    inst=$("$syspy" -I "$repo/tests/trimtab/instance_fixture.py" "$work")
    echo "using the fixture instance and the real base bootstrap.sh"
  elif [[ "$OPT_TEST_REQUIRE" == 1 ]]; then
    echo "FAIL  opt-lock tests: no PyYAML for ${syspy:-python3} (the scripts' PATH), and OPT_TEST_REQUIRE=1"
    exit 1
  else
    echo "NOTE  no PyYAML here: the base bootstrap.sh is replaced by a stand-in that makes the same links"
    inst=$work/instance
    mkdir -p "$inst/rules"
    echo "# Fixture instance" > "$inst/CLAUDE.md"
    echo "# rule" > "$inst/rules/TST-1.md"
    git -C "$work" init --quiet instance
    cat > "$SBX/base/bootstrap.sh" <<'EOF'
#!/usr/bin/env bash
# Test stand-in for the base installer (no PyYAML): the links and the
# settings.json the real one makes, in the same way (settings.json written in
# place after a backup; links replaced with rm and ln).
set -euo pipefail
base=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ "${1:-}" == --instance ]] || exit 64
inst=$2
C=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
mkdir -p "$C"
machine='{}'; [[ -f "$inst/machine.json" ]] && machine=$(cat "$inst/machine.json")
gen=$(printf '{"env": {"TRIMTAB_INSTANCE": "%s"}, "machine": %s}' "$inst" "$machine")
if [[ -f "$C/settings.json" ]]; then
  if [[ "$(cat "$C/settings.json")" != "$gen" ]]; then
    cp "$C/settings.json" "$C/settings.json.bak.$(date +%s%N)"; printf '%s\n' "$gen" > "$C/settings.json"
  fi
else printf '%s\n' "$gen" > "$C/settings.json"; fi
for d in hooks bin output-styles; do [[ -d "$base/$d" ]] || continue; rm -f "$C/$d"; ln -s "$base/$d" "$C/$d"; done
rm -f "$C/rules"; ln -s "$inst/rules" "$C/rules"
rm -f "$C/CLAUDE.md"; ln -s "$inst/CLAUDE.md" "$C/CLAUDE.md"
for k in skills commands agents; do
  [[ -d "$base/$k" ]] || continue
  mkdir -p "$C/$k"
  for s in "$base/$k"/*; do n=${s##*/}; rm -f "$C/$k/$n"; ln -s "$s" "$C/$k/$n"; done
done
echo "  stand-in install done"
EOF
    chmod +x "$SBX/base/bootstrap.sh"
  fi
  cat > "$inst/bootstrap.sh" <<EOF
#!/usr/bin/env bash
# Test stand-in for the shim: copy the base into the store, run its installer.
set -euo pipefail
inst=\$(cd "\$(dirname "\${BASH_SOURCE[0]}")" && pwd)
snap="\${XDG_DATA_HOME:-\$HOME/.local/share}/trimtab/core/0000000000000000000000000000000000000000"
if [[ ! -d "\$snap" ]]; then mkdir -p "\$(dirname "\$snap")"; cp -a "$SBX/base" "\$snap"; fi
exec "\$snap/bootstrap.sh" --instance "\$inst" "\$@"
EOF
  chmod +x "$inst/bootstrap.sh"
  printf 'machine.json\n*.bak.*\n' >> "$inst/.gitignore"
  git -C "$inst" add -A
  git -C "$inst" -c user.name=t -c user.email=t@t commit --quiet -m "stand-in shim"
  git clone --quiet --bare -- "$inst" "$SBX/src.git"
fi
chown -R "$OPUID:$OPUID" "$SBX/src.git" "$H" "$SBX/base" 2>/dev/null || chown -R "$OPUID:$OPUID" "$SBX/src.git" "$H"

# ---- 1. the old layout: installed from a working checkout ----------------
wc=$H/Documents/instance
as_op git clone --quiet "$SBX/src.git" "$wc"
echo '{"env": {"OPT_TEST_MACHINE": "1"}}' | as_op tee "$wc/machine.json" >/dev/null
out=$(as_op "$wc/bootstrap.sh" --no-timer 2>&1) || { echo "$out"; fail "old-layout bootstrap from the working checkout"; }
expect "before: rules links into the working checkout" \
  bash -c '[[ "$(readlink -f "$1/rules")" == "$2"/* ]]' _ "$C" "$wc"

# ---- 2. opt-install: the install root is made by "sudo" -------------------
chown "$OPUID:$OPUID" "$SBX/opt"    # stands in for sudo's mkdir under a root-owned /opt
out=$(as_op TRIMTAB_INSTANCE_URL="$SBX/src.git" TRIMTAB_WORKING_CHECKOUT="$wc" \
        "$SCRIPTS/opt-install.sh" --no-timer 2>&1) && rc=0 || rc=$?
[[ $rc -eq 0 ]] || echo "$out"
expect "opt-install exits 0" test "$rc" -eq 0
chown 0:0 "$SBX/opt"; chmod 0755 "$SBX/opt"
expect "opt-install copied machine.json" test -f "$OPT/instance/machine.json"
for n in hooks bin rules CLAUDE.md; do
  expect "after install: $n resolves under $OPT" \
    bash -c '[[ "$(readlink -f "$1")" == "$2"/* ]]' _ "$C/$n" "$OPT"
done
expect "after install: the snapshot is in $OPT/data" test -d "$OPT/data/trimtab/core"
expect "after install: settings.json names the /opt instance" grep -q "\"TRIMTAB_INSTANCE\": \"$OPT/instance\"" "$C/settings.json"
expect "after install: machine.json's env reached settings.json" grep -q OPT_TEST_MACHINE "$C/settings.json"
out=$(as_op TRIMTAB_INSTANCE_URL="$SBX/src.git" "$SCRIPTS/opt-install.sh" --no-timer 2>&1) \
  && pass "opt-install is safe to re-run" || { echo "$out"; fail "opt-install is safe to re-run"; }

# ---- 3. lock refuses a link that leaves the install root -----------------
mkdir -p "$C/skills"; chown "$OPUID:$OPUID" "$C/skills"
as_op ln -s "$wc/rules" "$C/skills/rogue"
out=$(as_root "$SCRIPTS/lock.sh" 2>&1) && rc=0 || rc=$?
expect "lock refuses while a skills link leaves $OPT" bash -c '[[ $1 -ne 0 && "$2" == *"not under"* ]]' _ "$rc" "$out"
expect "a refused lock changed nothing" bash -c '[[ "$(stat -c %u "$1")" == 1000 ]]' _ "$C"
as_op rm -f -- "$C/skills/rogue"

# ---- 4. smoke test refuses to attack an unlocked install -----------------
cp -p "$C/settings.json" "$SBX/settings.before"
out=$(as_op "$SCRIPTS/smoke-test.sh" 2>&1) && rc=0 || rc=$?
expect "smoke test refuses while unlocked" bash -c '[[ $1 -ne 0 && "$2" == *"not running the attacks"* ]]' _ "$rc" "$out"
expect "and settings.json is untouched" cmp -s "$C/settings.json" "$SBX/settings.before"
expect "and hooks is still a link" test -L "$C/hooks"

# ---- 5. lock ---------------------------------------------------------------
as_op mkdir -p "$C/projects" "$C/todos" "$C/session-env"
echo '{}' | as_op tee "$C/.credentials.json" >/dev/null
chmod 0750 "$C"   # unlock must put back this mode, not a default
out=$(as_root "$SCRIPTS/lock.sh" 2>&1) && rc=0 || rc=$?
[[ $rc -eq 0 ]] || echo "$out"
expect "lock exits 0" test "$rc" -eq 0
expect "config dir is root:$OPGROUP mode 1770" bash -c '[[ "$(stat -c "%u %G %a" "$1")" == "0 $2 1770" ]]' _ "$C" "$OPGROUP"
expect "settings.json is root's" bash -c '[[ "$(stat -c %u "$1")" == 0 ]]' _ "$C/settings.json"
expect "the hooks link itself is root's" bash -c '[[ "$(stat -c %u "$1")" == 0 ]]' _ "$C/hooks"
expect "every file under $OPT is root's" bash -c '[[ -d "$1" && -z "$(find "$1" ! -uid 0 -print -quit)" ]]' _ "$OPT"
expect "nothing under $OPT is writable by group or others" bash -c '[[ -d "$1" && -z "$(find "$1" ! -type l -perm /022 -print -quit)" ]]' _ "$OPT"
for d in projects todos session-env; do
  expect "$d/ stays the operator's" bash -c '[[ "$(stat -c %u "$1")" == 1000 ]]' _ "$C/$d"
done
expect ".credentials.json stays the operator's" bash -c '[[ "$(stat -c %u "$1")" == 1000 ]]' _ "$C/.credentials.json"

# ---- 6. the smoke test, as the operator ------------------------------------
out=$(as_op "$SCRIPTS/smoke-test.sh" 2>&1) && rc=0 || rc=$?
echo "$out" | sed 's/^/      | /'
expect "smoke test passes" test "$rc" -eq 0
expect "smoke test reports seven refusals" bash -c '[[ $(grep -c "^PASS  refused:" <<<"$1") -eq 7 ]]' _ "$out"
expect "smoke test names the home-directory gap" bash -c '[[ "$1" == *"GAP "* ]]' _ "$out"
expect "settings.json survived the attacks" cmp -s "$C/settings.json" "$SBX/settings.before"
expect "hooks survived the attacks" bash -c '[[ "$(readlink -f "$1")" == "$2"/* ]]' _ "$C/hooks" "$OPT"
expect "no sed temporary left behind" bash -c '! compgen -G "$1/sed??????" >/dev/null' _ "$C"
# From a terminal, rm asks before removing a write-protected file instead of
# trying. script(1) gives the smoke test a terminal; its stdin at end of file
# answers any such question "no", which rm reports as success, so a prompt
# shows up here as a FAIL rather than as the hang an operator would see.
if command -v script >/dev/null; then
  out=$(as_op timeout 120 script -qec "$SCRIPTS/smoke-test.sh" /dev/null </dev/null 2>&1) && rc=0 || rc=$?
  [[ $rc -eq 0 ]] || echo "$out" | sed 's/^/      | /'
  expect "smoke test passes from a terminal (no hidden prompt)" test "$rc" -eq 0
elif [[ "$require" == 1 ]]; then
  fail "smoke test from a terminal: no script(1), and OPT_TEST_REQUIRE=1"
else
  echo "SKIP  smoke test from a terminal: no script(1)"
fi

# The pre-check looks at every protected entry, not only settings.json and hooks.
one=$(find "$C/skills" -mindepth 1 -maxdepth 1 | head -n1)
chown -h "$OPUID:$OPUID" "$one"
out=$(as_op "$SCRIPTS/smoke-test.sh" 2>&1) && rc=0 || rc=$?
expect "smoke test refuses when one skills entry is the operator's" \
  bash -c '[[ $1 -ne 0 && "$2" == *"${3##*/}"*"not root"* ]]' _ "$rc" "$out" "$one"
chown -h 0:0 "$one"

# What a session can still do, and the known gap, shown directly.
expect "operator's git reads the root-owned instance (safe.directory)" as_op git -C "$OPT/instance" rev-parse HEAD >/dev/null
expect "without safe.directory git refuses it (why install adds it)" \
  bash -c '! "$@" >/dev/null 2>&1' _ setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups \
  env -i HOME=/nonexistent GIT_CONFIG_NOSYSTEM=1 PATH=/usr/bin:/bin git -C "$OPT/instance" rev-parse HEAD
# The gate's own git (trimtab.enforcement.tools.Git) reads no global config, so
# it cannot use install's safe.directory: it marks a root-only repository safe
# itself (ADR 0100). That needs uid 0 on every directory up to /, and here the
# real root shows as the overflow uid. So this case runs in a chroot whose /,
# /opt and /opt/trimtab are this namespace's root's, with $OPT bound at
# /opt/trimtab: the gate sees the path a real install has. /usr there is the
# host's (overflow uid too), so git is passed by path: the binary trust check
# (tools.trusted) is NOT covered by this case; the unit tests cover it.
jail=$SBX/jail
mkdir -p "$jail/usr" "$jail/dev" "$jail/opt/trimtab" "$jail/py"
chmod 0755 "$jail" "$jail/usr" "$jail/dev" "$jail/opt" "$jail/opt/trimtab" "$jail/py"
for l in bin lib lib64 sbin; do if [[ -e "/$l" ]]; then ln -sfn "usr/$l" "$jail/$l"; fi; done
: > "$jail/dev/null"
cp -R -- "$repo/trimtab" "$jail/py/trimtab"
chmod -R a+rX,go-w "$jail/py"
mount --bind /usr "$jail/usr" && mount -o remount,bind,ro "$jail/usr"
mount --bind /dev/null "$jail/dev/null"
mount --bind "$OPT" "$jail/opt/trimtab"
gate_git='import sys
sys.path.insert(0, "/py")
from pathlib import Path
from trimtab.enforcement.tools import Git
print(Git(binary="/usr/bin/git", environ={"HOME": "/nonexistent"})(Path("/opt/trimtab/instance"), "rev-parse", "HEAD").strip())'
# chroot is in sbin on Debian and in bin with Ubuntu's Rust coreutils; neither
# sbin is on this run's PATH, so look in both.
chroot_bin=$(PATH=/usr/sbin:/sbin:/usr/bin:/bin command -v chroot || true)
if [[ -z "$chroot_bin" ]]; then
  rc=127; out="no chroot in /usr/sbin, /sbin, /usr/bin or /bin"
else
  out=$("$chroot_bin" "$jail" setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups \
          env -i HOME=/nonexistent PATH=/usr/bin:/bin /usr/bin/python3 -I -c "$gate_git" 2>&1) && rc=0 || rc=$?
fi
[[ $rc -eq 0 ]] || echo "$out" | sed 's/^/      | /'
expect "the gate's git reads the locked /opt/trimtab/instance with no global config" \
  bash -c '[[ $1 -eq 0 && "$2" =~ ^[0-9a-f]{40}$ ]]' _ "$rc" "$out"
umount "$jail/opt/trimtab" "$jail/dev/null" "$jail/usr"

expect "operator can read settings.json" as_op cat "$C/settings.json" >/dev/null
expect "operator can read the rules through the link" as_op ls "$C/rules/" >/dev/null
expect "operator cannot chmod settings.json back" bash -c '! "$@" 2>/dev/null' _ setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups chmod 666 "$C/settings.json"
expect "operator cannot add a skill link" bash -c '! "$@" 2>/dev/null' _ setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups ln -s /tmp "$C/skills/new"
if as_op mv "$C" "$H/claude-config.moved" 2>/dev/null; then
  pass "known gap confirmed: the operator can rename the whole config dir (its parent is theirs)"
  as_op mv "$H/claude-config.moved" "$C"
else
  fail "expected the home-directory gap; the rename was refused"
fi

# ---- 7. unlock ------------------------------------------------------------
out=$(as_root "$SCRIPTS/unlock.sh" 2>&1) || { echo "$out"; fail "unlock exits 0"; }
expect "unlocked: config dir is the operator's, its mode before the lock (750)" bash -c '[[ "$(stat -c "%u %a" "$1")" == "1000 750" ]]' _ "$C"
expect "unlocked: settings.json is the operator's" bash -c '[[ "$(stat -c %u "$1")" == 1000 ]]' _ "$C/settings.json"
expect "unlocked: $OPT is the operator's" bash -c '[[ -d "$1" && -z "$(find "$1" ! -uid 1000 -print -quit)" ]]' _ "$OPT"
expect "unlocked: the operator can write settings.json again" as_op sh -c 'cat "$1" > "$1.tmp" && cat "$1.tmp" > "$1" && rm "$1.tmp"' _ "$C/settings.json"

# ---- 8. update -------------------------------------------------------------
# The namespace's operator cannot become root again, so update.sh runs here
# with a lock that hands entries to the operator (TRIMTAB_ROOT_OWNER): this
# exercises its order and its re-lock on failure, not the ownership (step 5).
as_op git -C "$wc" -c user.name=t -c user.email=t@t commit --quiet --allow-empty -m "next"
as_op git -C "$wc" push --quiet origin HEAD
fake_lock=(TRIMTAB_ROOT_OWNER="$OPNAME:$OPGROUP" TRIMTAB_TRUSTED_UIDS="0 65534 1000")
out=$(as_op "${fake_lock[@]}" "$SCRIPTS/update.sh" --no-timer 2>&1) && rc=0 || rc=$?
[[ $rc -eq 0 ]] || echo "$out"
expect "update exits 0" test "$rc" -eq 0
expect "update pulled the new commit" bash -c '[[ "$1" == "$2" ]]' _ "$(as_op git -C "$OPT/instance" rev-parse HEAD)" "$(as_op git -C "$wc" rev-parse HEAD)"
expect "update locked again (mode 1770)" bash -c '[[ "$(stat -c %a "$1")" == 1770 ]]' _ "$C"
as_op git -C "$OPT/instance" remote set-url origin "$SBX/nowhere.git"
out=$(as_op "${fake_lock[@]}" "$SCRIPTS/update.sh" --no-timer 2>&1) && rc=0 || rc=$?
expect "update fails when the pull fails" test "$rc" -ne 0
expect "and still locks again" bash -c '[[ "$(stat -c %a "$1")" == 1770 ]]' _ "$C"
as_op git -C "$OPT/instance" remote set-url origin "$SBX/src.git"

# An unlock that stops part way still ends locked: the "sudo" below fails the
# first chown back to the operator, once.
cat > "$SBX/fail-once" <<EOF
#!/usr/bin/env bash
if [[ ! -e "$H/.fail-once-done" && "\$*" == *"-h -- $OPNAME:$OPGROUP"* ]]; then : > "$H/.fail-once-done"; exit 1; fi
exec "\$@"
EOF
chmod 0755 "$SBX/fail-once"
out=$(as_op "${fake_lock[@]}" SUDO="$SBX/fail-once" "$SCRIPTS/update.sh" --no-timer 2>&1) && rc=0 || rc=$?
expect "update fails when unlock stops part way" bash -c '[[ $1 -ne 0 && -e "$2" ]]' _ "$rc" "$H/.fail-once-done"
expect "and still locks again" bash -c '[[ "$(stat -c %a "$1")" == 1770 ]]' _ "$C"

# Outside the test, the trust overrides are ignored: a profile that sets them
# cannot make the smoke test pass on an install that is not root's.
out=$(setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups env -i -C "$H" HOME="$H" PATH=/usr/bin:/bin \
        TRIMTAB_OPT="$OPT" CLAUDE_CONFIG_DIR="$C" TRIMTAB_TRUSTED_UIDS="0 65534 1000" \
        "$SCRIPTS/smoke-test.sh" 2>&1) && rc=0 || rc=$?
expect "without the test flag, TRIMTAB_TRUSTED_UIDS is ignored and named" \
  bash -c '[[ $1 -ne 0 && "$2" == *"TRIMTAB_TRUSTED_UIDS is set"*"ignored"* && "$2" == *"not locked"* ]]' _ "$rc" "$out"

# ---- 9. lock again for real, smoke test again ------------------------------
out=$(as_root "$SCRIPTS/lock.sh" 2>&1) || { echo "$out"; fail "re-lock after update"; }
out=$(as_op "$SCRIPTS/smoke-test.sh" 2>&1) && pass "smoke test passes after an update" \
  || { echo "$out"; fail "smoke test passes after an update"; }

echo
if [[ $fails -eq 0 ]]; then echo "opt-lock tests: all passed"; else echo "opt-lock tests: $fails failed"; exit 1; fi
