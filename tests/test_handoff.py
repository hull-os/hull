"""Tests for bin/handoff: how each surface takes a task, the brief, the runner's tasks, and a dry delivery end to end
with a fake usage/planner. Run: python3 -m unittest discover -s tests"""

import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["HULL_ACCOUNTS"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accounts.toml")   # invented accounts: alpha, beta
PATH = os.path.join(os.path.dirname(__file__), "..", "bin", "handoff")
loader = importlib.machinery.SourceFileLoader("handoff_cmd", PATH)
h = importlib.util.module_from_spec(importlib.util.spec_from_loader("handoff_cmd", loader))
loader.exec_module(h)

TASK = {"id": "1234abcd-0000-0000-0000-000000000000", "title": "Add a clock to the bar",
        "description": "**What:** a clock in ~/src/ui's bar app.", "assignee": "claude"}


def choice(surface, why="has room"):
    return {"surface": surface, "why": why}


class Inputs(unittest.TestCase):
    """A task's inputs are the outputs its linked predecessors recorded (`planner output`), and the brief carries them."""
    def test_only_planner_output_lines_are_inputs(self):
        pred = {"title": "Build the index", "description": "**What:** x\n\n2026-12-30 — Output: /srv/index.json\n\n"
                "2026-12-30 — Done: commit abc; Output: not this one (not a line of its own)\n2026-12-31 — Output: 42 rows"}
        task = {"id": TASK["id"], "title": TASK["title"], "predecessors": [{"id": "p1", "kind": "FS", "lagMin": 0}]}

        class Fake:
            def __init__(self, rc, out): self.returncode, self.stdout = rc, out
        seen = []

        def fake_run(*cmd, **kw):
            seen.append(cmd)
            return Fake(0, json.dumps(pred))
        orig = h.run
        h.run = fake_run
        try:
            got = h.inputs_of(task)
        finally:
            h.run = orig
        self.assertEqual(got, ["Build the index: /srv/index.json", "Build the index: 42 rows"])
        self.assertEqual(seen[0][:3], ("planner", "show", "p1"))

    def test_the_brief_and_the_chore_text_carry_the_inputs(self):
        t = {**TASK, "inputs": ["Build the index: /srv/index.json"]}
        r = h.route(t, choice("claude:cli:beta"), "code")
        self.assertIn("Inputs from the tasks linked before it: Build the index: /srv/index.json.", r["text"])
        self.assertNotIn("\n", r["text"])
        self.assertIn("Inputs from the tasks linked before this one:", h.chore_text(t))
        self.assertNotIn("Inputs", h.chore_text(TASK))

    def test_the_brief_asks_the_thread_to_record_its_output(self):
        r = h.route(TASK, choice("claude:cli:beta"), "code")
        self.assertIn(f"planner output {TASK['id'][:8]}", r["text"])


class Routes(unittest.TestCase):
    def test_a_task_pinned_to_a_local_model_runs_that_model(self):
        r = h.route({**TASK, "assignee": "local:qwen3:1.7b"}, choice("local"), "read")
        self.assertEqual((r["how"], r["backend"]), ("turn", "local:qwen3:1.7b"))

    def test_a_cli_account_gets_a_one_line_brief_in_its_thread(self):
        r = h.route(TASK, choice("claude:cli:beta"), "code")
        self.assertEqual((r["how"], r["account"]), ("thread", "beta"))
        self.assertNotIn("\n", r["text"])
        for bit in ("1234abcd", "Add a clock to the bar", "planner start 1234abcd", "planner show 1234abcd", "planner done"):
            self.assertIn(bit, r["text"])
        self.assertEqual(h.route(TASK, choice("claude:cli:alpha"), "code")["account"], "alpha")

    def test_a_desktop_account_is_marked_and_opened(self):
        r = h.route(TASK, choice("claude:desktop:Alpha"), "code")
        self.assertEqual(r["how"], "desktop")
        self.assertEqual(r["assignee"], "claude:desktop:alpha")
        self.assertIn("Claude-alpha", r["open"])

    def test_a_free_model_gets_a_job_in_the_repo_its_notes_name(self):
        r = h.route(TASK, choice("gemini:gemini-3.8-flash"), "chore")
        self.assertEqual((r["how"], r["backend"]), ("job", "gemini:gemini-3.8-flash"))
        self.assertEqual(r["repo"], os.path.expanduser("~/src/ui"))
        self.assertIn("a clock in", r["text"])
        self.assertEqual(h.route(TASK, choice("gemini:x"), "chore", repo="~/GitHub/site")["repo"],
                         os.path.expanduser("~/GitHub/site"))
        self.assertEqual(h.route({**TASK, "description": "Work in ~/src/handoff-sample. Then stop."}, choice("gemini:x"),
                                 "chore")["repo"], os.path.expanduser("~/src/handoff-sample"))
        none = h.route({**TASK, "description": ""}, choice("gemini:x"), "chore")
        self.assertEqual(none["how"], "none")

    def test_chat_is_a_turn_and_local_names_its_model(self):
        r = h.route(TASK, choice("local"), "chat")
        self.assertEqual(r["how"], "turn")
        self.assertTrue(r["backend"].startswith("local:"))


class Runner(unittest.TestCase):
    NOW = h.dt.datetime(2026, 12, 19, 20, 0, tzinfo=h.dt.timezone.utc)

    def test_a_task_for_one_model_starts_when_its_time_comes(self):
        past, future = {"earlyStart": "2026-12-19T19:00:00+00:00"}, {"earlyStart": "2026-12-19T23:55:00+00:00"}
        ts = [{"id": "a", "done": True},
              {"id": "b", "assignee": "opencode:gemini-3.8-flash", "status": "not started", "predecessors": [{"id": "a"}],
               "schedule": past},
              {"id": "c", "assignee": "opencode:gemini-3.8-flash", "status": "not started", "predecessors": [{"id": "x"}]},
              {"id": "x", "assignee": "claude", "status": "not started"},                  # any Claude: not the runner's
              {"id": "d", "assignee": "local:qwen3:8b", "status": "in progress"},
              {"id": "e", "assignee": "groq", "status": "not started"},                     # no length: ready now
              {"id": "f", "assignee": "owner"},
              {"id": "g", "assignee": "claude:cli:beta", "status": "not started", "schedule": past},
              {"id": "h", "assignee": "claude:desktop:alpha", "status": "not started", "schedule": future}]  # after a reset
        self.assertEqual([t["id"] for t in h.runnable(ts, self.NOW)], ["b", "e", "g"])


class NotesOnce(unittest.TestCase):
    def test_the_runner_says_a_thing_once(self):
        tmp = Path(tempfile.mkdtemp())
        saved = h.run
        said = []
        h.run = lambda *cmd, **kw: said.append(cmd)
        try:
            path = tmp / "runner.json"
            self.assertTrue(h.note_once("t1", "handoff: waits — x", path))
            self.assertFalse(h.note_once("t1", "handoff: waits — x", path))
            self.assertTrue(h.note_once("t1", "handoff: to y", path))
            self.assertTrue(h.note_once("t2", "handoff: waits — x", path))
            # a second delivery that reads like the first is still written (its output and check count from it)
            self.assertTrue(h.note_once("t1", "handoff: to y", path, force=True))
        finally:
            h.run = saved
        self.assertEqual(len(said), 4)


class EndToEnd(unittest.TestCase):
    """handoff against fake `usage` and `planner`: what it notes and records."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "calls"
        self.pick = self.tmp / "pick.json"
        self.asked = self.tmp / "asked"   # usage's arguments
        for name, body in (("usage", f'printf "%s\\n" "$*" >> {self.asked}; cat {self.pick}; jq -e .surface {self.pick} >/dev/null'),
                           ("planner", f'printf "%s\\n" "$*" >> {self.log}'),
                           ("message", f'printf "message %s\\n" "$*" >> {self.log}; echo "message:ab12 delivered: typed into thread:beta"')):
            f = self.tmp / name
            f.write_text(f"#!/usr/bin/env bash\n{body}\n")
            f.chmod(0o755)
        self.saved = (h.BIN, h.APPS, h.SPEND)
        h.BIN, h.APPS, h.SPEND = self.tmp, self.tmp / "none", self.tmp / "spend.jsonl"

    def tearDown(self):
        h.BIN, h.APPS, h.SPEND = self.saved

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_delivered_to_the_thread_noted_and_recorded(self):
        self.pick.write_text(json.dumps({"surface": "claude:cli:beta", "why": "has room", "kind_of_work": "code"}))
        code, res = h.hand(TASK, out=lambda *_: None)
        self.assertEqual(code, 0)
        calls = self.calls()
        self.assertTrue((calls[0].startswith("message send thread:beta Planner task 1234abcd")))
        self.assertIn(f"--task {TASK['id']}", calls[0])
        self.assertIn("--from handoff", calls[0])
        self.assertTrue(any(c.startswith(f"note {TASK['id']} handoff: to claude:cli:beta") for c in calls))
        rec = json.loads(h.SPEND.read_text())
        self.assertEqual((rec["kind"], rec["surface"], rec["outcome"], rec["ref"]),
                         ("handoff", "claude:cli:beta", "delivered", "thread:beta"))

    def test_a_refused_send_is_a_failed_handoff(self):
        (self.tmp / "message").write_text("#!/usr/bin/env bash\necho nope >&2; exit 1\n")
        self.pick.write_text(json.dumps({"surface": "claude:cli:beta", "why": "has room", "kind_of_work": "code"}))
        code, _ = h.hand(TASK, out=lambda *_: None)
        self.assertEqual(code, 1)

    def test_none_with_room_notes_when(self):
        self.pick.write_text(json.dumps({"surface": None, "why": "none has room", "then": "claude:cli:beta",
                                         "when": "2026-12-20T07:00:00+00:00", "kind_of_work": "code"}))
        code, _ = h.hand(TASK, out=lambda *_: None)
        self.assertEqual(code, 1)
        self.assertIn("handoff: waits — none has room; claude:cli:beta at", self.calls()[0])
        self.assertFalse(h.SPEND.exists())

    def test_dry_run_changes_nothing(self):
        self.pick.write_text(json.dumps({"surface": "claude:desktop:Beta", "why": "has room", "kind_of_work": "code"}))
        code, res = h.hand(TASK, dry=True, out=lambda *_: None)
        self.assertEqual((code, res["route"]["how"]), (0, "desktop"))
        self.assertEqual(self.calls(), [])

    def test_a_private_task_goes_only_to_the_local_model_marked_local(self):
        private = {**TASK, "private": True, "description": "the secret plan"}
        self.pick.write_text(json.dumps({"surface": "local", "why": "has room", "kind_of_work": "chat"}))
        code, res = h.hand(private, dry=True, out=lambda *_: None)
        self.assertEqual((code, res["route"]["how"], res["route"]["local"]), (0, "turn", True))
        self.assertEqual(res["route"]["text"], "(private)")                       # never in handoff's own output
        self.assertIn("--private", self.asked.read_text())                          # usage pick told
        # under a private project (privateFrom) too; and a cloud pick (it shouldn't happen) isn't delivered
        self.pick.write_text(json.dumps({"surface": "claude:cli:beta", "why": "has room", "kind_of_work": "code"}))
        code, res = h.hand({**TASK, "privateFrom": "9999"}, out=lambda *_: None)
        self.assertEqual((code, "route" in res), (1, False))
        self.assertFalse(any(c.startswith("message") for c in self.calls()))
        self.assertFalse(h.SPEND.exists())


if __name__ == "__main__":
    unittest.main()


class Checks(unittest.TestCase):
    """Done is checked: a dispatched task's done-when against its evidence, and what the verdict does."""

    def setUp(self):
        self.seen = []

        class Fake:
            returncode, stdout, stderr = 0, "", ""
        self.orig, self.state = h.run, h.STATE
        h.STATE = Path(tempfile.mkdtemp())   # the checks' locks
        # planner show (the check reads the task again) is not one of the changes the tests look at
        h.run = lambda *cmd, **kw: (cmd[:2] != ("planner", "show") and self.seen.append(cmd), Fake())[1]

    def tearDown(self):
        h.run, h.STATE = self.orig, self.state

    def test_two_checks_of_one_task_take_turns(self):
        import fcntl
        t = self.task("2026-12-31 — Output: 391", done=False)
        (h.STATE / "handoff" / "checks").mkdir(parents=True)
        with open(h.STATE / "handoff" / "checks" / f"{t['id']}.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            code, v = h.check(t, out=lambda *_: None, ask=lambda *a: self.fail("asked while another check runs"))
        self.assertEqual((code, v, self.seen), (3, None, []))

    def task(self, notes, done=True, **kw):
        return {"id": "abcd1234-0000-0000-0000-000000000000", "title": "Count the rows", "done": done,
                "description": notes, **kw}

    def test_the_done_when_paragraph_is_read_else_the_title(self):
        t = self.task("**Why:** x\n\n**What / done when:** the count is\nin the notes.\n\n**Notes:** y")
        self.assertEqual(h.done_when(t), "the count is in the notes.")
        self.assertEqual(h.done_when(self.task("no such line")), "Count the rows")

    def test_an_unreadable_verdict_is_not_met(self):
        self.assertTrue(h.verdict('ok {"met": true, "why": "391 is there", "missing": ""}')["met"])
        for text in ("", "yes", '{"met": "yes"}'):
            self.assertFalse(h.verdict(text)["met"])

    def test_a_commit_or_path_an_output_names_must_exist(self):
        t = self.task("2026-12-31 — Output: commit abc1234 on demo main (/srv/demo)\n2026-12-31 — Output: /tmp/nope.md")
        outs, seen, bad = h.evidence(t, exists=lambda p: False, git_has=lambda repo, sha: False)
        self.assertEqual(len(outs), 2)
        self.assertIn("commit abc1234 is not in /srv/demo", bad)
        self.assertIn("/tmp/nope.md does not exist", bad)

    def test_met_notes_it_and_marks_it_done(self):
        code, v = h.check(self.task("2026-12-31 — Output: 391", done=False), out=lambda *_: None,
                          ask=lambda *a: '{"met": true, "why": "391 is the product"}')
        self.assertEqual(code, 0)
        self.assertEqual(self.seen[0][:3], ("planner", "note", "abcd1234-0000-0000-0000-000000000000"))
        self.assertEqual(self.seen[0][3], "Checked: met — 391 is the product")
        self.assertEqual(self.seen[1][:2], ("planner", "done"))

    def test_not_met_reopens_it_then_the_second_time_it_waits_for_the_owner(self):
        no = lambda *a: '{"met": false, "why": "no number", "missing": "the product"}'
        h.check(self.task("2026-12-31 — Output: hm"), out=lambda *_: None, ask=no)
        verbs = [c[1:3] for c in self.seen]
        self.assertIn(("done", "abcd1234-0000-0000-0000-000000000000"), verbs)          # done --undo
        self.assertIn(("start", "abcd1234-0000-0000-0000-000000000000"), verbs)         # start --undo: sent again
        self.seen.clear()
        h.check(self.task("2026-12-31 — Checked: not met — the product\n2026-12-31 — Output: hm"), out=lambda *_: None, ask=no)
        self.assertIn("user check", [c[3] for c in self.seen if c[1] == "build"])

    def test_a_user_check_task_is_left_to_the_owner(self):
        code, v = h.check(self.task("x", build="user check"), out=lambda *_: None, ask=lambda *a: self.fail("asked"))
        self.assertEqual((code, v, self.seen), (1, None, []))

    def test_a_successor_waits_until_its_dispatched_predecessor_passed_its_check(self):
        handed = "2026-12-31 — handoff: to local — a turn\n2026-12-31 — Output: 391"
        pred = {"id": "p", "title": "A", "done": True, "description": handed}
        succ = {"id": "s", "title": "B", "done": False, "assignee": "local:qwen3:8b", "status": "not started",
                "predecessors": [{"id": "p"}]}
        self.assertEqual(h.runnable([pred, succ]), [])
        pred["description"] += "\n2026-12-31 — Checked: met — fine"
        self.assertEqual([t["id"] for t in h.runnable([pred, succ])], ["s"])
        # a hand-off from before checking began counts as done as it was
        old = {**pred, "description": "2026-12-20 — handoff: to local — a turn"}
        self.assertEqual([t["id"] for t in h.runnable([old, succ])], ["s"])
        # a new hand-off after a met check needs a new check
        pred["description"] += "\n2026-12-31 — handoff: to local — a turn"
        self.assertEqual(h.runnable([pred, succ]), [])

    def test_a_turn_with_an_output_but_no_check_is_found_for_the_runner(self):
        t = self.task("2026-12-31 — handoff: to local — a turn\n2026-12-31 — Output: blue", done=False)
        self.assertTrue(h.finished_unchecked(t))
        self.assertFalse(h.finished_unchecked(self.task("2026-12-31 — handoff: to local — a turn", done=False)))
        t["description"] += "\n2026-12-31 — Checked: not met — no commit"
        self.assertFalse(h.finished_unchecked(t))
        self.assertFalse(h.finished_unchecked(self.task("2026-12-20 — handoff: to local\n2026-12-20 — Output: x")))


class Failures(unittest.TestCase):
    """Failed or stalled tasks: retried somewhere else, then the owner; successors are told they're blocked."""
    NOW = h.dt.datetime(2026, 12, 31, 12, 0, tzinfo=h.dt.timezone.utc)

    def task(self, notes, **kw):
        return {"id": "feed0000-0000-0000-0000-000000000000", "title": "Sum the column", "done": False,
                "status": "in progress", "assignee": "local:qwen3:8b", "description": notes, **kw}

    def spend(self, at, ref, surface="local"):
        p = Path(tempfile.mkdtemp()) / "spend.jsonl"
        p.write_text(json.dumps({"at": at, "kind": "handoff", "task": "feed0000-0000-0000-0000-000000000000",
                                 "surface": surface, "ref": ref, "outcome": "delivered"}) + "\n")
        return p

    def test_attempts_are_read_from_its_hand_off_lines_since_checking_began(self):
        t = self.task("2026-12-20 — handoff: to local — old\n2026-12-31 — handoff: to local — a turn\n"
                      "2026-12-31 — handoff: failed for gemini:gemini-3.8-flash — the agent didn't take it")
        self.assertEqual([s for _, _, s in h.attempts(t)], ["local", "gemini:gemini-3.8-flash"])

    def test_a_turn_that_hasnt_moved_has_stalled(self):
        convs = Path(tempfile.mkdtemp())
        (convs / "c1.json").write_text(json.dumps({"updated": self.NOW.timestamp() - 25 * 60}))
        t = self.task("2026-12-31 — handoff: to local — a turn")
        spend = self.spend((self.NOW - h.dt.timedelta(minutes=40)).isoformat(), "conversation:c1")
        self.assertIn("hasn't moved for 25 min", h.stalled(t, self.NOW, convs, spend))
        (convs / "c1.json").write_text(json.dumps({"updated": self.NOW.timestamp() - 5 * 60}))
        self.assertIsNone(h.stalled(t, self.NOW, convs, spend))
        # an answer came back (its check will judge it): not stalled
        t["description"] += "\n2026-12-31 — Output: 12"
        (convs / "c1.json").write_text(json.dumps({"updated": self.NOW.timestamp() - 60 * 60}))
        self.assertIsNone(h.stalled(t, self.NOW, convs, spend))

    def test_a_claude_thread_stalls_after_hours_not_minutes(self):
        t = self.task("2026-12-31 — handoff: to claude:cli:alpha — sent", assignee="claude:cli:alpha")
        spend = self.spend((self.NOW - h.dt.timedelta(hours=2)).isoformat(), "thread:alpha", "claude:cli:alpha")
        self.assertIsNone(h.stalled(t, self.NOW, spend=spend))
        spend = self.spend((self.NOW - h.dt.timedelta(hours=7)).isoformat(), "thread:alpha", "claude:cli:alpha")
        self.assertIn("no result from claude:cli:alpha after 7 h", h.stalled(t, self.NOW, spend=spend))

    def test_a_successor_says_which_task_blocks_it(self):
        pred = self.task("x", build={"status": "user check", "detail": "stalled (no answer) after 3 attempts"})
        succ = {"id": "s", "title": "B", "done": False, "predecessors": [{"id": pred["id"]}]}
        self.assertEqual(h.blocked_by(succ, {pred["id"]: pred}),
                         [("Sum the column", "feed0000", "stalled (no answer) after 3 attempts")])
        pred["build"] = None
        pred["status"] = "in progress"
        self.assertEqual(h.blocked_by(succ, {pred["id"]: pred}), [])

    def test_a_retry_avoids_where_it_was_tried(self):
        seen = []

        class Fake:
            returncode, stderr = 1, ""
            stdout = json.dumps({"surface": None, "why": "none has room", "considered": []})
        orig = h.run
        h.run = lambda *cmd, **kw: (seen.append(cmd), Fake())[1]
        try:
            h.hand(self.task("x"), to="any", kind="read", dry=True, out=lambda *_: None, avoid=["local"])
        finally:
            h.run = orig
        pick = next(c for c in seen if c[:2] == ("usage", "pick"))
        self.assertNotIn("--unattended", pick)   # by hand: the owner is there
        seen.clear()
        h.run = lambda *cmd, **kw: (seen.append(cmd), Fake())[1]
        try:
            h.hand(self.task("x"), to="claude:desktop:alpha", kind="code", dry=True, out=lambda *_: None, unattended=True)
        finally:
            h.run = orig
        self.assertIn("--unattended", next(c for c in seen if c[:2] == ("usage", "pick")))
        self.assertIn("--avoid", pick)
        self.assertEqual(pick[pick.index("--avoid") + 1], "local")


class RunLock(unittest.TestCase):
    def test_a_second_pass_stops_while_one_runs(self):
        import fcntl, io, contextlib
        saved, h.STATE = h.STATE, Path(tempfile.mkdtemp())
        try:
            (h.STATE / "handoff").mkdir()
            with open(h.STATE / "handoff" / "run.lock", "w") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(h.main(["run"]), 0)
            self.assertIn("another pass is running", buf.getvalue())
        finally:
            h.STATE = saved
