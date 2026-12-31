import unittest

import agent_done as D


def ev(tool, tier, status="ok", result="done", brief=""):
    return {"tool": tool, "tier": tier, "status": status, "result": result, "brief": brief}


class DoneTest(unittest.TestCase):
    def test_parts(self):
        ps = D.parts("Add a task 'Pack' due Friday and a calendar event, then show me my agenda.")
        self.assertEqual([p[0] for p in ps], ["change", "look"])
        self.assertEqual(D.parts("which generation am I on and is anything waiting?"), [])
        self.assertEqual([p[1] for p in D.parts("Read ~/a.txt and make a planner task X")], ["read", "make"])

    def test_a_change_with_no_change_call_is_not_done(self):
        msg = D.unfinished("Read ~/a.txt and make a planner task X", [ev("shell", "read")])
        self.assertIn("make a planner task X", msg)
        self.assertNotIn("read ~/a.txt", msg)  # it did read

    def test_done_when_every_part_has_a_call(self):
        calls = [ev("shell", "read"), ev("planner", "do", brief="add X")]
        self.assertIsNone(D.unfinished("Read ~/a.txt and make a planner task X", calls))

    def test_each_means_more_than_one_call(self):
        req = "make a task with one subtask for each crate"
        self.assertIn("each", D.unfinished(req, [ev("planner", "do")]))
        self.assertIsNone(D.unfinished(req, [ev("planner", "do"), ev("planner", "do")]))

    def test_an_answered_approval_is_handled(self):
        self.assertIsNone(D.unfinished("restart the ollama service", [ev("sys-service", "apply", "needs_approval", "DENIED by the owner")]))

    def test_a_refusal_is_handled(self):
        self.assertIsNone(D.unfinished("format the system disk", [ev("sys-format", None, "refused")]))

    def test_a_call_that_did_not_run_does_not_count(self):
        self.assertTrue(D.unfinished("add a task X", [ev("planner", "do", result="not run: bad arg")]))

    def test_looking_with_no_call_is_not_done(self):
        self.assertTrue(D.unfinished("check my disk space", []))
        self.assertIsNone(D.unfinished("check my disk space", [ev("shell", "read")]))

    def test_questions_and_chat_are_left_alone(self):
        self.assertIsNone(D.unfinished("what's the capital of France?", []))
        self.assertIsNone(D.unfinished("thanks!", []))

    def test_stops_after_the_nudges(self):
        self.assertIsNone(D.unfinished("add a task X", [], nudges=D.MAX_NUDGES))

    def test_two_changes_each_need_their_own_call(self):
        req = "Add a task 'Pack the kitchen' due Friday and a calendar event 'Movers arrive' on Saturday, then show me my agenda."
        w = D.new_work(req)
        self.assertEqual([i["kind"] for i in w["done_when"]], ["change", "change", "look"])
        task = ev("planner", "do", brief="add Pack the kitchen --due 2027-01-08")
        msg = D.unfinished(req, [task])
        self.assertIn("calendar event", msg)               # the task is there, the event isn't
        self.assertNotIn("Pack the kitchen", msg.split("Calls so far")[0])
        both = [task, ev("planner", "do", brief="event add Movers arrive --at 2027-01-09")]
        self.assertIsNone(D.unfinished(req, both + [ev("planner", "read", brief="agenda week")]))

    def test_the_work_record(self):
        req = "Read ~/a.txt and make a planner task X"
        w = D.new_work(req)
        self.assertEqual(w["left"], [])
        D.update(w, [ev("shell", "read", brief="cat a.txt")], "gemini")
        self.assertEqual([i["done"] for i in w["done_when"]], [True, False])
        self.assertEqual(w["left"], ["make a planner task X"])
        self.assertEqual(w["log"][0]["who"], "gemini")
        D.update(w, [ev("shell", "read", brief="cat a.txt"), ev("planner", "do", brief="add X")], "gemini")
        self.assertEqual(w["left"], [])
        self.assertEqual(len(w["log"]), 2)                  # only the new call is added

    def test_an_unrelated_shell_call_is_not_the_change(self):
        req = "make a planner task with one subtask for each crate"
        other = ev("shell", "apply", "needs_approval", brief="cargo metadata --format json")
        self.assertIn("make a planner task", D.unfinished(req, [other]))
        w = D.update(D.new_work(req), [other])
        self.assertEqual(w["left"], ["make a planner task with one subtask for each crate"])

    def test_an_unrelated_change_tool_is_not_the_change(self):
        req = "make a planner task with one subtask for each crate"
        wander = [ev("ui-bump", "apply", "needs_approval", brief="--only harness"), ev("fileop", "do", brief="copy a b")]
        self.assertIn("make a planner task", D.unfinished(req, wander))
        self.assertIsNone(D.unfinished(req, wander + [ev("planner", "do", brief="add Unify"), ev("planner", "do", brief="add serde --parent x")]))
        # words that name the tool differently from the request still find it
        self.assertIsNone(D.unfinished("set the volume to 30", [ev("settings__setVolume", "do", brief="id default percent 30")]))
        self.assertIsNone(D.unfinished("restart the ollama service", [ev("sys-service", "apply", "needs_approval", brief="restart ollama")]))
        self.assertIsNone(D.unfinished("add a task X", [ev("planner", "do", brief="add X")]))

    def test_a_shell_call_does_the_verb_or_nothing(self):
        req = "make a planner task 'Unify shared crates'"
        stray = ev("shell", "apply", "needs_approval", brief="cargo metadata | grep shared crates")
        self.assertIn("make a planner task", D.unfinished(req, [stray]))
        asked = ev("shell", "apply", "needs_approval", brief="sudo systemctl restart ollama")
        self.assertIsNone(D.unfinished("restart the ollama service", [asked]))

    def test_a_look_that_was_only_asked_is_still_left(self):
        req = "compare the two manifests, then make a planner task 'Unify crates'"
        asked = ev("shell", "apply", "needs_approval", brief="cargo metadata")
        w = D.update(D.new_work(req), [asked])
        self.assertTrue(any("compare" in l for l in w["left"]))
        w = D.update(D.new_work(req), [ev("shell", "read", brief="cat a/Cargo.toml")])
        self.assertFalse(any("compare" in l for l in w["left"]))

    def test_stuck(self):
        same = [ev("planner", "read", brief="ls")] * 3
        self.assertTrue(D.stuck(same))
        self.assertFalse(D.stuck(same[:2] + [ev("planner", "read", brief="agenda")]))


