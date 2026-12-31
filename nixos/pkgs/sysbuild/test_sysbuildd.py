"""Tests for sysbuildd's queue and request checks. Run: python3 -m unittest discover -s nixos/pkgs/sysbuild
The daemon runs as the current user on a temporary socket with the fake executor (no root, nothing built)."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from sysbuildd import Invalid, validate, watch_history  # noqa: E402

HOME = "/home/tester"


class Validate(unittest.TestCase):
    def test_good(self):
        r = validate({"kind": "build", "why": "settings map", "by": "claude", "repo": f"{HOME}/src/settings",
                      "commit": "d233e59", "tasks": [{"id": "869e14a6", "completes": True}]})
        self.assertEqual(r["tasks"], [{"id": "869e14a6", "completes": True, "check": False}])
        self.assertEqual(validate({"kind": "bump", "target": "ui"})["by"], "owner")
        self.assertEqual(validate({"kind": "rollback", "generation": 412})["generation"], 412)
        self.assertEqual(validate({"kind": "upgrade", "sha": "a" * 40})["sha"], "a" * 40)
        u = validate({"kind": "update", "channel": "testing", "tag": "hull-1.2.3"})
        self.assertEqual((u["channel"], u["tag"]), ("testing", "hull-1.2.3"))

    def test_refused(self):
        bad = [
            None, [], {"kind": "shell"}, {"kind": "build", "cmd": "rm -rf /"},
            {"kind": "build", "repo": "/etc"}, {"kind": "build", "repo": f"{HOME}/src/../../etc"},
            {"kind": "build", "repo": f"{HOME}/src/x; reboot"}, {"kind": "build", "commit": "HEAD"},
            {"kind": "build", "why": "two\nlines"}, {"kind": "build", "by": "root"},
            {"kind": "build", "tasks": [{"id": "x; drop"}]}, {"kind": "build", "tasks": [{"id": "869e14a6", "completes": "yes"}]},
            {"kind": "bump"}, {"kind": "bump", "target": "ui", "sha": "main"}, {"kind": "build", "target": "ui"},
            {"kind": "rollback", "generation": True}, {"kind": "rollback", "generation": -1},
            {"kind": "build", "generation": 3}, {"kind": "build", "dry_run": True},
            {"kind": "update", "channel": "nightly"}, {"kind": "update", "tag": "main"}, {"kind": "update", "tag": "hull-1.0.0; x"},
            {"kind": "build", "channel": "stable"}, {"kind": "build", "tag": "hull-1.0.0"},
            {"kind": "upgrade"}, {"kind": "upgrade", "sha": "abc"}, {"kind": "upgrade", "sha": "a" * 40, "target": "ui"},
        ]
        for req in bad:
            with self.assertRaises(Invalid, msg=repr(req)):
                validate(req)


class WatchHistory(unittest.TestCase):
    def test_records_only_changes(self):
        h = watch_history(None, True, "fine")
        self.assertEqual([x["ok"] for x in h], [True])
        prev = {"ok": True, "history": h}
        self.assertEqual(len(watch_history(prev, True, "still fine")), 1)
        h2 = watch_history(prev, False, "broken")
        self.assertEqual([x["ok"] for x in h2], [True, False])
        self.assertEqual(h2[-1]["detail"], "broken")

    def test_old_findings_without_history(self):
        self.assertEqual([x["ok"] for x in watch_history({"ok": True}, False, "x")], [False])


class Daemon(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.sock = os.path.join(self.tmp, "s.sock")
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "sysbuildd.py"), "--socket", self.sock, "--state", self.tmp,
             "--owner-uid", str(os.getuid()), "--executor", "fake", "--fake-seconds", "0.3"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.05)

    def tearDown(self):
        self.proc.terminate()
        self.proc.wait(5)

    def call(self, msg):
        s = socket.socket(socket.AF_UNIX)
        s.connect(self.sock)
        s.sendall((json.dumps(msg) + "\n").encode())
        data = s.makefile().readline()
        s.close()
        return json.loads(data)

    def submit(self, **req):
        return self.call({"op": "submit", "request": req})

    def test_requests_during_a_build_become_one_follow_up_build(self):
        a = self.submit(kind="build", why="first")
        time.sleep(0.2)  # a is running now
        self.assertEqual(self.call({"op": "status"})["running"]["id"], a["job"])
        b = self.submit(kind="build", why="second", tasks=[{"id": "869e14a6", "completes": False}])
        c = self.submit(kind="build", why="third", tasks=[{"id": "01af0e33", "completes": True}])
        self.assertFalse(b["merged"])
        self.assertTrue(c["merged"])
        self.assertEqual(b["job"], c["job"])
        st = self.call({"op": "status"})
        self.assertEqual(len(st["queued"]), 1)
        self.assertEqual([r["why"] for r in st["queued"][0]["requests"]], ["second", "third"])
        # tasks keep their own completes flag inside the merged job
        self.assertEqual([r["tasks"][0]["completes"] for r in st["queued"][0]["requests"]], [False, True])
        deadline = time.time() + 10
        while time.time() < deadline and self.call({"op": "job", "id": b["job"]})["job"]["state"] != "done":
            time.sleep(0.2)
        job = self.call({"op": "job", "id": b["job"]})["job"]
        self.assertEqual(job["state"], "done")
        self.assertEqual([s["step"] for s in job["steps"]], ["checking", "building", "switching", "verifying", "restarting"])
        self.assertEqual(len(self.call({"op": "log", "n": 5})["jobs"]), 2)

    def test_other_kinds_are_not_merged(self):
        self.submit(kind="build")
        time.sleep(0.1)
        r1 = self.submit(kind="upgrade", sha="a" * 40)
        r2 = self.submit(kind="upgrade", sha="a" * 40)
        self.assertNotEqual(r1["job"], r2["job"])

    def test_refusals_over_the_socket(self):
        self.assertIn("refused", self.submit(kind="build", repo="/etc")["error"])
        self.assertIn("op must be", self.call({"op": "exec", "cmd": "id"})["error"])
        s = socket.socket(socket.AF_UNIX)
        s.connect(self.sock)
        s.sendall(b"not json\n")
        self.assertEqual(json.loads(s.makefile().readline())["error"], "not JSON")
        s.close()

    def test_settings(self):
        self.assertEqual(self.call({"op": "status"})["settings"], {"downloads": 8, "notify_upgrades": True})
        r = self.call({"op": "settings", "set": {"downloads": 4, "notify_upgrades": False}})
        self.assertEqual(r["settings"], {"downloads": 4, "notify_upgrades": False})
        for bad in ({"downloads": 0}, {"downloads": 99}, {"downloads": "8"}, {"notify_upgrades": "yes"}, {"shell": "x"}):
            self.assertFalse(self.call({"op": "settings", "set": bad})["ok"], bad)
        self.assertEqual(self.call({"op": "status"})["settings"]["downloads"], 4)

    def test_check_now_waits_for_a_running_build(self):
        self.submit(kind="build", why="first")
        time.sleep(0.2)
        r = self.call({"op": "check"})
        self.assertFalse(r["ok"])
        self.assertIn("build is running", r["error"])

    def test_status_file_is_written(self):
        self.submit(kind="cleanup", dry_run=True)
        with open(os.path.join(self.tmp, "status.json")) as f:
            st = json.load(f)
        self.assertIn("queued", st)


if __name__ == "__main__":
    unittest.main()
