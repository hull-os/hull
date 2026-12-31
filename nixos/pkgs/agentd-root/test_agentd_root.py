"""Tests for agentd-root: who may ask (uid, agentd's cgroup), what (only the declared commands, plain arguments),
the dry run as root before anything runs, and the socket end to end (as the test's own user: refused, since it isn't
agentd). Nothing runs as root here. Run: python3 -m unittest test_agentd_root (in nixos/pkgs/agentd-root)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import agentd_root as ar

AGENTD = "/user.slice/user-1000.slice/user@1000.service/app.slice/agentd.service"


class Check(unittest.TestCase):
    def test_who(self):
        self.assertEqual(ar.check({"command": "sys-format", "args": ["/dev/sdb1", "--fs", "ext4"]}, 1000, AGENTD, 1000),
                         ("sys-format", ["/dev/sdb1", "--fs", "ext4"]))
        with self.assertRaisesRegex(ValueError, "isn't the owner"):
            ar.check({"command": "sys-format", "args": []}, 1001, AGENTD, 1000)
        for cg in ("/user.slice/user-1000.slice/session-2.scope", "/user.slice/x/app.slice/not-agentd.service", "",
                   "/user.slice/x/agentd.service.fake"):
            with self.assertRaisesRegex(ValueError, "only through agentd"):
                ar.check({"command": "sys-format", "args": []}, 1000, cg, 1000)

    def test_what(self):
        for req, why in (({"command": "bash", "args": ["-c", "id"]}, "isn't one of"),
                         ({"command": "/nix/store/x/bin/sys-format", "args": []}, "isn't one of"),
                         ({"command": "sys-disks", "args": []}, "isn't one of"),
                         ({"command": "sys-format", "args": "/dev/sdb1"}, "list of strings"),
                         ({"command": "sys-format", "args": [1]}, "list of strings"),
                         ({"command": "sys-format", "args": ["a\nb"]}, "newline"),
                         ({"command": "sys-format", "args": [], "env": {"PATH": "/tmp"}}, "send"),
                         (["sys-format"], "send")):
            with self.assertRaisesRegex(ValueError, why):
                ar.check(req, 1000, AGENTD, 1000)


class Run(unittest.TestCase):
    def runner(self, results):
        calls = []

        def fake(argv, **kw):
            calls.append((argv, kw["env"]))
            code, out = results.pop(0)
            return subprocess.CompletedProcess(argv, code, out, "")
        return fake, calls

    def test_dry_run_first_then_the_real_thing(self):
        fake, calls = self.runner([(0, "plan"), (0, "done")])
        r = ar.run("/store/bin", "sys-partition", ["/dev/sdb", "--table", "gpt", "--part", "rest:linux"], runner=fake)
        self.assertEqual((r["status"], r["output"]), ("ok", "done"))
        self.assertEqual(calls[0][0], ["/store/bin/sys-partition", "--dry-run", "/dev/sdb", "--table", "gpt", "--part", "rest:linux"])
        self.assertEqual(calls[1][0], ["/store/bin/sys-partition", "/dev/sdb", "--table", "gpt", "--part", "rest:linux"])
        self.assertEqual(calls[1][1], ar.CLEAN_ENV)

    def test_a_refusing_dry_run_stops_it(self):
        fake, calls = self.runner([(2, "refused: holds the running system")])
        r = ar.run("/store/bin", "sys-partition", ["/dev/nvme0n1", "--table", "gpt", "--part", "rest:linux"], runner=fake)
        self.assertEqual(r["status"], "refused")
        self.assertIn("running system", r["output"])
        self.assertEqual(len(calls), 1)

    def test_a_dry_run_request_only_plans(self):
        fake, calls = self.runner([(0, "plan")])
        r = ar.run("/store/bin", "sys-format", ["--dry-run", "/dev/sdb1", "--fs", "ext4"], runner=fake)
        self.assertEqual((r["status"], len(calls)), ("ok", 1))


class Socket(unittest.TestCase):
    def test_end_to_end_refuses_anyone_but_agentd(self):
        tmp = Path(tempfile.mkdtemp())
        sock = tmp / "root.sock"
        bindir = tmp / "bin"
        bindir.mkdir()
        ran = tmp / "ran"
        (bindir / "sys-format").write_text(f"#!/bin/sh\necho ran > {ran}\n")
        (bindir / "sys-format").chmod(0o755)
        srv = subprocess.Popen([sys.executable, ar.__file__, "--owner-uid", str(os.getuid()), "--commands", str(bindir),
                                "--socket", str(sock)], stdout=subprocess.PIPE, text=True)
        try:
            self.assertIn("agentd-root:", srv.stdout.readline())
            self.assertEqual(oct(sock.stat().st_mode & 0o777), "0o600")
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(str(sock))
                s.sendall(json.dumps({"command": "sys-format", "args": ["/dev/sdb1", "--fs", "ext4"]}).encode() + b"\n")
                reply = json.loads(s.makefile().readline())
            self.assertEqual(reply["status"], "refused")
            self.assertIn("only through agentd", reply["reason"])
            time.sleep(0.1)
            self.assertFalse(ran.exists())
        finally:
            srv.kill()
            srv.wait()
            srv.stdout.close()


if __name__ == "__main__":
    unittest.main()
