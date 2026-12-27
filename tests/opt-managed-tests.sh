#!/usr/bin/env bash
# Tests scripts/opt/managed-settings.sh, and update.sh's refresh of it, without
# sudo and without touching the real /etc, /opt or ~/.claude.
#
# Same approach as tests/opt-lock-tests.sh: a private user namespace with its
# own mounts (unshare --map-auto --map-root-user --mount), in which the caller
# is "root" and uid 1000 plays the operator, so ownership and EACCES are the
# kernel's own. /tmp is a fresh tmpfs holding the sandbox; the real
# ~/.claude, ~/.local/share/trimtab, /opt and /etc are remounted read-only.
# The managed directory is $SBX/etc/claude-code, named through
# TRIMTAB_MANAGED_DIR, which the scripts honour only with TRIMTAB_OPT_TEST=1.
#
# It does not run bootstrap: it builds a locked layout directly (the snapshot's
# hooks are this checkout's, settings.json is settings.base.json plus an env),
# since tests/opt-lock-tests.sh already covers getting there. It cannot run
# Claude Code, so what Claude Code does with the files is not tested here; the
# ADR lists the checks to make by hand.
#
# Needs unshare with --map-auto (util-linux 2.38+), newuidmap and a
# /etc/subuid range for the caller. Without them it prints SKIP and exits 0.
set -euo pipefail
[[ -n "${OPT_TEST_TRACE:-}" ]] && set -x
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ "${1:-}" != --inner ]]; then
  if ! unshare --map-auto --map-root-user --mount true 2>/dev/null; then
    echo "SKIP  opt-managed tests: no user namespace with subordinate ids here"
    exit 0
  fi
  exec unshare --map-auto --map-root-user --mount \
    env OPT_TEST_REAL_HOME="$HOME" OPT_TEST_TRACE="${OPT_TEST_TRACE:-}" "$repo/tests/opt-managed-tests.sh" --inner
fi

# ---- inside the namespace, as its root -----------------------------------
[[ $EUID -eq 0 ]] || { echo "inner run is not root in its namespace" >&2; exit 1; }
for v in $(compgen -v HOOK_ALLOW_); do unset "$v"; done
unset TRIMTAB_INSTANCE CLAUDE_CONFIG_DIR XDG_DATA_HOME XDG_CONFIG_HOME

for p in "$OPT_TEST_REAL_HOME/.claude" "$OPT_TEST_REAL_HOME/.local/share/trimtab" /opt /etc; do
  [[ -d "$p" ]] || continue
  mount --bind "$p" "$p" && mount -o remount,bind,ro "$p"
done
mount -t tmpfs tmpfs /tmp
chmod 1777 /tmp

