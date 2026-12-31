"""Tests for the builder's parsing (Nix's internal-json log, hash mismatches). Run with the other sysbuild tests."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from builder import Progress, build_argv, file_with_hash, find_mismatch, hyprland_version, parse_checks, stale_deps_package, switch_problem  # noqa: E402

OLD = "sha256-mW0eSyX9g9A6XpChCy52XhU4R4AFKRwMTCLBqLYVCCs="
NEW = "sha256-Y0COW4XsUm9kO6KRw//ge7JYCAg4KIHKw+UuRdczWYE="
ERR = ("error: hash mismatch in fixed-output derivation '/nix/store/abc-settings-0.1.0-npm-deps.drv':\n"
       f"         specified: {OLD}\n            got:    {NEW}")


def nix(**ev):
    return "@nix " + json.dumps(ev)


class Parsing(unittest.TestCase):
    def test_progress_counts(self):
        p = Progress()
        self.assertFalse(p.feed(nix(action="start", id=1, type=104, text="")))
        p.feed(nix(action="start", id=2, type=103, text=""))
        self.assertTrue(p.feed(nix(action="result", id=1, type=105, fields=[3, 12, 1, 0])))
        p.feed(nix(action="result", id=2, type=105, fields=[10, 40, 2, 0]))
        p.feed(nix(action="result", id=9, type=105, fields=[1, 1, 0, 0]))  # unknown activity: ignored
        self.assertEqual(p.detail(), "3/12 built, 10/40 fetched")
        self.assertEqual(p.fraction(), round(13 / 52, 3))
        self.assertEqual(Progress().detail(), "evaluating")

    def test_errors_and_mismatch(self):
        p = Progress()
        p.feed(nix(action="msg", level=0, msg="\x1b[31;1merror:\x1b[0m " + ERR[7:]))
        self.assertEqual(find_mismatch(p.error_text()), ("/nix/store/abc-settings-0.1.0-npm-deps.drv", OLD, NEW))
        self.assertEqual(find_mismatch(ERR)[2], NEW)  # plain (non-json) text too
        self.assertIsNone(find_mismatch("error: builder for '/nix/store/x.drv' failed with exit code 1"))

    def test_file_with_hash(self):
        repo = tempfile.mkdtemp()
        for name, text in (("settings", f'hash = "{OLD}";'), ("browse", f'hash = "{NEW}";'), ("hyprtabs", "")):
            os.makedirs(os.path.join(repo, "nixos", "pkgs", name))
            with open(os.path.join(repo, "nixos", "pkgs", name, "default.nix"), "w") as f:
                f.write(text)
        self.assertTrue(file_with_hash(repo, OLD).endswith("pkgs/settings/default.nix"))
        self.assertIsNone(file_with_hash(repo, "sha256-" + "A" * 43 + "="))
        with open(os.path.join(repo, "nixos", "pkgs", "hyprtabs", "default.nix"), "w") as f:
            f.write(OLD)  # in two files: ambiguous, so no automatic fix
        self.assertIsNone(file_with_hash(repo, OLD))


    def test_stale_deps(self):
        repo = tempfile.mkdtemp()
        os.makedirs(os.path.join(repo, "nixos", "pkgs", "personal-calendar"))
        open(os.path.join(repo, "nixos", "pkgs", "personal-calendar", "default.nix"), "w").close()
        p = Progress()
        p.feed(nix(action="result", id=5, type=101, fields=["ERROR: npmDepsHash is out of date"]))
        p.feed(nix(action="msg", level=0, msg="error: Cannot build '/nix/store/" + "a" * 32 + "-personal-calendar-0.1.0.drv'.\n       Reason: builder failed with exit code 1."))
        self.assertTrue(stale_deps_package(p, repo).endswith("pkgs/personal-calendar/default.nix"))
        q = Progress()
        q.feed(nix(action="msg", level=0, msg="error: Cannot build '/nix/store/" + "a" * 32 + "-personal-calendar-0.1.0.drv'.\n       Reason: builder failed"))
        self.assertIsNone(stale_deps_package(q, repo))  # failed for another reason


    def test_hyprland_version(self):
        root = tempfile.mkdtemp()
        store = os.path.join(root, "store", "abc-hyprland-0.58.1", "bin")
        os.makedirs(store)
        open(os.path.join(store, "Hyprland"), "w").close()
        os.makedirs(os.path.join(root, "gen", "sw", "bin"))
        os.symlink(os.path.join(store, "Hyprland"), os.path.join(root, "gen", "sw", "bin", "Hyprland"))
        self.assertEqual(hyprland_version(os.path.join(root, "gen")), "0.58.1")
        self.assertIsNone(hyprland_version(os.path.join(root, "nothing")))


class Checks(unittest.TestCase):
    OUT = ("System\n  \x1b[32m✓\x1b[0m /etc/nixos → ~/system/nixos\n"
           "  \x1b[31m✗\x1b[0m failed services: sysbuild-canary.service\n      → systemctl status <unit>\n"
           "Repo\n  \x1b[31m✗\x1b[0m pushed to GitHub\n  ✗ ~/system committed (2 uncommitted)\n"
           "  \x1b[33m!\x1b[0m a warning\n  ✗ hyprtabs plugin not loaded\n")

    def test_failing_lines(self):
        self.assertEqual(parse_checks(self.OUT), {"failed services: sysbuild-canary.service", "hyprtabs plugin not loaded"})

    def test_new_failures_only(self):
        before = {"hyprtabs plugin not loaded"}
        self.assertEqual(parse_checks(self.OUT) - before, {"failed services: sysbuild-canary.service"})


    def test_switch_problem(self):
        out = "restarting the following units: a.service\nwarning: the following units failed: sysbuild-canary.service\n\n× sysbuild-canary.service\n"
        self.assertEqual(switch_problem(4, out), "the switch failed to start: sysbuild-canary.service")
        self.assertEqual(switch_problem(1, "x\nboom\n"), "switch-to-configuration exited 1: boom")


if __name__ == "__main__":
    unittest.main()


class Engines(unittest.TestCase):
    def test_the_channel_engine_is_the_desktops_command_unchanged(self):
        a = build_argv("/var/lib/sysbuild/src", "/var/lib/sysbuild/result", engine="channel")
        self.assertEqual(a[:5], ["nix-build", "<nixpkgs/nixos>", "-A", "system", "-I"])
        self.assertEqual(a[5], "nixos-config=/var/lib/sysbuild/src/nixos/configuration.nix")
        self.assertIn("--out-link", a)

    def test_the_flake_engine_builds_the_named_host(self):
        a = build_argv("/var/lib/sysbuild/src", "/var/lib/sysbuild/result", engine="flake", host="vm")
        self.assertEqual(a[:2], ["nix", "build"])
        self.assertIn("path:/var/lib/sysbuild/src#nixosConfigurations.vm.config.system.build.toplevel", a)
        self.assertIn("--no-write-lock-file", a)   # the lock is the repo's, never rewritten by a build
        self.assertIn("internal-json", a)          # the same progress feed as the channel engine
        self.assertNotIn("nix-build", a)


class FlakeEngineSkipsOwnerSteps(unittest.TestCase):
    """On the image (flake engine) a build must not look for the owner's planner, apps or caches."""

    def setUp(self):
        import asyncio
        import builder
        self.asyncio, self.b = asyncio, builder
        self.called = []
        self.saved = {n: getattr(builder, n) for n in ("ENGINE", "generation", "run_checks", "as_owner", "check_planner_lines",
                                                         "seed_caches", "build_committed")}
        builder.generation = lambda: 7
        builder.run_checks = lambda: set()
        builder.as_owner = lambda *a, **k: type("R", (), {"stdout": b"abc123\n", "returncode": 0})()
        builder.check_planner_lines = lambda owner: self.called.append("planner lines")
        builder.seed_caches = lambda: self.called.append("seed")

        async def fake_build(report, head, out_link=None, nix_path=None):
            self.called.append("build")
            return {"ok": False, "head": head, "fixes": [], "error": "build failed, nothing changed: boom"}
        builder.build_committed = fake_build

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(self.b, n, v)

    def run_job(self, kind="build"):
        return self.asyncio.run(self.b.run_build({"kind": kind, "requests": []}, lambda *a, **k: None))

    def test_the_image_builds_without_them(self):
        self.b.ENGINE = "flake"
        r = self.run_job()
        self.assertEqual(self.called, ["build"])
        self.assertFalse(r["ok"])
        self.assertIn("boom", r["result"])

    def test_the_desktop_still_does_them(self):
        self.b.ENGINE = "channel"
        from unittest import mock
        with mock.patch.object(self.b.library, "load", lambda: {"built": {"x": "1"}}), \
                mock.patch.object(self.b.library.Owner, "heads", lambda self: {"x": "1"}), \
                mock.patch.object(self.b.library, "changed", lambda state, heads: []):
            self.run_job()
        self.assertEqual(self.called[:2], ["planner lines", "seed"])   # the owner's steps ran before the build

    def test_bump_means_nothing_on_the_image(self):
        self.b.ENGINE = "flake"
        r = self.run_job("bump")
        self.assertFalse(r["ok"])
        self.assertIn("development workflow", r["result"])
        self.assertEqual(self.called, [])


