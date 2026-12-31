"""Tests for bin/system-updates' parsing. Run: python3 -m unittest discover -s tests"""

import importlib.machinery
import importlib.util
import os
import unittest

PATH = os.path.join(os.path.dirname(__file__), "..", "bin", "system-updates")
loader = importlib.machinery.SourceFileLoader("system_updates", PATH)
su = importlib.util.module_from_spec(importlib.util.spec_from_loader("system_updates", loader))
loader.exec_module(su)


class Diff(unittest.TestCase):
    def test_parse(self):
        text = ("hyprland: 0.57.2 → 0.58.0, +1234.5 KiB\n"
                "libfoo: 1.2 → 1.3\n"
                "newthing: ∅ → 2.0, +10.0 KiB\n"
                "linux: 6.18.66 → 6.18.70, -3.1 MiB\n"
                "garbage line\n")
        e = su.parse_diff(text)
        self.assertEqual([(x["name"], x["installed"], x["available"]) for x in e],
                         [("hyprland", "0.57.2", "0.58.0"), ("libfoo", "1.2", "1.3"), ("linux", "6.18.66", "6.18.70")])
        self.assertEqual([x["kind"] for x in e], ["notable", "package", "notable"])
        self.assertIn("plugins", e[0]["note"])


if __name__ == "__main__":
    unittest.main()