OPUID=1000
OPNAME=$(id -un "$OPUID")
OPGROUP=$(id -gn "$OPUID")
SBX=/tmp/sbx
H=$SBX/home
C=$H/claude-config
OPT=$SBX/opt/trimtab
MD=$SBX/etc/claude-code
MS=$MD/managed-settings.json
MM=$MD/managed-mcp.json
SHA1=1111111111111111111111111111111111111111
SHA2=2222222222222222222222222222222222222222
mkdir -p "$SBX" "$H" "$SBX/etc" "$OPT/data/trimtab/core"
chmod 0755 "$SBX" "$SBX/etc" "$SBX/opt" "$OPT" "$OPT/data" "$OPT/data/trimtab" "$OPT/data/trimtab/core"
SCRIPTS=$SBX/scripts/opt
mkdir -p "$SCRIPTS"
cp -- "$repo"/scripts/opt/* "$SCRIPTS/"
chmod -R a+rX "$SBX/scripts"

fails=0
pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1${2:+ ($2)}"; fails=$((fails + 1)); }
expect() { local label=$1; shift; if "$@"; then pass "$label"; else fail "$label"; fi; }

common=(SUDO= TRIMTAB_OPT_TEST=1 TRIMTAB_OPT="$OPT" CLAUDE_CONFIG_DIR="$C" TRIMTAB_TRUSTED_UIDS="0 65534"
        TRIMTAB_MANAGED_DIR="$MD" PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8)
as_op()   { setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups \
              env -i -C "$H" HOME="$H" USER="$OPNAME" "${common[@]}" "$@"; }
as_root() { env -i HOME=/root "${common[@]}" TRIMTAB_USER="$OPNAME" "$@"; }
ms() { as_root "$SCRIPTS/managed-settings.sh" "$@"; }
msq() { ms "$@" >/dev/null 2>&1; }

# ---- a locked layout ----------------------------------------------------
snap() { # snap <sha>: a base snapshot holding this checkout's hooks
  mkdir -p "$OPT/data/trimtab/core/$1"
  cp -a "$repo/hooks" "$OPT/data/trimtab/core/$1/hooks"
}
snap "$SHA1"
mkdir -p "$OPT/instance"
mkdir -p "$C"
ln -s "$OPT/data/trimtab/core/$SHA1/hooks" "$C/hooks"
python3 -I - "$repo/settings.base.json" "$OPT/instance" > "$C/settings.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))
s["env"] = {"TRIMTAB_INSTANCE": sys.argv[2], "OPT_TEST_MACHINE": "1"}
print(json.dumps(s, indent=2))
PY
cp "$C/settings.json" "$SBX/settings.good"
chown -R "$OPUID:$OPUID" "$H"
lock() {
  chown -R 0:0 "$OPT"; chmod -R go-w "$OPT"
  chown -h 0:0 "$C/hooks" "$C/settings.json"; chmod 0644 "$C/settings.json"
  chown "0:$OPGROUP" "$C"; chmod 1770 "$C"
}

# ---- 1. refuses on an unlocked install -----------------------------------
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses while settings.json is the operator's" bash -c '[[ $1 -ne 0 && "$2" == *"run lock.sh first"* ]]' _ "$rc" "$out"
expect "and created no managed directory" test ! -e "$MD"
lock

# ---- 2. install ----------------------------------------------------------
out=$(ms 2>&1) && rc=0 || rc=$?
[[ $rc -eq 0 ]] || echo "$out"
expect "installs on a locked layout" test "$rc" -eq 0
for f in "$MS" "$MM"; do
  expect "${f##*/} is root's, mode 0644" bash -c '[[ "$(stat -c "%u %a" "$1")" == "0 644" ]]' _ "$f"
done
expect "the managed directory is root's, mode 0755" bash -c '[[ "$(stat -c "%u %a" "$1")" == "0 755" ]]' _ "$MD"

# ---- 3. what the managed file says ---------------------------------------
check_ms=$(cat <<'PY'
import json, os, sys
ms, mm, live, hooks_dir, inst = sys.argv[1:6]
m = json.load(open(ms)); l = json.load(open(live))
errs = []
for k in ("allowManagedHooksOnly", "allowManagedMcpServersOnly", "disableSideloadFlags"):
    if m.get(k) is not True: errs.append(f"{k} is not true")
if "disableAllHooks" in m: errs.append("disableAllHooks is set")
if m.get("env") != {"TRIMTAB_INSTANCE": inst}: errs.append(f"env is {m.get('env')}")
guards = {"guard-paths.sh", "guard-bash.sh", "guard-security.sh", "guard-mcp.sh", "guard-github.sh"}
seen_guards = set()
for event, groups in l["hooks"].items():
    if len(m["hooks"].get(event, [])) != len(groups): errs.append(f"{event}: hook count differs")
for event, groups in m["hooks"].items():
    for g in groups:
        for h in g["hooks"]:
            c = h["command"]
            if ".claude/hooks" in c: errs.append(f"{event}: still names .claude/hooks")
            if c.startswith('"/'):
                p = c[1:].split('"', 1)[0]
                if not p.startswith(hooks_dir + "/"): errs.append(f"{event}: {p} is not under {hooks_dir}")
                if not os.access(p, os.X_OK): errs.append(f"{event}: {p} is not executable")
                name = os.path.basename(p)
                want = "block" if (name in guards and event == "PreToolUse") else None
                if h.get("onFailure") != want: errs.append(f"{event} {name}: onFailure {h.get('onFailure')}")
                if want: seen_guards.add(name)
            elif h.get("onFailure"):
                errs.append(f"{event}: an inline command has onFailure")
if seen_guards != guards: errs.append(f"guards with onFailure block: {sorted(seen_guards)}")
if json.load(open(mm)) != {"mcpServers": {}}: errs.append("managed-mcp.json is not empty")
print("\n".join(errs))
sys.exit(1 if errs else 0)
PY
)
out=$(python3 -I -c "$check_ms" "$MS" "$MM" "$C/settings.json" "$OPT/data/trimtab/core/$SHA1/hooks" "$OPT/instance" 2>&1) && rc=0 || rc=$?
[[ $rc -eq 0 ]] || echo "$out" | sed 's/^/      | /'
expect "managed file: hooks rewritten to the root-owned snapshot, guards block on failure, policy keys set, env trimmed" test "$rc" -eq 0
expect "the liveness check now tests the snapshot's hooks" grep -qF "[ -x \\\"$OPT/data/trimtab/core/$SHA1/hooks/\$g.sh\\\" ]" "$MS"

