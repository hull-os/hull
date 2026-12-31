"""Build cards: a sysbuild job the agent queued, followed live into the window's card.
Run: python3 -m unittest test_agent_build (in nixos/pkgs/agent)."""
import asyncio
import unittest
from unittest import mock

import agent
import agent_build
import agent_tasks
import test_agent

REAL_SLEEP = asyncio.sleep
FAST = {"side_effect": lambda _s: REAL_SLEEP(0)}   # the follower's one-second waits, at once
T0 = 1797724117.9


def job(state, steps, **kw):
    return {"id": "ac53f151", "kind": "build", "state": state, "created": T0, "started": T0,
            "requests": [{"kind": "build", "tasks": [{"id": "aaaaaaaa-0000-4000-8000-000000000000"}]}],
            "steps": [{"step": s, "at": T0 + i} for i, s in enumerate(steps)], "step": steps[-1] if steps else None,
            "detail": None, "progress": None, "result": None, **kw}


DONE = job("done", ["checking", "building", "switching", "restarting", "verifying"], finished=T0 + 34,
           generation_before=390, generation_after=391, result="switched to generation 391 (~/system d5ea861); restarted: agent.service restarted",
           restarts={"done": ["agent.service restarted"], "problems": [], "needs": None,
                     "apps": [{"name": "Planner", "comm": ".personal-calen"}]})
FAILED = job("failed", ["checking", "building", "switching", "restarting", "verifying", "rolling back"], finished=T0 + 72,
             generation_before=383, generation_after=383, rolled_back=True, result="rolled back to generation 383: system map: 1 problem")


class Parts(unittest.TestCase):
    def test_which_sysbuild_calls_are_followed(self):
        self.assertEqual(agent_build.follows("sysbuild", ["request", "--task", "x", "--wait"]), "request")
        self.assertEqual(agent_build.follows("sysbuild", ["upgrade"]), "upgrade")
        self.assertIsNone(agent_build.follows("sysbuild", ["cleanup", "--dry-run"]))
        self.assertIsNone(agent_build.follows("sysbuild", ["bump", "ui", "--pin-only"]))
        self.assertIsNone(agent_build.follows("sysbuild", ["status"]))
        self.assertIsNone(agent_build.follows("planner", ["request"]))
        self.assertEqual(agent_build.without_wait(["request", "--wait", "--task", "x"]), ["request", "--task", "x"])
        self.assertEqual(agent_build.job_id("job ea722c2c queued, position 1\n"), "ea722c2c")

    def test_a_running_build_has_its_steps_and_bar(self):
        c = agent_build.card(job("running", ["checking", "building"], detail="12/17 built", progress=12 / 17), "build-1", "request")
        self.assertEqual([(s["id"], s["status"]) for s in c["steps"]],
                         [("checking", "done"), ("building", "running"), ("switching", "pending"), ("restarting", "pending"), ("verifying", "pending")])
        self.assertEqual((c["label"], c["detail"]), ("Building the system", "12/17 built"))
        self.assertAlmostEqual(c["progress"], 12 / 17)

    def test_a_finished_build_says_what_came_of_it(self):
        c = agent_build.card(DONE, "build-1", "request", tasks=[{"id": "t", "title": "T"}])
        self.assertEqual((c["state"], c["doneLabel"], c["before"], c["generation"]), ("done", "Switched to generation 391", 390, 391))
        self.assertEqual((c["restarted"], c["apps"], c["canRollBack"]), (["agent service"], ["Planner"], True))
        self.assertTrue(all(s["status"] == "done" for s in c["steps"]))
        self.assertIn("Planner still run", agent_build.line(c))

    def test_a_failed_build_marks_the_failed_step_and_the_rollback(self):
        c = agent_build.card(FAILED, "build-1", "request")
        self.assertEqual(c["doneLabel"], "Build failed: rolled back to generation 383")
        self.assertEqual([s["status"] for s in c["steps"]][-2:], ["failed", "done"])
        self.assertFalse(c["canRollBack"])

    def test_nothing_changed(self):
        c = agent_build.card(job("done", ["checking", "building"], generation_before=380, generation_after=380,
                                 result="nothing changed (~/system 768ac92)"), "b", "request")
        self.assertEqual(c["doneLabel"], "Nothing changed: the system was already this")
        self.assertFalse(c["canRollBack"])


