import unittest
from types import SimpleNamespace

import trailers

TASKS = {"ef491de3-c7d8-4faf-9d03-e5002d9c0188", "bebd0373-0000-0000-0000-000000000000"}


def log(*commits):
    return "".join(f"{sha}\x1f{body}\x1f{note}\x1e\n" for sha, body, note in commits)


class TrailerTests(unittest.TestCase):
    def test_ids_and_notes(self):
        self.assertEqual(trailers.ids_in("fix\n\nPlanner: EF491DE3\nPlanner: bebd0373\nCo-Authored-By: x"), ["ef491de3", "bebd0373"])
        self.assertEqual(trailers.commit_ids("x\n\nPlanner: ac6b17f4", "Planner: ef491de3\n(correction)"), ["ef491de3"])
        self.assertEqual(trailers.commit_ids("x\n\nPlanner: ac6b17f4", ""), ["ac6b17f4"])

    def test_check(self):
        out = log(("a" * 40, "good\n\nPlanner: ef491de3", ""), ("b" * 40, "bad\n\nPlanner: ac6b17f4", ""),
                  ("c" * 40, "fixed\n\nPlanner: ac6b17f4", "Planner: ef491de3"), ("d" * 40, "no line", ""))
        run = lambda *cmd: SimpleNamespace(returncode=0, stdout=out)
        probs = trailers.check(run, {"ui": ("/r", "base", "head")}, TASKS)
        self.assertEqual(probs, ["ui bbbbbbb: 'Planner: ac6b17f4' matches no planner task"])

    def test_never_blocks_without_a_list_or_a_range(self):
        run = lambda *cmd: SimpleNamespace(returncode=0, stdout=log(("b" * 40, "Planner: ac6b17f4", "")))
        self.assertEqual(trailers.check(run, {"ui": ("/r", "x", "y")}, None), [])
        self.assertEqual(trailers.check(run, {"ui": ("/r", None, "y")}, TASKS), [])
        self.assertEqual(trailers.check(run, {"ui": ("/r", "y", "y")}, TASKS), [])
        gone = lambda *cmd: SimpleNamespace(returncode=128, stdout="")
        self.assertEqual(trailers.check(gone, {"ui": ("/r", "x", "y")}, TASKS), [])


if __name__ == "__main__":
    unittest.main()
