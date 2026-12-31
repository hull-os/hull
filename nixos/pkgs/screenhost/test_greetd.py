import os
import tempfile
import unittest

from fake_greetd import FakeGreetd
from greetd import GreetdError, Login


class LoginTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "g.sock")
        self.server = FakeGreetd(self.path).start()
        self.login = Login(self.path)

    def tearDown(self):
        self.login.close()
        self.server.shutdown()
        self.server.server_close()

    def test_right_password(self):
        r = self.login.begin("alice")
        self.assertEqual(r["prompt"], {"kind": "secret", "text": "Password:"})
        r = self.login.respond("demo")
        self.assertTrue(r["accepted"])
        self.assertIsNone(r["prompt"])
        self.login.start(["Hyprland"], ["A=1"])
        self.assertEqual(self.server.started[0]["cmd"], ["Hyprland"])

    def test_wrong_password_asks_again_with_the_error(self):
        self.login.begin("alice")
        r = self.login.respond("nope")
        self.assertFalse(r["accepted"])
        self.assertEqual(r["messages"][0]["kind"], "error")
        self.assertEqual(r["prompt"]["kind"], "secret")
        self.assertTrue(self.login.respond("demo")["accepted"])  # the new session works

    def test_cannot_start_without_auth(self):
        self.login.begin("alice")
        with self.assertRaises(GreetdError):
            self.login.start(["Hyprland"])

    def test_greetd_gone(self):
        self.login.begin("alice")
        self.server.shutdown()
        self.server.server_close()
        os.unlink(self.path)
        self.login.close()
        with self.assertRaises(OSError):
            self.login.begin("alice")


if __name__ == "__main__":
    unittest.main()
