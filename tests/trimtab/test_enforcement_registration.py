"""Every hook the enforcement manifest names is registered in settings.base.json for its event and matcher
(ADR 0103). The list comes from the manifest, so a new manifest entry with no registration fails here."""

import copy
import json
import unittest
from pathlib import Path

from trimtab.enforcement import gate, manifest

ROOT = Path(__file__).resolve().parents[2]
CONFIG = gate._home_config()  # the base registers "$HOME/.claude/hooks/<file>", which the gate accepts for this dir


def manifest_hooks():
    entries = manifest.parse((ROOT / "trimtab" / "enforcement" / "manifest.json").read_text(encoding="utf-8"))
    return sorted({h for e in entries.values() for h in e.hooks}, key=lambda h: (h.file, h.event, h.matcher))


def unregistered(settings):
    return [h for h in manifest_hooks() if not gate._registers(settings, CONFIG, h)]


def base_settings():
    return json.loads((ROOT / "settings.base.json").read_text(encoding="utf-8"))


def without(settings, hook):
    """A copy of settings with this hook's command removed under its event and matcher; other hooks in the same
    group stay, and a group left empty is dropped."""
    out = copy.deepcopy(settings)
    command = f'"$HOME/.claude/hooks/{hook.file}"'
    groups = []
    for g in out["hooks"][hook.event]:
        if g.get("matcher") == hook.matcher:
            g["hooks"] = [h for h in g["hooks"] if h.get("command") != command]
            if not g["hooks"]:
                continue
        groups.append(g)
    out["hooks"][hook.event] = groups
    return out


class ManifestHooksAreRegistered(unittest.TestCase):
    def test_the_manifest_names_hooks(self):
        self.assertTrue(manifest_hooks())

    def test_every_manifest_hook_is_registered_in_the_base_settings(self):
        self.assertEqual(unregistered(base_settings()), [])

    def test_the_manifest_names_guard_paths_for_skill_before_and_after(self):
        wanted = {manifest.Hook("guard-paths.sh", "PreToolUse", "Skill"),
                  manifest.Hook("guard-paths.sh", "PostToolUse", "Skill")}

        self.assertLessEqual(wanted, set(manifest_hooks()))

    def test_removing_a_registration_turns_the_check_red(self):
        for hook in manifest_hooks():
            with self.subTest(hook=hook):
                self.assertEqual(unregistered(without(base_settings(), hook)), [hook])


if __name__ == "__main__":
    unittest.main()
