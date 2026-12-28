"""A part's first push is judged inside guard-github's deadline in a repository of many pull requests
(ADR 0063 §6, Amendment 7), from the same complete list as before."""

import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import plan_fixture
from first_push_fixture import BRANCH, PULLS, REPO, Server, checkout, first_push
from gh_fake import query_of
from test_scrub import isolate_git
from trimtab.adapters.guard_github import ALLOW, BLOCK
from trimtab.capture.ghapi import GhApi, SourceError
from trimtab.enforcement import guardgate

BOUND = 8  # requests in flight at once
WAIT = 10  # seconds before a test that waits on another thread gives up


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

        def run(argv, stdin):
            with lock:
                state["now"] += 1
                state["most"] = max(state["most"], state["now"])
            if int(query_of(argv)["page"]) <= BOUND:
                together.wait(WAIT)  # breaks, failing the read, unless the first eight are in flight at once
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

    def test_a_fault_nobody_expected_is_raised_and_never_a_shorter_list(self):
        def broken(page, rows):
            if page == 2:
                raise RuntimeError("boom")
            return rows

        with self.assertRaises(RuntimeError):
            self.read(answer=broken)

    def test_the_guards_deadline_ends_the_read_while_a_request_hangs(self):
        release, hanging = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        server = Server("", prs=1600)

        def run(argv, stdin):
            if query_of(argv)["page"] == "2":
                hanging.set()
                release.wait(WAIT)
            return server(argv, stdin)

        real = GhApi._next_page

        def deadline(done):
            if hanging.wait(WAIT) and not release.is_set():
                raise guardgate.OutOfTime("the guard's deadline passed")
            return real(done)

        with mock.patch.object(GhApi, "_next_page", staticmethod(deadline)), self.assertRaises(guardgate.OutOfTime):
            self.read(run=run)
        self.assertFalse(release.is_set())  # it did not wait for the hanging request


if __name__ == "__main__":
    unittest.main()