# ---- 4. the operator reads, and cannot change, the managed files ----------
expect "operator can read managed-settings.json" bash -c '"$@" >/dev/null' _ setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups cat "$MS"
expect "operator can read managed-mcp.json" bash -c '"$@" >/dev/null' _ setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups cat "$MM"
nope() { ! setpriv --reuid "$OPUID" --regid "$OPUID" --clear-groups "$@" 2>/dev/null; }
expect "operator cannot append to managed-settings.json" nope sh -c 'echo x >> "$1"' _ "$MS"
expect "operator cannot delete managed-settings.json" nope rm -f "$MS"
expect "operator cannot rename the managed directory" nope mv "$MD" "$SBX/etc/moved"
expect "operator cannot add a drop-in" nope sh -c 'echo {} > "$1/managed-settings.d"' _ "$MD"

# ---- 5. idempotent, and --check agrees ---------------------------------
before=$(stat -c %Y.%i "$MS")
out=$(ms 2>&1) && rc=0 || rc=$?
expect "a re-run writes nothing" bash -c '[[ $1 -eq 0 && "$2" == *"managed-settings.json up to date"* && "$3" == "$4" ]]' _ "$rc" "$out" "$before" "$(stat -c %Y.%i "$MS")"
expect "--check passes when up to date" msq --check

# ---- 6. the instance's policy file ---------------------------------------
cp -p "$MS" "$SBX/ms.before"
echo '{"disableAllHooks": true}' > "$OPT/instance/managed.instance.json"
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses an instance policy that sets disableAllHooks" bash -c '[[ $1 -ne 0 && "$2" == *"disableAllHooks"* ]]' _ "$rc" "$out"
echo '{"allowManagedHooksOnly": false}' > "$OPT/instance/managed.instance.json"
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses an instance policy that sets allowManagedHooksOnly" bash -c '[[ $1 -ne 0 && "$2" == *"allowManagedHooksOnly"* ]]' _ "$rc" "$out"
expect "a refusal leaves the managed file as it was" cmp -s "$MS" "$SBX/ms.before"
echo '{"allowAllClaudeAiMcps": true, "deniedMcpServers": [{"serverName": "x"}]}' > "$OPT/instance/managed.instance.json"
expect "--check sees the policy change" bash -c '! "$@" >/dev/null 2>&1' _ env -i HOME=/root "${common[@]}" TRIMTAB_USER="$OPNAME" "$SCRIPTS/managed-settings.sh" --check
out=$(ms 2>&1) || echo "$out"
expect "an allowed instance policy reaches the managed file" python3 -I -c '
import json,sys; m=json.load(open(sys.argv[1]))
sys.exit(0 if m.get("allowAllClaudeAiMcps") is True and m.get("deniedMcpServers")==[{"serverName":"x"}] and m["allowManagedHooksOnly"] is True else 1)' "$MS"
chown "$OPUID" "$OPT/instance/managed.instance.json"
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses an instance policy file that is not root's" bash -c '[[ $1 -ne 0 && "$2" == *"not root"* ]]' _ "$rc" "$out"
rm -f "$OPT/instance/managed.instance.json"

