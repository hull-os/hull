import json
import os
import stat
import tempfile
import unittest

import hull_firstboot as fb


class FirstBoot(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.flag = os.path.join(self.dir, "state", "onboarded")
        self.log = os.path.join(self.dir, "chpasswd.log")
        fake = os.path.join(self.dir, "fake-chpasswd")
        with open(fake, "w") as f:
            f.write(f"#!/bin/sh\ncat >> {self.log}\n")
        os.chmod(fake, 0o755)
        self.chpasswd = [fake]

    def ask(self, **req):
        return fb.handle(json.dumps(req), "alex", self.flag, self.chpasswd)

    def test_status_before_and_after(self):
        self.assertEqual(self.ask(op="status"), {"ok": True, "onboarded": False})
        self.assertTrue(self.ask(op="set_password", password="correct horse")["ok"])
        self.assertEqual(self.ask(op="status"), {"ok": True, "onboarded": True})

    def test_sets_the_users_password_and_the_flag(self):
        self.assertTrue(self.ask(op="set_password", password="correct horse")["ok"])
        self.assertEqual(open(self.log).read(), "alex:correct horse\n")
        self.assertTrue(os.path.exists(self.flag))
        self.assertTrue(os.stat(self.flag).st_mode & stat.S_IROTH)

    def test_only_once(self):
        self.ask(op="set_password", password="correct horse")
        r = self.ask(op="set_password", password="another one 1")
        self.assertFalse(r["ok"])
        self.assertIn("already set up", r["error"])
        self.assertEqual(open(self.log).read(), "alex:correct horse\n")   # not changed

    def test_bad_passwords_change_nothing(self):
        for pw in ("short", "x" * 129, "line\nbreak password", 12345678, None):
            r = self.ask(op="set_password", password=pw)
            self.assertFalse(r["ok"], pw)
        self.assertFalse(os.path.exists(self.log))
        self.assertFalse(os.path.exists(self.flag))

    def test_a_failing_chpasswd_does_not_mark_the_machine_done(self):
        self.chpasswd = ["false"]
        self.assertFalse(self.ask(op="set_password", password="correct horse")["ok"])
        self.assertFalse(os.path.exists(self.flag))

    def test_junk_requests(self):
        self.assertFalse(fb.handle("not json", "alex", self.flag, self.chpasswd)["ok"])
        self.assertFalse(fb.handle("[1]", "alex", self.flag, self.chpasswd)["ok"])
        self.assertFalse(self.ask(op="rm -rf")["ok"])


if __name__ == "__main__":
    unittest.main()
