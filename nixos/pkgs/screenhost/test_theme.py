import os
import tempfile
import unittest
from unittest import mock

import theme
from greetd import GreetdError


def make_root():
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "themes"))
    open(os.path.join(d, "tokens.toml"), "w").write('[color]\ndesktop = "#000001"\nsurface = "#000002"\ntext = "#000003"\nfocus = "#000004"\n')
    open(os.path.join(d, "themes", "nord.toml"), "w").write('[meta]\nscheme = "dark"\n[color]\ndesktop = "#111111"\n')
    open(os.path.join(d, "themes", "light.toml"), "w").write('[meta]\nscheme = "light"\n[color]\ndesktop = "#eeeeee"\ntext = "#222222"\n')
    open(os.path.join(d, "themes", "notes.txt"), "w").write("ignored")
    return d


class ThemeTest(unittest.TestCase):
    def test_lists_the_default_first_then_the_files_with_four_colours_each(self):
        t = theme.themes(make_root())
        self.assertEqual([x["name"] for x in t], ["mono", "light", "nord"])
        self.assertEqual(t[0]["colors"], ["#000001", "#000002", "#000003", "#000004"])
        nord = t[2]
        self.assertEqual(nord["colors"], ["#111111", "#000002", "#000003", "#000004"])   # what it doesn't set comes from the base
        self.assertEqual(t[1]["scheme"], "light")

    def test_an_unknown_name_is_never_run(self):
        with mock.patch("theme.subprocess.run") as run:
            with self.assertRaises(GreetdError):
                theme.set_theme("../../x; rm -rf ~", make_root())
        run.assert_not_called()

    def test_a_listed_name_runs_ui_theme(self):
        with mock.patch("theme.subprocess.run") as run:
            run.return_value.returncode = 0
            theme.set_theme("nord", make_root())
        self.assertEqual(run.call_args[0][0], ["ui-theme", "nord"])

    def test_a_failing_switch_is_an_error(self):
        with mock.patch("theme.subprocess.run") as run:
            run.return_value.returncode = 1
            with self.assertRaises(GreetdError):
                theme.set_theme("nord", make_root())

    def test_a_missing_design_system_still_lists_the_default(self):
        t = theme.themes(os.path.join(tempfile.mkdtemp(), "nope"))
        self.assertEqual([x["name"] for x in t], ["mono"])


if __name__ == "__main__":
    unittest.main()