class Gate(test_agent.FakeGate):
    async def __call__(self, req):
        if req["op"] == "catalogue":
            return {"status": "ok", "tools": test_agent.with_cards(test_agent.CATALOGUE + [
                {"id": "sysbuild", "kind": "command", "tier": "do", "summary": "builds", "callable": True}])}
        if req.get("tool") == "sysbuild" and req["op"] in ("check", "call"):
            self.seen.append(req)
            out = ("job ac53f151 queued, position 1\n" if req["args"][0] in ("request", "rollback", "upgrade")
                   else "403  2026-12-19 17:01  NixOS 26.11.937  (current)\n" if req["args"][0] == "generations" else "restarted Planner")
            return {"status": "ok", "tier": "do", "output": out, "exit": 0, "id": "audit-1"}
        return await super().__call__(req)


class InATurn(test_agent.Base):
    def setUp(self):
        super().setUp()
        self.gate = Gate()

    def test_a_build_is_followed_into_one_card(self):
        a = self.agent(("Building.", [test_agent.run("run_tool", "sysbuild", "request --wait")]), ("Done.", []))
        states = iter([job("queued", []), job("running", ["checking"]), job("running", ["checking", "building"], detail="3/9 built", progress=1 / 3), DONE])
        with mock.patch.object(agent_build, "fetch", side_effect=lambda _id: next(states)), \
             mock.patch.object(agent_tasks, "fetch", return_value=[{"id": "aaaaaaaa-0000-4000-8000-000000000000", "title": "The task", "done": False}]), \
             mock.patch.object(agent.asyncio, "sleep", **FAST):
            conv = asyncio.run(a.send("build it", self.emit))
        call = [r for r in self.gate.seen if r["op"] == "call"][0]
        self.assertNotIn("--wait", call["args"])
        builds = self.cards("build")
        self.assertEqual([b["state"] for b in builds], ["queued", "running", "running", "done"])
        self.assertEqual(len({b["id"] for b in builds}), 1)
        self.assertEqual([c["kind"] for c in conv["shown"][-1]["cards"]], ["build"])   # no result card beside it
        final = conv["shown"][-1]["cards"][0]
        self.assertEqual(final["tasks"][0]["title"], "The task")
        heard = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("SHOWN", heard)
        self.assertIn("Switched to generation 391", heard)

    def test_the_window_refreshes_a_card_and_its_buttons_answer(self):
        a = self.agent(("Done.", []))
        # a saved conversation with a running card, as after the agent restarted mid-build
        conv = {"id": "c1", "shown": [{"role": "assistant", "text": "", "cards": [
            agent_build.card(job("running", ["checking"]), "build-x", "request")]}], "llm": []}
        a.save(conv)
        with mock.patch.object(agent_build, "fetch", return_value=DONE), mock.patch.object(agent_tasks, "fetch", return_value=[]):
            r = asyncio.run(a.build_refresh("c1", "build-x"))
        self.assertEqual((r["status"], r["card"]["state"]), ("ok", "done"))
        self.assertEqual(a.load("c1")["shown"][0]["cards"][0]["generation"], 391)
        r = asyncio.run(a.build_answer("c1", "build-x", "restart-apps"))
        self.assertTrue(r["card"]["appsRestarted"])
        with mock.patch.object(agent_build, "fetch", return_value=job("queued", [], kind="rollback")):
            r = asyncio.run(a.build_answer("c1", "build-x", "rollback"))
        self.assertEqual(r["added"]["label"], "Rolling back")
        rb = [q for q in self.gate.seen if q["args"][0] == "rollback"][0]
        self.assertEqual((rb["args"], rb["by"]), (["rollback", "390"], "owner:agent window"))
        self.assertEqual(len(a.load("c1")["shown"][0]["cards"]), 2)
        self.assertEqual(asyncio.run(a.build_answer("c1", "build-x", "rollback"))["status"], "refused")   # once


GENS = [{"number": 403, "date": "2026-12-19 17:01", "version": "26.11.937.dd3c", "current": True, "booted": False,
         "tasks": [{"id": "3d469086-x", "title": "Sources card"}], "manifest": {}},
        {"number": 402, "date": "2026-12-19 16:59", "version": "26.11.937.dd3c", "current": False, "tasks": []}]


