"""Tasks cards: a planner read (ls / next / show) comes back to the window as the planner's tasks, a tree to check off.
Run: python3 -m unittest test_agent_tasks (in nixos/pkgs/agent)."""
import asyncio
import unittest
from unittest import mock

import agent
import agent_tasks
import test_agent

ID = {k: k * 4 + "-0000-4000-8000-000000000000" for k in ("aa", "bb", "cc", "dd", "ee")}  # 36 characters, like the API's


def task(k, title, parent=None, **kw):
    return {"id": ID[k], "title": title, "isTask": True, "done": False, "status": "not started", "priority": 0,
            "due": None, "assignee": None, "parentId": ID[parent] if parent else None, "build": None, **kw}


ITEMS = [
    task("aa", "System", status="user check"),
    task("bb", "UI library", parent="aa", priority=0.25, assignee="claude"),
    task("cc", "Task primitive", parent="bb", status="user check",
         build={"status": "user check", "detail": "generation 380"}, due="2026-12-20"),
    task("dd", "Hidden in between", parent="aa"),
    task("ee", "Under the hidden one", parent="dd", done=True, status="done", assignee="owner"),
]

LS = f"""{ID['aa'][:8]}  [1/2] System   · 1 to check
    {ID['bb'][:8]}  [0/1] UI library   · for claude · low
        {ID['cc'][:8]}  [ ] Task primitive   · user check (generation 380)
"""


class Parts(unittest.TestCase):
    def test_which_planner_commands_are_actions(self):
        self.assertEqual(agent_tasks.action("planner", ["ls"]), "ls")
        self.assertEqual(agent_tasks.action("planner", ["add", "x"]), "add")
        self.assertEqual(agent_tasks.action("planner", ["done", "aaaaaaaa"]), "done")
        self.assertIsNone(agent_tasks.action("planner", ["ls", "--json"]))
        self.assertIsNone(agent_tasks.action("planner", ["log"]))
        self.assertIsNone(agent_tasks.action("planner", []))
        self.assertIsNone(agent_tasks.action("sys-disks", ["ls"]))
        self.assertEqual(agent_tasks.labels("done", ["done", "x", "--undo"])[1], "Reopened")

    def test_event_commands_say_what_was_set(self):
        self.assertEqual(agent_tasks.action("planner", ["event", "add", "Dentist", "--at", "fri 10:00"]), "event add")
        self.assertIsNone(agent_tasks.action("planner", ["event"]))
        self.assertIsNone(agent_tasks.action("planner", ["event", "add", "--help"]))
        self.assertEqual(agent_tasks.action("planner", ["agenda", "week"]), "agenda")   # its card: the agenda
        out = "d3cf444d-7ea1-4f8f-a8c3-8802fcd71b70\nd3cf444d  Dentist   · Fri Dec 25 10:00–10:45 · @ Main St\n"
        c = agent_tasks.action_card("event add", ["event", "add", "Dentist"], True, out, ITEMS, "a", "t")
        self.assertEqual((c["label"], c["doneLabel"]), ("Adding an event", "Added an event: Dentist · Fri Dec 25 10:00–10:45 · @ Main St"))
        self.assertNotIn("card", c)
        r = agent_tasks.action_card("event rm", ["event", "rm", "d3cf"], True, "removed: Dentist\n", ITEMS, "a", "t")
        self.assertEqual(r["doneLabel"], "Removed the event: Dentist")

    def test_the_task_a_write_touched(self):
        self.assertEqual(agent_tasks.touched("add", ["add", "New"], ID["cc"] + "\n", ITEMS), [ITEMS[2]])
        self.assertEqual(agent_tasks.touched("done", ["done", ID["bb"][:8]], "done: UI library", ITEMS), [ITEMS[1]])
        self.assertEqual(agent_tasks.touched("note", ["note", "task primitive", "hi"], "noted: Task primitive", ITEMS), [ITEMS[2]])
        self.assertEqual(agent_tasks.touched("link", ["link", ID["aa"][:8], ID["dd"][:8]], "", ITEMS), [ITEMS[0], ITEMS[3]])
        self.assertEqual(agent_tasks.touched("edit", ["edit", "nope"], f"{ID['cc'][:8]}  [ ] Task primitive", ITEMS), [ITEMS[2]])
        self.assertEqual(agent_tasks.touched("rm", ["rm", ID["aa"][:8]], "removed: System", ITEMS), [])

    def test_the_action_card(self):
        c = agent_tasks.action_card("add", ["add", "Task primitive"], True, ID["cc"] + "\n", ITEMS, "a1", "t1")
        self.assertEqual((c["kind"], c["state"], c["label"], c["doneLabel"]), ("action", "done", "Creating a task", "Created a task"))
        self.assertEqual(c["card"]["tasks"][0]["id"], ID["cc"])
        r = agent_tasks.action_card("rm", ["rm", "x"], True, "removed: System", ITEMS, "a2", "t2")
        self.assertEqual(r["doneLabel"], "Removed the task: System")
        self.assertNotIn("card", r)
        f = agent_tasks.action_card("done", ["done", "x"], False, "planner: no task 'x'", None, "a3", "t3")
        self.assertEqual((f["state"], f["failedLabel"]), ("failed", "Couldn't check off the task"))
        ls = agent_tasks.action_card("next", ["next"], True, LS, ITEMS, "a4", "t4")
        self.assertNotIn("title", ls["card"])  # the action's own line says "Next up"

    def test_ids_come_from_the_lines_in_order_each_once(self):
        out = LS + f"waits on: 1 task\n  {ID['cc'][:8]}  [ ] Task primitive\nid: {ID['dd']}\n"
        self.assertEqual(agent_tasks.ids_in(out), [ID["aa"][:8], ID["bb"][:8], ID["cc"][:8]])

    def test_the_tree_follows_the_planner_with_only_the_named_tasks(self):
        [root] = agent_tasks.tree([ID["aa"][:8], ID["bb"][:8], ID["cc"][:8], ID["ee"][:8]], ITEMS)
        self.assertEqual(root["title"], "System")
        # ee's parent (dd) wasn't named: it goes under the nearest one that was
        self.assertEqual([c["title"] for c in root["children"]], ["UI library", "Under the hidden one"])
        [leaf] = root["children"][0]["children"]
        self.assertEqual(leaf, {"id": ID["cc"], "title": "Task primitive", "done": False, "status": "user check",
                                "statusDetail": "generation 380", "due": "2026-12-20"})
        self.assertEqual(root["children"][0]["priority"], 0.25)
        self.assertEqual(root["children"][0]["assignee"], "claude")
        self.assertNotIn("assignee", root["children"][1])  # the owner's own: no "who"
        self.assertTrue(root["children"][1]["done"])

    def test_tasks_with_no_parent_named_are_roots_and_unknown_ids_are_skipped(self):
        roots = agent_tasks.tree([ID["cc"][:8], "ffffffff", ID["dd"][:8]], ITEMS)
        self.assertEqual([t["title"] for t in roots], ["Task primitive", "Hidden in between"])

    def test_the_card(self):
        c = agent_tasks.card("ls", LS, ITEMS, "k1")
        self.assertEqual((c["kind"], c["id"], c["app"]), ("tasks", "k1", "planner"))
        self.assertNotIn("title", c)  # one root: its own title says what it is
        self.assertEqual(agent_tasks.card("next", LS, ITEMS, "k2")["title"], "Next up")
        self.assertIsNone(agent_tasks.card("ls", "no tasks", ITEMS, "k3"))

    def test_a_status_the_window_doesnt_know_is_left_out(self):
        [t] = agent_tasks.tree([ID["aa"][:8]], [task("aa", "x", status="someday")])
        self.assertNotIn("status", t)


