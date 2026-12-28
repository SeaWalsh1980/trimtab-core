"""A part's first push is judged inside guard-github's deadline in a repository of many pull requests
(ADR 0063 §6, Amendment 7), from the same complete list as before."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import plan_fixture
from first_push_fixture import BRANCH, PULLS, REPO, Server, checkout, first_push
from gh_fake import path_of, query_of
from test_enforcement_tools import FIXTURE_TOKEN
from test_scrub import isolate_git
from trimtab import planfacts
from trimtab.adapters.guard_github import ALLOW, BLOCK
from trimtab.capture.ghapi import GhApi, SourceError
from trimtab.enforcement import guardgate, tools
from trimtab.planrows import FactsError

BOUND = 8  # requests in flight at once
WAIT = 10  # seconds before a test that waits on another thread or process gives up
ROOT = Path(__file__).resolve().parents[2]


def setUpModule():
    plan_fixture.set_up()


def tearDownModule():
    plan_fixture.tear_down()


class FirstPush(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        isolate_git(self, self.tmp)
        config = self.tmp / "config"
        config.mkdir(mode=0o700)
        patched = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config)})  # no ledger: the part is new
        patched.start()
        self.addCleanup(patched.stop)
        self.repo, self.base = checkout(self.tmp)

    def push(self, **kw):
        self.server = Server(self.base, **{"prs": 1600, **kw})
        return first_push(self.repo, self.server)

    def test_the_next_part_is_allowed_in_a_repository_of_many_pull_requests(self):
        self.assertEqual(self.push(), (ALLOW, ""))

    def test_the_list_is_read_several_pages_at_a_time(self):
        together = threading.Barrier(BOUND)

        def answer(page, rows):
            if page <= BOUND:
                together.wait(WAIT)  # breaks, failing the read, unless eight are in flight at once
            return rows

        self.assertEqual(self.push(answer=answer), (ALLOW, ""))

    def test_a_later_part_on_any_page_refuses(self):
        for number in (0, 850, 1599):
            with self.subTest(number):
                code, message = self.push(refs={number: BRANCH.replace("part1", "part4")})

                self.assertEqual(code, BLOCK)
                self.assertIn("§6", message)

    def test_a_page_that_cannot_be_read_refuses(self):
        code, message = self.push(answer=lambda page, rows: None if page == 9 else rows)

        self.assertEqual(code, BLOCK)
        self.assertIn("§6", message)

    def test_the_branch_and_the_repository_are_each_asked_for_once(self):
        self.push()

        self.assertEqual(sorted(self.server.paths), sorted({
            PULLS, f"repos/{REPO}/git/ref/heads/{BRANCH}", f"repos/{REPO}", f"repos/{REPO}/branches/main"}))

    def test_the_list_is_read_oldest_first_so_a_new_pull_request_moves_no_page(self):
        self.push()

        self.assertEqual({(q["sort"], q["direction"]) for q in self.server.listed}, {("created", "asc")})


class EveryPage(unittest.TestCase):
    """`GhApi.pages_at_once`: `all_pages`, with several pages in flight."""

    def read(self, rows=1600, limit=2000, answer=None, run=None):
        server = run or Server("", prs=rows, answer=answer)
        return GhApi(server).pages_at_once(PULLS, {"state": "all"}, limit, "the list", BOUND)

    def test_every_row_comes_back_once_in_order(self):
        for rows in (0, 1, 99, 100, 101, 800, 1418, 2000):
            with self.subTest(rows):
                self.assertEqual([r["head"]["ref"] for r in self.read(rows)], [f"feature/{n}" for n in range(rows)])

    def test_one_row_past_the_limit_refuses(self):
        with self.assertRaises(SourceError):
            self.read(rows=2001)

    def test_pages_are_read_together_up_to_the_bound(self):
        server, lock = Server("", prs=1600), threading.Lock()
        together, state = threading.Barrier(BOUND), {"now": 0, "most": 0}
        ninth = threading.Event()

        def run(argv, stdin):
            with lock:
                state["now"] += 1
                state["most"] = max(state["most"], state["now"])
            if int(query_of(argv)["page"]) <= BOUND:
                together.wait(WAIT)  # breaks, failing the read, unless the first eight are in flight at once
                ninth.wait(0.3)  # time for one too many to show itself
            else:
                ninth.set()
            try:
                return server(argv, stdin)
            finally:
                with lock:
                    state["now"] -= 1

        self.assertEqual(len(self.read(run=run)), 1600)
        self.assertEqual(state["most"], BOUND)

    def test_a_short_page_before_a_later_row_refuses(self):
        with self.assertRaises(SourceError):
            self.read(answer=lambda page, rows: rows[:-1] if page == 3 else rows)

    def test_a_failed_or_misshapen_page_refuses(self):
        for name, body in (("not found", None), ("not a list", {"message": "x"})):
            with self.subTest(name), self.assertRaises(SourceError):
                self.read(answer=lambda page, rows: body if page == 5 else rows)

    def test_a_page_that_is_not_a_list_is_never_an_empty_one(self):
        with self.assertRaisesRegex(SourceError, "unexpected JSON"):
            self.read(rows=0, answer=lambda page, rows: {} if page == 1 else rows)

    def test_a_fault_nobody_expected_is_raised_and_never_a_shorter_list(self):
        def broken(page, rows):
            if page == 2:
                raise RuntimeError("boom")
            return rows

        with self.assertRaises(RuntimeError):
            self.read(answer=broken)

    def test_the_guards_deadline_ends_the_read_while_a_request_hangs(self):
        release, returned = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        before = signal.signal(signal.SIGALRM, guardgate.out_of_time)
        self.addCleanup(signal.signal, signal.SIGALRM, before)
        server = Server("", prs=1600)

        def run(argv, stdin):
            if query_of(argv)["page"] == "2":
                os.kill(os.getpid(), signal.SIGALRM)
                release.wait(WAIT)
                returned.set()
            return server(argv, stdin)

        with self.assertRaises(guardgate.OutOfTime):
            self.read(run=run)
        self.assertFalse(returned.is_set())  # it did not wait for the hanging request

    def test_the_interpreter_exits_while_a_request_hangs(self):
        code = ("import os, signal, time\n"
                "from trimtab.capture.ghapi import GhApi\n"
                "from trimtab.enforcement import guardgate\n"
                "signal.signal(signal.SIGALRM, guardgate.out_of_time)\n"
                "def run(argv, stdin):\n"
                "    os.kill(os.getpid(), signal.SIGALRM)\n"
                f"    time.sleep({6 * WAIT})\n"
                "try:\n"
                "    GhApi(run).pages_at_once('repos/o/r/pulls', {}, 100, 'the list', 1)\n"
                "except guardgate.OutOfTime:\n"
                "    print('out of time')\n")

        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=WAIT)

        self.assertEqual((done.returncode, done.stdout), (0, "out of time\n"), done.stderr)

    def test_no_page_is_asked_for_past_the_end_or_the_limit(self):
        short, long = Server("", prs=1), Server("", prs=5000)

        self.read(run=short)
        with self.assertRaises(SourceError):
            self.read(run=long)

        self.assertEqual(len(short.listed), BOUND)
        self.assertEqual(max(int(q["page"]) for q in long.listed), 21)

    def test_a_bound_below_one_refuses_rather_than_reading_nothing(self):
        with self.assertRaises(SourceError):
            GhApi(Server("", prs=5)).pages_at_once(PULLS, {}, 2000, "the list", 0)


class StoppedRequests(unittest.TestCase):
    """A read that ends early leaves none of its gh processes running. A script stands in for gh: page 1 waits
    for the other seven to start, then ends the read; each of them would run for a minute."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.pids = self.tmp / "pids"
        self.pids.mkdir()
        self.addCleanup(self.kill_all)

    def started(self):
        return [int(p.name) for p in self.pids.iterdir()]

    def kill_all(self):
        for pid in self.started():
            if self.alive(pid):
                os.kill(pid, signal.SIGKILL)

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def runner(self, first):
        gh = self.tmp / "gh"
        gh.write_text(f"""#!/bin/sh
case "$*" in
*"&page=1")
    while [ "$(ls '{self.pids}' | wc -l)" -lt {BOUND - 1} ]; do sleep 0.02; done
    {first} ;;
esac
: > '{self.pids}'/$$
exec sleep 60
""", encoding="utf-8")
        gh.chmod(0o700)
        return tools.gh_runner(tools.GhAuth(environ={"GH_TOKEN": FIXTURE_TOKEN}, binary=str(gh)))

    def all_end(self):
        give_up = time.monotonic() + WAIT
        while any(self.alive(pid) for pid in self.started()):
            if time.monotonic() > give_up:
                return False
            time.sleep(0.02)
        return True

    def read(self, first):
        GhApi(self.runner(first)).pages_at_once(PULLS, {"state": "all"}, 2000, "the list", BOUND)

    def test_a_failed_page_stops_the_others(self):
        with self.assertRaises(SourceError):
            self.read("echo boom >&2; exit 1")

        self.assertGreaterEqual(len(self.started()), BOUND - 1)
        self.assertTrue(self.all_end())

    def test_the_deadline_stops_them_all(self):
        before = signal.signal(signal.SIGALRM, guardgate.out_of_time)
        self.addCleanup(signal.signal, signal.SIGALRM, before)

        with self.assertRaises(guardgate.OutOfTime):
            self.read("kill -ALRM $PPID")

        self.assertGreaterEqual(len(self.started()), BOUND - 1)
        self.assertTrue(self.all_end())

    def test_a_deadline_that_lands_while_they_are_being_stopped_leaves_none(self):
        before = signal.signal(signal.SIGALRM, guardgate.out_of_time)
        self.addCleanup(signal.signal, signal.SIGALRM, before)
        real, fired = subprocess.Popen.kill, []

        def kill(child):
            if not fired:
                fired.append(True)
                os.kill(os.getpid(), signal.SIGALRM)
            real(child)

        with mock.patch.object(subprocess.Popen, "kill", kill), self.assertRaises(guardgate.OutOfTime):
            self.read("echo boom >&2; exit 1")

        self.assertTrue(fired)
        self.assertGreaterEqual(len(self.started()), BOUND - 1)
        self.assertTrue(self.all_end())

    def test_a_grouped_request_that_hangs_is_ended_at_the_timeout(self):
        grouped, _ = self.runner("").stoppable()
        ended = []

        def call():
            try:
                grouped(["gh", "api"], None)
            except subprocess.TimeoutExpired as err:
                ended.append(err)

        with mock.patch.object(tools, "GH_TIMEOUT_SECONDS", 0.5):
            thread = threading.Thread(target=call, daemon=True)
            thread.start()
            thread.join(WAIT)

        self.assertEqual(len(ended), 1)
        self.assertEqual(len(self.started()), 1)
        self.assertTrue(self.all_end())

    def test_one_too_slow_to_start_for_the_stop_to_wait_is_ended_once_started(self):
        real, starting, go = subprocess.Popen, threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def slow(*args, **kw):
            child = real(*args, **kw)
            starting.set()
            go.wait(WAIT)
            return child

        grouped, stop = self.runner("").stoppable()
        with mock.patch.object(tools.subprocess, "Popen", slow):
            thread = threading.Thread(target=grouped, args=(["gh", "api"], None), daemon=True)
            thread.start()
            self.assertTrue(starting.wait(WAIT))
            stop()  # gives up waiting for the start, which is still held
            go.set()
            thread.join(WAIT)

        self.assertFalse(thread.is_alive())  # its gh would have run for a minute

    def test_a_grouped_request_is_given_its_body(self):
        auth = tools.GhAuth(environ={"GH_TOKEN": FIXTURE_TOKEN}, binary="/bin/cat")
        grouped, _ = tools.gh_runner(auth).stoppable()

        self.assertEqual(grouped(["gh"], "body").stdout, "body")

    def test_a_stopped_group_starts_nothing_more_and_the_runner_still_answers(self):
        run = tools.gh_runner(tools.GhAuth(environ={"GH_TOKEN": FIXTURE_TOKEN}, binary="/bin/echo"))
        grouped, stop = run.stoppable()

        self.assertEqual(grouped(["gh", "api"], None).stdout, "api\n")
        stop()
        with self.assertRaises(tools.ToolError):
            grouped(["gh", "api"], None)
        with self.assertRaises(tools.ToolError):
            run.stoppable()[0](["git", "push"], None)
        self.assertEqual(run(["gh", "api"], None).stdout, "api\n")