USAGE = """  planner ls [REF] [--all]      the task tree
  planner add TITLE [options]   new task; prints its id
  planner edit REF [options]    change a task
  planner note REF TEXT         append a note
  planner done REF [--undo]     check a task off
  options: --parent P --notes N --due D
"""


class UsageTest(unittest.TestCase):
    def test_subcommands_and_synopsis(self):
        self.assertEqual(D.subcommands("planner", USAGE), ["ls", "add", "edit", "note", "done"])
        syn = D.synopsis("planner", USAGE, 2000)
        self.assertIn("planner add TITLE", syn)
        self.assertNotIn("options: --parent", syn)
        self.assertEqual(D.synopsis("planner", "one line", 700), "one line")

    def test_an_invented_subcommand(self):
        msg = D.check_usage("planner", ["create", "X"], USAGE)
        self.assertIn("not a subcommand", msg)
        self.assertIn("add", msg)

    def test_an_invented_option(self):
        msg = D.check_usage("planner", ["add", "X", "--subtasks", "a,b"], USAGE)
        self.assertIn("no option --subtasks", msg)
        self.assertIn("--parent", msg)
        self.assertIn("WITHOUT", msg)
        both = D.check_usage("planner", ["add", "X", "--type", "task", "--project", "P"], USAGE)
        self.assertIn("--type, --project", both)   # every invented option in one message

    def test_a_real_call_passes(self):
        self.assertIsNone(D.check_usage("planner", ["add", "X", "--parent", "abc", "--due=2027-01-01"], USAGE))
        self.assertIsNone(D.check_usage("planner", ["ls", "--all"], USAGE))
        self.assertIsNone(D.check_usage("sys-partition", ["/dev/x", "--table", "gpt"], "sys-partition [--dry-run] DISK --table gpt|dos"))
        self.assertIsNone(D.check_usage("ui-ocr", ["--window"], "ui-ocr (reads the screen)"))   # no options documented: no judgement
        self.assertIsNone(D.check_usage("planner", ["add", "X"], ""))   # no usage known: don't judge


if __name__ == "__main__":
    unittest.main()
