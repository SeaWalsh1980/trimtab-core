"""The review loop's round ledger (ADR 0104): private, append-only, keyed by repository and branch."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from trimtab import reviewround_ledger as rl

REPO, BRANCH = "owner/proj", "feat/x"
H1, H2, C1 = "1" * 40, "2" * 40, "c" * 40
SESSION, OTHER_SESSION = "session-a", "session-b"
DIGEST, OTHER_DIGEST = "d" * 64, "e" * 64
NOW = "2026-12-20T10:00:00+00:00"


def clock():
    return NOW


def item(severity="high", path="app/x.py", line=3, category="error-handling", rule="ENG-2", key="a" * 64,
         text="The error is swallowed.", fix="Re-raise it."):
    return {"severity": severity, "path": path, "line": line, "category": category, "rule": rule, "key": key,
            "text": text, "fix": fix}


class LedgerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Path(tmp.name)
        os.chmod(self.cfg, 0o700)

    def ledger(self, branch=BRANCH):
        return rl.Ledger(self.cfg, REPO, branch, clock=clock)


class Paths(LedgerCase):
    def test_the_ledger_is_keyed_by_hashes_of_repository_and_branch(self):
        repo_key = hashlib.sha256(REPO.encode()).hexdigest()
        branch_key = hashlib.sha256(BRANCH.encode()).hexdigest()

        root = self.ledger().root

        self.assertEqual(root, self.cfg / "guard-state" / "review-rounds" / repo_key / branch_key)

    def test_two_branches_keep_separate_rounds(self):
        self.ledger().triage(H1)

        self.assertEqual(self.ledger(branch="feat/y").rounds(), [])


class Takeover(LedgerCase):
    def test_a_takeover_names_who_it_follows_and_the_rounds_so_far(self):
        led = self.ledger()
        led.call(SESSION, H1)
        led.resume(OTHER_SESSION, H1, rl.session_hash(SESSION), 2)

        self.assertEqual(led.session_events()[-1],
                         {"v": 1, "time": NOW, "type": "resume", "session": rl.session_hash(OTHER_SESSION), "head": H1,
                          "follows": rl.session_hash(SESSION), "rounds": 2})

    def test_an_earlier_owners_call_after_a_takeover_is_recorded_again(self):
        led = self.ledger()
        led.call(SESSION, H1)
        led.resume(OTHER_SESSION, H1, rl.session_hash(SESSION), 0)
        led.call(SESSION, H1)
        led.call(SESSION, H1)

        self.assertEqual([e["type"] for e in led.session_events()], ["call", "resume", "call"])

    def test_a_takeover_out_of_shape_is_refused(self):
        for follows, rounds in (("x", 1), (rl.session_hash(SESSION), -1), (rl.session_hash(SESSION), 11)):
            with self.subTest(follows=follows, rounds=rounds), self.assertRaises(rl.LedgerError):
                self.ledger().resume(OTHER_SESSION, H1, follows, rounds)


class Absent(LedgerCase):
    def test_a_branch_with_no_ledger_reads_as_empty(self):
        led = self.ledger()

        self.assertEqual((led.rounds(), led.session_events()), ([], []))


class Rounds(LedgerCase):
    def test_triage_opens_round_one_on_a_head(self):
        led = self.ledger()

        n = led.triage(H1)

        self.assertEqual((n, [r[0]["head"] for r in led.rounds()]), (1, [H1]))

    def test_triage_again_on_the_same_head_keeps_the_round(self):
        led = self.ledger()
        led.triage(H1)

        n = led.triage(H1)

        self.assertEqual((n, len(led.rounds())), (1, 1))

    def test_triage_on_a_new_head_opens_the_next_round(self):
        led = self.ledger()
        led.triage(H1)

        self.assertEqual(led.triage(H2), 2)

    def test_an_eleventh_round_is_refused(self):
        led = self.ledger()
        for n in range(10):
            led.triage(f"{n:040x}")

        with self.assertRaises(rl.LedgerError):
            led.triage("f" * 40)

    def test_a_pass_is_recorded_once_by_its_full_skill_name(self):
        led = self.ledger()
        led.triage(H1)

        led.review_pass(H1, "mattpocock-skills:code-review")
        led.review_pass(H1, "mattpocock-skills:code-review")

        passes = [e["skill"] for e in led.rounds()[0] if e["type"] == "pass"]
        self.assertEqual(passes, ["mattpocock-skills:code-review"])

    def test_a_pass_on_a_head_with_no_open_round_is_refused(self):
        led = self.ledger()
        led.triage(H1)

        with self.assertRaises(rl.LedgerError):
            led.review_pass(H2, "code-review")

    def test_a_pass_names_the_session_that_ran_it_once_for_each(self):
        led = self.ledger()
        led.triage(H1)
        for session in ("session-a", "session-a", "session-b"):
            led.review_pass(H1, "code-review", session)

        self.assertEqual([e["session"] for e in led.rounds()[0][1:]],
                         [rl.session_hash("session-a"), rl.session_hash("session-b")])

    def test_a_pass_recorded_before_passes_named_their_session_is_still_read(self):
        led = self.ledger()
        led.triage(H1)
        led.review_pass(H1, "code-review")

        self.assertNotIn("session", led.rounds()[0][1])

    def test_findings_are_held_with_their_items(self):
        led = self.ledger()
        led.triage(H1)

        led.findings(H1, "code-review", DIGEST, [item()])

        ev = led.rounds()[0][-1]
        self.assertEqual((ev["type"], ev["items"]), ("findings", [item()]))

    def test_a_second_different_submission_from_one_pass_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        led.findings(H1, "code-review", DIGEST, [item()])

        with self.assertRaises(rl.LedgerError):
            led.findings(H1, "code-review", OTHER_DIGEST, [])

    def test_the_same_submission_twice_is_held_once(self):
        led = self.ledger()
        led.triage(H1)

        led.findings(H1, "code-review", DIGEST, [item()])
        led.findings(H1, "code-review", DIGEST, [item()])

        self.assertEqual(len(led.rounds()[0]), 2)

    def test_a_finding_out_of_shape_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        bad = [item(severity="blocker"), item(path="../x"), item(line=0), item(text="caf\u00e9"),
               item(fix="x" * (rl.MAX_TEXT + 1)), item(rule="eng-2")]

        for b in bad:
            with self.subTest(b=b), self.assertRaises(rl.LedgerError):
                led.findings(H1, "code-review", DIGEST, [b])

    def test_more_findings_than_the_bound_are_refused(self):
        led = self.ledger()
        led.triage(H1)

        with self.assertRaises(rl.LedgerError):
            led.findings(H1, "code-review", DIGEST, [item(line=n + 1) for n in range(rl.MAX_ITEMS + 1)])


class Session(LedgerCase):
    def test_a_session_is_held_as_a_hash_only(self):
        led = self.ledger()

        led.commit(C1, SESSION)

        text = (led.root / "session.jsonl").read_text()
        self.assertNotIn(SESSION, text)
        self.assertEqual(led.session_events()[0]["session"], hashlib.sha256(SESSION.encode()).hexdigest())

    def test_calls_from_two_sessions_are_both_held(self):
        led = self.ledger()

        led.call(SESSION, H1)
        led.call(OTHER_SESSION, H1)

        self.assertEqual(len(led.session_events()), 2)

    def test_a_commit_that_is_not_a_full_sha_is_refused(self):
        with self.assertRaises(rl.LedgerError):
            self.ledger().commit("abc", SESSION)


class Planted(LedgerCase):
    def test_a_link_in_place_of_the_session_file_is_refused(self):
        led = self.ledger()
        led.commit(C1, SESSION)
        target = self.cfg / "elsewhere"
        target.write_text("")
        os.unlink(led.root / "session.jsonl")
        os.symlink(target, led.root / "session.jsonl")

        with self.assertRaises(rl.LedgerError):
            led.session_events()

    def test_a_file_open_to_others_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        os.chmod(led.root / "round-01.jsonl", 0o644)

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_a_directory_open_to_others_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        os.chmod(led.root, 0o755)

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_a_malformed_line_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        with open(led.root / "round-01.jsonl", "a") as fh:
            fh.write(json.dumps({"v": 1, "type": "pass", "time": NOW, "head": H1}) + "\n")

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_a_round_on_another_head_inside_a_round_file_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        with open(led.root / "round-01.jsonl", "a") as fh:
            fh.write(json.dumps({"v": 1, "type": "pass", "time": NOW, "head": H2, "skill": "x"}) + "\n")

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_a_gap_in_the_round_numbers_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        os.rename(led.root / "round-01.jsonl", led.root / "round-02.jsonl")

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_a_file_the_ledger_never_writes_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        (led.root / "notes.txt").write_text("")
        os.chmod(led.root / "notes.txt", 0o600)

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_a_findings_file_for_a_round_the_ledger_lacks_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        name = rl.skill_file(2, "code-review")
        (led.root / name).write_text("")
        os.chmod(led.root / name, 0o600)

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_a_findings_file_under_another_skills_name_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        led.findings(H1, "code-review", DIGEST, [])
        os.rename(led.root / rl.skill_file(1, "code-review"), led.root / rl.skill_file(1, "security-review"))

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_a_findings_file_with_two_submissions_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        led.findings(H1, "code-review", DIGEST, [])
        path = led.root / rl.skill_file(1, "code-review")
        with open(path, "a") as fh:
            fh.write(path.read_text())

        with self.assertRaises(rl.LedgerError):
            led.rounds()

    def test_lines_out_of_shape_are_each_refused(self):
        good = {"v": 1, "type": "pass", "time": NOW, "head": H1, "skill": "code-review"}
        cases = {
            "another version": {**good, "v": 2},
            "a version that is a bool": {**good, "v": True},
            "no time": {k: v for k, v in good.items() if k != "time"},
            "an extra field": {**good, "note": "x"},
            "a short head": {**good, "head": "1" * 12},
            "a skill out of shape": {**good, "skill": "../x"},
            "an unknown type": {**good, "type": "verdict"},
        }
        for name, line in cases.items():
            with self.subTest(name):
                led = self.ledger(branch=name)
                led.triage(H1)
                with open(led.root / "round-01.jsonl", "a") as fh:
                    fh.write(json.dumps(line) + "\n")

                with self.assertRaises(rl.LedgerError):
                    led.rounds()


class Atomic(LedgerCase):
    def test_a_second_creator_of_one_file_leaves_the_first_whole(self):
        led = self.ledger()
        led.triage(H1)
        path = led.root / "round-02.jsonl"

        first = rl.guardstate.create(path, "one\n")
        second = rl.guardstate.create(path, "two\n")

        self.assertEqual((first, second, path.read_text()), (True, False, "one\n"))

    def test_a_create_over_a_planted_link_does_not_write_through_it(self):
        led = self.ledger()
        led.triage(H1)
        target = self.cfg / "elsewhere"
        target.write_text("")
        os.symlink(target, led.root / "round-02.jsonl")

        made = rl.guardstate.create(led.root / "round-02.jsonl", "x\n")

        self.assertEqual((made, target.read_text()), (False, ""))

    def test_a_create_leaves_no_temporary_file(self):
        led = self.ledger()
        led.triage(H1)

        led.findings(H1, "code-review", DIGEST, [])

        self.assertFalse([n for n in os.listdir(led.root) if n.startswith(rl.guardstate.TEMP_PREFIX)])


    def test_a_create_past_the_size_bound_is_refused(self):
        led = self.ledger()
        led.triage(H1)

        with self.assertRaises(rl.guardstate.GuardStateError):
            rl.guardstate.create(led.root / "round-02.jsonl", "x" * (rl.guardstate.MAX_BYTES + 1))

    def test_a_create_that_fails_leaves_no_temporary_file(self):
        led = self.ledger()
        led.triage(H1)

        with self.assertRaises(rl.guardstate.GuardStateError):
            rl.guardstate.create(led.root / "no-such-dir" / "f", "x\n")
        self.assertFalse([n for n in os.listdir(led.root) if n.startswith(rl.guardstate.TEMP_PREFIX)])

    def test_a_link_at_a_level_above_the_ledger_is_refused_not_read_as_absent(self):
        elsewhere = self.cfg / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        (self.cfg / "guard-state").mkdir(mode=0o700)
        os.symlink(elsewhere / "missing", self.cfg / "guard-state" / "review-rounds")

        with self.assertRaisesRegex(rl.LedgerError, "not a private directory"):
            self.ledger().rounds()

    def test_an_empty_round_file_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        (led.root / "round-01.jsonl").write_text("")

        with self.assertRaisesRegex(rl.LedgerError, "exactly one triage"):
            led.rounds()

    def test_a_round_with_two_triages_is_refused(self):
        led = self.ledger()
        led.triage(H1)
        path = led.root / "round-01.jsonl"
        with open(path, "a") as fh:
            fh.write(path.read_text())

        with self.assertRaisesRegex(rl.LedgerError, "exactly one triage"):
            led.rounds()


class Escape(LedgerCase):
    def test_the_operators_escape_is_held_with_its_head(self):
        led = self.ledger()

        led.unreviewed(SESSION, H1)

        self.assertEqual([(e["type"], e["head"]) for e in led.session_events()], [("unreviewed", H1)])

    def test_the_same_call_twice_is_held_once(self):
        led = self.ledger()

        led.call(SESSION, H1)
        led.call(SESSION, H1)

        self.assertEqual(len(led.session_events()), 1)


if __name__ == "__main__":
    unittest.main()
