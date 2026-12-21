"""The instance file's `review_loop` and `accounts.agent_git` keys (ADR 0105 decisions 3 and 5): read, defaulted
and refused in every bad shape; never accepted from a project's lock."""

import unittest

from trimtab import config, instance
from trimtab.instance import InstanceFileError

BASE = {"schema_version": 1, "repo": "owner/instance", "base": {"repo": "owner/core", "sha": "a" * 40}}
CORE = "SeaWalsh1980/trimtab-core"
ADMIN = "some-owner"
AGENT_GIT = {"name": "Claude Control Tower", "email": "agent@example.invalid"}


def parsed(**keys):
    return instance.parse({**BASE, **keys})


class ReviewLoop(unittest.TestCase):
    def test_absent_means_no_repository_is_exempt(self):
        self.assertEqual(parsed().review_exempt, ())

    def test_reads_the_exempt_repositories(self):
        self.assertEqual(parsed(review_loop={"exempt": [CORE]}).review_exempt, (CORE,))

    def test_an_empty_object_exempts_nothing(self):
        self.assertEqual(parsed(review_loop={}).review_exempt, ())

    def test_refuses_each_bad_shape(self):
        bad = {
            "not an object": [CORE],
            "unknown key": {"exempt": [CORE], "extra": 1},
            "exempt not a list": {"exempt": CORE},
            "a URL": {"exempt": ["https://github.com/a/b"]},
            "a dot part": {"exempt": ["a/.."]},
            "not a string": {"exempt": [3]},
            "duplicate": {"exempt": [CORE, CORE]},
            "duplicate by case": {"exempt": [CORE, CORE.lower()]},
            "too many": {"exempt": [f"owner/r{i}" for i in range(instance.EXEMPT_LIMIT + 1)]},
        }
        for name, value in bad.items():
            with self.subTest(name), self.assertRaises(InstanceFileError):
                parsed(review_loop=value)

    def test_a_projects_lock_cannot_exempt_a_repository(self):
        problem = config._check_instance_keys({"review_loop": {"exempt": [CORE]}})

        self.assertIsNotNone(problem)


class AgentGit(unittest.TestCase):
    def test_absent_means_no_identity(self):
        self.assertIsNone(parsed(accounts={"admin": ADMIN}).agent_git)

    def test_reads_the_name_and_email(self):
        found = parsed(accounts={"admin": ADMIN, "agent_git": AGENT_GIT}).agent_git

        self.assertEqual((found.name, found.email), (AGENT_GIT["name"], AGENT_GIT["email"]))

    def test_refuses_each_bad_shape(self):
        bad = {
            "not an object": "Claude <a@b.c>",
            "missing email": {"name": "Claude"},
            "missing name": {"email": "a@b.c"},
            "unknown key": {**AGENT_GIT, "extra": 1},
            "empty name": {**AGENT_GIT, "name": ""},
            "name with a newline": {**AGENT_GIT, "name": "a\nb"},
            "name with angle brackets": {**AGENT_GIT, "name": "a <b>"},
            "name too long": {**AGENT_GIT, "name": "n" * 101},
            "email without @": {**AGENT_GIT, "email": "nobody"},
            "email with a space": {**AGENT_GIT, "email": "a b@c.d"},
            "email with angle brackets": {**AGENT_GIT, "email": "<a@b.c>"},
            "email too long": {**AGENT_GIT, "email": "a" * 250 + "@b.cd"},
        }
        for name, value in bad.items():
            with self.subTest(name), self.assertRaises(InstanceFileError):
                parsed(accounts={"admin": ADMIN, "agent_git": value})


if __name__ == "__main__":
    unittest.main()