class Planner(test_agent.FakeGate):
    async def __call__(self, req):
        if req["op"] == "catalogue":
            return {"status": "ok", "tools": test_agent.with_cards(test_agent.CATALOGUE + [
                {"id": "planner", "kind": "command", "tier": "read", "summary": "the plan", "callable": True}])}
        if req.get("tool") == "planner" and req["op"] in ("check", "call"):
            self.seen.append(req)
            out = LS if req["args"][:1] == ["ls"] else "done: Task primitive"
            return {"status": "ok", "tier": "read", "output": out, "exit": 0}
        return await super().__call__(req)


class InATurn(test_agent.Base):
    def setUp(self):
        super().setUp()
        self.gate = Planner()

    def test_planner_ls_is_one_action_card_that_holds_the_tasks(self):
        a = self.agent(("Looking.", [test_agent.run("run_tool", "planner", "ls")]), ("One task waits for you.", []))
        with mock.patch.object(agent_tasks, "fetch", return_value=ITEMS):
            conv = asyncio.run(a.send("what's on my plan?", self.emit))
        self.assertEqual([c["kind"] for c in conv["shown"][-1]["cards"]], ["action"])
        states = [c["state"] for c in self.cards("action")]
        self.assertEqual(states, ["running", "done"])   # sent running first, then the same card done
        ac = self.cards("action")[-1]
        self.assertEqual((ac["tool"], ac["args"], ac["doneLabel"]), ("planner", ["ls"], "Your plan"))
        self.assertEqual(ac["card"]["tasks"][0]["children"][0]["children"][0]["id"], ID["cc"])
        self.assertIn("[ ] Task primitive", agent.card_line(ac))
        heard = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("Don't list or repeat it", heard)

    def test_no_tasks_when_the_planner_cant_be_reached(self):
        a = self.agent(("Looking.", [test_agent.run("run_tool", "planner", "ls")]), ("Here.", []))
        with mock.patch.object(agent_tasks, "fetch", side_effect=OSError("refused")):
            conv = asyncio.run(a.send("what's on my plan?", self.emit))
        ac = self.cards("action")[-1]
        self.assertEqual(ac["state"], "done")
        self.assertNotIn("card", ac)
        heard = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertNotIn("SHOWN", heard)

    def test_the_prompt_tells_the_model_about_the_card(self):
        self.assertIn("tasks card", agent.system_prompt(test_agent.CATALOGUE))