class Listings(test_agent.Base):
    def setUp(self):
        super().setUp()
        self.gate = Gate()

    def test_which_calls(self):
        self.assertEqual(agent_build.listing("system-updates", []), "updates")
        self.assertEqual(agent_build.listing("sysbuild", ["generations"]), "generations")
        self.assertIsNone(agent_build.listing("sysbuild", ["generations", "--help"]))
        self.assertIsNone(agent_build.listing("sysbuild", ["diff", "402"]))

    def test_the_updates_card_from_the_cache(self):
        import json, tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"checked_at": "2026-12-20T01:01:33+00:00", "entries": [
                {"group": "OS", "name": "NixOS 26.11 channel", "installed": "26.11.937", "available": "26.11.3048", "kind": "release", "how_to_update": "x"},
                {"group": "Libraries", "name": "Planner: @chris/ui", "installed": "a", "available": "b", "kind": "commits", "note": "2 behind"}]}, f)
        c = agent_build.updates_card("build-u", f.name)
        self.assertEqual((c["upgrade"], len(c["entries"])), ("offered", 2))
        self.assertNotIn("how_to_update", c["entries"][0])
        said = agent_build.updates_summary(c)
        self.assertIn("NixOS 26.11 channel: 26.11.937 → 26.11.3048", said)
        self.assertIn("1 app(s) run an older UI library: Planner", said)
        self.assertEqual(agent_build.updates_summary({"entries": []}), "Everything is up to date.")

    def test_generations_then_roll_back_from_the_card(self):
        a = self.agent(("Here.", [test_agent.run("run_tool", "sysbuild", "generations")]), ("You're on 403.", []))
        with mock.patch.object(agent_build, "generations", return_value=GENS):
            conv = asyncio.run(a.send("what versions do I have", self.emit))
        c = conv["shown"][-1]["cards"][0]
        self.assertEqual((c["kind"], [g["number"] for g in c["generations"]], c["canRollBack"]), ("generations", [403, 402], True))
        self.assertTrue(c["id"].startswith("build-"))   # the window sends its answers to build_answer
        self.assertIn("SHOWN", [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"])
        self.assertEqual(asyncio.run(a.build_answer(conv["id"], c["id"], "rollback:403"))["status"], "refused")   # current
        with mock.patch.object(agent_build, "fetch", return_value=job("queued", [], kind="rollback")):
            r = asyncio.run(a.build_answer(conv["id"], c["id"], "rollback:402"))
        self.assertEqual((r["status"], r["card"]["rollingBackTo"], r["added"]["kind"]), ("ok", 402, "build"))
        self.assertEqual([q["args"] for q in self.gate.seen if q["op"] == "call"][-1], ["rollback", "402"])
        self.assertEqual(asyncio.run(a.build_answer(conv["id"], c["id"], "rollback:402"))["status"], "refused")   # once

    def test_upgrade_from_the_card(self):
        a = self.agent(("Done.", []))
        conv = {"id": "c2", "shown": [{"role": "assistant", "text": "", "cards": [
            {"kind": "updates", "id": "build-u", "upgrade": "offered", "entries": []}]}], "llm": []}
        a.save(conv)
        with mock.patch.object(agent_build, "fetch", return_value=job("queued", [], kind="upgrade")):
            r = asyncio.run(a.build_answer("c2", "build-u", "upgrade"))
        self.assertEqual((r["card"]["upgrade"], r["added"]["label"]), ("started", "Upgrading NixOS"))
        self.assertEqual(asyncio.run(a.build_answer("c2", "build-u", "upgrade"))["status"], "refused")


class Messages(test_agent.Base):
    """The messages card: the waiting messages, each with Cancel that goes through agentd."""

    ROWS = [{"id": "9aff740a", "text": "later", "from": "claude", "to": "thread:alpha", "state": "queued", "at": "2026-12-23T14:20:02Z", "note": "mid-turn"},
            {"id": "11112222", "text": "done one", "from": "owner", "to": "task:1234abcd", "state": "delivered", "how": "read by session:abcd"}]

    def conversation(self, a):
        import agent_desk
        card = {"kind": "messages", "id": "build-m1", "messages": [dict(r) for r in self.ROWS]}
        a.save({"id": "m1", "shown": [{"role": "assistant", "text": "", "cards": [card]}], "llm": []})
        return card

    def test_only_message_ls_is_a_card(self):
        import agent_desk
        self.assertTrue(agent_desk.messages_sub("message", ["ls"]))
        self.assertFalse(agent_desk.messages_sub("message", ["send", "thread:alpha", "hi"]))
        self.assertFalse(agent_desk.messages_sub("message", ["ls", "--help"]))
        self.assertFalse(agent_desk.messages_sub("sessions", ["ls"]))

    def test_the_card_carries_the_rows(self):
        import agent_desk, json
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps([dict(r, seq=1, route="x") for r in self.ROWS]))):
            c = agent_desk.messages_card("build-m", ["ls"][1:])
        self.assertEqual([m["id"] for m in c["messages"]], ["9aff740a", "11112222"])
        self.assertNotIn("seq", c["messages"][0])
        self.assertEqual(c["messages"][0]["note"], "mid-turn")
        self.assertIn("message:9aff740a queued claude → thread:alpha: later", agent_desk.messages_line(c))
        self.assertEqual(agent_desk.messages_line({"messages": []}), "- nothing is waiting")

    def test_message_ls_in_a_turn_is_a_messages_card_the_window_answers(self):
        import agent_desk, json
        a = self.agent(("Two are waiting.", [test_agent.run("run_tool", "message", "ls")]), ("Two are waiting.", []))
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.ROWS))):
            conv = asyncio.run(a.send("what messages are waiting", self.emit))
        c = conv["shown"][-1]["cards"][0]
        self.assertEqual((c["kind"], len(c["messages"])), ("messages", 2))
        self.assertTrue(c["id"].startswith("build-"))   # the window sends its answers to build_answer
        self.assertIn("SHOWN", [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"])

    def test_cancel_asks_agentd_then_the_row_says_cancelled(self):
        a = self.agent(("Done.", []))
        self.conversation(a)
        seen = []

        async def gate(req):
            seen.append(req)
            return {"status": "ok", "output": "message:9aff740a cancelled"}
        a.gate = gate
        r = asyncio.run(a.build_answer("m1", "build-m1", "cancel:9aff740a"))
        self.assertEqual((r["status"], r["answer"]), ("ok", "Message cancelled"))
        self.assertEqual((seen[0]["tool"], seen[0]["args"], seen[0]["by"]), ("message", ["cancel", "9aff740a"], "owner:agent window"))
        self.assertEqual([m["state"] for m in r["card"]["messages"]], ["cancelled", "delivered"])
        self.assertEqual(asyncio.run(a.build_answer("m1", "build-m1", "cancel:9aff740a"))["status"], "refused")   # once

    def test_a_sessions_card_cancels_too_and_its_row_loses_the_message(self):
        a = self.agent(("Done.", []))
        card = {"kind": "sessions", "id": "build-s1", "sessions": [
            {"id": "aaaa1111-thread", "waiting": 2, "messageIds": ["9aff740a", "55556666"]}, {"id": "bbbb2222"}],
            "messages": [dict(self.ROWS[0]), dict(self.ROWS[0], id="55556666")]}
        a.save({"id": "s1", "shown": [{"role": "assistant", "text": "", "cards": [card]}], "llm": []})

        async def gate(req):
            return {"status": "ok"}
        a.gate = gate
        r = asyncio.run(a.build_answer("s1", "build-s1", "cancel:9aff740a"))
        self.assertEqual(r["status"], "ok")
        row = r["card"]["sessions"][0]
        self.assertEqual((row["waiting"], row["messageIds"]), (1, ["55556666"]))
        self.assertEqual([m["state"] for m in r["card"]["messages"]], ["cancelled", "queued"])

    def test_a_delivered_or_unknown_message_is_not_cancelled(self):
        a = self.agent(("Done.", []))
        self.conversation(a)
        called = []

        async def gate(req):
            called.append(req)
            return {"status": "ok"}
        a.gate = gate
        for v in ("cancel:11112222", "cancel:deadbeef", "delete:9aff740a", "9aff740a"):
            self.assertEqual(asyncio.run(a.build_answer("m1", "build-m1", v))["status"], "refused", v)
        self.assertEqual(called, [])

    def test_a_refused_ok_leaves_the_card_alone(self):
        a = self.agent(("Done.", []))
        self.conversation(a)

        async def gate(req):
            return {"status": "denied", "reason": "the owner said no"}
        a.gate = gate
        r = asyncio.run(a.build_answer("m1", "build-m1", "cancel:9aff740a"))
        self.assertEqual((r["status"], r["reason"]), ("refused", "the owner said no"))
        self.assertEqual(a.load("m1")["shown"][0]["cards"][0]["messages"][0]["state"], "queued")


class Videos(test_agent.Base):
    """The videos card: Studio's projects, a video ref each; the model is told their refs so its reply can name one."""

    ROWS = [{"id": "dream-thief-short", "title": "Dream Thief — Short", "aspect": "9:16", "song": "Dream Thief", "clips": 45, "notes": 1, "updated": "2026-12-23T02:08:02+00:00"},
            {"id": "estrella-negra", "title": "Estrella Negra", "aspect": "16:9", "song": "Estrella Negra", "clips": 18, "render": {"status": "done"}}]

    def test_only_studio_ls_is_a_card(self):
        import agent_desk
        self.assertTrue(agent_desk.videos_sub("studio", ["ls"]))
        self.assertFalse(agent_desk.videos_sub("studio", ["show", "estrella-negra"]))
        self.assertFalse(agent_desk.videos_sub("studio", ["ls", "--help"]))
        self.assertFalse(agent_desk.videos_sub("sessions", ["ls"]))

    def test_the_card_carries_the_rows_and_the_model_their_refs(self):
        import agent_desk, json
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.ROWS))):
            c = agent_desk.videos_card("v1")
        self.assertEqual([v["id"] for v in c["videos"]], ["dream-thief-short", "estrella-negra"])
        self.assertEqual(c["videos"][1]["render"], {"status": "done"})   # the row's chip shows it (a dot), and so does the model's line
        self.assertIn('video:dream-thief-short "Dream Thief — Short" 9:16 · Dream Thief · 45 clips\n', agent_desk.videos_line(c) + "\n")
        self.assertIn('video:estrella-negra "Estrella Negra" 16:9 · Estrella Negra · 18 clips · rendered', agent_desk.videos_line(c))
        self.assertEqual(agent_desk.render_words({"status": "done", "stale": True}), " · rendered, changed since")
        self.assertEqual(agent_desk.render_words({"status": "running", "progress": "300/1800 frames"}), " · rendering 300/1800 frames")
        self.assertEqual(agent_desk.videos_line({"videos": []}), "- Studio has no projects")

    def test_studio_ls_in_a_turn_is_a_videos_card(self):
        import agent_desk, json
        a = self.agent(("Two projects.", [test_agent.run("run_tool", "studio", "ls")]), ("Two projects.", []))
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.ROWS))):
            conv = asyncio.run(a.send("what projects are in the studio", self.emit))
        c = conv["shown"][-1]["cards"][0]
        self.assertEqual((c["kind"], len(c["videos"])), ("videos", 2))
        told = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("SHOWN", told)
        self.assertIn("video:estrella-negra", told)


