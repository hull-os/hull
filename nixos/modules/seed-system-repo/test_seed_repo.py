"""hull-seed-repo on scratch repos."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = str(Path(__file__).with_name("hull-seed-repo"))
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


class Seed(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {**ENV, "HOME": str(self.home), "GIT_CONFIG_GLOBAL": str(self.home / ".gitconfig"), "GIT_CONFIG_SYSTEM": "/dev/null"}
        work = self.tmp / "work"
        work.mkdir()
        g = lambda *a, cwd=work: subprocess.run(["git", *a], cwd=cwd, env=self.env, check=True, capture_output=True)
        g("init", "-q", "-b", "main")
        (work / "flake.nix").write_text("{ }\n")
        g("add", "-A")
        g("commit", "-q", "-m", "release 0.1.0")
        g("tag", "-a", "hull-0.1.0", "-m", "Hull 0.1.0")
        g("branch", "channel/stable")
        self.source = self.tmp / "upstream.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(work), str(self.source)], env=self.env, check=True)
        self.dest = self.home / "system"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_seed(self, *extra, dest=None):
        return subprocess.run(["bash", SCRIPT, str(self.source), str(dest or self.dest), *extra], env=self.env, capture_output=True, text=True)

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.dest), *a], env=self.env, capture_output=True, text=True).stdout.strip()

    def test_clones_with_an_upstream_remote_and_the_channels(self):
        r = self.run_seed()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.dest / "flake.nix").is_file())
        self.assertEqual(self.git("remote"), "upstream")
        self.assertIn("upstream/channel/stable", self.git("branch", "-r"))
        self.assertEqual(self.git("tag"), "hull-0.1.0")
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual(self.git("config", "user.email"), "user@hull.invalid")   # a commit identity for merges

    def test_a_url_becomes_the_upstream_remote(self):
        self.assertEqual(self.run_seed("https://example.invalid/hull.git").returncode, 0)
        self.assertEqual(self.git("remote", "get-url", "upstream"), "https://example.invalid/hull.git")

    def test_the_users_own_identity_is_left_alone(self):
        subprocess.run(["git", "config", "--global", "user.email", "me@example.org"], env=self.env, check=True)
        self.run_seed()
        self.assertEqual(self.git("config", "--local", "user.email"), "")

    def test_an_existing_repo_is_never_touched(self):
        self.run_seed()
        (self.dest / "mine.txt").write_text("keep")
        r = self.run_seed()
        self.assertEqual(r.returncode, 0)
        self.assertIn("nothing to do", r.stdout)
        self.assertEqual((self.dest / "mine.txt").read_text(), "keep")

    def test_a_folder_with_something_in_it_is_refused(self):
        self.dest.mkdir()
        (self.dest / "notes.txt").write_text("mine")
        r = self.run_seed()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((self.dest / "notes.txt").read_text(), "mine")

    def test_an_empty_folder_is_replaced(self):
        self.dest.mkdir()
        self.assertEqual(self.run_seed().returncode, 0)
        self.assertTrue((self.dest / ".git").is_dir())

    def test_no_release_repo_fails_loudly(self):
        shutil.rmtree(self.source)
        r = self.run_seed()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no release repo", r.stderr)
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