EV = {"id": "d3cf444d-7ea1-4f8f-a8c3-8802fcd71b70", "title": "Dentist", "isTask": False, "allDay": False,
      "start": "2026-12-25T10:00", "end": "2026-12-25T10:45", "location": "Main St", "repeat": None, "reminders": [60]}
OCC = [
    {"id": "e1", "title": "Dentist", "allDay": False, "start": "2026-12-25T10:00:00-08:00", "end": "2026-12-25T10:45:00-08:00",
     "location": "Main St", "meta": {"seriesId": EV["id"], "kind": "event", "isTask": False}},
    {"id": "e2", "title": "meds", "allDay": True, "start": "2026-12-21T00:00:00", "end": "2026-12-22T00:00:00",
     "meta": {"seriesId": "m", "kind": "event", "isTask": False}},
    {"id": "e3", "title": "Task primitive", "allDay": True, "start": "2026-12-20T00:00:00", "end": "2026-12-20T00:00:00",
     "meta": {"seriesId": ID["cc"], "kind": "due", "isTask": True}},
    {"id": "e4", "title": "UI library", "allDay": False, "start": "2026-12-20T09:00:00-08:00", "end": "2026-12-20T17:00:00-08:00",
     "meta": {"seriesId": ID["bb"], "kind": "event", "isTask": True, "done": False}},
]
SERIES = ITEMS + [EV, {"id": "m", "title": "meds", "isTask": False, "repeat": {"freq": "weekly", "interval": 3, "byDay": ["MO"]}}]


class Calendar(unittest.TestCase):
    def test_the_agenda_range_reads_like_the_planner(self):
        import datetime as dt
        sat = dt.date(2026, 12, 19)
        self.assertEqual(agent_tasks.agenda_range(["agenda"], sat), (sat, 1))
        self.assertEqual(agent_tasks.agenda_range(["agenda", "week"], sat), (sat, 7))
        self.assertEqual(agent_tasks.agenda_range(["agenda", "mon"], sat), (dt.date(2026, 12, 21), 1))
        self.assertEqual(agent_tasks.agenda_range(["agenda", "2027-03-15", "--days", "3"], sat), (dt.date(2027, 3, 15), 3))

    def test_the_agenda_card(self):
        with mock.patch.object(agent_tasks, "calendar", return_value=(OCC, SERIES)):
            c = agent_tasks.agenda_card(["agenda", "week"], "a1")
            with_tasks = agent_tasks.agenda_card(["agenda", "week", "--tasks"], "a2")
        self.assertEqual((c["kind"], c["days"]), ("agenda", 7))
        self.assertEqual([e["title"] for e in c["entries"]], ["Dentist", "meds", "Task primitive"])   # scheduled tasks: only with --tasks
        self.assertEqual(c["entries"][1], {"id": "m", "title": "meds", "allDay": True, "start": "2026-12-21", "repeat": "every 3 weeks on mo"})
        self.assertEqual(c["entries"][2]["kind"], "due")
        self.assertEqual(len(with_tasks["entries"]), 4)

    def test_the_event_card_after_add(self):
        out = EV["id"] + "\nd3cf444d  Dentist   · Fri Dec 25 10:00–10:45 · @ Main St\n"
        with mock.patch.object(agent_tasks, "calendar", return_value=([], SERIES)):
            c = agent_tasks.event_card(out, "e1")
        self.assertEqual(c["events"], [{"id": EV["id"], "title": "Dentist", "start": "2026-12-25T10:00", "allDay": False,
                                        "end": "2026-12-25T10:45", "location": "Main St", "reminders": [60]}])
        self.assertIsNone(agent_tasks.event_card("removed: Dentist", "e2"))