class Repos(test_agent.Base):
    """The repos card: the git checkouts, a repo ref each; the model is told their refs and state so its reply can name one."""

    ROWS = [{"id": "assistant", "title": "assistant", "path": "/home/alex/src/assistant", "place": "src", "branch": "main", "changed": 0, "week": 72, "size": 4089446,
             "last": {"sha": "bff3fe1", "subject": "chore: bump @chris/ui", "date": "2026-12-23T18:02:00-08:00"}},
            {"id": "portfolio", "title": "portfolio", "branch": "master", "changed": 5, "ahead": 1, "week": 1, "last": {"sha": "a1", "subject": "Music page", "date": "2026-12-21T10:00:00-08:00"}},
            {"id": "hyprland-src", "title": "hyprland-src", "branch": None, "changed": 0}]

    def test_only_repos_ls_is_a_card(self):
        import agent_desk
        self.assertTrue(agent_desk.repos_sub("repos", ["ls"]))
        self.assertFalse(agent_desk.repos_sub("repos", ["show", "ui"]))
        self.assertFalse(agent_desk.repos_sub("repos", ["ls", "--help"]))
        self.assertFalse(agent_desk.repos_sub("studio", ["ls"]))

    def test_the_card_carries_the_rows_and_the_model_their_refs(self):
        import agent_desk, json
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.ROWS))):
            c = agent_desk.repos_card("r1")
        self.assertEqual([r["id"] for r in c["repos"]], ["assistant", "portfolio", "hyprland-src"])
        self.assertNotIn("branch", c["repos"][2])   # detached: left out, the chip says so
        line = agent_desk.repos_line(c)
        self.assertIn('- repo:assistant "assistant" main · clean · last commit 2026-12-23: chore: bump @chris/ui · 72 commits this week · 3.9 MB', line)
        self.assertIn('- repo:portfolio "portfolio" master · 5 uncommitted · 1 ahead · last commit 2026-12-21', line)
        self.assertIn('- repo:hyprland-src "hyprland-src" detached · clean · no commits', line)
        self.assertEqual(agent_desk.repos_line({"repos": []}), "- no git checkouts")

    def test_repos_ls_in_a_turn_is_a_repos_card(self):
        import agent_desk, json
        a = self.agent(("Three repos.", [test_agent.run("run_tool", "repos", "ls")]), ("Three repos.", []))
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.ROWS))):
            conv = asyncio.run(a.send("how far along are my repos", self.emit))
        c = conv["shown"][-1]["cards"][0]
        self.assertEqual((c["kind"], len(c["repos"])), ("repos", 3))
        told = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("SHOWN", told)
        self.assertIn("repo:portfolio", told)


