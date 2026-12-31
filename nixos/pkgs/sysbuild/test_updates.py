"""updates.py on scratch repos: an 'upstream' release repo and a user's clone of it."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import updates  # noqa: E402

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def runner(cwd):
    def git(*args):
        p = subprocess.run(["git", *args], cwd=cwd, env=ENV, capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr
    return git


class Repos(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.up, self.me = self.tmp / "upstream", self.tmp / "me"
        self.up.mkdir()
        self.U = runner(self.up)
        self.U("init", "-q", "-b", "main")
        (self.up / "nixos/local").mkdir(parents=True)
        (self.up / "nixos/local/default.nix").write_text("{ }\n")
        (self.up / "nixos/base.nix").write_text("base 1\n")
        (self.up / "CHANGELOG.md").write_text("# Changelog\n")
        self.release("0.1.0", "first")
        subprocess.run(["git", "clone", "-q", "-o", "upstream", str(self.up), str(self.me)], env=ENV, check=True)
        self.M = runner(self.me)
        self.M("checkout", "-q", "-B", "main", "upstream/main")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def release(self, version, note, files=None, channels=("stable", "testing")):
        for name, text in (files or {}).items():
            (self.up / name).write_text(text)
        with open(self.up / "CHANGELOG.md", "a") as f:
            f.write(f"- {version}: {note}\n")
        self.U("add", "-A")
        self.U("commit", "-q", "-m", f"release {version}")
        self.U("tag", "-a", f"hull-{version}", "-m", f"Hull {version}: {note}")
        for c in channels:
            self.U("branch", "-f", f"channel/{c}")
        self.U("update-ref", "refs/heads/channel/stable", "HEAD") if "stable" in channels else None

    def local_edit(self, text="{ services.foo.enable = true; }\n", path="nixos/local/default.nix"):
        (self.me / path).write_text(text)
        self.M("add", "-A")
        self.M("commit", "-q", "-m", "local: " + path)


class Flow(Repos):
    def test_resolve_picks_the_tag_at_the_channel_tip(self):
        self.release("0.2.0", "second")
        updates.fetch(self.M)
        self.assertEqual(updates.resolve(self.M, "stable"), "hull-0.2.0")
        self.assertEqual(updates.resolve(self.M, "testing"), "hull-0.2.0")
        self.assertEqual(updates.resolve(self.M, tag="hull-0.1.0"), "hull-0.1.0")

    def test_the_stable_channel_lags_the_testing_one(self):
        self.release("0.2.0", "second", channels=("testing",))
        updates.fetch(self.M)
        self.assertEqual(updates.resolve(self.M, "stable"), "hull-0.1.0")
        self.assertEqual(updates.resolve(self.M, "testing"), "hull-0.2.0")

    def test_bad_names_are_refused(self):
        for bad in ("main", "hull-1", "v1.0.0", "hull-1.0.0; rm"):
            with self.assertRaises(updates.UpdateError):
                updates.resolve(self.M, tag=bad)
        with self.assertRaises(updates.UpdateError):
            updates.resolve(self.M, "nightly")

    def test_a_clean_update_merges_and_leaves_the_local_layer(self):
        self.local_edit()
        self.release("0.2.0", "second", {"nixos/base.nix": "base 2\n"})
        updates.fetch(self.M)
        tag = updates.resolve(self.M)
        s = updates.summary(self.M, tag)
        self.assertEqual(s["tag"], "hull-0.2.0")
        self.assertEqual(len(s["commits"]), 1)
        self.assertIn("0.2.0: second", s["changelog"])
        self.assertEqual(s["touches_local"], [])
        self.assertIn("Hull 0.2.0", s["message"])
        r = updates.merge(self.M, tag)
        self.assertEqual(r["status"], "merged")
        self.assertEqual((self.me / "nixos/base.nix").read_text(), "base 2\n")
        self.assertIn("services.foo", (self.me / "nixos/local/default.nix").read_text())   # the user's edit survived
        self.assertEqual(updates.state(self.M, tag), "current")
        self.assertIn("update to hull 0.2.0", self.M("log", "-1", "--format=%s")[1])

    def test_already_up_to_date(self):
        updates.fetch(self.M)
        self.assertEqual(updates.state(self.M, updates.resolve(self.M)), "current")

    def test_a_conflict_is_aborted_and_changes_nothing(self):
        self.local_edit("base MINE\n", "nixos/base.nix")   # the user edited an upstream file
        before = self.M("rev-parse", "HEAD")[1].strip()
        self.release("0.2.0", "second", {"nixos/base.nix": "base 2\n"})
        updates.fetch(self.M)
        r = updates.merge(self.M, updates.resolve(self.M))
        self.assertEqual(r["status"], "conflict")
        self.assertEqual(r["files"], ["nixos/base.nix"])
        self.assertEqual(self.M("rev-parse", "HEAD")[1].strip(), before)
        self.assertEqual(self.M("status", "--porcelain")[1].strip(), "")
        self.assertEqual((self.me / "nixos/base.nix").read_text(), "base MINE\n")

    def test_uncommitted_edits_refuse_the_update(self):
        (self.me / "nixos/local/default.nix").write_text("{ wip = 1; }\n")
        self.release("0.2.0", "second")
        updates.fetch(self.M)
        with self.assertRaises(updates.UpdateError) as e:
            updates.merge(self.M, updates.resolve(self.M))
        self.assertIn("uncommitted", str(e.exception))

    def test_undo_puts_the_repo_back_after_a_failed_build(self):
        self.release("0.2.0", "second", {"nixos/base.nix": "base 2\n"})
        updates.fetch(self.M)
        r = updates.merge(self.M, updates.resolve(self.M))
        updates.undo(self.M, r["before"])
        self.assertEqual(self.M("rev-parse", "HEAD")[1].strip(), r["before"])
        self.assertEqual((self.me / "nixos/base.nix").read_text(), "base 1\n")

    def test_an_update_that_touches_the_local_layer_is_flagged(self):
        self.release("0.2.0", "second", {"nixos/local/default.nix": "{ upstream = 1; }\n"})
        updates.fetch(self.M)
        self.assertEqual(updates.summary(self.M, "hull-0.2.0")["touches_local"], ["nixos/local/default.nix"])

    def test_no_upstream_remote(self):
        self.M("remote", "remove", "upstream")
        with self.assertRaises(updates.UpdateError):
            updates.fetch(self.M)


class Check(Repos):
    def test_up_to_date_then_available(self):
        c = updates.check(self.M)
        self.assertEqual((c["installed"], c["latest"], c["available"]), ("hull-0.1.0", "hull-0.1.0", False))
        self.release("0.2.0", "second")
        c = updates.check(self.M)   # no fetch: ls-remote reads the remote, downloads nothing
        self.assertEqual((c["installed"], c["latest"], c["available"]), ("hull-0.1.0", "hull-0.2.0", True))
        self.assertEqual(self.M("tag", "-l")[1].split(), ["hull-0.1.0"])   # nothing was fetched or stored

    def test_after_an_update_it_is_current(self):
        self.release("0.2.0", "second", {"nixos/base.nix": "base 2\n"})
        updates.fetch(self.M)
        updates.merge(self.M, updates.resolve(self.M))
        c = updates.check(self.M)
        self.assertEqual((c["installed"], c["available"]), ("hull-0.2.0", False))

    def test_the_channel_decides_not_the_newest_tag(self):
        self.release("0.2.0", "second", channels=("testing",))
        self.assertEqual(updates.latest_remote(self.M, "stable"), "hull-0.1.0")
        self.assertEqual(updates.latest_remote(self.M, "testing"), "hull-0.2.0")

    def test_a_channel_tip_without_a_tag_offers_nothing(self):
        (self.up / "x").write_text("1")
        self.U("add", "-A")
        self.U("commit", "-q", "-m", "untagged")
        self.U("branch", "-f", "channel/stable")
        self.assertIsNone(updates.latest_remote(self.M, "stable"))
        self.assertFalse(updates.check(self.M)["available"])

    def test_an_unreachable_repo_is_an_error_not_a_crash(self):
        self.M("remote", "set-url", "upstream", str(self.tmp / "nowhere"))
        with self.assertRaises(updates.UpdateError):
            updates.check(self.M)

    def test_no_installed_release_counts_as_behind(self):
        self.M("tag", "-d", "hull-0.1.0")
        self.assertTrue(updates.check(self.M)["available"])


@unittest.skipUnless(shutil.which("ssh-keygen"), "needs ssh-keygen")
class Signatures(Repos):
    def setUp(self):
        super().setUp()
        self.key = self.tmp / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        pub = (self.tmp / "key.pub").read_text().split()
        self.signers = self.tmp / "allowed"
        self.signers.write_text(f"release@hull {pub[0]} {pub[1]}\n")

    def sign_tag(self, version):
        self.U("-c", "gpg.format=ssh", "-c", f"user.signingkey={self.key}.pub", "tag", "-s", "-f", f"hull-{version}", "-m", "signed")

    def test_a_signed_tag_verifies_an_unsigned_one_does_not(self):
        self.release("0.2.0", "second")
        updates.fetch(self.M)
        with self.assertRaises(updates.UpdateError):
            updates.verify(self.M, "hull-0.2.0", str(self.signers))
        self.sign_tag("0.2.0")
        self.M("fetch", "--quiet", "--tags", "--force", "upstream")
        updates.verify(self.M, "hull-0.2.0", str(self.signers))

    def test_a_tag_signed_by_someone_else_is_refused(self):
        self.release("0.2.0", "second")
        other = self.tmp / "other"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other)], check=True)
        self.U("-c", "gpg.format=ssh", "-c", f"user.signingkey={other}.pub", "tag", "-s", "-f", "hull-0.2.0", "-m", "signed")
        self.M("fetch", "--quiet", "--tags", "--force", "upstream")
        with self.assertRaises(updates.UpdateError):
            updates.verify(self.M, "hull-0.2.0", str(self.signers))


if __name__ == "__main__":
    unittest.main()