class ReadOnce(unittest.TestCase):
    """`GitHubFacts` keeps a branch's head and the repository's record once read, and never a failure to read."""

    def facts(self, broken=()):
        self.broken, self.asked = set(broken), []
        heads = {f"repos/{REPO}/git/ref/heads/{name}": {"object": {"sha": sha * 40, "type": "commit"}}
                 for name, sha in (("one", "1"), ("two", "2"))}

        def run(argv, stdin):
            path = path_of(argv)
            self.asked.append(path)
            if path in self.broken:
                self.broken.remove(path)
                return subprocess.CompletedProcess(argv, 1, "", "gh: Server Error (HTTP 500)")
            return subprocess.CompletedProcess(argv, 0, json.dumps({**heads, f"repos/{REPO}": {
                "default_branch": "main"}}[path]), "")

        return planfacts.GitHubFacts(REPO, GhApi(run), None, Path("."), None)

    def test_each_branch_has_its_own_head_read_once(self):
        f = self.facts()

        self.assertEqual([f.branch_head(b) for b in ("one", "two", "one", "two")], ["1" * 40, "2" * 40] * 2)
        self.assertEqual(len(self.asked), 2)

    def test_a_head_that_could_not_be_read_is_asked_for_again(self):
        f = self.facts(broken=[f"repos/{REPO}/git/ref/heads/one"])

        with self.assertRaises(FactsError):
            f.branch_head("one")
        self.assertEqual(f.branch_head("one"), "1" * 40)

    def test_a_repository_that_could_not_be_read_is_asked_for_again(self):
        f = self.facts(broken=[f"repos/{REPO}"])

        with self.assertRaises(FactsError):
            f.default_branch()
        self.assertEqual(f.default_branch(), "main")

    def test_one_repository_answering_says_nothing_of_another(self):
        def run(argv, stdin):
            if path_of(argv) == f"repos/{REPO}":
                return subprocess.CompletedProcess(argv, 0, json.dumps({"default_branch": "main"}), "")
            return subprocess.CompletedProcess(argv, 1, "", "gh: Not Found (HTTP 404)")

        f = planfacts.GitHubFacts(REPO, GhApi(run), None, Path("."), None)

        self.assertEqual(f.default_branch(), "main")
        with self.assertRaisesRegex(FactsError, "not readable"):
            f.pr_head(7, "other/repo")

    def test_a_list_that_cannot_be_read_says_why(self):
        f = planfacts.GitHubFacts(REPO, GhApi(Server("", prs=2001)), None, Path("."), None)

        with self.assertRaisesRegex(FactsError, "more than 2000"):
            f.pr_head_refs()


if __name__ == "__main__":
    unittest.main()