class Jobs(test_agent.Base):
    """jobsearch ls / summary: the job search's leads as a jobs card; the model reads at most JOBS_SEEN rows and their
    refs, never the whole list (a search can match thousands)."""

    LS = {"total": 3600, "matched": 40, "source": "app", "asOf": "2026-12-27T05:00",
          "jobs": [{"id": f"acme/{i}-qa-engineer", "title": "QA Engineer", "company": "Acme", "status": "submitted", "group": "history",
                    "fit": 90 - i, "dateApplied": "2026-12-2" + str(i % 7), "nextAction": "Follow up 2027-01-04 if no reply" if i == 0 else "none - done"}
                   for i in range(40)]}
    SUMMARY = {"total": 3600, "groups": {"discovery": 1500, "active": 47, "history": 2053}, "history": {"closed": 1400, "submitted": 409},
               "applied7": 8, "applied30": 131, "found7": 140, "due7": 3, "action": 50, "followups": 3, "source": "cache", "asOf": "2026-12-26T09:00",
               "waiting": [{"id": "contoso/88-frontend", "title": "Frontend Engineer", "company": "Contoso", "status": "drafted", "group": "active",
                            "fit": 85, "nextAction": "Review form-answers.md"}]}

    def test_ls_and_summary_are_cards_show_and_open_are_not(self):
        import agent_desk
        self.assertTrue(agent_desk.jobs_sub("jobsearch", ["ls", "--since", "7"]))
        self.assertTrue(agent_desk.jobs_sub("jobsearch", ["summary"]))
        self.assertTrue(agent_desk.jobs_sub("jobsearch", []))
        self.assertTrue(agent_desk.jobs_sub("jobsearch", ["--applied", "--since", "7"]))
        self.assertFalse(agent_desk.jobs_sub("jobsearch", ["show", "acme"]))
        self.assertFalse(agent_desk.jobs_sub("jobsearch", ["open", "acme"]))
        self.assertFalse(agent_desk.jobs_sub("jobsearch", ["ls", "--help"]))
        self.assertFalse(agent_desk.jobs_sub("repos", ["ls"]))

    def test_a_list_carries_its_filters_and_the_model_reads_only_the_first_rows(self):
        import agent_desk, json
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.LS))) as run:
            c = agent_desk.jobs_card("j1", ["ls", "acme", "--since", "7"])
        self.assertEqual(run.call_args.args, ("jobsearch", "ls", "acme", "--since", "7", "--limit", str(agent_desk.JOBS_CARD), "--json"))
        self.assertEqual((c["kind"], c["matched"], len(c["jobs"])), ("jobs", 40, 40))
        line = agent_desk.jobs_line(c)
        self.assertIn('- job:acme/0-qa-engineer "Acme — QA Engineer" submitted · fit 90 · applied 2026-12-20 · next: Follow up 2027-01-04 if no reply', line)
        self.assertNotIn("none - done", line)
        self.assertEqual(line.count("- job:"), agent_desk.JOBS_SEEN)
        self.assertIn("(25 more match", line)

    def test_a_summary_is_its_counts_and_what_waits(self):
        import agent_desk, json
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.SUMMARY))):
            c = agent_desk.jobs_card("j2", ["summary"])
        self.assertEqual(c["title"], "Waiting on you")
        self.assertIn({"label": "applied this week", "n": 8}, c["counts"])
        self.assertEqual(c["cached"], "2026-12-26T09:00")
        line = agent_desk.jobs_line(c)
        self.assertIn("- 3600 leads: 1500 in discovery (found, not yet approved), 47 active, 2053 in history (1400 closed, 409 submitted)", line)
        self.assertIn("applied: 8 in the last 7 days, 131 in the last 30", line)
        self.assertIn('job:contoso/88-frontend "Contoso — Frontend Engineer" drafted · fit 85 · next: Review form-answers.md', line)
        self.assertIn("(49 more wait; `jobsearch ls --action` lists them)", line)
        self.assertIn("isn't running", line)

    def test_a_job_question_in_a_turn_is_a_jobs_card(self):
        import agent_desk, json
        a = self.agent(("Eight this week.", [test_agent.run("run_tool", "jobsearch", "ls --since 7")]), ("Eight this week.", []))
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.LS))):
            conv = asyncio.run(a.send("how many jobs did I apply to this week?", self.emit))
        c = conv["shown"][-1]["cards"][0]
        self.assertEqual((c["kind"], c["matched"]), ("jobs", 40))
        told = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("SHOWN", told)
        self.assertIn("job:acme/0-qa-engineer", told)
        self.assertLess(len(told), 6000)


