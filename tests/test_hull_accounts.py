"""bin/hull_accounts.py: the accounts file, its default when absent, and the hull-accounts command."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"
FIXTURE = Path(__file__).with_name("accounts.toml")
os.environ["HULL_ACCOUNTS"] = str(FIXTURE)   # before the import: the module reads it once
sys.path.insert(0, str(BIN))
import hull_accounts as va  # noqa: E402


def run(*args, accounts=FIXTURE):
    p = subprocess.run([sys.executable, str(BIN / "hull-accounts"), *args], capture_output=True, text=True,
                       env={**os.environ, "HULL_ACCOUNTS": str(accounts)})
    return p.returncode, p.stdout.strip(), p.stderr.strip()


class Accounts(unittest.TestCase):
    def test_the_file_is_read(self):
        accts, default = va.load(FIXTURE)
        self.assertEqual([a.key for a in accts], ["alpha", "beta"])
        self.assertEqual(default, "alpha")
        self.assertEqual(accts[1].tmux, "claude-beta")
        self.assertEqual(accts[1].conf, Path.home() / ".claude-beta")

    def test_no_file_is_one_default_account(self):
        accts, default = va.load(Path("/nonexistent/accounts.toml"))
        self.assertEqual((len(accts), default, accts[0].conf, accts[0].tmux), (1, "default", Path.home() / ".claude", "claude"))

    def test_a_broken_file_is_the_default_too(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.toml"
            f.write_text("this is [not toml")
            self.assertEqual(va.load(f)[1], "default")

    def test_an_unknown_default_falls_back_to_the_first(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.toml"
            f.write_text('default = "gone"\n[accounts.one]\n[accounts.two]\n')
            accts, default = va.load(f)
            self.assertEqual((default, accts[0].name, accts[0].conf.name), ("one", "One", ".claude"))

    def test_a_login_folder_names_its_account(self):
        self.assertEqual(va.key_for_conf(".claude"), "alpha")
        self.assertEqual(va.key_for_conf(".claude-beta"), "beta")
        self.assertEqual(va.key_for_conf(".claude-other"), "other")   # not in the file: the folder's own suffix

    def test_the_command(self):
        self.assertEqual(run("list")[1].split("\n"), ["alpha  (default)", "beta"])
        self.assertEqual(run("default")[1], "alpha")
        self.assertEqual(run("tmux", "beta")[1], "claude-beta")
        self.assertEqual(run("org", "alpha")[1], "11111111-1111-4111-8111-111111111111")
        self.assertEqual(run("table")[1].split("\n")[1].split("\t")[:2], ["beta", "Beta"])
        rc, _, err = run("tmux", "nope")
        self.assertEqual(rc, 2)
        self.assertIn("no account", err)


if __name__ == "__main__":
    unittest.main()
