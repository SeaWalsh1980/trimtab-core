# 0102. The shim validates the plan-run keys of instance.json inline

## Status

Proposed (2026-12-19). Accepted when the PR that adds it merges. Extends ADR 0003 (the shim) and ADR 0063 §5 (the
keys the reader gained); it rewrites neither.

## Context

`shim/bootstrap.sh` validates `instance.json` with its own inline `python3 -I` block before anything is fetched. It
exists because the shim runs before the base package is verified, so it cannot import `trimtab/instance.py`. Its
comment said a test pinned the two "key for key". It did not, for the keys ADR 0063 and ADR 0101 added to the
reader (`TOP` now holds `enforcement`, `secret_scan`, `review` and `fix_limits`). The shim's top-level allow-list
still read `schema_version, repo, base, guards, accounts`.

Effect: any instance that uses a plan-run key stops at the shim with `instance.json: enforcement: unknown key` and
`instance.json is invalid (see above); nothing was changed`. Seen in SeaWalsh1980/Trimtab PR #284 (`lint-test`,
every `bootstrap:` step). On the host the same file fails at `bootstrap.sh` and `update.sh`, so the lock bump for
ControlTower (the first autonomous plan run) cannot land.

Constraints in force: the shim's check is the gate for what gets installed, so it fails closed and names the key;
a refusal changes nothing (ADR 0003); the shim runs with nothing from the caller on its path (`python3 -I`); and
the shim is copied byte for byte into each instance, so its text is a public contract with every instance.

## Decision

**1. Extend the inline validator** with `enforcement`, `secret_scan`, `review` and `fix_limits`, under the reader's
rules at the same commit: `_enforcement` (record path, project names without case collisions, row ids E1-E23, the
job's workflow and name, and `event`: `push`, or for E2, E3, E4 and E22 a pull-request event, per ADR 0101),
`_job_ref`, `_review` (run, facts, login, label, the five tags, bounds, comment policy) and `_fix_limits` (marker
and threshold lists, their bounds, blank and duplicate entries, patterns that compile). The same regexes and
bounds, the same refusal of `cloud` and `routines` at every level. The shim carries `PR_EVENTS` and `PR_ROWS` as
literals, because it cannot import `trimtab/config.py`.

**2. Make the agreement a test that cannot go stale.** `tests/trimtab/test_shim.py` runs the shim's validator
(extracted from `bootstrap.sh`) and `instance.parse` on the same documents and requires the same verdict, and a
refusal that names the same key.

- The key sets come from `instance.py` (`TOP`, `BASE`, `GUARDS`, `ACCOUNTS`, `ENFORCEMENT`, `ROW_JOB`, `JOB`,
  `REVIEW`, `RUN_JOB`, `TAGS`, `FIX_LIMITS`). For each level, the fixture must hold exactly the reader's keys, so a
  key the reader gains fails the test until the fixture and the shim learn it. Each level is then probed with
  every key removed, and with an unknown key, `cloud` and `routines` added.
- Every top-level key the reader knows must pass the shim's unknown-key check, with no fixture needed.
- The `event` rule is run for every row E1-E23 against every event, with the accepted set computed from
  `config.PR_EVENTS` and `config.PR_ROWS`, so a change to ADR 0101's rows fails the shim until it follows.
- A table of good and bad values for each new key (bounds at, below and above the limit; wrong types; newline,
  case and length edges), and two end-to-end runs of the real shim: a file with every key passes, and a bad value
  in each of the four sections exits 1, names the key and creates no snapshot.

## Options considered

- **(a) Extend the inline validator and pin it by test (chosen).** The shim stays self-contained; the drift is
  caught by CI the day the reader changes.
- **(b) The shim calls the base package's reader.** Rejected. The reader lives in the package, and the package
  is fetched from the commit that `instance.json` names. The shim must therefore validate `base.repo` and
  `base.sha` before it may fetch anything, so the reader cannot be the check that lets the fetch happen. Running
  it after the fetch makes fetched, not yet verified code the gate on its own admission, and any key it reads
  (`accounts`, `enforcement`) would be judged by the code the file chose.
- **(c) The shim validates only the keys it needs (`repo`, `base`) and ignores the rest.** Rejected. The shim's
  check is the gate for what gets installed, and it holds the `accounts` rules and the refusal of routine and
  environment IDs for the whole file today. Ignoring the plan-run sections would let a malformed one through to the
  installer's reader in a half-trusted state, and would make the shim's rule "the keys I know are checked" a silent
  exception list. It also is not smaller: it needs the same allow-list change, with weaker guarantees.
- **(d) Generate the shim's validator from `instance.py`.** Not taken. It would remove the duplication, but the
  generated block would need its own verification and build step, and the shim is a hand-readable copy that
  instances inspect. The test gives the same protection against drift at lower cost.

## Consequences

- The shim and the reader now agree on every key and every rule at the commit this record lands. A test fails when
  either changes alone for: every key set, the numeric bounds, `EVENTS`, `PR_EVENTS` and `PR_ROWS`. The regular
  expressions (workflow, job name, record, label, tag, login) are pinned only by the table of values, at their
  edges, so a change to one in the reader alone is caught only if a row sits on the changed edge. The cost is a
  second copy of the rules, kept equal by the tests, not by construction.
- The shim's text changes, so each instance's copy of `bootstrap.sh` must be replaced by a byte copy (a separate
  step per instance), and each instance pins the base commit that holds it.
- The shim's `PR_EVENTS` and `PR_ROWS` are literals. If ADR 0101's sets change, the `event` test fails until the
  shim's literals follow.
- Found and not fixed here: `instance._review` raises `TypeError` rather than `InstanceFileError` when
  `review.run.event` is an unhashable value (a list), because it tests membership in a set. The shim refuses it
  cleanly. The reader's behaviour is out of scope and is reported apart.