class Windows(test_agent.Base):
    """ui-window list: the open windows as a windows card; the model is told their refs so its reply can name one."""

    ROWS = [{"address": "0x5f03c61c2bc0", "app": "Assistant", "class": "assistant", "title": "Assistant", "workspace": "1", "tabs": 3, "focused": True},
            {"address": "0x5f03c61c2bd0", "app": "Chrome", "class": "google-chrome", "title": "auth - Google Sheets - Google Chrome", "workspace": "1", "tabs": 3, "focused": False},
            {"address": "0x5f03c61c2c00", "app": "com.obsproject.Studio", "class": "com.obsproject.Studio", "title": "", "workspace": "special:obs", "tabs": 0, "focused": False}]

    def test_only_list_is_a_card(self):
        import agent_desk
        self.assertTrue(agent_desk.windows_sub("ui-window", ["list"]))
        self.assertFalse(agent_desk.windows_sub("ui-window", ["focus", "chrome"]))
        self.assertFalse(agent_desk.windows_sub("ui-window", ["list", "--help"]))
        self.assertFalse(agent_desk.windows_sub("repos", ["list"]))

    def test_the_card_carries_the_rows_and_the_model_their_refs(self):
        import agent_desk, json
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.ROWS))):
            c = agent_desk.windows_card("w1")
        self.assertEqual([w["address"] for w in c["windows"]], ["0x5f03c61c2bc0", "0x5f03c61c2bd0", "0x5f03c61c2c00"])
        self.assertEqual(c["windows"][2]["title"], "")   # no title: still a string, the card's check wants one
        line = agent_desk.windows_line(c)
        self.assertIn('- window:0x5f03c61c2bc0 "Assistant" workspace 1 · a tab of 3 · focused', line)
        self.assertIn('- window:0x5f03c61c2bd0 "Chrome — auth - Google Sheets" workspace 1 · a tab of 3', line)
        self.assertIn('- window:0x5f03c61c2c00 "com.obsproject.Studio" hidden workspace obs', line)
        self.assertEqual(agent_desk.windows_line({"windows": []}), "- no windows open")

    def test_ui_window_list_in_a_turn_is_a_windows_card(self):
        import agent_desk, json
        a = self.agent(("Three windows.", [test_agent.run("run_tool", "ui-window", "list")]), ("Three windows.", []))
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.ROWS))):
            conv = asyncio.run(a.send("which windows do I have on workspace 1", self.emit))
        c = conv["shown"][-1]["cards"][0]
        self.assertEqual((c["kind"], len(c["windows"])), ("windows", 3))
        told = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("SHOWN", told)
        self.assertIn("window:0x5f03c61c2bd0", told)


