"""Tests for bin/usage: each source read into surfaces, availability, reset estimates. Run: python3 -m unittest discover -s tests"""

import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["HULL_ACCOUNTS"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accounts.toml")   # invented accounts: alpha, beta
PATH = os.path.join(os.path.dirname(__file__), "..", "bin", "usage")
loader = importlib.machinery.SourceFileLoader("usage_cmd", PATH)
u = importlib.util.module_from_spec(importlib.util.spec_from_loader("usage_cmd", loader))
loader.exec_module(u)

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
ms = lambda t: round(t.timestamp() * 1000)


class Sources(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def write(self, name, data):
        p = self.tmp / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))
        return p

    def test_groq_left_and_a_passed_reset_is_full_again(self):
        p = self.write("cloud.json", {"models": {
            "groq:a": {"limits": {"requests_per_day": 100, "requests_left": 0, "requests_full_at": ms(NOW + dt.timedelta(hours=3)),
                                  "tokens_per_minute": 8000, "tokens_left": 8000, "at": ms(NOW)}, "last": {"at": ms(NOW)}},
            "groq:b": {"limits": {"requests_per_day": 100, "requests_left": 0, "requests_full_at": ms(NOW - dt.timedelta(hours=1)),
                                  "at": ms(NOW - dt.timedelta(hours=30))}, "last": {"at": ms(NOW - dt.timedelta(hours=30))}}}})
        a, b = u.cloud(NOW, p)
        self.assertFalse(a["available"])
        self.assertEqual(u.at(a["until"]), NOW + dt.timedelta(hours=3))
        self.assertTrue(b["available"])  # its day came back since the reading
        self.assertEqual(b["windows"][0]["used"], 0)
        self.assertFalse(b["stale"])  # a free cloud count doesn't go old

    def test_gemini_counted_without_a_limit(self):
        p = self.write("cloud.json", {"models": {"gemini:g": {"quota_day": {"date": "2026-12-19", "requests": 7,
                                                                            "full_at": ms(NOW + dt.timedelta(hours=8))}}}})
        (g,) = u.cloud(NOW, p)
        self.assertTrue(g["available"])
        self.assertEqual(g["windows"][0]["used"], 7)
        self.assertIn("not known", g["note"])

    def test_a_provider_that_refused_the_key_is_out_for_hours_then_tried_again(self):
        mk = lambda hours, status: {"models": {"gemini:g": {"quota_day": {"date": "2026-12-19", "requests": 0, "full_at": ms(NOW + dt.timedelta(hours=8))},
                                                              "last": {"at": ms(NOW - dt.timedelta(hours=hours)), "status": status}}}}
        (g,) = u.cloud(NOW, self.write("c1.json", mk(1, 402)))
        self.assertFalse(g["available"])
        self.assertEqual(u.at(g["until"]), NOW + dt.timedelta(hours=u.REFUSED_H - 1))
        self.assertIn("402", g["note"])
        (g,) = u.cloud(NOW, self.write("c2.json", mk(7, 402)))
        self.assertTrue(g["available"])    # the rest is over: it is tried again
        (g,) = u.cloud(NOW, self.write("c3.json", mk(1, 200)))
        self.assertTrue(g["available"])    # a later success cleared it
        (g,) = u.cloud(NOW, self.write("c4.json", mk(1, 429)))
        self.assertTrue(g["available"])    # a 429 is the limit logic's, not a refusal

    def test_cli_out_from_its_limit_message(self):
        self.write("cli/cli-beta.json", {"source": "cli", "account": "beta", "from": "limit message",
                                          "updated": (NOW - dt.timedelta(hours=9)).isoformat(),
                                          "seven_day": {"used_percentage": 100, "resets_at": (NOW + dt.timedelta(days=1)).isoformat()}})
        (c,) = u.cli(NOW, self.tmp / "cli", {})
        self.assertEqual(c["surface"], "claude:cli:beta")
        self.assertEqual(c["org"], u.CLI_ORGS["beta"])   # the login's account, though the reading has no org
        self.assertFalse(c["available"])
        self.assertFalse(c["stale"])  # "out until X" holds until X
        (c,) = u.cli(NOW + dt.timedelta(days=2), self.tmp / "cli", {})
        self.assertTrue(c["available"])  # after the reset
        self.assertEqual(c["windows"][0]["used_pct"], 0)   # and the window counts as empty, so it has room

    def test_a_signed_in_login_without_a_reading_is_listed(self):
        self.write("conf/.credentials.json", {})
        (c,) = u.cli(NOW, self.tmp / "none", {"beta": self.tmp / "conf", "alpha": self.tmp / "absent"})
        self.assertEqual((c["surface"], c["available"], c["windows"]), ("claude:cli:beta", True, []))

    def test_a_cli_login_and_a_desktop_app_on_one_account_share_the_newer_reading(self):
        org = u.CLI_ORGS["alpha"]
        cli = u.surface("claude:cli:alpha", "claude", [u.window("week", 10, NOW + dt.timedelta(days=2))],
                        NOW - dt.timedelta(hours=40), "f", NOW, account="alpha", org=org)
        desk = u.surface("claude:desktop:Alpha", "claude", [u.window("week", 100, None)],
                         NOW - dt.timedelta(hours=1), "g", NOW, account="Alpha", org=org)
        other = u.surface("claude:desktop:Beta", "claude", [u.window("week", 50, None)], NOW, "h", NOW, org="o2")
        u.share_pools([cli, desk, other])
        self.assertFalse(cli["available"])   # the desktop app's newer reading says the account is out
        self.assertIn("claude:desktop:Alpha", cli["note"])
        self.assertEqual(other["windows"][0]["used_pct"], 50)

    def test_desktop_latest_account_and_estimated_week_reset(self):
        start = NOW - dt.timedelta(days=3)
        samples = [{"t": ms(start - dt.timedelta(hours=1)), "org": "o1", "u": {"fh": 50, "sd": 90}},
                   {"t": ms(start), "org": "o1", "u": {"fh": 0, "sd": 2}},     # the week reset here
                   {"t": ms(NOW - dt.timedelta(hours=2)), "org": "o1", "u": {"fh": 0, "sd": 1}},
                   {"t": ms(NOW - dt.timedelta(hours=1)), "org": "o1", "u": {"fh": 30, "sd": 40}},
                   {"t": ms(NOW - dt.timedelta(days=9)), "org": "old", "u": {"fh": 98, "sd": 94}}]
        self.write("app/plan-usage-history.json", {"samples": samples})
        (d,) = u.desktop(NOW, {"Beta": self.tmp / "app"})
        self.assertEqual((d["surface"], d["org"]), ("claude:desktop:Beta", "o1"))
        week = [w for w in d["windows"] if w["window"] == "week"][0]
        self.assertEqual((week["used_pct"], u.at(week["resets"]), week["estimated"]), (40, start + dt.timedelta(days=7), True))
        five = [w for w in d["windows"] if w["window"] == "5-hour"][0]
        self.assertEqual(u.at(five["resets"]), NOW - dt.timedelta(hours=1) + dt.timedelta(hours=5))  # from its rise off 0
        self.assertTrue(d["available"])

    def test_desktop_spent_with_no_known_reset(self):
        self.write("k/plan-usage-history.json", {"samples": [{"t": ms(NOW), "org": "o2", "u": {"fh": 0, "sd": 100}}]})
        (d,) = u.desktop(NOW, {"Alpha": self.tmp / "k"})
        self.assertFalse(d["available"])
        self.assertIsNone(d["until"])
        self.assertIn("reset unknown", u.line(d, NOW))


