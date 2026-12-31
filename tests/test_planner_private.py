"""Tests for bin/planner's private tasks (docs/apps.md → Private tasks): hidden in a Claude Code session, not changed
from one, and output naming one flagged for agentd. No server: the API calls are stubbed.
Run: python3 -m unittest discover -s tests"""

import importlib.machinery
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

PATH = os.path.join(os.path.dirname(__file__), "..", "bin", "planner")


def load(**env):
    """bin/planner as a module, with HIDE_PRIVATE worked out from this environment."""
    saved = {k: os.environ.get(k) for k in ("CLAUDECODE", "PLANNER_HIDE_PRIVATE")}
    for k in saved:
        os.environ.pop(k, None)
    os.environ.update(env)
    try:
        loader = importlib.machinery.SourceFileLoader("planner_cmd", PATH)
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("planner_cmd", loader))
        loader.exec_module(m)
        return m
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


def series(id, title, parent=None, private=False, private_from=None, notes=None):
    return {"id": id, "title": title, "parentId": parent, "isTask": True, "done": False, "description": notes,
            "private": private, "privateFrom": private_from, "durationMin": None, "pctComplete": 0, "priority": 0,
            "createdBy": "owner", "assignee": "owner", "start": None, "due": None, "predecessors": [], "builds": [],
            "schedule": {"earlyStart": None, "earlyFinish": None, "critical": False, "note": "waits for x"}}


def rows():
    return [series("aaaaaaaa-1", "Taxes 2026", private=True, notes="SSN 123"),
            series("bbbbbbbb-2", "Call the accountant", parent="aaaaaaaa-1", private_from="aaaaaaaa-1"),
            series("cccccccc-3", "Fix the bar clock")]


class Hidden(unittest.TestCase):
    def setUp(self):
        self.p = load(CLAUDECODE="1")
        self.p.all_series = rows

    def test_a_claude_session_sees_only_the_id_of_a_private_task(self):
        ts = {t["id"]: t for t in self.p.tasks()}
        for tid in ("aaaaaaaa-1", "bbbbbbbb-2"):   # its own flag, and through its project
            t = ts[tid]
            self.assertEqual((t["title"], t["description"], t["schedule"]["note"]), ("private task", None, None))
            self.assertIn("private", self.p.line(t, []))
        self.assertEqual(ts["cccccccc-3"]["title"], "Fix the bar clock")

    def test_it_cant_change_one(self):
        ts = {t["id"]: t for t in self.p.tasks()}
        with self.assertRaises(self.p.Fail):
            self.p.draft_of(ts["aaaaaaaa-1"])
        with self.assertRaises(self.p.Fail):   # before any request is made
            self.p.call("POST", "/api/personal/bbbbbbbb-2/done", {"done": True})

    def test_a_title_doesnt_find_it(self):
        with self.assertRaises(self.p.Fail):
            self.p.resolve("Taxes 2026", self.p.tasks())

    def test_it_is_never_flagged_here(self):
        out = Path(tempfile.mkdtemp()) / "flag"
        self.p.FLAG[0] = str(out)
        self.p.tasks()
        self.p.flag_local_only("aaaaaaaa")
        self.assertFalse(out.exists())


class ForTheAgent(unittest.TestCase):
    """Run by agentd: lists hide private tasks (so they stay fine for a cloud model); a command naming one shows it in
    full and is flagged (the reply stays local)."""
    def setUp(self):
        self.p = load()
        self.p.all_series = rows
        self.flag = Path(tempfile.mkdtemp()) / "flag"

    def run_planner(self, *argv):
        os.environ["AGENTD_LOCAL_ONLY_FILE"] = str(self.flag)
        saved = sys.argv
        sys.argv = ["planner", *argv]
        try:
            with redirect_stdout(io.StringIO()) as out:
                try:
                    self.p.main()
                except SystemExit:
                    pass
            self.assertNotIn("AGENTD_LOCAL_ONLY_FILE", os.environ)   # children don't get it
        finally:
            sys.argv = saved
            os.environ.pop("AGENTD_LOCAL_ONLY_FILE", None)
            sys.stdout = sys.__stdout__
        flagged = self.flag.exists()
        self.flag.unlink(missing_ok=True)
        self.p.REVEAL[0], self.p.FLAG[0] = False, None
        self.p.PRIVATE.clear()
        return out.getvalue(), flagged

    def test_a_list_hides_them_and_stays_cloud_ok(self):
        out, flagged = self.run_planner("ls")
        self.assertNotIn("Taxes 2026", out)
        self.assertIn("private task", out)
        self.assertIn("Fix the bar clock", out)
        self.assertFalse(flagged)

    def test_naming_one_shows_it_and_keeps_it_local(self):
        for argv in (["show", "taxes"], ["show", "bbbbbbbb"], ["ls", "aaaaaaaa"]):
            out, flagged = self.run_planner(*argv)
            self.assertIn("Taxes 2026" if argv[1] != "bbbbbbbb" else "Call the accountant", out, argv)
            self.assertTrue(flagged, argv)

    def test_naming_another_task_doesnt(self):
        out, flagged = self.run_planner("show", "cccccccc")
        self.assertIn("Fix the bar clock", out)
        self.assertFalse(flagged)

    def test_a_title_in_the_output_is_flagged_anyway(self):
        self.p.FLAG[0] = str(self.flag)
        self.p.PRIVATE["aaaaaaaa-1"] = "Taxes 2026"
        self.p.flag_local_only("a change to Taxes 2026")
        self.assertTrue(self.flag.exists())


if __name__ == "__main__":
    unittest.main()
