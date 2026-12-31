"""Tests for bin/message: the inbox, queue-while-working, held without a session, one per thread per pass, urgent.
Run: python3 -m unittest discover -s tests"""

import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["HULL_ACCOUNTS"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accounts.toml")   # invented accounts: alpha, beta
PATH = os.path.join(os.path.dirname(__file__), "..", "bin", "message")
loader = importlib.machinery.SourceFileLoader("message_cmd", PATH)
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("message_cmd", loader))
loader.exec_module(m)

NOW = m.now()
TASK = "1234abcd-0000-0000-0000-000000000000"


class Inbox(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "calls"
        for name in ("claude-session", "planner"):
            f = self.tmp / name
            f.write_text(f'#!/usr/bin/env bash\nprintf "{name} %s\\n" "$*" >> {self.log}\n')
            f.chmod(0o755)
        (self.tmp / "ids").mkdir()
        (self.tmp / "ids" / "alpha.id").write_text("aaaa1111-thread\n")
        (self.tmp / "ids" / "beta.id").write_text("bbbb2222-thread\n")
        (self.tmp / "reg").mkdir()
        self.landed, self.agent_rows, self.agent_sock = m.landed, m.agent_rows, m.AGENT_SOCK
        m.agent_rows = lambda at=None: []   # not this machine's conversations
        m.landed = lambda *a, **k: True   # the thread's screen shows it (a real tmux is not here)
        self.saved = (m.BIN, m.APPS, m.DIR, m.THREAD_IDS, m.REGISTRY)
        m.BIN, m.APPS, m.DIR, m.THREAD_IDS, m.REGISTRY = self.tmp, self.tmp / "none", self.tmp / "inbox", self.tmp / "ids", self.tmp / "reg"

    def tearDown(self):
        m.landed, m.agent_rows, m.AGENT_SOCK = self.landed, self.agent_rows, self.agent_sock
        m.BIN, m.APPS, m.DIR, m.THREAD_IDS, m.REGISTRY = self.saved

    def record(self, sid, state="waiting", **kw):
        rec = {"id": sid, "kind": "claude", "state": state, "lastAt": NOW.strftime("%Y-%m-%dT%H:%M:%S.000Z"), **kw}
        (self.tmp / "reg" / f"{sid}.json").write_text(json.dumps(rec))

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def typed(self):
        return [c for c in self.calls() if c.startswith("claude-session")]

    def test_a_waiting_thread_is_typed_into_at_once(self):
        self.record("aaaa1111-thread", thread="alpha")
        r = m.send("thread:alpha", "hello  there", frm="owner")
        self.assertEqual(r["state"], "delivered")
        self.assertEqual(self.typed(), ["claude-session --account alpha send hello there"])   # one line, spaces folded
        self.assertIn("typed into thread:alpha", r["how"])

    def test_a_working_thread_queues_until_its_turn_ends(self):
        self.record("aaaa1111-thread", "working", thread="alpha")
        r = m.send("thread:alpha", "later")
        self.assertEqual(r["state"], "queued")
        self.assertEqual(self.typed(), [])
        self.record("aaaa1111-thread", "waiting", thread="alpha")   # the Stop hook ran
        done = m.deliver(session="aaaa1111")
        self.assertEqual([d["id"] for d in done], [r["id"]])
        self.assertEqual(len(self.typed()), 1)
        self.assertEqual(m.load_all()[0]["state"], "delivered")

    def test_urgent_is_typed_in_mid_turn(self):
        self.record("aaaa1111-thread", "working", thread="alpha")
        r = m.send("thread:alpha", "stop that", urgent=True)
        self.assertEqual(r["state"], "delivered")
        self.assertIn("urgent", r["how"])

    def test_a_task_with_no_live_session_holds_the_message_and_starts_nothing(self):
        r = m.send("task:" + TASK, "when you can")
        self.assertEqual(r["state"], "held")
        self.assertEqual(self.calls(), [])
        self.assertEqual(len(m.waiting_for(task=TASK[:8])), 1)

    def test_a_held_task_message_goes_when_a_session_is_on_the_task(self):
        r = m.send("task:" + TASK, "when you can")
        self.record("bbbb2222-thread", thread="beta", task=TASK[:8])
        done = m.deliver(task=TASK[:8])
        self.assertEqual([d["id"] for d in done], [r["id"]])
        self.assertEqual(self.typed(), ["claude-session --account beta send when you can"])
        self.assertIn(f"planner link-session {TASK[:8]}-0000-0000-0000-000000000000 bbbb2222-thread", self.calls())

    def test_a_desktop_session_is_held_and_reads_it_from_its_inbox(self):
        self.record("cccc3333-desktop", entrypoint="claude-desktop", task=TASK[:8])
        r = m.send("session:cccc3333", "a note")
        self.assertEqual(r["state"], "held")
        self.assertEqual(self.typed(), [])
        msgs = m.waiting_for(session="cccc3333")   # its own
        self.assertEqual(len(msgs), 1)
        m.send("task:" + TASK, "for the task")
        self.assertEqual(len(m.waiting_for(session="cccc3333")), 2)   # and its task's
        m.take(m.waiting_for(session="cccc3333"), "cccc3333")
        self.assertEqual(m.waiting_for(session="cccc3333"), [])

    def test_one_message_per_thread_per_pass(self):
        self.record("aaaa1111-thread", "working", thread="alpha")
        m.send("thread:alpha", "one")
        m.send("thread:alpha", "two")
        self.record("aaaa1111-thread", "waiting", thread="alpha")
        self.assertEqual(len(m.deliver()), 1)
        self.assertEqual(len(m.deliver()), 1)   # the next at the next turn end
        self.assertEqual([c.split("send ")[1] for c in self.typed()], ["one", "two"])

    def test_the_task_is_linked_when_a_brief_is_typed_in(self):
        self.record("bbbb2222-thread", thread="beta")
        m.send("thread:beta", "brief", frm="handoff", task=TASK)
        self.assertIn(f"planner link-session {TASK} bbbb2222-thread", self.calls())

    def test_a_refused_send_stays_queued(self):
        (self.tmp / "claude-session").write_text("#!/usr/bin/env bash\necho 'waiting for you at a prompt' >&2; exit 4\n")
        self.record("aaaa1111-thread", thread="alpha")
        r = m.send("thread:alpha", "hi")
        self.assertEqual(r["state"], "queued")
        self.assertIn("prompt", r["note"])

    def test_keys_the_thread_swallowed_stay_queued(self):
        m.landed = lambda *a, **k: False
        self.record("aaaa1111-thread", thread="alpha")
        r = m.send("thread:alpha", "lost")
        self.assertEqual(r["state"], "queued")
        self.assertIn("never showed it", r["note"])
        self.assertEqual(r["tries"], 1)
        self.assertFalse(any(c.startswith("planner link-session") for c in self.calls()))   # nothing linked

    def test_a_thread_at_a_prompt_waits_without_failing(self):
        (self.tmp / "claude-session").write_text("#!/usr/bin/env bash\necho 'waiting for you at a prompt' >&2; exit 4\n")
        self.record("aaaa1111-thread", thread="alpha")
        m.send("thread:alpha", "hi")
        for _ in range(8):
            m.deliver()
        r = m.load_all()[0]
        self.assertEqual((r["state"], r.get("tries", 0)), ("queued", 0))

    def test_lost_keys_fail_after_the_cap_and_notify(self):
        self.landed_false = True
        m.landed = lambda *a, **k: False
        (self.tmp / "ui-notify").write_text(f'#!/usr/bin/env bash\nprintf "notify %s\\n" "$*" >> {self.log}\n')
        (self.tmp / "ui-notify").chmod(0o755)
        self.record("aaaa1111-thread", thread="alpha")
        m.send("thread:alpha", "lost")
        for _ in range(m.MAX_TRIES):
            m.deliver()
        r = m.load_all()[0]
        self.assertEqual(r["state"], "failed")
        self.assertTrue(any(c.startswith("notify") and "not delivered" in c for c in self.calls()))
        self.assertEqual(len(self.typed()), m.MAX_TRIES)   # tried each time, never past the cap

    def test_an_empty_inbox_reads_no_registry(self):
        orig = m.live
        m.live = lambda *a, **k: self.fail("the registry was read")
        try:
            self.assertEqual(m.deliver(), [])
        finally:
            m.live = orig

    def test_take_leaves_queued_messages_to_their_thread(self):
        self.record("aaaa1111-thread", "working", thread="alpha", task=TASK[:8])
        r = m.send("task:" + TASK, "typed in at the turn end")
        self.assertEqual(r["state"], "queued")
        m.take(m.waiting_for(session="aaaa1111"), "aaaa1111")
        self.assertEqual(m.load_all()[0]["state"], "queued")

    def test_a_line_is_a_ref(self):
        r = m.send("task:" + TASK, 'say "hi"')
        self.assertTrue(m.line(r).startswith(f"message:{r['id']} \"say 'hi'\"  held"))

    def test_sessions_count_what_waits_for_them(self):
        sessions = m._sessions()
        sessions.MESSAGES = m.DIR
        self.record("aaaa1111-thread", "working", thread="alpha", task=TASK[:8])
        m.send("thread:alpha", "to the thread")          # queued
        m.send("task:" + TASK, "to the task")            # queued (the thread is on it, mid-turn)
        m.send("task:99999999", "to another task")       # held, not for these
        rows = [{"id": "aaaa1111-thread", "thread": "thread:alpha", "task": TASK[:8]}, {"id": "dddd4444", "task": "99999999"}, {"id": "eeee5555"}]
        sessions.count_waiting(rows)
        self.assertEqual([r.get("waiting") for r in rows], [2, 1, None])

    # ---- the agent's own conversations and jobs ----

    def agent_server(self, reply=None):
        """A stand-in for the agent's socket: records the requests, answers with a conversation event (or `reply`)."""
        import socket, threading
        path = self.tmp / "agent.sock"
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(path))
        srv.listen(4)
        self.asked = []

        def serve():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                req = json.loads(c.makefile().readline())
                self.asked.append(req)
                c.sendall((json.dumps(reply or {"event": "conversation", "id": req.get("conversation"), "title": "t"}) + "\n").encode())
                c.close()
        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(srv.close)
        m.AGENT_SOCK = path

    def agents(self, *rows):
        m.agent_rows = lambda at=None: [dict({"kind": "agent", "state": "idle", "lastAt": "2026-12-23T10:00:00Z", "task": None}, **r) for r in rows]

    def test_a_conversation_takes_a_new_turn(self):
        self.agent_server()
        self.agents({"id": "conv1111-aaaa"})
        r = m.send("session:conv1111", "also check the logs")
        self.assertEqual(r["state"], "delivered")
        self.assertEqual(self.asked, [{"op": "send", "text": "also check the logs", "conversation": "conv1111-aaaa"}])
        self.assertIn("a new turn in session:conv1111", r["how"])

    def test_a_conversation_mid_turn_queues_until_it_is_done(self):
        self.agent_server()
        self.agents({"id": "conv1111-aaaa", "state": "working"})
        r = m.send("session:conv1111", "later")
        self.assertEqual((r["state"], self.asked), ("queued", []))
        self.agents({"id": "conv1111-aaaa", "state": "idle"})   # its turn ended; the timer's pass
        self.assertEqual([d["id"] for d in m.deliver()], [r["id"]])
        self.assertEqual(len(self.asked), 1)

    def test_a_task_reaches_the_conversation_on_it(self):
        self.agent_server()
        self.agents({"id": "conv1111-aaaa", "task": TASK[:8]}, {"id": "conv2222-bbbb", "task": "99999999"})
        r = m.send("task:" + TASK, "how is it going")
        self.assertEqual((r["state"], self.asked[0]["conversation"]), ("delivered", "conv1111-aaaa"))

    def test_a_coding_job_takes_no_messages(self):
        self.agents({"id": "job11111-aaaa", "kind": "job", "task": TASK[:8]})
        r = m.send("session:job11111", "stop")
        self.assertEqual(r["state"], "held")
        self.assertIn("takes no messages", r["note"])

    def test_an_agent_that_refuses_is_retried_then_failed(self):
        self.agent_server(reply={"event": "error", "message": "no such conversation"})
        (self.tmp / "ui-notify").write_text(f'#!/usr/bin/env bash\nprintf "notify %s\\n" "$*" >> {self.log}\n')
        (self.tmp / "ui-notify").chmod(0o755)
        self.agents({"id": "conv1111-aaaa"})
        r = m.send("session:conv1111", "hi")
        self.assertEqual((r["state"], r["tries"]), ("queued", 1))
        for _ in range(m.MAX_TRIES):
            m.deliver()
        self.assertEqual(m.load_all()[0]["state"], "failed")
        self.assertTrue(any(c.startswith("notify") for c in self.calls()))

    def test_bad_targets_are_errors(self):
        for t in ("alpha", "thread:bogus", "session:nope"):
            with self.assertRaises(ValueError):
                m.send(t, "x")

    def test_the_model_is_passed_on(self):
        self.record("aaaa1111-thread", thread="alpha")
        m.send("thread:alpha", "hi", model="claude-opus-5-5")
        self.assertEqual(self.typed(), ["claude-session --account alpha --model claude-opus-5-5 send hi"])

    def test_old_delivered_messages_are_pruned(self):
        self.record("aaaa1111-thread", thread="alpha")
        r = m.send("thread:alpha", "old")
        rec = m.load_all()[0]
        rec["doneAt"] = "2020-01-01T00:00:00Z"
        m.save(rec)
        m.deliver()
        self.assertEqual(m.load_all(), [])