if __name__ == "__main__":
    unittest.main()


def reply(mid, tokens_in, tokens_out, cached=0, command=None, ts="2026-12-19T10:00:00Z", model="claude-opus-5-5"):
    content = [{"type": "tool_use", "input": {"command": command}}] if command else [{"type": "text", "text": "x"}]
    return {"type": "assistant", "timestamp": ts, "entrypoint": "cli",
            "message": {"id": mid, "model": model, "content": content,
                        "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out, "cache_read_input_tokens": cached}}}


class Spend(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "spend.jsonl"
        self.transcript = self.tmp / "s1.jsonl"

    def lines(self, *recs):
        with open(self.transcript, "a") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")

    def record(self, env=None):
        return u.record_session("s1", self.transcript, env=env or {"CLAUDE_ACCOUNT": "beta"}, folder=self.tmp / "state", path=self.log)

    def test_which_commands_name_a_task(self):
        self.assertEqual(u.task_moves("planner start ab26875d && planner note ab26875d 'x'"), ["ab26875d", "ab26875d"])
        self.assertEqual(u.task_moves("sysbuild request --task 50FDA733 --wait"), ["50fda733"])
        self.assertEqual(u.task_moves('git commit -m "x\n\nPlanner: 31a14883"; planner done 31a14883'), ["31a14883", None])
        self.assertEqual(u.task_moves("planner show ab26875d"), [])   # reading a task isn't working on it

    def test_a_session_split_by_task_each_reply_once(self):
        self.lines(reply("m1", 100, 10),                                       # before any task
                   reply("m2", 200, 20, command="planner start ab26875d"),    # this reply names it: later ones are its
                   reply("m2", 200, 20, command="planner start ab26875d"),    # the same reply, another line: once
                   reply("m3", 300, 30, cached=5000))
        recs = self.record()
        self.assertEqual([(r["task"], r["in"], r["out"], r["requests"]) for r in recs],
                         [("ab26875d", 300, 30, 2), ("ab26875d", 300, 30, 1)])   # what came before: the first task named
        self.assertEqual(recs[1]["cached"], 5000)
        self.assertEqual(recs[0]["surface"], "claude:cli:beta")
        # the next run reads only what's new, and remembers the task
        self.lines(reply("m4", 50, 5, command="planner done ab26875d"), reply("m5", 7, 1))
        recs = self.record()
        self.assertEqual([(r["task"], r["in"]) for r in recs], [("ab26875d", 50), (None, 7)])
        self.assertEqual(self.record(), [])

    def test_spent_by_task_prefix_and_links(self):
        u.append({"kind": "code", "surface": "gemini:x", "in": 10, "out": 2, "requests": 1, "task": None, "ref": "j1"}, self.log)
        u.append({"kind": "claude", "surface": "claude:cli:beta", "in": 100, "out": 5, "requests": 2, "task": "ab26875d", "ref": "s"}, self.log)
        u.append({"kind": "link", "ref": "j1", "task": "ab26875d-eb9c-4c91-b67f-3fdf8f05fb0a", "outcome": "handed on"}, self.log)
        runs = u.spent("ab26875d-eb9c", path=self.log, now=NOW)
        self.assertEqual(len(runs), 2)
        self.assertEqual([r["outcome"] for r in runs if r["ref"] == "j1"], ["handed on"])
        s = u.summary(runs)["total"]
        self.assertEqual((s["in"], s["out"], s["requests"]), (110, 7, 3))

    def test_the_registrys_task_names_a_session_that_never_ran_a_planner_command(self):
        reg = self.tmp / "sessions"
        reg.mkdir()
        (reg / "s1.json").write_text(json.dumps({"id": "s1", "task": "dc5df83e"}))
        saved, u.REGISTRY = u.REGISTRY, reg
        try:
            self.lines(reply("m1", 100, 10))
            (rec,) = self.record()
        finally:
            u.REGISTRY = saved
        self.assertEqual((rec["task"], rec.get("lead")), ("dc5df83e", None))

    def test_outcomes_by_model_size_and_why(self):
        for ref, n, model in (("j1", 5_000, "g"), ("j2", 8_000, "g"), ("j3", 70_000, "g"), ("j4", 3_000, "g")):
            u.append({"kind": "code", "surface": model, "in": n, "out": 0, "requests": 1, "ref": ref, "outcome": "waiting"}, self.log)
        for ref, o, why in (("j1", "accepted", None), ("j2", "discarded", "mind"), ("j3", "discarded", "failed"), ("j4", "discarded", None)):
            u.append({"kind": "link", "ref": ref, "outcome": o, **({"reason": why} if why else {})}, self.log)
        t = u.outcomes(u.records(self.log))
        self.assertEqual(t[("g", "≤20k")]["accepted"], 1)
        self.assertEqual(t[("g", "≤20k")]["discarded (mind)"], 1)      # not the model's fault
        self.assertEqual(t[("g", "≤20k")]["discarded (no reason)"], 1)
        self.assertEqual(t[("g", "60–150k")]["discarded"], 1)
        self.assertEqual(t[("g", "≤20k")]["jobs"], 3)

    def test_lead_tokens_from_earlier_runs_go_to_the_first_task_named(self):
        self.lines(reply("m1", 100, 10))
        (first,) = self.record()
        self.assertEqual((first["task"], first.get("lead")), (None, True))
        self.lines(reply("m2", 5, 1, command="sysbuild request --task 4345b676"))
        recs = self.record()
        self.assertEqual(recs[-1]["kind"], "link")
        self.assertEqual([r["task"] for r in u.records(self.log)], ["4345b676", "4345b676"])


class Learning(unittest.TestCase):
    def test_cost_per_percent_is_the_median_day(self):
        H = 3600_000
        day = lambda d, h: ms(dt.datetime(2026, 12, d, h, tzinfo=UTC))
        samples = {"org": [(day(10, 9), {"fh": 0, "sd": 10}), (day(10, 10), {"fh": 20, "sd": 14}),
                           (day(11, 9), {"fh": 0, "sd": 14}), (day(11, 10), {"fh": 10, "sd": 16}),   # sd moved 2: noise
                           (day(11, 12), {"fh": 30, "sd": 20})]}   # a 2-hour gap: not a pair
        replies = {"org": [(day(10, 9) + H // 2, 2_000_000), (day(11, 9) + H // 2, 1_000_000), (day(11, 11), 9e9)]}
        r = u.learn(samples, replies)["org"]
        self.assertEqual(r["5-hour"]["per_pct"], 100_000)     # 2M / 20 and 1M / 10
        self.assertEqual((r["week"]["per_pct"], r["week"]["days"]), (500_000, 1))   # day 11's 2 % doesn't count

    def test_price_weighted_cost(self):
        self.assertEqual(u.cost(100, 10, 1000), 100 + 50 + 100)


class Predicting(unittest.TestCase):
    def task(self, tid, parent=None, minutes=60, done=True):
        return {"id": tid + "-0000", "parentId": parent, "durationMin": minutes, "done": done, "title": tid}

    def run_(self, tid, tokens, cached=0):
        return {"kind": "claude", "task": tid, "in": tokens, "out": 0, "cached": cached, "requests": 10}

    def test_from_finished_tasks_of_the_same_parent_per_hour(self):
        tasks = [self.task("p0000001", minutes=None, done=False)] + \
                [self.task(f"a000000{i}", "p0000001-0000", 60) for i in range(3)] + \
                [self.task(f"b000000{i}", None, 60) for i in range(3)] + [self.task("t0000001", "p0000001-0000", 120, False)]
        runs = [self.run_("a0000000", 10_000), self.run_("a0000001", 20_000), self.run_("a0000002", 30_000)] + \
               [self.run_(f"b000000{i}", 900_000) for i in range(3)]
        p = u.predict(tasks[-1], tasks, runs)
        self.assertEqual(p["tokens"], 40_000)          # 20k an hour × 2 hours
        self.assertIn("same parent", p["basis"])

    def test_an_estimate_is_corrected_by_how_its_author_did(self):
        tasks = [self.task(f"a000000{i}", None, 60) for i in range(3)] + [self.task("t0000001", None, 60, False)]
        runs = [self.run_(f"a000000{i}", 20_000) for i in range(3)]
        est = {f"a000000{i}": {"tokens": 10_000, "by": "claude"} for i in range(3)} | {"t0000001": {"tokens": 50_000, "by": "claude"}}
        p = u.predict(tasks[-1], tasks, runs, est)
        self.assertEqual(p["tokens"], 100_000)          # their estimates came out at half: ×2
        self.assertIn("estimate by claude", p["basis"])

    def test_shares_against_what_is_left(self):
        pred = {"tokens": 100_000, "cost": 1_000_000, "requests": 40}
        claude = u.surface("claude:desktop:Beta", "claude", [u.window("5-hour", 95, None), u.window("week", 50, None)],
                           NOW, "x", NOW, org="o1")
        groq = u.surface("groq:m", "free cloud", [u.window("day", 90, None, used=90, total=100, unit="requests")], NOW, "x", NOW)
        sh = {x["surface"]: x for x in u.shares(pred, [claude, groq], {"o1": {"5-hour": {"per_pct": 100_000}}})}
        five, week = sh["claude:desktop:Beta"]["windows"]
        self.assertEqual((five["need"], five["left"], five["fits"]), (10.0, 5, False))
        self.assertFalse(week["learned"])                # no learned weekly rate: the default
        self.assertFalse(sh["groq:m"]["fits"])           # 40 requests, 10 left


class LateNaming(Spend):
    def test_a_task_named_hours_in_gets_none_of_what_came_before(self):
        self.lines(reply("m1", 100, 10, ts="2026-12-19T08:00:00Z"),
                   reply("m2", 5, 1, ts="2026-12-19T11:00:00Z", command="planner start 4345b676"),
                   reply("m3", 7, 1, ts="2026-12-19T11:01:00Z"))
        self.assertEqual([r["task"] for r in self.record()], [None, "4345b676"])


class Picking(unittest.TestCase):
    """A set of sample tasks gets the expected surface, or the expected time when none has room."""
    LEARNED = {"org-a": {"5-hour": {"per_pct": 100_000}, "week": {"per_pct": 1_000_000}},
               "org-b": {"5-hour": {"per_pct": 100_000}, "week": {"per_pct": 1_000_000}}}

    def claude(self, name, org, fh, wk, wk_resets_h, reading_h=0.1):
        ws = [u.window("5-hour", fh, NOW + dt.timedelta(hours=2)), u.window("week", wk, NOW + dt.timedelta(hours=wk_resets_h))]
        return u.surface(name, "claude", ws, NOW - dt.timedelta(hours=reading_h), "test", NOW, account=name.split(":")[-1], org=org)

    def free(self, name, used, total=100, full_h=5):
        return u.surface(name, "free cloud", [u.window("day", 100 * used / total, NOW + dt.timedelta(hours=full_h), used=used,
                                                       total=total, unit="requests")], NOW, "test", NOW)

    def surfaces(self, a_week=50, b_week=50, a_5h=10, b_5h=10, groq_used=10):
        return [u.surface("local", "local", [], None, "test", NOW),
                self.free("groq:big", groq_used), self.free("gemini:flash", 50),
                self.claude("claude:cli:a", "org-a", a_5h, a_week, 100),
                self.claude("claude:desktop:A", "org-a", a_5h, a_week, 100),
                self.claude("claude:desktop:B", "org-b", b_5h, b_week, 20)]

    def pred(self, tokens, requests=2):
        return {"tokens": tokens, "low": tokens, "high": tokens, "cost": tokens * 8, "requests": requests, "basis": "test"}

    def pick(self, tokens, surfaces=None, **kw):
        return u.pick(self.pred(tokens), surfaces or self.surfaces(), self.LEARNED, NOW, **kw)

    def test_chat_goes_to_the_local_model(self):
        self.assertEqual(self.pick(5_000, kind="chat")["surface"], "local")

    def test_private_work_stays_local_even_as_code(self):
        r = self.pick(5_000, kind="code", private=True)
        self.assertIsNone(r["surface"])
        self.assertIn("may not", next(c["why"] for c in r["considered"] if c["surface"] == "claude:desktop:B"))

    def test_private_work_says_why_nothing_takes_it(self):
        self.assertIn("only this machine's model", self.pick(5_000, kind="code", private=True)["why"])

    def test_a_private_planner_task_is_picked_as_private(self):
        # `usage pick TASK`: the task's own flag (or its project's: privateFrom) makes it private, and its assignee
        # ("claude": who made it) doesn't pin it to a cloud model
        import contextlib
        import io
        task = {"id": "abcd1234-0000", "title": "t", "assignee": "claude", "privateFrom": "p1", "parentId": None}
        saved = (u.planner_tasks, u.readings, u.rates, u.records, u.estimates_by_task)
        u.planner_tasks, u.readings = (lambda: [task]), (lambda now=None: self.surfaces())
        u.rates, u.records, u.estimates_by_task = (lambda *a, **k: self.LEARNED), (lambda *a, **k: []), (lambda *a, **k: {})
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                u.main(["pick", "abcd1234", "--kind", "chat", "--json"])
            r = json.loads(out.getvalue())
        finally:
            u.planner_tasks, u.readings, u.rates, u.records, u.estimates_by_task = saved
        self.assertEqual((r["surface"], r["pin"]), ("local", None))
        self.assertTrue(all(c["why"].startswith("may not") for c in r["considered"] if c["surface"] != "local"))

    def test_a_chore_goes_to_the_free_model_with_the_most_left(self):
        self.assertEqual(self.pick(50_000, kind="chore")["surface"], "groq:big")
        self.assertEqual(self.pick(50_000, kind="chore", surfaces=self.surfaces(groq_used=90))["surface"], "gemini:flash")

    def test_a_pin_narrows_it(self):
        self.assertEqual(self.pick(50_000, kind="chore", pin="opencode:flash")["surface"], "gemini:flash")
        self.assertEqual(self.pick(50_000, kind="chore", pin="claude")["surface"], "claude:desktop:B")
        self.assertEqual(self.pick(50_000, kind="code", pin="claude:desktop:A")["surface"], "claude:desktop:A")

    def test_unattended_work_never_goes_to_a_desktop_app(self):
        names = [s["surface"] for s in self.surfaces()]
        desk = next(n for n in names if ":desktop:" in n)
        r = self.pick(50_000, kind="code", unattended=True)
        self.assertNotIn(":desktop:", r["surface"])
        self.assertIn("unattended", next(c["why"] for c in r["considered"] if c["surface"] == desk))
        # a pin to a desktop account goes to a CLI (that account's when it has one)
        r = self.pick(50_000, kind="code", unattended=True, pin=desk)
        self.assertTrue(r["surface"].startswith("claude:cli:"), r)
        self.assertEqual(u.unattended_pin("claude:desktop:Sam", [{"surface": "claude:cli:sam"}]), "claude:cli:sam")
        self.assertEqual(u.unattended_pin("openai:desktop:work", [{"surface": "claude:cli:sam"}]), "openai")

    def test_a_surface_it_failed_on_is_avoided(self):
        first = self.pick(50_000, kind="chore")["surface"]
        again = self.pick(50_000, kind="chore", avoid={first})
        self.assertNotEqual(again["surface"], first)
        self.assertIn("tried already", next(c["why"] for c in again["considered"] if c["surface"] == first))

    def test_a_pin_to_one_local_model_is_the_local_surface(self):
        local = {"surface": "local", "kind": "local", "windows": []}
        self.assertTrue(u.can_do(local, "read", pin="local:qwen3:8b"))
        self.assertFalse(u.can_do(local, "chore", pin="local:qwen3:8b"))

    def test_code_goes_to_the_account_whose_week_would_go_unused(self):
        # same week left, B resets in 20h and A in 100h: use B's before it resets
        self.assertEqual(self.pick(100_000, kind="code")["surface"], "claude:desktop:B")
        # B nearly spent: A, and its CLI before its desktop app (the system can start the CLI)
        self.assertEqual(self.pick(100_000, kind="code", surfaces=self.surfaces(b_week=97))["surface"], "claude:cli:a")

    def test_a_stale_reading_comes_after_a_fresh_one(self):
        ss = self.surfaces()
        ss[-1] = self.claude("claude:desktop:B", "org-b", 10, 50, 20, reading_h=12)
        self.assertTrue(ss[-1]["stale"])
        self.assertEqual(self.pick(100_000, kind="code", surfaces=ss)["surface"], "claude:cli:a")

    def test_no_room_gives_the_earliest_reset_that_fits(self):
        # 1M tokens × 8 × 1.5 = 12M cost = 120 % of 5 hours: too big anywhere
        self.assertIn("split", self.pick(1_000_000, kind="code")["why"])
        # 500k → 60 % of 5 hours: neither account's 5-hour has that left; both reset in 2h
        r = self.pick(500_000, kind="code", surfaces=self.surfaces(a_5h=70, b_5h=80))
        self.assertIsNone(r["surface"])
        self.assertEqual(u.at(r["when"]), NOW + dt.timedelta(hours=2))
        # B's week has 5 % left (needs 6 %): B waits for its week (20h), A for its 5 hours (2h) → A at 2h
        r = self.pick(500_000, kind="code", surfaces=self.surfaces(a_5h=70, b_week=95))
        self.assertEqual((r["then"], u.at(r["when"])), ("claude:cli:a", NOW + dt.timedelta(hours=2)))

    def test_an_out_account_waits_for_its_reset(self):
        ss = [self.claude("claude:cli:a", "org-a", 100, 60, 100)]
        r = self.pick(10_000, kind="code", surfaces=ss)
        self.assertEqual((r["surface"], r["then"], u.at(r["when"])), (None, "claude:cli:a", NOW + dt.timedelta(hours=2)))


class ChoresNeedRoomPerMinute(Picking):
    def test_a_free_model_with_a_small_minute_limit_cant_take_a_chore(self):
        small = u.surface("groq:small", "free cloud", [u.window("day", 1, NOW, used=1, total=100, unit="requests"),
                                                        u.window("minute", 0, None, used=0, total=8000, unit="tokens")], NOW, "t", NOW)
        self.assertFalse(u.can_do(small, "chore"))
        self.assertTrue(u.can_do(small, "chat"))
        self.assertEqual(self.pick(50_000, kind="chore", surfaces=[small, *self.surfaces()[2:]])["surface"], "gemini:flash")


class Infer(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        proj = self.tmp / "projects" / "-x"
        proj.mkdir(parents=True)
        self.roots = [self.tmp / "projects"]
        self.run_ = lambda ref: [{"kind": "claude", "ref": ref, "in": 5, "out": 1, "task": None}]
        for ref in ("a", "b", "c"):
            (proj / f"{ref}.jsonl").write_text(json.dumps({"cwd": str(self.tmp), "timestamp": "2026-12-20T10:00:00Z"}) + "\n"
                                               + json.dumps({"cwd": str(self.tmp), "timestamp": "2026-12-20T11:00:00Z"}) + "\n")

    def tasks(self, ref, log):
        return u.infer(self.run_(ref), roots=self.roots, git=lambda args, cwd: log)[0]

    def test_one_task_in_the_commits_names_the_session(self):
        self.assertEqual(self.tasks("a", "fix it\n\nPlanner: 44bc7262\n\0again\n\nPlanner: 44BC7262\n\0")[1], "44bc7262")

    def test_several_tasks_or_none_is_unknown_never_a_guess(self):
        self.assertIsNone(self.tasks("b", "x\n\nPlanner: 44bc7262\n\0y\n\nPlanner: dc5df83e\n\0")[1])
        self.assertIsNone(self.tasks("c", "no trailer here\n\0")[1])

    def test_a_session_with_some_spend_on_a_task_is_left_alone(self):
        runs = [{"kind": "claude", "ref": "a", "in": 1, "out": 1, "task": "44bc7262"}, *self.run_("a")]
        self.assertEqual(u.infer(runs, roots=self.roots, git=lambda *a: "Planner: dc5df83e\n"), [])

    def test_a_missing_transcript_is_unknown(self):
        self.assertEqual(u.infer(self.run_("zz"), roots=self.roots)[0][1:], (None, "no transcript"))
