"""instance.json (ADR 0008) and the lock at schema 2: parsers tested from values,
then `trimtab instance --json` and `--check` at the file boundary."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import cli_fixture
from instance_fixture import REPO_NAME, env_for, make_instance
from trimtab import config as project_config
from trimtab import instance, roots, upstream

TRIMTAB = roots.code_root() / "bin" / "trimtab"

SHA = "a" * 40
VALID = {"schema_version": 1, "repo": "owner/inst", "base": {"repo": "owner/base", "sha": SHA}}
ADMIN = "some-owner"
AGENT = "some-agent"
APPROVER = "some-approver[bot]"


def with_(**changes):
    data = {**VALID, **changes}
    return {k: v for k, v in data.items() if v is not ...}


class Parse(unittest.TestCase):
    def refuses(self, data, word):
        with self.assertRaises(instance.InstanceFileError) as ctx:
            instance.parse(data)
        self.assertIn(word, str(ctx.exception))

    def test_a_minimal_file_parses_with_every_pack_and_no_private_file(self):
        f = instance.parse(VALID)
        self.assertEqual((f.repo, f.base_repo, f.base_sha), ("owner/inst", "owner/base", SHA))
        self.assertIsNone(f.secrets_packs)
        self.assertIsNone(f.secrets_patterns)

    def test_a_short_sha_is_refused(self):
        self.refuses(with_(base={"repo": "owner/base", "sha": "a" * 12}), "base.sha")

    def test_a_branch_name_is_refused(self):
        self.refuses(with_(base={"repo": "owner/base", "sha": "main"}), "base.sha")

    def test_an_uppercase_sha_is_refused(self):
        self.refuses(with_(base={"repo": "owner/base", "sha": "A" * 40}), "base.sha")

    def test_a_url_as_base_repo_is_refused(self):
        self.refuses(with_(base={"repo": "https://github.com/owner/base", "sha": SHA}), "base.repo")

    def test_a_url_as_repo_is_refused(self):
        self.refuses(with_(repo="git@github.com:owner/inst.git"), "repo")

    def test_routine_ids_have_no_field(self):
        self.refuses(with_(routines={"upstream_retro": None}), "routines")

    def test_environment_ids_have_no_field(self):
        self.refuses(with_(cloud={"environment_id": None}), "cloud")

    def test_an_unknown_key_is_refused(self):
        self.refuses(with_(extra=1), "extra")

    def test_another_schema_version_is_refused(self):
        self.refuses(with_(schema_version=2), "schema_version")

    def test_a_dot_component_in_base_repo_is_refused(self):
        for repo in ("../x", "owner/..", "./x", "owner/."):
            with self.subTest(repo=repo):
                self.refuses(with_(base={"repo": repo, "sha": SHA}), "base.repo")

    def test_a_dot_component_in_repo_is_refused(self):
        self.refuses(with_(repo="../x"), "repo")

    def test_a_boolean_or_float_schema_version_is_refused(self):
        for version in (True, 1.0):
            with self.subTest(version=version):
                self.refuses(with_(schema_version=version), "schema_version")

    def test_a_pack_list_is_kept_in_order(self):
        f = instance.parse(with_(guards={"secrets_packs": ["zoho", "google"]}))
        self.assertEqual(instance.packs_env(f), "zoho,google")

    def test_none_turns_every_pack_off(self):
        self.assertEqual(instance.packs_env(instance.parse(with_(guards={"secrets_packs": "none"}))), "none")

    def test_an_empty_pack_list_is_refused_as_ambiguous(self):
        self.refuses(with_(guards={"secrets_packs": []}), "secrets_packs")

    def test_an_invalid_pack_name_is_refused(self):
        self.refuses(with_(guards={"secrets_packs": ["Bad_Name"]}), "secrets_packs")

    def test_an_absolute_patterns_path_is_refused(self):
        self.refuses(with_(guards={"secrets_patterns": "/etc/x.patterns"}), "secrets_patterns")

    def test_a_home_relative_patterns_path_is_refused(self):
        self.refuses(with_(guards={"secrets_patterns": "~/x.patterns"}), "secrets_patterns")

    def test_a_patterns_path_climbing_out_is_refused(self):
        self.refuses(with_(guards={"secrets_patterns": "guards/../../x.patterns"}), "secrets_patterns")

    def test_an_unknown_guards_key_is_refused(self):
        self.refuses(with_(guards={"other": 1}), "other")

    def test_not_an_object_is_refused(self):
        self.refuses([], "object")

    def test_a_file_naming_no_accounts_reads_as_no_admin(self):
        self.assertIsNone(instance.parse(VALID).admin)

    def test_the_admin_login_is_read(self):
        self.assertEqual(instance.parse(with_(accounts={"admin": ADMIN})).admin, ADMIN)

    def test_accounts_that_are_not_an_object_are_refused(self):
        self.refuses(with_(accounts=ADMIN), "accounts")

    def test_accounts_naming_no_admin_are_refused(self):
        self.refuses(with_(accounts={}), "accounts.admin")

    def test_an_unknown_accounts_key_is_refused(self):
        self.refuses(with_(accounts={"admin": ADMIN, "other": "x"}), "accounts.other")

    def test_a_routine_id_in_accounts_is_refused_as_one(self):
        self.refuses(with_(accounts={"admin": ADMIN, "routines": {}}), "routine")

    def test_an_app_cannot_be_the_admin(self):
        self.refuses(with_(accounts={"admin": f"{ADMIN}[bot]"}), "accounts.admin")

    def test_an_admin_login_that_is_no_login_is_refused(self):
        for login in ("", " ", f"{ADMIN}\n", "-leading", "a" * 40, "owner/name", None, 5):
            with self.subTest(login=login):
                self.refuses(with_(accounts={"admin": login}), "accounts.admin")

    def test_every_shape_of_user_login_is_read(self):
        for login in ("a", "a" * 39, "user_corp", "user1"):
            with self.subTest(login=login):
                self.assertEqual(instance.parse(with_(accounts={"admin": login})).admin, login)

    def test_a_file_naming_no_agent_reads_as_no_agent(self):
        self.assertIsNone(instance.parse(with_(accounts={"admin": ADMIN})).agent)

    def test_the_agent_login_is_read(self):
        f = instance.parse(with_(accounts={"admin": ADMIN, "agent": AGENT}))
        self.assertEqual((f.admin, f.agent), (ADMIN, AGENT))

    def test_an_agent_with_no_admin_is_refused(self):
        self.refuses(with_(accounts={"agent": AGENT}), "accounts.admin")

    def test_an_app_cannot_be_the_agent(self):
        self.refuses(with_(accounts={"admin": ADMIN, "agent": f"{AGENT}[bot]"}), "accounts.agent")

    def test_an_agent_login_that_is_no_login_is_refused(self):
        for login in ("", None, 5):
            with self.subTest(login=login):
                self.refuses(with_(accounts={"admin": ADMIN, "agent": login}), "accounts.agent")

    def test_one_login_for_admin_and_agent_is_refused_whatever_its_case(self):
        self.refuses(with_(accounts={"admin": ADMIN, "agent": ADMIN.upper()}), "accounts.agent")

    def test_a_file_naming_no_approver_reads_as_no_approver(self):
        self.assertIsNone(instance.parse(with_(accounts={"admin": ADMIN})).approver)

    def test_the_approver_named_as_an_app_is_read(self):
        f = instance.parse(with_(accounts={"admin": ADMIN, "approver": APPROVER}))
        self.assertEqual((f.admin, f.approver), (ADMIN, APPROVER))

    def test_an_approver_with_no_admin_is_refused(self):
        self.refuses(with_(accounts={"approver": APPROVER}), "accounts.admin")

    def test_a_user_cannot_be_the_approver(self):
        self.refuses(with_(accounts={"admin": ADMIN, "approver": AGENT}), "App's")

    def test_an_approver_login_that_is_no_app_login_is_refused(self):
        for login in ("", " ", None, 5, "[bot]", "-leading[bot]", "some-app[BOT]", "some-app[bot]\n",
                      "some.app[bot]", "a" * 35 + "[bot]"):
            with self.subTest(login=login):
                self.refuses(with_(accounts={"admin": ADMIN, "approver": login}), "App's")

    def test_an_app_login_of_the_longest_name_is_read(self):
        login = "a" * 34 + "[bot]"
        self.assertEqual(instance.parse(with_(accounts={"admin": ADMIN, "approver": login})).approver, login)


class PatternsPath(unittest.TestCase):
    """Integration at the file boundary: resolves against a temporary instance root."""

    def test_resolves_to_an_absolute_file_inside_the_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "guards").mkdir()
            (root / "guards" / "secrets.patterns").write_text("# none yet\n")
            f = instance.parse(with_(guards={"secrets_patterns": "guards/secrets.patterns"}))
            self.assertEqual(instance.patterns_path(f, root), root / "guards" / "secrets.patterns")

    def test_a_declared_file_that_is_missing_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = instance.parse(with_(guards={"secrets_patterns": "guards/secrets.patterns"}))
            with self.assertRaises(instance.InstanceFileError):
                instance.patterns_path(f, Path(tmp))

    def test_a_symlink_leaving_the_instance_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as out:
            root = Path(tmp)
            (Path(out) / "x.patterns").write_text("# elsewhere\n")
            (root / "guards").mkdir()
            (root / "guards" / "secrets.patterns").symlink_to(Path(out) / "x.patterns")
            f = instance.parse(with_(guards={"secrets_patterns": "guards/secrets.patterns"}))
            with self.assertRaises(instance.InstanceFileError):
                instance.patterns_path(f, root)

# The lock's schema table lives with the format it migrates to.

LOCK = {"trimtab_sha": "b" * 40, "id_prefix": "INS"}


def lock(**fields):
    return json.dumps({**LOCK, **fields})


class AtCommit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_instance(Path(self._tmp.name), commit=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_it_reads_the_base_pinned_at_a_commit(self):
        head = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()

        self.assertEqual(instance.at_commit(self.root, head).base_sha, "0" * 40)

    def test_anything_but_a_commit_name_is_refused_before_git_sees_it(self):
        for value in ("--output=/tmp/x", "HEAD", "main", "abc", 7):
            with self.subTest(value=value):
                with self.assertRaisesRegex(instance.InstanceFileError, "not a commit name"):
                    instance.at_commit(self.root, value)

    def test_an_unknown_commit_is_an_instance_file_error(self):
        with self.assertRaises(instance.InstanceFileError):
            instance.at_commit(self.root, "e" * 40)


class LockSchema(unittest.TestCase):
    """Each row of the lock's schema table is one test."""

    def test_schema_2_without_bindings_is_accepted(self):
        config, problems = project_config.parse(lock(schema_version=2))
        self.assertEqual(problems, [])
        self.assertEqual(config.warnings, ())

    def test_schema_2_with_source_is_refused_naming_the_key(self):
        _, problems = project_config.parse(lock(schema_version=2, source="owner/x"))
        self.assertEqual([p.code for p in problems], ["bad-config"])
        self.assertIn("source", problems[0].message)

    def test_schema_2_with_routines_is_refused_naming_the_key(self):
        _, problems = project_config.parse(lock(schema_version=2, routines={}))
        self.assertIn("routines", problems[0].message)

    def test_schema_1_is_accepted_with_a_warning_that_bindings_are_ignored(self):
        config, problems = project_config.parse(lock(schema_version=1, source="owner/x", routines={}))
        self.assertEqual(problems, [])
        self.assertTrue(any("source" in w and "ignored" in w for w in config.warnings))

    def test_schema_1_no_longer_needs_source(self):
        config, problems = project_config.parse(lock(schema_version=1))
        self.assertEqual(problems, [])

    def test_a_newer_schema_is_refused(self):
        _, problems = project_config.parse(lock(schema_version=3))
        self.assertIn("newer", problems[0].message)

    def test_a_lock_without_base_sha_reads_it_as_none(self):
        config, _ = project_config.parse(lock(schema_version=2))
        self.assertIsNone(config.base_sha)

    def test_a_full_base_sha_is_read(self):
        config, problems = project_config.parse(lock(schema_version=2, base_sha="a" * 40))
        self.assertEqual((problems, config.base_sha), ([], "a" * 40))

    def test_a_base_sha_that_is_not_a_full_commit_sha_is_refused_naming_the_key(self):
        for value in ("a" * 12, "main", "A" * 40, 7):
            with self.subTest(value=value):
                _, problems = project_config.parse(lock(schema_version=2, base_sha=value))
                self.assertEqual([p.code for p in problems], ["bad-config"])
                self.assertIn("base_sha", problems[0].message)

    def test_a_bad_base_sha_says_how_to_repair_it(self):
        _, problems = project_config.parse(lock(schema_version=2, base_sha="main"))

        self.assertIn("remove it and re-run /trimtab-bump", problems[0].message)


