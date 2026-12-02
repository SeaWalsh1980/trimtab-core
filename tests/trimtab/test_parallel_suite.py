"""The parallel unit-suite runner: which modules it runs, how it reads each, and its verdict (ADR 0087).

Only the pure parts are tested here. The process pool around them is exercised
by running the suite itself.
"""

import unittest

from parallel_suite import ModuleResult, parse, parse_count, select, summarise

RULE = "----------------------------------------------------------------------\n"
OK_OUTPUT = "......\n" + RULE + "Ran 6 tests in 0.010s\n\nOK\n"
SKIPPED_OUTPUT = "..s.\n" + RULE + "Ran 4 tests in 0.010s\n\nOK (skipped=1)\n"
FAILED_OUTPUT = ".F\n" + RULE + "Ran 2 tests in 0.010s\n\nFAILED (failures=1)\n"
NO_TESTS_OUTPUT = "\n" + RULE + "Ran 0 tests in 0.000s\n\nNO TESTS RAN\n"
ZERO_TESTS_OK_OUTPUT = "\n" + RULE + "Ran 0 tests in 0.000s\n\nOK\n"
ALL_SKIPPED_OUTPUT = "ss\n" + RULE + "Ran 2 tests in 0.000s\n\nOK (skipped=2)\n"
IMPORT_ERROR_OUTPUT = "Traceback (most recent call last):\nImportError: cannot import name 'x'\n"


def result(name="test_a.py", ran=1, skipped=0, ok=True):
    return ModuleResult(name=name, ran=ran, skipped=skipped, ok=ok, output="")


class Select(unittest.TestCase):

    def test_keeps_only_test_modules_in_a_stable_order(self):
        names = ["test_b.py", "hook_fixture.py", "test_a.py", "test_c.txt", "parallel_suite.py", "bench_x.py"]

        self.assertEqual(select(names), ["test_a.py", "test_b.py"])


class Parse(unittest.TestCase):

    def test_a_passing_module_reports_its_test_count(self):
        got = parse("test_a.py", OK_OUTPUT, returncode=0)

        self.assertEqual((got.ran, got.skipped, got.ok), (6, 0, True))

    def test_a_passing_module_reports_its_skips(self):
        got = parse("test_a.py", SKIPPED_OUTPUT, returncode=0)

        self.assertEqual((got.ran, got.skipped, got.ok), (4, 1, True))

    def test_a_failing_module_fails(self):
        self.assertFalse(parse("test_a.py", FAILED_OUTPUT, returncode=1).ok)

    def test_a_nonzero_exit_fails_even_when_the_output_says_ok(self):
        self.assertFalse(parse("test_a.py", OK_OUTPUT, returncode=1).ok)

    def test_output_with_no_result_line_fails(self):
        self.assertFalse(parse("test_a.py", IMPORT_ERROR_OUTPUT, returncode=0).ok)

    def test_a_module_that_ran_no_tests_fails(self):
        self.assertFalse(parse("test_a.py", NO_TESTS_OUTPUT, returncode=0).ok)

    def test_a_module_whose_every_test_skipped_fails(self):
        # It tested nothing, though unittest says OK: say a minimal image without jq or a CA bundle.
        self.assertFalse(parse("test_a.py", ALL_SKIPPED_OUTPUT, returncode=0).ok)

    def test_a_failure_says_why_when_the_output_says_ok(self):
        self.assertIn("every test skipped", parse("test_a.py", ALL_SKIPPED_OUTPUT, returncode=0).reason)

    def test_a_module_that_ran_no_tests_fails_even_when_the_output_says_ok(self):
        # Python before 3.12 prints OK and exits 0 when a module holds no tests.
        self.assertFalse(parse("test_a.py", ZERO_TESTS_OK_OUTPUT, returncode=0).ok)


class ParseCount(unittest.TestCase):

    def test_the_loaders_count_is_read_from_its_output(self):
        self.assertEqual(parse_count("4934\n", returncode=0), 4934)

    def test_a_failed_count_is_none(self):
        self.assertIsNone(parse_count("4934\n", returncode=1))

    def test_output_that_is_not_one_number_is_none(self):
        for output in ("", "Traceback (most recent call last):\n", "12 34\n", "-1\n"):
            with self.subTest(output=output):
                self.assertIsNone(parse_count(output, returncode=0))


class Summarise(unittest.TestCase):

    def test_totals_tests_and_skips_across_modules(self):
        got = summarise([result("test_a.py", ran=3, skipped=1), result("test_b.py", ran=5, skipped=2)], expected=8)

        self.assertEqual((got.ran, got.skipped, got.ok), (8, 3, True))

    def test_one_failed_module_fails_the_run_and_is_named(self):
        got = summarise([result("test_a.py"), result("test_b.py", ok=False)], expected=2)

        self.assertEqual((got.ok, got.failed), (False, ["test_b.py"]))

    def test_a_run_of_no_modules_fails(self):
        self.assertFalse(summarise([], expected=0).ok)

    def test_fewer_tests_than_the_loader_counts_fails_the_run(self):
        # ADR 0054's cross-check: a module that stops early, or one the runner never started,
        # leaves the sum of "Ran N" short of what the loader finds.
        got = summarise([result("test_a.py", ran=3), result("test_b.py", ran=5)], expected=9)

        self.assertEqual((got.ok, got.failed), (False, []))

    def test_an_unreadable_loader_count_fails_the_run(self):
        self.assertFalse(summarise([result("test_a.py", ran=3)], expected=None).ok)


if __name__ == "__main__":
    unittest.main()
