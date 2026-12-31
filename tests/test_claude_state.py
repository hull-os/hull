"""Tests for the session registry the claude-state hook writes and `sessions registry` reads (docs/orchestration.md →
Session registry). Run: python3 -m unittest discover -s tests"""

import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ["HULL_ACCOUNTS"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accounts.toml")   # invented accounts: alpha, beta
ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "home" / "config" / "ui" / "apps" / "claude-state"
loader = importlib.machinery.SourceFileLoader("sessions_cmd", str(ROOT / "bin" / "sessions"))
sessions = importlib.util.module_from_spec(importlib.util.spec_from_loader("sessions_cmd", loader))
loader.exec_module(sessions)

planner_loader = importlib.machinery.SourceFileLoader("planner_cmd", str(ROOT / "bin" / "planner"))
planner = importlib.util.module_from_spec(importlib.util.spec_from_loader("planner_cmd", planner_loader))
planner_loader.exec_module(planner)

UTC = dt.timezone.utc
STARTED = {"session_id": "abc-123", "transcript_path": "/home/tester/.claude-beta/projects/-home-tester-x/abc-123.jsonl",
           "cwd": "/home/tester/x", "hook_event_name": "PostToolUse"}


class Hook(unittest.TestCase):
    def setUp(self):
        self.rt = tempfile.mkdtemp()

    def fire(self, state, payload=None, **env):
        e = {**os.environ, "XDG_RUNTIME_DIR": self.rt, **env}
        e.pop("CLAUDE_ACCOUNT", None) if "CLAUDE_ACCOUNT" not in env else None
        subprocess.run([str(HOOK), state], input=json.dumps(payload or STARTED), text=True, env=e, check=True, capture_output=True)

    def record(self, sid="abc-123"):
        return json.loads((Path(self.rt) / "sessions" / f"{sid}.json").read_text())

    def test_one_record_from_the_hook_alone(self):
        self.fire("thinking", CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_ACCOUNT_UUID="org-1")
        r = self.record()
        self.assertEqual((r["id"], r["state"], r["hookState"], r["cwd"]), ("abc-123", "working", "thinking", "/home/tester/x"))
        self.assertEqual((r["configDir"], r["entrypoint"], r["org"]), ("/home/tester/.claude-beta", "claude-desktop", "org-1"))
        self.assertNotIn("thread", r)
        self.assertEqual((Path(self.rt) / "claude-state" / "abc-123").read_text().strip(), "thinking")  # the bar's file stays

    def test_the_thread_says_which_account(self):
        self.fire("thinking", CLAUDE_ACCOUNT="beta")
        self.assertEqual(self.record()["thread"], "beta")

    def test_stop_means_waiting_and_the_start_time_stays(self):
        self.fire("thinking")
        first = self.record()["startedAt"]
        self.fire("idle", {"session_id": "abc-123", "hook_event_name": "Stop"})
        r = self.record()
        self.assertEqual((r["state"], r["hookState"], r["startedAt"]), ("waiting", "idle", first))
        self.assertEqual(r["transcript"], STARTED["transcript_path"])   # what an earlier event gave is kept

    def test_a_field_another_writer_added_survives(self):
        self.fire("thinking")
        p = Path(self.rt) / "sessions" / "abc-123.json"
        p.write_text(json.dumps({**self.record(), "task": "adbd04ca"}))
        self.fire("thinking")
        self.assertEqual(self.record()["task"], "adbd04ca")

    def test_session_end_removes_it(self):
        self.fire("thinking")
        self.fire("end", {"session_id": "abc-123"})
        self.assertFalse((Path(self.rt) / "sessions" / "abc-123.json").exists())
        self.assertFalse((Path(self.rt) / "claude-state" / "abc-123").exists())

    def test_many_hooks_at_once_leave_whole_records(self):
        with ThreadPoolExecutor(12) as ex:
            list(ex.map(lambda i: self.fire("thinking" if i % 2 else "idle"), range(36)))
        r = self.record()   # json.loads: never torn
        self.assertEqual(r["id"], "abc-123")
        self.assertEqual([f.name for f in (Path(self.rt) / "sessions").glob("*.tmp*")], [])


class TaskLink(Hook):
    """planner writes `task` into the record the hook made (stage 2): by a command naming a task, by hand-off."""

    def setUp(self):
        super().setUp()
        os.environ["XDG_RUNTIME_DIR"] = self.rt
        self.addCleanup(os.environ.pop, "XDG_RUNTIME_DIR", None)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "abc-123"
        self.addCleanup(os.environ.pop, "CLAUDE_CODE_SESSION_ID", None)

    def test_a_command_links_this_session(self):
        self.fire("thinking")
        planner.link_session("adbd04ca-full-id")
        r = self.record()
        self.assertEqual(r["task"], "adbd04ca-full-id")
        self.assertIn("taskAt", r)
        self.assertEqual(r["transcript"], STARTED["transcript_path"])   # what the hook wrote is kept

    def test_the_hook_keeps_the_link(self):
        planner.link_session("t1")
        self.fire("thinking")
        self.fire("idle", {"session_id": "abc-123", "hook_event_name": "Stop"})
        self.assertEqual(self.record()["task"], "t1")

    def test_another_task_replaces_it_and_done_clears_it(self):
        self.fire("thinking")
        planner.link_session("t1")
        planner.link_session("t2")
        self.assertEqual(self.record()["task"], "t2")
        planner.link_session("t1", clear=True)   # done on a task this session is not on: nothing changes
        self.assertEqual(self.record()["task"], "t2")
        planner.link_session("t2", clear=True)
        self.assertNotIn("task", self.record())

    def test_a_handoff_links_a_named_session(self):
        planner.link_session("t9", sid="thread-sess")
        self.assertEqual(self.record("thread-sess")["task"], "t9")

    def test_no_session_no_link(self):
        os.environ.pop("CLAUDE_CODE_SESSION_ID")
        planner.link_session("t1")
        self.assertFalse((Path(self.rt) / "sessions").exists() and any((Path(self.rt) / "sessions").iterdir()))


class Listing(unittest.TestCase):
    """`sessions ls` takes state and task from the registry and reads a transcript only for the tail (docs: stage 3)."""
    NOW = dt.datetime(2026, 12, 23, 12, 0, tzinfo=UTC)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        conf = self.tmp / "claude"
        proj = conf / "projects" / "-x"
        proj.mkdir(parents=True)
        at = (self.NOW - dt.timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        for sid in ("live-one", "ended-one"):
            lines = [{"type": "user", "timestamp": at, "message": {"content": "do the thing"}},
                     {"type": "assistant", "timestamp": at, "message": {"model": "claude-sonnet-5-5", "stop_reason": "end_turn",
                                                                       "content": [{"type": "text", "text": "done"}]}}]
            f = proj / f"{sid}.jsonl"
            f.write_text("\n".join(json.dumps(x) for x in lines))
            os.utime(f, (self.NOW.timestamp(), self.NOW.timestamp()))
        self.reg = self.tmp / "sessions"
        self.reg.mkdir()
        (self.reg / "live-one.json").write_text(json.dumps({"id": "live-one", "state": "working", "task": "adbd04ca-5707-43ad", "lastAt": at}))
        self.saved = (sessions.U.CLI_CONFS, sessions.REGISTRY, sessions._TITLES, sessions.U.SESSIONS)
        sessions.U.CLI_CONFS = {"alpha": conf}
        sessions.REGISTRY = self.reg
        sessions._TITLES = {"adbd04ca-5707-43ad": "Session refs"}
        sessions.U.SESSIONS = self.tmp / "none"
        self.addCleanup(lambda: (setattr(sessions.U, "CLI_CONFS", self.saved[0]), setattr(sessions, "REGISTRY", self.saved[1]),
                                 setattr(sessions, "_TITLES", self.saved[2]), setattr(sessions.U, "SESSIONS", self.saved[3])))

    def test_registry_state_and_task_win_over_the_transcript(self):
        rows = {r["id"]: r for r in sessions.claude_sessions(60, self.NOW)}
        self.assertEqual((rows["live-one"]["state"], rows["live-one"]["task"], rows["live-one"]["title"]), ("working", "adbd04ca", "Session refs"))
        self.assertEqual(rows["ended-one"]["state"], "waiting")   # no record: worked out from its tail (its turn ended)

    def test_live_leaves_out_what_the_hooks_do_not_know(self):
        self.assertEqual([r["id"] for r in sessions.claude_sessions(60, self.NOW, live=True)], ["live-one"])


class Reader(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 23, 12, 0, tzinfo=UTC)

    def write(self, d, sid, state, minutes_ago):
        at = (self.NOW - dt.timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        (d / f"{sid}.json").write_text(json.dumps({"id": sid, "state": state, "lastAt": at}))

    def test_expiry(self):
        d = Path(tempfile.mkdtemp())
        self.write(d, "fresh-working", "working", 1)
        self.write(d, "died-mid-turn", "working", 45)
        self.write(d, "waiting-long", "waiting", 600)
        self.write(d, "never-ended", "waiting", 3000)
        (d / "torn.json").write_text('{"id": "x", "sta')
        got = {r["id"]: r for r in sessions.registry(self.NOW, d)}
        self.assertEqual(sorted(got), ["died-mid-turn", "fresh-working", "waiting-long"])
        self.assertEqual((got["fresh-working"]["state"], got["died-mid-turn"]["state"], got["waiting-long"]["state"]),
                         ("working", "idle", "waiting"))
        self.assertTrue(got["died-mid-turn"]["stale"])
        self.assertEqual(list(got)[0], "fresh-working")   # newest first


if __name__ == "__main__":
    unittest.main()