class History(test_agent.Base):
    """The history tool: agentd's log as a history card with Undo per row; the undo tool and a row's Undo go through the gate."""

    def test_entries_and_lines(self):
        import agent_desk
        from datetime import datetime
        e = agent_desk.history_entry({"id": "x1", "t": "2026-12-25T10:00:00-08:00", "by": "agent:local", "why": "w", "tool": "shell",
                                      "args": {"command": "df -h"}, "tier": "read", "status": "ok", "undo": None, "undone_by": None, "undoes": None})
        self.assertEqual((e["action"], e["undo"]), ("df -h", None))
        self.assertNotIn("undoneBy", e)
        c = {"changes": True, "entries": [agent_desk.history_entry({"id": "a1", "t": "2026-12-25T10:00:00-08:00", "by": "agent:local", "why": "Switch",
                                                                     "tool": "ui-theme", "args": ["oasis"], "status": "ok", "undo": ["ui-theme", "mono"]})]}
        now = datetime.fromisoformat("2026-12-25T10:05:00-08:00")
        self.assertEqual(agent_desk.history_line(c, now, undo=True), 'The newest action that can be undone: a1, ui-theme oasis (5 min ago).\n'
                         '- a1 5 min ago by agent:local: ui-theme oasis ("Switch") · ok · undo: ui-theme mono')
        self.assertEqual(agent_desk.history_line({"changes": True, "entries": []}), "- nothing changed through the gate yet")

    def test_offered_only_when_asked_about_what_was_done(self):
        for t in ("undo the last thing", "what did you just change?", "put it back", "revert that", "show me your recent changes"):
            self.assertTrue(agent.HISTORY_ASK.search(t), t)
        for t in ("is bluetooth on?", "what windows are open?", "switch to oasis", "what did the planner say?"):
            self.assertFalse(agent.HISTORY_ASK.search(t), t)

    def test_history_in_a_turn_is_a_card_and_a_row_undoes_through_the_gate(self):
        a = self.agent(("", [("history", {})]), ("You switched to oasis.", []))
        conv = asyncio.run(a.send("what did you change today?", self.emit))
        [c] = [x for m in conv["shown"] for x in m.get("cards", []) if x["kind"] == "history"]
        self.assertEqual([e["id"] for e in c["entries"]], ["a91c02d4", "5e6f7a8b"])
        self.assertTrue(c["changes"])
        told = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("a91c02d4", told)
        self.assertIn("undo: ui-theme mono", told)
        self.assertIn("1 more on the card tried and changed nothing", told)
        self.assertNotIn("5e6f7a8b", told)
        self.assertEqual(asyncio.run(a.undo(conv["id"], c["id"], "5e6f7a8b"))["status"], "refused")   # no undo on that row
        self.assertEqual(asyncio.run(a.undo(conv["id"], c["id"], "zzz"))["status"], "refused")        # not on the card
        r = asyncio.run(a.undo(conv["id"], c["id"], "a91c02d4"))
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["card"]["entries"][0]["undoneBy"], "u1")
        self.assertIn({"op": "undo", "id": "a91c02d4", "by": "owner:agent window"}, self.gate.seen)
        self.assertEqual(asyncio.run(a.undo(conv["id"], c["id"], "a91c02d4"))["status"], "refused")   # once

    def test_undo_runs_only_when_the_owner_asked_for_one(self):
        a = self.agent(("", [("undo", {"id": "last", "why": "tidy up"})]), ("Nothing.", []))
        conv = asyncio.run(a.send("what have you changed recently?", self.emit))
        self.assertFalse([r for r in self.gate.seen if r["op"] == "undo"])
        told = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("not run", told)

    def test_an_undo_request_that_only_read_the_history_is_nudged_once(self):
        a = self.agent(("", [("history", {})]), ("Would you like me to undo it?", []),
                       ("", [("undo", {"id": "a91c02d4", "why": "the owner asked"})]), ("Put back.", []))
        asyncio.run(a.send("undo the last thing you did", self.emit))
        self.assertIn({"op": "undo", "id": "a91c02d4", "by": "agent:local"}, self.gate.seen)

    def test_the_undo_tool_runs_through_the_gate_as_the_agent(self):
        a = self.agent(("", [("undo", {"id": "last", "why": "the owner asked"})]), ("Put back.", []))
        conv = asyncio.run(a.send("undo the last thing", self.emit))
        self.assertIn({"op": "undo", "id": "last", "by": "agent:local"}, self.gate.seen)
        [d] = [x for m in conv["shown"] for x in m.get("cards", []) if x["kind"] == "done"]
        self.assertEqual(d["summary"], "Undid ui-theme oasis")