class UpdateJob(unittest.TestCase):
    """run_update on scratch repos, with the build faked: success keeps the merge, failure puts the repo back."""

    def setUp(self):
        import asyncio
        import shutil
        import builder
        import test_updates
        self.asyncio, self.b = asyncio, builder
        self.r = test_updates.Repos("setUp")
        self.r.setUp()
        self.addCleanup(self.r.tearDown)
        self.r.release("0.2.0", "second", {"nixos/base.nix": "base 2\n"})
        self.saved = {n: getattr(builder, n) for n in ("ENGINE", "owner_git", "generation", "run_build", "regenerate_theme")}
        self.themed = []

        async def fake_theme():
            self.themed.append(1)
        builder.regenerate_theme = fake_theme
        builder.ENGINE = "flake"
        builder.owner_git = self.r.M
        builder.generation = lambda: 5
        self.built = []
        self.verify_saved = builder.updates.verify
        builder.updates.verify = lambda git, tag, signers: None   # signatures are tested in test_updates
        self.addCleanup(lambda: setattr(builder.updates, "verify", self.verify_saved))

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(self.b, n, v)

    def go(self, build_ok, **job):
        async def fake_build(j, report, **k):
            self.built.append(j["kind"])
            return {"ok": build_ok, "result": "switched to generation 6" if build_ok else "rolled back to generation 5: x"}
        self.b.run_build = fake_build
        return self.asyncio.run(self.b.run_update({"kind": "update", "requests": [{"kind": "update", **job}]}, lambda *a, **k: None))   # as the queue wraps it

    def head(self):
        return self.r.M("rev-parse", "HEAD")[1].strip()

    def test_a_good_update_keeps_the_merge(self):
        before = self.head()
        r = self.go(True)
        self.assertTrue(r["ok"])
        self.assertIn("updated to hull 0.2.0", r["result"])
        self.assertEqual(self.built, ["build"])
        self.assertNotEqual(self.head(), before)
        self.assertEqual((self.r.me / "nixos/base.nix").read_text(), "base 2\n")

    def test_the_tag_and_channel_of_the_request_are_used(self):
        r = self.go(True, tag="hull-9.9.9")
        self.assertFalse(r["ok"])
        self.assertIn("no tag hull-9.9.9", r["result"])      # the asked-for tag, not the channel's newest

    def test_the_theme_is_regenerated_after_a_good_update_only(self):
        self.go(False)
        self.assertEqual(self.themed, [])
        self.go(True)
        self.assertEqual(self.themed, [1])

    def test_a_failed_build_puts_the_repo_back(self):
        before = self.head()
        r = self.go(False)
        self.assertFalse(r["ok"])
        self.assertEqual(self.head(), before)
        self.assertIn("back at", r["result"])
        self.assertEqual((self.r.me / "nixos/base.nix").read_text(), "base 1\n")

    def test_a_conflict_builds_nothing(self):
        self.r.local_edit("base MINE\n", "nixos/base.nix")
        before = self.head()
        r = self.go(True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["conflicts"], ["nixos/base.nix"])
        self.assertEqual(self.built, [])
        self.assertEqual(self.head(), before)

    def test_already_current_builds_nothing(self):
        self.go(True)
        self.built.clear()
        r = self.go(True)
        self.assertTrue(r["ok"])
        self.assertIn("nothing to update", r["result"])
        self.assertEqual(self.built, [])

    def test_the_desktop_refuses(self):
        self.b.ENGINE = "channel"
        r = self.go(True)
        self.assertFalse(r["ok"])
        self.assertIn("owner's desktop", r["result"])
