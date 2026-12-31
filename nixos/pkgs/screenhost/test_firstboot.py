import json
import os
import socketserver
import tempfile
import threading
import unittest

import firstboot
from greetd import GreetdError


class Helper(socketserver.ThreadingUnixStreamServer):
    """Stands in for hull-firstboot: accepts one password, then refuses."""
    done = False
    got = None


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        req = json.loads(self.rfile.readline())
        if self.server.done:
            out = {"ok": False, "error": "this machine is already set up"}
        elif len(req.get("password") or "") < 8:
            out = {"ok": False, "error": "the password needs at least 8 characters"}
        else:
            self.server.done, self.server.got, out = True, req["password"], {"ok": True}
        self.wfile.write((json.dumps(out) + "\n").encode())


class FirstBootClient(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.sock = os.path.join(self.dir, "h.sock")
        self.flag = os.path.join(self.dir, "onboarded")
        self.srv = Helper(self.sock, Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_pending_only_with_the_socket_and_without_the_flag(self):
        self.assertTrue(firstboot.pending(self.sock, self.flag))
        open(self.flag, "w").close()
        self.assertFalse(firstboot.pending(self.sock, self.flag))
        os.unlink(self.flag)
        self.assertFalse(firstboot.pending(os.path.join(self.dir, "none.sock"), self.flag))
        self.assertFalse(firstboot.pending("", self.flag))

    def test_set_password_reaches_the_helper(self):
        firstboot.set_password(self.sock, "correct horse")
        self.assertEqual(self.srv.got, "correct horse")

    def test_the_helpers_refusal_is_an_error_with_its_words(self):
        with self.assertRaises(GreetdError) as e:
            firstboot.set_password(self.sock, "short")
        self.assertIn("at least 8", str(e.exception))
        firstboot.set_password(self.sock, "correct horse")
        with self.assertRaises(GreetdError) as e:
            firstboot.set_password(self.sock, "correct horse")
        self.assertIn("already set up", str(e.exception))

    def test_no_helper_is_a_clear_error(self):
        with self.assertRaises(GreetdError):
            firstboot.set_password(os.path.join(self.dir, "none.sock"), "correct horse")
        with self.assertRaises(GreetdError):
            firstboot.set_password("", "correct horse")


if __name__ == "__main__":
    unittest.main()