class CliInstanceJson(unittest.TestCase):
    """Integration at the file boundary: `trimtab instance --json` against a fixture instance.

    Bootstrap consumes exactly this object, so its shape is a contract.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.inst = make_instance(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def run_json(self):
        return cli_fixture.run([str(TRIMTAB), "instance", "--json", "--instance", str(self.inst)],
                              capture_output=True, text=True, env=env_for(None))

    def test_prints_the_validated_values_and_the_env_bootstrap_writes(self):
        done = self.run_json()

        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {
            "schema_version": 1, "root": str(self.inst), "repo": REPO_NAME,
            "base": {"repo": "owner/base", "sha": "0" * 40},
            "accounts": {"admin": None, "agent": None, "approver": None},
            "env": {"TRIMTAB_SECRET_PACKS": None,
                    "TRIMTAB_SECRET_PATTERNS": str(self.inst / "guards" / "secrets.patterns")},
        })

    def test_prints_the_logins_the_file_names(self):
        named = {"admin": ADMIN, "agent": AGENT, "approver": APPROVER}
        data = json.loads((self.inst / instance.FILE).read_text())
        (self.inst / instance.FILE).write_text(json.dumps({**data, "accounts": named}))

        done = self.run_json()

        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["accounts"], named)

    def test_routine_ids_in_the_file_exit_2_naming_the_key(self):
        data = json.loads((self.inst / instance.FILE).read_text())
        (self.inst / instance.FILE).write_text(json.dumps({**data, "routines": {}}))

        done = self.run_json()

        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("routines", done.stderr)

    def test_a_declared_pattern_file_that_is_missing_exits_2(self):
        (self.inst / "guards" / "secrets.patterns").unlink()

        done = self.run_json()

        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("secrets_patterns", done.stderr)


class CliInstanceCheck(unittest.TestCase):
    """Integration at the file boundary: `trimtab instance --check` against a fixture instance.

    The instance's CI runs it, so a malformed file must fail it naming the file.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.inst = make_instance(Path(self.tmp.name), harness=True)
        # The fixture doctrine's two prefixes, so every HARNESS.md item is covered.
        (self.inst / "review-triage.json").write_text(json.dumps(
            {"schema_version": 1, "rows": {}, "items": {"TST": [], "NRM": []}}))

    def tearDown(self):
        self.tmp.cleanup()

    def write_consumers(self, data):
        (self.inst / upstream.CONSUMERS).write_text(json.dumps(data))

    def run_check(self):
        return cli_fixture.run([str(TRIMTAB), "instance", "--check", "--instance", str(self.inst)],
                              capture_output=True, text=True, env=env_for(None))

    def test_a_valid_instance_passes_counting_its_consumers(self):
        self.write_consumers({"consumers": [{"repo": "o/r"}]})

        done = self.run_check()

        self.assertEqual((done.returncode, done.stdout), (0, "instance: ok (1 consumer(s), review-triage.json)\n"), done.stderr)

    def test_a_consumers_object_instead_of_a_list_exits_2_naming_consumers_json(self):
        self.write_consumers({"consumers": {}})

        done = self.run_check()

        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn(upstream.CONSUMERS, done.stderr)

    def test_a_missing_consumers_json_exits_2_naming_it(self):
        done = self.run_check()

        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn(upstream.CONSUMERS, done.stderr)

    def test_a_consumers_json_that_is_not_utf8_exits_2_naming_it(self):
        (self.inst / upstream.CONSUMERS).write_bytes(b'{"consumers": [{"repo": "o/r\xff"}]}')

        done = self.run_check()

        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn(upstream.CONSUMERS, done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_a_malformed_instance_json_exits_2_naming_it(self):
        self.write_consumers({"consumers": [{"repo": "o/r"}]})
        data = json.loads((self.inst / instance.FILE).read_text())
        (self.inst / instance.FILE).write_text(json.dumps({**data, "base": {**data["base"], "sha": "a" * 12}}))

        done = self.run_check()

        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn(instance.FILE, done.stderr)
