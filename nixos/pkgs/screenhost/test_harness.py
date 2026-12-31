import json
import os
import stat
import tempfile
import unittest
from unittest import mock

import harness
from greetd import GreetdError


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.environ["PATH"]
        self.addCleanup(lambda: os.environ.update(PATH=self.path))

    def fake(self, name, body):
        p = os.path.join(self.dir, name)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(p, 0o755)
        os.environ["PATH"] = self.dir + os.pathsep + self.path

    def test_not_installed(self):
        os.environ["PATH"] = self.dir          # nothing on it
        self.assertEqual(harness.status("claude"), {"installed": False, "signed_in": False})

    def test_installed_but_signed_out(self):
        self.fake("claude", """echo '{"loggedIn": false}'""")
        self.assertEqual(harness.status("claude"), {"installed": True, "signed_in": False})

    def test_signed_in(self):
        self.fake("claude", """echo '{"loggedIn": true, "email": "x"}'""")
        self.assertEqual(harness.status("claude"), {"installed": True, "signed_in": True})

    def test_a_broken_status_is_signed_out_not_an_error(self):
        self.fake("claude", "echo not json; exit 1")
        self.assertEqual(harness.status("claude"), {"installed": True, "signed_in": False})

    def test_a_status_that_waits_is_unchecked_not_stuck(self):
        self.fake("claude", "sleep 30")
        with mock.patch.object(harness.subprocess, "run", side_effect=harness.subprocess.TimeoutExpired("claude", 8)):
            self.assertEqual(harness.status("claude"), {"installed": True, "signed_in": False, "unchecked": True})

    def test_codex_is_signed_in_by_its_exit_code(self):
        self.fake("codex", "exit 0")
        self.assertEqual(harness.status("codex"), {"installed": True, "signed_in": True})
        self.fake("codex", "echo Not logged in; exit 1")
        self.assertEqual(harness.status("codex"), {"installed": True, "signed_in": False})

    def test_opencode_is_signed_in_when_its_integration_list_is_not_empty(self):
        self.fake("opencode", 'case "$*" in *"auth list"*) echo "$OC_LIST" ;; esac')
        with mock.patch.dict(os.environ, {"OC_LIST": "[]"}):
            self.assertEqual(harness.status("opencode"), {"installed": True, "signed_in": False, "window_only": True})
        with mock.patch.dict(os.environ, {"OC_LIST": '[{"id": "provider-x"}]'}):
            self.assertEqual(harness.status("opencode"), {"installed": True, "signed_in": True, "window_only": True})
        self.fake("kitty", "true")
        with mock.patch("harness.subprocess.Popen") as popen:
            harness.login("opencode")      # an interactive picker: always in a terminal
        self.assertEqual(popen.call_args[0][0][0], "kitty")
        self.assertEqual(popen.call_args[0][0][-2:], ["auth", "login"])

    def test_gemini_is_signed_in_by_its_credentials_file_and_signs_in_in_a_terminal(self):
        self.fake("gemini", "true")
        self.fake("kitty", "true")
        home = os.path.join(self.dir, "home")
        os.makedirs(os.path.join(home, ".gemini"))
        with mock.patch.dict(os.environ, {"HOME": home}, clear=False):
            self.assertEqual(harness.status("gemini"), {"installed": True, "signed_in": False, "window_only": True})
            open(os.path.join(home, ".gemini", "oauth_creds.json"), "w").close()
            self.assertEqual(harness.status("gemini"), {"installed": True, "signed_in": True, "window_only": True})
        with mock.patch("harness.subprocess.Popen") as popen:
            harness.login("gemini")      # no window asked for: it has no non-interactive form
        self.assertEqual(popen.call_args[0][0][0], "kitty")
        self.assertEqual(popen.call_args[0][0][-1], "gemini")

    def test_login_shows_no_terminal_only_the_harness_command(self):
        self.fake("codex", "true")
        self.fake("claude", "true")
        for hid, argv in (("codex", ["codex", "login"]), ("claude", ["claude", "auth", "login"])):
            with mock.patch("harness.subprocess.Popen") as popen, mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.dir}):
                harness.login(hid)
            self.assertEqual(popen.call_args[0][0], argv)

    def test_the_window_form_is_a_terminal_with_the_device_code_for_codex(self):
        self.fake("codex", "true")
        self.fake("kitty", "true")
        with mock.patch("harness.subprocess.Popen") as popen:
            harness.login("codex", window=True)
        self.assertEqual(popen.call_args[0][0][-3:], ["codex", "login", "--device-auth"])
        self.assertEqual(popen.call_args[0][0][0], "kitty")

    def test_a_second_click_ends_the_first_attempt(self):
        self.fake("claude", "true")
        old = mock.Mock()
        old.poll.return_value = None
        harness._running["claude"] = old
        with mock.patch("harness.subprocess.Popen"), mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.dir}):
            harness.login("claude")
        old.terminate.assert_called_once()

    def test_only_known_harnesses(self):
        for f in (harness.status, harness.login):
            with self.assertRaises(GreetdError):
                f("rm -rf /")

    def test_the_window_form_runs_the_listed_command_and_nothing_else(self):
        self.fake("claude", "true")
        self.fake("kitty", "true")
        with mock.patch("harness.subprocess.Popen") as popen:
            harness.login("claude", window=True)
        argv = popen.call_args[0][0]
        self.assertEqual(argv[0], "kitty")
        self.assertEqual(argv[-3:], ["claude", "auth", "login"])

    def test_login_without_the_harness_says_so(self):
        os.environ["PATH"] = self.dir
        with self.assertRaises(GreetdError) as e:
            harness.login("claude")
        self.assertIn("isn't installed", str(e.exception))

    def test_open_app_only_from_the_list(self):
        with self.assertRaises(GreetdError):
            harness.open_app("rm")
        self.fake("assistant", "true")
        with mock.patch("harness.subprocess.Popen") as popen:
            harness.open_app("assistant")
        self.assertEqual(popen.call_args[0][0], ["assistant"])

    def test_open_app_not_installed(self):
        os.environ["PATH"] = self.dir
        with self.assertRaises(GreetdError):
            harness.open_app("assistant")

    def test_finish_writes_the_flag_once_and_only_there(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.dir}):
            harness.finish()
            harness.finish()
            self.assertEqual(open(os.path.join(self.dir, "hull", "welcomed")).read(), "welcomed\n")


if __name__ == "__main__":
    unittest.main()