echo '{"mcpServers": {}, "allowManagedHooksOnly": false}' > "$OPT/instance/managed-mcp.instance.json"
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses a managed-mcp.instance.json with other keys" bash -c '[[ $1 -ne 0 && "$2" == *"mcpServers"* ]]' _ "$rc" "$out"
echo '{"mcpServers": {"docs": {"type": "http", "url": "https://example.invalid/mcp"}}}' > "$OPT/instance/managed-mcp.instance.json"
out=$(ms 2>&1) || echo "$out"
expect "the instance's MCP servers reach managed-mcp.json" grep -q example.invalid "$MM"
rm -f "$OPT/instance/managed-mcp.instance.json"
ms >/dev/null 2>&1

# ---- 7. refusals on the live settings --------------------------------------
cp -p "$MS" "$SBX/ms.before"
put_settings() { python3 -I -c "$1" "$SBX/settings.good" > "$C/settings.json"; chown 0:0 "$C/settings.json"; }
put_settings 'import json,sys; s=json.load(open(sys.argv[1])); s["env"]["HOOK_ALLOW_PATHS"]="1"; print(json.dumps(s))'
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses a settings.json that names HOOK_ALLOW_*" bash -c '[[ $1 -ne 0 && "$2" == *"HOOK_ALLOW_"* ]]' _ "$rc" "$out"
put_settings 'import json,sys; s=json.load(open(sys.argv[1])); s["hooks"]["Stop"]=[{"hooks":[{"type":"command","command":"\"$HOME/.claude/hooks/nope.sh\""}]}]; print(json.dumps(s))'
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses a hook whose script is missing" bash -c '[[ $1 -ne 0 && "$2" == *"nope.sh"*"missing"* ]]' _ "$rc" "$out"
put_settings 'import json,sys; s=json.load(open(sys.argv[1])); s["hooks"]["Stop"]=[{"hooks":[{"type":"command","command":"\"$CLAUDE_CONFIG_DIR/hooks/x.sh\""}]}]; print(json.dumps(s))'
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses a hook that still names the config directory" bash -c '[[ $1 -ne 0 && "$2" == *"still names the config directory"* ]]' _ "$rc" "$out"
cp "$SBX/settings.good" "$C/settings.json"; chown 0:0 "$C/settings.json"; chmod 0644 "$C/settings.json"
chown "$OPUID" "$OPT/data/trimtab/core/$SHA1/hooks"
out=$(ms 2>&1) && rc=0 || rc=$?
expect "refuses when the hooks directory is the operator's" bash -c '[[ $1 -ne 0 && "$2" == *"not root"* ]]' _ "$rc" "$out"
chown 0 "$OPT/data/trimtab/core/$SHA1/hooks"
expect "no refusal changed the managed file" cmp -s "$MS" "$SBX/ms.before"

# ---- 8. the test overrides are ignored outside the test -------------------
out=$(env -i HOME=/root PATH=/usr/bin:/bin SUDO= TRIMTAB_OPT="$OPT" CLAUDE_CONFIG_DIR="$C" TRIMTAB_USER="$OPNAME" \
        TRIMTAB_MANAGED_DIR="$SBX/elsewhere" "$SCRIPTS/managed-settings.sh" --print 2>&1) && rc=0 || rc=$?
expect "without the test flag, TRIMTAB_MANAGED_DIR is ignored and named" \
  bash -c '[[ "$1" == *"TRIMTAB_MANAGED_DIR is set"*"ignored"* && "$1" != *"$2"*json* ]]' _ "$out" "$SBX/elsewhere"
expect "and nothing was written there" test ! -e "$SBX/elsewhere"

