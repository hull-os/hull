import importlib.machinery
import importlib.util
import io
import os
import tempfile
import unittest
from unittest import mock

PATH = os.path.join(os.path.dirname(__file__), "..", "bin", "hull-voice-setup")
loader = importlib.machinery.SourceFileLoader("vvs", PATH)
vvs = importlib.util.module_from_spec(importlib.util.spec_from_loader("vvs", loader))
loader.exec_module(vvs)


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class VoiceSetup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        vvs.MODELS = os.path.join(self.tmp.name, "models")
        vvs.VENV = os.path.join(self.tmp.name, "venv")

    def tearDown(self):
        self.tmp.cleanup()

    def test_everything_is_missing_at_first(self):
        self.assertEqual(vvs.missing(), ["ggml-tiny.en.bin", "kokoro-v1.0.onnx", "voices-v1.0.bin", "venv"])

    def test_a_download_that_matches_its_checksum_is_kept(self):
        import hashlib
        data = b"x" * 10
        with mock.patch.object(vvs.urllib.request, "urlopen", return_value=FakeResp(data)), mock.patch("builtins.print"):
            vvs.fetch("f.bin", "https://example.test/f", hashlib.sha256(data).hexdigest(), len(data))
        self.assertEqual(open(os.path.join(vvs.MODELS, "f.bin"), "rb").read(), data)

    def test_a_download_that_does_not_match_is_deleted_and_never_used(self):
        with mock.patch.object(vvs.urllib.request, "urlopen", return_value=FakeResp(b"evil")), mock.patch("builtins.print"):
            with self.assertRaises(RuntimeError):
                vvs.fetch("f.bin", "https://example.test/f", "0" * 64, 4)
        self.assertEqual(os.listdir(vvs.MODELS), [])

    def test_only_pinned_https_urls(self):
        for _n, url, sha, _s in vvs.FILES:
            self.assertTrue(url.startswith("https://"))
            self.assertEqual(len(sha), 64)


if __name__ == "__main__":
    unittest.main()
