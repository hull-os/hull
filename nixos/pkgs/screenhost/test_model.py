import io
import json
import os
import tempfile
import unittest
from unittest import mock

import model
from greetd import GreetdError

REC = {"recommendation": {"model": "qwen3:4b"}}


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class ModelTest(unittest.TestCase):
    def setUp(self):
        model._state.update(state="idle", model="", percent=0, error="")
        self.dir = tempfile.mkdtemp()
        p = mock.patch.object(model, "CHOICE", os.path.join(self.dir, "hull", "local-model"))
        p.start()
        self.addCleanup(p.stop)

    def test_installed_lists_models_on_disk_and_is_empty_without_ollama(self):
        with mock.patch("model.urllib.request.urlopen", return_value=FakeResp(b'{"models":[{"name":"qwen3:4b"}]}')):
            self.assertEqual(model.installed(), ["qwen3:4b"])
        with mock.patch("model.urllib.request.urlopen", side_effect=OSError("refused")):
            self.assertEqual(model.installed(), [])

    def test_only_the_recommended_model_is_pulled(self):
        with mock.patch("model.check", return_value=REC), mock.patch("model.threading.Thread") as t:
            with self.assertRaises(GreetdError):
                model.pull("llama3:70b")
            t.assert_not_called()
            model.pull("qwen3:4b")
            t.assert_called_once()
        self.assertEqual(model.status()["state"], "pulling")

    def test_progress_then_the_choice_is_written_for_the_agent(self):
        lines = b'{"status":"pulling","total":100,"completed":40}\n{"status":"pulling","total":100,"completed":100}\n{"status":"success"}\n'
        with mock.patch("model.urllib.request.urlopen", return_value=FakeResp(lines)), mock.patch("model.subprocess.run") as run:
            model._pull("qwen3:4b")
        st = model.status()
        self.assertEqual((st["state"], st["percent"]), ("done", 100))
        self.assertEqual(open(model.CHOICE).read(), "qwen3:4b\n")
        self.assertEqual(run.call_args[0][0], ["systemctl", "--user", "restart", "agent"])

    def test_a_failed_download_is_an_error_in_words_and_writes_nothing(self):
        with mock.patch("model.urllib.request.urlopen", side_effect=OSError("down")):
            model._pull("qwen3:4b")
        self.assertEqual(model.status()["state"], "error")
        self.assertIn("try again or skip", model.status()["error"])
        self.assertFalse(os.path.exists(model.CHOICE))

    def test_no_internet_is_said_in_its_own_words(self):
        line = b'{"error":"pull model manifest: Get \\"https://registry.ollama.ai/v2/x\\": dial tcp: lookup registry.ollama.ai: no such host"}\n'
        with mock.patch("model.urllib.request.urlopen", return_value=FakeResp(line)):
            model._pull("qwen3:4b")
        self.assertIn("No internet connection", model.status()["error"])
        self.assertIn("Skip", model.status()["error"])

    def test_an_ollama_error_line_fails_the_pull(self):
        with mock.patch("model.urllib.request.urlopen", return_value=FakeResp(b'{"error":"no space"}\n')):
            model._pull("qwen3:4b")
        self.assertEqual(model.status()["state"], "error")

    def test_a_check_that_cannot_run_is_an_error(self):
        with mock.patch("model.subprocess.run", side_effect=OSError):
            with self.assertRaises(GreetdError):
                model.check()


if __name__ == "__main__":
    unittest.main()


class Voice(unittest.TestCase):
    def setUp(self):
        model._voice.update(state="idle", percent=0, error="")

    def test_only_offered_where_voice_fits(self):
        with mock.patch("model.check", return_value={"voice": False}):
            with self.assertRaises(GreetdError):
                model.voice_pull()

    def test_progress_across_the_files_then_done(self):
        lines = ['{"step":"a","percent":100}', '{"step":"b","percent":100}', '{"step":"c","percent":100}', '{"step":"venv","percent":100}', '{"done":true}']

        class P:
            stdout = iter(l + "\n" for l in lines)
            returncode = 0

            def wait(self):
                pass
        with mock.patch("model.subprocess.Popen", return_value=P()):
            model._voice_run()
        self.assertEqual((model._voice["state"], model._voice["percent"]), ("done", 100))

    def test_an_error_line_is_shown_with_the_way_out(self):
        class P:
            stdout = iter(['{"error":"no internet connection: try again when you are online"}\n'])
            returncode = 1

            def wait(self):
                pass
        with mock.patch("model.subprocess.Popen", return_value=P()):
            model._voice_run()
        self.assertEqual(model._voice["state"], "error")
        self.assertIn("try again", model._voice["error"])