class Hook(unittest.TestCase):
    """apps/claude-inbox: the desktop session's way to its inbox."""
    HOOK = os.path.join(os.path.dirname(__file__), "..", "home", "config", "ui", "apps", "claude-inbox")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / ".local" / "bin").mkdir(parents=True)
        os.symlink(os.path.abspath(PATH), self.tmp / ".local" / "bin" / "message")
        for n in ("planner", "claude-session"):
            (self.tmp / ".local" / "bin" / n).write_text("#!/usr/bin/env bash\n")
            (self.tmp / ".local" / "bin" / n).chmod(0o755)
        self.state, self.run = self.tmp / "state", self.tmp / "run"
        (self.run / "sessions").mkdir(parents=True)
        self.env = {**os.environ, "HOME": str(self.tmp), "XDG_STATE_HOME": str(self.state), "XDG_RUNTIME_DIR": str(self.run),
                    "MESSAGE_DIR": str(self.state / "messages")}
        self.env.pop("CLAUDE_ACCOUNT", None)
        (self.run / "sessions" / "cccc3333-desktop.json").write_text(json.dumps(
            {"id": "cccc3333-desktop", "kind": "claude", "state": "working", "entrypoint": "claude-desktop", "task": TASK[:8],
             "lastAt": NOW.strftime("%Y-%m-%dT%H:%M:%S.000Z")}))

    def hook(self, sid="cccc3333-desktop", env=None):
        import subprocess
        e = {**self.env, **(env or {})}
        return subprocess.run([self.HOOK], input=json.dumps({"session_id": sid, "hook_event_name": "PostToolUse"}),
                              capture_output=True, text=True, env=e, timeout=30)

    def send(self, target, text):
        import subprocess
        return subprocess.run([PATH, "send", target, text], capture_output=True, text=True, env=self.env, timeout=30)

    def test_nothing_held_prints_nothing(self):
        self.assertEqual(self.hook().stdout, "")

    def test_a_held_message_reaches_the_session_once(self):
        self.assertIn("held", self.send(f"task:{TASK[:8]}", "please also check the logs").stdout)
        out = json.loads(self.hook().stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PostToolUse")
        self.assertIn("please also check the logs", out["additionalContext"])
        self.assertEqual(self.hook().stdout, "")   # read: it is not said twice
        msg = [json.loads(f.read_text()) for f in (self.state / "messages").glob("*.json")][0]
        self.assertEqual(msg["state"], "delivered")
        self.assertIn("read by session:cccc3333", msg["how"])

    def test_a_message_for_another_session_is_not_read(self):
        self.send("task:99999999", "not yours")
        self.assertEqual(self.hook().stdout, "")
        self.assertEqual([json.loads(f.read_text())["state"] for f in (self.state / "messages").glob("*.json")], ["held"])

    def test_a_persistent_thread_is_skipped(self):
        self.send(f"task:{TASK[:8]}", "x")
        self.assertEqual(self.hook(env={"CLAUDE_ACCOUNT": "alpha"}).stdout, "")


if __name__ == "__main__":
    unittest.main()
