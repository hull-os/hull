"""Tests for restart.plan: what changed between two generations and what that means."""

import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import restart  # noqa: E402


def gen(root, name, files):
    """A fake generation: each path links to a fake store path (the value)."""
    g = os.path.join(root, name)
    for path, target in files.items():
        t = os.path.join(root, "store", target)
        os.makedirs(os.path.dirname(t), exist_ok=True)
        open(t, "a").close()
        os.makedirs(os.path.dirname(os.path.join(g, path)), exist_ok=True)
        os.symlink(t, os.path.join(g, path))
    return g


BASE = {"sw/bin/settings": "settings-a", "sw/bin/browse": "browse-a", "etc/hypr/plugins/libhyprtabs.so": "tabs-a",
        "etc/hypr/plugins/libhyprsnip.so": "snip-a", "sw/bin/ui-gtk-python": "gtk-a", "sw/bin/mako": "mako-a",
        "sw/bin/Hyprland": "hypr-a", "kernel": "kernel-a", "kernel-modules": "mods-a",
        "etc/systemd/user/personal-calendar-server.service": "pcs-a", "etc/systemd/user/pipewire.service": "pw-a"}


class Plan(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.old = gen(self.root, "old", BASE)

    def new(self, **changes):
        files = dict(BASE)
        for k, v in changes.items():
            files[k.replace("__", "/").replace("_DOT_", ".")] = v
        return gen(self.root, "new" + str(len(os.listdir(self.root))), files)

    def test_a_running_app_on_an_older_program_is_stale(self):
        store = tempfile.mkdtemp()
        with unittest.mock.patch.object(restart, "rp", return_value="/nix/store/abc-assistant-0.1.0/bin/assistant"), \
             unittest.mock.patch.object(restart, "pids", return_value=[42]), \
             unittest.mock.patch.object(restart.os, "readlink", return_value="/nix/store/old-assistant-0.1.0/bin/.assistant-wrapped"):
            self.assertTrue(restart.stale("new", "sw/bin/assistant", ".assistant-wrap"))
        with unittest.mock.patch.object(restart, "rp", return_value="/nix/store/abc-assistant-0.1.0/bin/assistant"), \
             unittest.mock.patch.object(restart, "pids", return_value=[42]), \
             unittest.mock.patch.object(restart.os, "readlink", return_value="/nix/store/abc-assistant-0.1.0/bin/.assistant-wrapped"):
            self.assertFalse(restart.stale("new", "sw/bin/assistant", ".assistant-wrap"))
        with unittest.mock.patch.object(restart, "pids", return_value=[]):
            self.assertFalse(restart.stale(self.old, "sw/bin/settings", ".settings-wrapp"))
        os.rmdir(store)

    def test_a_new_greeter_restarts_the_wallpaper(self):
        p = restart.plan(self.old, self.new(sw__bin__wallpaper="greeter-b"))
        self.assertTrue(p["wallpaper"])
        self.assertIn("wallpaper", restart.describe(p))

    def test_a_wallpaper_from_an_older_greeter_is_stale(self):
        new = "/nix/store/abc-greeter-0.1.0/bin/wallpaper"
        with unittest.mock.patch.object(restart, "rp", return_value=new), \
             unittest.mock.patch.object(restart, "wallpapers", return_value=[(7, "/nix/store/old-greeter-0.1.0/share/greeter")]):
            self.assertTrue(restart.wallpaper_stale("new"))
        with unittest.mock.patch.object(restart, "rp", return_value=new), \
             unittest.mock.patch.object(restart, "wallpapers", return_value=[(7, "/nix/store/abc-greeter-0.1.0/share/greeter")]):
            self.assertFalse(restart.wallpaper_stale("new"))
        with unittest.mock.patch.object(restart, "rp", return_value=new), \
             unittest.mock.patch.object(restart, "wallpapers", return_value=[]):
            self.assertFalse(restart.wallpaper_stale("new"))

    def test_nothing(self):
        p = restart.plan(self.old, self.new())
        self.assertEqual((p["plugins"], p["ui"], p["apps"], p["units"], p["needs"]), ([], False, [], [], None))
        self.assertEqual(restart.describe(p), "nothing")

    def test_app_and_plugin_and_service(self):
        p = restart.plan(self.old, self.new(**{"sw__bin__settings": "settings-b", "etc__hypr__plugins__libhyprtabs_DOT_so": "tabs-b",
                                               "etc__systemd__user__personal-calendar-server_DOT_service": "pcs-b"}))
        self.assertEqual([a[0] for a in p["apps"]], ["Settings"])
        self.assertEqual(p["plugins"], ["hyprtabs"])
        self.assertEqual(p["units"], ["personal-calendar-server.service"])
        self.assertIsNone(p["needs"])
        self.assertEqual(restart.describe(p), "hyprtabs plugin, personal-calendar-server.service")

    def test_needs(self):
        self.assertEqual(restart.plan(self.old, self.new(sw__bin__Hyprland="hypr-b"))["needs"], "log out")
        self.assertEqual(restart.plan(self.old, self.new(**{"etc__systemd__user__pipewire_DOT_service": "pw-b"}))["needs"], "log out")
        self.assertEqual(restart.plan(self.old, self.new(kernel_DOT_x="x", **{"kernel-modules": "mods-b"}))["needs"], "restart")

    def test_app_maps(self):
        p = restart.plan(self.old, self.new(**{"sw__share__ui-map__settings_DOT_json": "map-b"}))
        self.assertTrue(p["maps"])
        self.assertIn("system map", restart.describe(p))

    def test_ui_runtime(self):
        p = restart.plan(self.old, self.new(**{"sw__bin__ui-gtk-python": "gtk-b"}))
        self.assertTrue(p["ui"])
        self.assertEqual(restart.describe(p), "bar + menus")


    def test_pids(self):
        me = os.getpid()
        with open(f"/proc/{me}/comm") as f:
            self.assertIn(me, restart.pids(f.read().strip()))
        self.assertEqual(restart.pids("no-such-process-x"), [])


if __name__ == "__main__":
    unittest.main()