# ---- 9. update.sh refreshes the managed file to the new snapshot ----------
# update.sh runs as the operator, who cannot become root in the namespace. So,
# as in opt-lock-tests.sh, the operator stands in for root here: the lock and
# unlock are stubs, the operator's uid is trusted, and everything it touches
# is the operator's. This exercises update.sh's order, not ownership.
UPD=$SBX/scripts-update
cp -a "$repo/hooks" "$SBX/hooks-src"; chmod -R a+rX "$SBX/hooks-src"   # the operator cannot read this checkout
mkdir -p "$UPD"; cp -- "$SCRIPTS"/* "$UPD/"
# The stub lock keeps the one step of lock.sh that the refresh's own check
# depends on: no group or other write anywhere under the install root.
printf '#!/usr/bin/env bash\necho "  (stub) $0"\n' > "$UPD/unlock.sh"
printf '#!/usr/bin/env bash\necho "  (stub) $0"\nchmod -R go-w -- "$TRIMTAB_OPT"\n' > "$UPD/lock.sh"
chmod -R a+rX "$UPD"; chmod 0755 "$UPD"/*.sh
git init --quiet --bare "$SBX/src.git"
git clone --quiet "$SBX/src.git" "$SBX/build" 2>/dev/null  # "empty repository" warning
cat > "$SBX/build/bootstrap.sh" <<EOF
#!/usr/bin/env bash
# Stand-in shim: the pull brought a new base pin, so link the new snapshot.
set -euo pipefail
[[ -n "${OPT_TEST_TRACE:-}" ]] && set -x
d=\$XDG_DATA_HOME/trimtab/core/$SHA2
[[ -d \$d ]] || { mkdir -p "\$d"; cp -a "$SBX/hooks-src" "\$d/hooks"; }
rm -f "\$CLAUDE_CONFIG_DIR/hooks"; ln -s "\$d/hooks" "\$CLAUDE_CONFIG_DIR/hooks"
EOF
chmod +x "$SBX/build/bootstrap.sh"
git -C "$SBX/build" add -A
git -C "$SBX/build" -c user.name=t -c user.email=t@t commit --quiet -m shim
git -C "$SBX/build" push --quiet origin HEAD
rm -rf "$OPT/instance"; git clone --quiet "$SBX/src.git" "$OPT/instance"
chown -R "$OPUID:$OPUID" "$OPT" "$MD" "$SBX/src.git" "$SBX/build"
chown -h "$OPUID:$OPUID" "$C/hooks" "$C/settings.json"
chown "$OPUID" "$C"; chmod 0775 "$C"
fake=(TRIMTAB_ROOT_OWNER="$OPNAME:$OPGROUP" TRIMTAB_TRUSTED_UIDS="0 65534 $OPUID")
bump() { as_op git -C "$SBX/build" -c user.name=t -c user.email=t@t commit --quiet --allow-empty -m "$1" \
           && as_op git -C "$SBX/build" push --quiet origin HEAD; }
bump next
out=$(as_op "${fake[@]}" "$UPD/update.sh" 2>&1) && rc=0 || rc=$?
[[ $rc -eq 0 ]] || echo "$out" | sed 's/^/      | /'
expect "update exits 0" test "$rc" -eq 0
expect "update refreshed managed settings" bash -c '[[ "$1" == *"refreshing managed settings"* ]]' _ "$out"
expect "the managed hooks now name the new snapshot" grep -q "$SHA2/hooks/guard-paths.sh" "$MS"
expect "and no longer the old one" bash -c '! grep -q "$1" "$2"' _ "$SHA1" "$MS"

# A failed refresh is loud and fails the update.
chmod 0644 "$OPT/data/trimtab/core/$SHA2/hooks/guard-bash.sh"
bump again
out=$(as_op "${fake[@]}" "$UPD/update.sh" 2>&1) && rc=0 || rc=$?
expect "update fails, loudly, when the refresh is refused" \
  bash -c '[[ $1 -ne 0 && "$2" == *"MANAGED SETTINGS ARE STALE"* ]]' _ "$rc" "$out"
chmod 0755 "$OPT/data/trimtab/core/$SHA2/hooks/guard-bash.sh"

# --remove, then an update creates no managed file.
out=$(as_op "${fake[@]}" "$UPD/managed-settings.sh" --remove 2>&1) || echo "$out"
expect "--remove deletes both managed files" bash -c '[[ ! -e "$1" && ! -e "$2" ]]' _ "$MS" "$MM"
out=$(as_op "${fake[@]}" "$UPD/update.sh" 2>&1) && rc=0 || rc=$?
expect "with no managed file, update neither refreshes nor creates one" \
  bash -c '[[ $1 -eq 0 && "$2" != *"refreshing managed"* && ! -e "$3" ]]' _ "$rc" "$out" "$MS"

echo
if [[ $fails -eq 0 ]]; then echo "opt-managed tests: all passed"; else echo "opt-managed tests: $fails failed"; exit 1; fi
