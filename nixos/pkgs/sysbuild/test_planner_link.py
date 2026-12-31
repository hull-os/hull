"""Tests for planner_link: what each outcome does to the tasks (the planner commands it queues; none run)."""

import os
import queue
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from planner_link import PlannerLink, tasks_of  # noqa: E402


def link():
    pl = PlannerLink.__new__(PlannerLink)  # no worker thread: only look at what it would run
    pl.owner, pl.home, pl.q, pl.last = "x", "/home/x", queue.Queue(), {}
    return pl


def drained(pl):
    out = []
    while not pl.q.empty():
        out.append(pl.q.get())
    return out


def drained_after(pl, j):
    pl.on_finish(j)
    return drained(pl)


def job(state="done", completes=False, **kw):
    return {"id": "j1", "state": state, "generation_after": 300, "commit": "abcdef1234",
            "requests": [{"tasks": [{"id": "t1", "completes": completes}]}], "result": "switched to generation 300", **kw}


class Link(unittest.TestCase):
    def test_success_without_completes_is_built_and_open(self):
        pl = link()
        pl.on_finish(job())
        cmds = drained(pl)
        self.assertEqual([c[0] for c in cmds], ["record-build", "build"])
        self.assertEqual(cmds[0][1:], ["t1", "--result", "built", "--job", "j1", "--generation", "300"])
        self.assertEqual(cmds[1][2], "built")
        self.assertIn("generation 300", cmds[1][4])

    def test_success_with_completes_notes_and_closes(self):
        pl = link()
        pl.on_finish(job(completes=True))
        self.assertEqual([c[0] for c in drained(pl)], ["record-build", "note", "done"])

    def test_failure_never_closes(self):
        pl = link()
        pl.on_finish(job(state="failed", completes=True, result="build failed, nothing changed: error: x"))
        cmds = drained(pl)
        self.assertEqual([c[0] for c in cmds], ["record-build", "build", "note"])
        self.assertNotIn("--generation", cmds[0])  # a failed build produced no version
        self.assertEqual(cmds[1][2], "build failed")
        pl.on_finish(job(state="failed", completes=True, rolled_back=True, result="rolled back to generation 299: y"))
        self.assertEqual(drained(pl)[1][2], "rolled back")

    def test_success_then_check(self):
        pl = link()
        j = job()
        j["requests"][0]["tasks"][0]["check"] = True
        cmds = drained_after(pl, j)
        self.assertEqual([c[0] for c in cmds], ["record-build", "build", "note"])
        self.assertEqual(cmds[1][2], "user check")

    def test_merged_requests(self):
        j = {"requests": [{"tasks": [{"id": "a", "completes": False}, {"id": "b", "completes": False}]},
                          {"tasks": [{"id": "a", "completes": True}]}]}
        self.assertEqual(tasks_of(j), [{"id": "a", "completes": True, "check": False}, {"id": "b", "completes": False, "check": False}])

    def test_steps_throttled(self):
        pl = link()
        j = job()
        pl.on_step(j, "building", "1/10 built")
        pl.on_step(j, "building", "2/10 built")  # same step within 15 s: skipped
        pl.on_step(j, "switching", None)
        self.assertEqual([c[2] for c in drained(pl)], ["building", "switching"])
        pl.on_step({"id": "j2", "requests": []}, "building", None)  # no tasks: nothing
        self.assertTrue(pl.q.empty())


if __name__ == "__main__":
    unittest.main()
