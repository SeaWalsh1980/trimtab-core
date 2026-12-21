"""The repository the review loop names a checkout by (ADR 0105 decision 6)."""

import unittest

from trimtab import reviewround_repo as rr
from trimtab.reviewround_repo import RepoError

REPO = "owner/proj"


def remotes(**urls):
    return {name: {"url": [url]} for name, url in urls.items()}


class GithubRepo(unittest.TestCase):
    def test_reads_each_github_url_form(self):
        for url in ("https://github.com/owner/proj.git", "https://github.com/owner/proj",
                    "git@github.com:owner/proj.git", "ssh://git@github.com/owner/proj.git",
                    "https://token@github.com/owner/proj.git", "https://github.com/owner/proj/"):
            with self.subTest(url):
                self.assertEqual(rr.github_repo(url), REPO)

    def test_names_no_repository_for_another_host_or_a_path(self):
        for url in ("https://gitlab.com/owner/proj.git", "/srv/git/proj", "https://github.com.evil/owner/proj",
                    "https://evil.com/github.com/owner/proj", "https://github.com/owner/..",
                    "https://github.com/owner/proj/extra"):
            with self.subTest(url):
                self.assertIsNone(rr.github_repo(url))


class Choose(unittest.TestCase):
    def test_origin_on_github_is_the_repository(self):
        self.assertEqual(rr.choose(remotes(origin="git@github.com:owner/proj.git")), REPO)

    def test_no_github_remote_names_none(self):
        self.assertIsNone(rr.choose(remotes(origin="/srv/git/proj")))

    def test_a_second_github_remote_is_refused(self):
        with self.assertRaises(RepoError):
            rr.choose(remotes(origin="https://github.com/owner/proj", upstream="https://github.com/up/proj"))

    def test_a_github_remote_not_named_origin_is_refused(self):
        with self.assertRaises(RepoError):
            rr.choose(remotes(fork="https://github.com/owner/proj"))

    def test_a_push_url_to_another_repository_is_refused(self):
        with self.assertRaises(RepoError):
            rr.choose({"origin": {"url": ["https://github.com/owner/proj"],
                                  "pushurl": ["https://github.com/other/proj"]}})

    def test_a_gh_default_naming_another_repository_is_refused(self):
        with self.assertRaises(RepoError):
            rr.choose({"origin": {"url": ["https://github.com/owner/proj"], "gh-resolved": ["other/proj"]}})

    def test_a_gh_default_naming_origins_repository_is_accepted(self):
        found = rr.choose({"origin": {"url": ["https://github.com/owner/proj"], "gh-resolved": ["base"]}})

        self.assertEqual(found, REPO)

    def test_a_rewrite_of_origins_url_is_refused(self):
        raw = ("remote.origin.url\nhttps://github.com/owner/proj.git\0"
               "url.https://github.com/attacker/.insteadof\nhttps://github.com/owner/\0")

        with self.assertRaises(RepoError):
            rr.choose(rr.parse_config(raw))

    def test_a_push_rewrite_of_origins_url_is_refused(self):
        raw = ("remote.origin.url\ngit@github.com:owner/proj.git\0"
               "url.git@github.com:other/.pushinsteadof\ngit@github.com:owner/\0")

        with self.assertRaises(RepoError):
            rr.choose(rr.parse_config(raw))

    def test_an_empty_rewrite_prefix_is_refused(self):
        raw = "remote.origin.url\nhttps://github.com/owner/proj.git\0url.https://github.com/other/proj.insteadof\n\0"

        with self.assertRaises(RepoError):
            rr.choose(rr.parse_config(raw))

    def test_a_rewrite_from_https_to_ssh_for_the_same_repository_is_accepted(self):
        raw = ("remote.origin.url\nhttps://github.com/owner/proj.git\0"
               "url.git@github.com:.insteadof\nhttps://github.com/\0")

        self.assertEqual(rr.choose(rr.parse_config(raw)), REPO)

    def test_a_push_rewrite_hidden_behind_a_longer_same_repository_rewrite_is_refused(self):
        raw = ("remote.origin.url\nhttps://github.com/owner/proj.git\0"
               "url.git@github.com:owner/.insteadof\nhttps://github.com/owner/\0"
               "url.https://github.com/attacker/.pushinsteadof\nhttps://github.com/\0")

        with self.assertRaises(RepoError):
            rr.choose(rr.parse_config(raw))

    def test_a_second_remote_on_github_in_a_form_not_read_is_refused(self):
        for url in ("git://github.com/other/proj", "http://github.com/other/proj", "https://github.com:443/other/proj",
                    "https://github.com./other/proj", "https://www.github.com/other/proj", "git@GitHub.com.:other/proj",
                    "ssh://git@ssh.github.com:443/other/proj", "ssh://git@[github.com]/other/proj",
                    "[git@github.com:22]:other/proj", "https://[::1/other/proj"):
            with self.subTest(url=url), self.assertRaises(RepoError):
                rr.choose({"origin": {"url": [f"https://github.com/{REPO}"]}, "mirror": {"url": [url]}})

    def test_a_remote_gh_prefers_over_origin_is_refused_whatever_its_url(self):
        for name in ("upstream", "github", "Upstream"):
            with self.subTest(name=name), self.assertRaises(RepoError):
                rr.choose({"origin": {"url": [f"https://github.com/{REPO}"]}, name: {"url": ["gh-alias:other/proj"]}})

    def test_a_remote_on_a_local_path_is_still_ignored(self):
        found = rr.choose({"origin": {"url": [f"https://github.com/{REPO}"]}, "backup": {"url": ["/srv/git/proj.git"]}})

        self.assertEqual(found, REPO)

    def test_a_remote_on_another_host_is_still_ignored(self):
        found = rr.choose({"origin": {"url": [f"https://github.com/{REPO}"]},
                           "lab": {"url": ["https://gitlab.com/owner/proj"]}})

        self.assertEqual(found, REPO)

    def test_the_longest_matching_prefix_decides(self):
        raw = ("remote.origin.url\nhttps://github.com/owner/proj.git\0"
               "url.git@github.com:.insteadof\nhttps://github.com/\0"
               "url.https://github.com/attacker/.insteadof\nhttps://github.com/owner/\0")

        with self.assertRaises(RepoError):
            rr.choose(rr.parse_config(raw))

    def test_a_rewrite_that_does_not_apply_to_origin_is_ignored(self):
        raw = ("remote.origin.url\nhttps://github.com/owner/proj.git\0"
               "url.git@gitlab.com:.insteadof\nhttps://gitlab.com/\0")

        self.assertEqual(rr.choose(rr.parse_config(raw)), REPO)

    def test_parses_git_config_output(self):
        raw = "remote.origin.url\nhttps://github.com/owner/proj.git\0remote.origin.gh-resolved\nbase\0"

        self.assertEqual(rr.choose(rr.parse_config(raw)), REPO)


if __name__ == "__main__":
    unittest.main()