class Found(test_agent.Base):
    """files find: what a search by name found, as a files card; the model is told the refs (newest first) so it names a real path."""

    FOUND = {"query": "trouble", "kind": "video", "total": 3, "files": [
        {"path": "/home/alex/GitHub/studio/out/Trouble-reel.mp4", "kind": "file", "size": 101818777, "mtime": "2026-12-23T16:16:00+00:00", "media": "video"},
        {"path": "/home/alex/Videos/trouble take 2.mov", "kind": "file", "size": 2048, "mtime": "2026-12-01T10:00:00+00:00", "media": "video"}]}

    def test_only_files_find_is_a_card(self):
        import agent_desk
        self.assertTrue(agent_desk.found_sub("files", ["find", "trouble"]))
        self.assertTrue(agent_desk.found_sub("files", ["trouble"]))   # the command takes `files WORDS` as `files find WORDS`
        self.assertFalse(agent_desk.found_sub("files", ["find", "--help"]))
        self.assertFalse(agent_desk.found_sub("repos", ["find", "x"]))

    def test_the_card_carries_the_search_and_the_model_the_refs(self):
        import agent_desk, json
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.FOUND))) as run:
            c = agent_desk.found_card("f1", ["find", "trouble", "--kind", "video", "--json"])
        self.assertEqual(run.call_args.args, ("files", "find", "trouble", "--kind", "video", "--json"))   # one --json, the call's options kept
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.FOUND))) as run:
            agent_desk.found_card("f2", ["trouble.mp4"])
        self.assertEqual(run.call_args.args, ("files", "find", "trouble.mp4", "--json"))
        self.assertEqual((c["kind"], c["query"], c["searched"], c["total"], len(c["files"])), ("files", "trouble", "video", 3, 2))
        line = agent_desk.found_line(c)
        self.assertTrue(line.startswith("3 matched, newest first (the newest 2 shown)"))
        self.assertIn('- file:/home/alex/GitHub/studio/out/Trouble-reel.mp4 "Trouble-reel.mp4" video · 97.1 MB · 2026-12-23', line)
        self.assertEqual(agent_desk.found_line({"files": []}), "- nothing matched")

    def test_files_find_in_a_turn_is_a_files_card(self):
        import agent_desk, json
        a = self.agent(("The latest is Trouble-reel.mp4.", [test_agent.run("run_tool", "files", "find trouble --kind video")]), ("The latest is Trouble-reel.mp4.", []))
        with mock.patch.object(agent_desk, "run", return_value=mock.Mock(stdout=json.dumps(self.FOUND))):
            conv = asyncio.run(a.send("get me the latest trouble video", self.emit))
        c = conv["shown"][-1]["cards"][0]
        self.assertEqual((c["kind"], c["query"], len(c["files"])), ("files", "trouble", 2))
        told = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertIn("SHOWN", told)
        self.assertIn("file:/home/alex/GitHub/studio/out/Trouble-reel.mp4", told)
