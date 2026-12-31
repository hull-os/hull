"""agent_files: fileop actions as cards with the files in them (python3 -m unittest test_agent_files)."""
import os
import tempfile
import unittest
from unittest import mock

import agent_files as f


class Files(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.a = os.path.join(self.d, "a.txt")
        with open(self.a, "w") as h:
            h.write("hello")
        os.mkdir(os.path.join(self.d, "into"))

    def test_which_calls(self):
        self.assertEqual(f.action("fileop", ["copy", "a", "b"]), "copy")
        self.assertEqual(f.action("fileop", ["--by", "x", "trash", "a"]), "trash")
        self.assertIsNone(f.action("fileop", ["history"]))
        self.assertIsNone(f.action("fileop", ["copy", "--help"]))
        self.assertIsNone(f.action("fileop", ["trash"]))   # nothing named

    def test_labels(self):
        self.assertEqual(f.labels("copy", ["copy", "/x/report.pdf", "/y"])[1], "Copied report.pdf to /y")
        self.assertEqual(f.labels("move", ["move", "/x/a", "/x/b", "/y"])[0], "Moving 2 items to /y")
        self.assertEqual(f.labels("rename", ["rename", "/x/IMG.jpg", "beach.jpg"])[1], "Renamed IMG.jpg to beach.jpg")
        self.assertEqual(f.labels("trash", ["trash", "/x/old.md"])[1], "Moved old.md to the trash")

    def test_relative_paths_are_from_home(self):
        self.assertEqual(f.full("Documents/x"), os.path.join(os.path.expanduser("~"), "Documents/x"))
        self.assertEqual(f.full("~/x"), os.path.join(os.path.expanduser("~"), "x"))

    def test_the_done_card_holds_what_fileop_did(self):
        e = {"id": "20261220-130317-ff73", "op": "copy", "items": [{"from": self.a, "to": os.path.join(self.d, "into", "a.txt")}]}
        with open(os.path.join(self.d, "into", "a.txt"), "w") as h:
            h.write("hello")
        with mock.patch.object(f, "entry", return_value=e):
            c = f.done_card("copy", ["copy", self.a, os.path.join(self.d, "into")], True, "Copied a.txt  (20261220-130317-ff73)\n", "c", "i")
        self.assertEqual(c["doneLabel"], f"Copied a.txt to {os.path.join(self.d, 'into')}")
        self.assertEqual(c["card"]["files"], [{"path": os.path.join(self.d, "into", "a.txt"), "kind": "file", "size": 5, "from": self.a}])

    def test_trashed_and_failed(self):
        e = {"id": "20261220-130318-8f8e", "op": "trash", "items": [{"from": self.a, "trash": "/nope/info/a.txt.trashinfo"}]}
        with mock.patch.object(f, "entry", return_value=e):
            c = f.done_card("trash", ["trash", self.a], True, "Moved a.txt to trash  (20261220-130318-8f8e)", "c", "i")
        self.assertEqual(c["card"]["files"], [{"path": self.a, "trashed": True}])
        bad = f.done_card("copy", ["copy", "/no", "/where"], False, "fileop: /no: not found", "c", "i")
        self.assertEqual((bad["state"], bad["failedLabel"]), ("failed", "Couldn't copy no"))
        self.assertNotIn("card", bad)

    def test_progress_for_a_big_copy(self):
        big = os.path.join(self.d, "big.bin")
        with open(big, "wb") as h:
            h.truncate(f.BIG + 10)
        w = f.watch_total("copy", ["copy", big, os.path.join(self.d, "into")])
        self.assertEqual(w[1], f.BIG + 10)
        self.assertIsNone(f.watch_total("copy", ["copy", self.a, os.path.join(self.d, "into")]))   # small
        self.assertIsNone(f.watch_total("move", ["move", big, os.path.join(self.d, "into")]))       # same drive: instant
        with open(os.path.join(self.d, "into", "big.bin"), "wb") as h:
            h.truncate((f.BIG + 10) // 2)
        frac, words = f.progress(*w)
        self.assertAlmostEqual(frac, 0.5, places=2)
        self.assertTrue(words.endswith("· big.bin"))


if __name__ == "__main__":
    unittest.main()
