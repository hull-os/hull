"""Tests for library.py: which apps follow the library, and blocked library commits."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import library  # noqa: E402


class FakeOwner:
    def __init__(self, latest):
        self._latest, self.pinned = latest, []

    def latest(self, lib):
        return self._latest.get(lib)

    def pin(self, lib, apps):
        self.pinned.append((lib, list(apps)))
        return [{"app": a, "repo": f"/r/{a}", "commit": "c" + a, "from": "old"} for a in apps], None


class Follow(unittest.TestCase):
    def test_changed(self):
        st = {"built": {"settings": "a", "browse": "b"}, "blocked": {}}
        self.assertEqual(library.changed(st, {"settings": "a2", "browse": "b"}), ["settings"])
        self.assertEqual(library.changed({"built": {}, "blocked": {}}, {"settings": "x"}), [])  # first run

    def test_only_changed_apps_are_pinned(self):
        o = FakeOwner({"ui": "1111111", "tokens": "2" * 40})
        pins, problems = library.follow(o, {"built": {}, "blocked": {}}, ["settings"])
        self.assertEqual(o.pinned, [("ui", ["settings"]), ("tokens", ["settings"])])
        self.assertEqual({(p["app"], p["lib"], p["sha"]) for p in pins}, {("settings", "ui", "1111111"), ("settings", "tokens", "2" * 40)})
        self.assertEqual(problems, [])

    def test_blocked_until_the_library_moves(self):
        st = {"built": {}, "blocked": {"settings": {"ui": "1111111"}}}
        o = FakeOwner({"ui": "1111111"})
        library.follow(o, st, ["settings", "browse"])
        self.assertEqual(o.pinned, [("ui", ["browse"])])  # settings skipped: that ui commit broke it
        o = FakeOwner({"ui": "3333333"})
        library.follow(o, st, ["settings"])
        self.assertEqual(o.pinned, [("ui", ["settings"])])  # the library moved on: try again

    def test_block(self):
        st = {"built": {}, "blocked": {}}
        library.block(st, [{"app": "settings", "lib": "ui", "sha": "1111111"}])
        self.assertEqual(st["blocked"], {"settings": {"ui": "1111111"}})


if __name__ == "__main__":
    unittest.main()
