"""agent_desk: theme, windows and Settings, screenshots, text, usage and handoff as cards
(python3 -m unittest test_agent_desk)."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_desk as d

USAGE_NOW = {"at": "2026-12-21T08:00:00-08:00", "surfaces": [
    {"surface": "claude:cli:alpha", "kind": "claude", "account": "alpha", "available": True, "windows": [
        {"window": "5-hour", "used_pct": 6.0, "resets": "2026-12-21T20:27:57+00:00", "estimated": True}]},
    {"surface": "gemini:gemini-3.8-flash", "kind": "free cloud", "account": None, "available": True, "windows": [
        {"window": "day", "used_pct": None, "used": 2, "unit": "requests"}]},
    {"surface": "local", "kind": "local", "available": True, "windows": [], "note": "always there"}]}
PICK = {"surface": "claude:cli:alpha", "why": "has room", "prediction": {"tokens": 239146},
        "considered": [{"surface": "local", "fit": False, "why": "can't: code"}, {"surface": "claude:cli:alpha", "fit": True, "why": "has room"}]}
HANDOFF = {"choice": {"surface": "groq:openai/gpt-oss-120b", "why": "free and has room", "prediction": {"tokens": 4000}},
           "route": {"how": "agent"}, "ok": True, "ref": "c7d2a19e"}


def fake_run(answers):
    """run() standing in for the commands: the first argv words → stdout."""
    def run(*argv, timeout=20):
        for key, out in answers.items():
            if list(argv[:len(key)]) == list(key):
                return mock.Mock(stdout=out if isinstance(out, str) else json.dumps(out), returncode=0)
        raise OSError(f"no {argv}")
    return run


class Themes(unittest.TestCase):
    def setUp(self):
        self.design = Path(tempfile.mkdtemp())
        (self.design / "themes").mkdir()
        (self.design / "tokens.toml").write_text('[color]\ndesktop = "#0b0b0c"\nsurface = "#1e1e21"\ntext = "#f4f4f5"\n'
                                                 '[status]\ngood = "#4ade80"\nwarn = "#e3b341"\nbad = "#e06c75"\ninfo = "#7aa2f7"\n')
        (self.design / "themes" / "oasis.toml").write_text('[meta]\nscheme = "light"\n[color]\ndesktop = "#f3fbfc"\nbrand = "#2397a9"\n')
        p = mock.patch.object(d, "DESIGN", self.design)
        p.start()
        self.addCleanup(p.stop)

    def test_which_calls(self):
        self.assertEqual(d.theme_change("ui-theme", ["oasis"]), "oasis")
        self.assertIsNone(d.theme_change("ui-theme", ["list"]))
        self.assertIsNone(d.theme_change("ui-theme", ["set-color", "color.text", "#ffffff"]))
        self.assertEqual(d.theme_change("settings__setTheme", {"name": "nord"}), "nord")
        self.assertTrue(d.theme_list("ui-theme", ["list"]))
        self.assertTrue(d.theme_list("ui-theme", []))   # bare: it only prints the current one
        self.assertFalse(d.theme_list("ui-theme", ["colors"]))

    def test_swatches_from_the_theme_files(self):
        self.assertEqual(d.swatch("mono")["colors"][:4], ["#0b0b0c", "#1e1e21", "#f4f4f5", "#f4f4f5"])   # accent: the text
        o = d.swatch("oasis")
        self.assertEqual((o["colors"][0], o["colors"][3], o["dark"]), ("#f3fbfc", "#2397a9", False))

    def test_a_change_and_a_list(self):
        c = d.theme_card("t", "oasis", "mono")
        self.assertEqual(([t["name"] for t in c["themes"]], c["before"], c["current"]), (["mono", "oasis"], "mono", "oasis"))
        lst = d.theme_card("act-1", "mono", pick=True)
        self.assertEqual(([t["name"] for t in lst["themes"]], lst["canPick"]), (["mono", "oasis"], True))
        self.assertIsNone(d.theme_card("t", "gone"))   # no such theme file: no card


class Windows(unittest.TestCase):
    def test_window_and_its_show_card(self):
        w = d.window_action("ui-window", ["open", "settings", "--at", "usage"])
        self.assertEqual(d.window_labels(w)[1], "Opened Settings at Usage")
        self.assertEqual(d.show_card(w, "s")["target"], "usage")
        self.assertIsNone(d.show_card(d.window_action("ui-window", ["open", "chrome"]), "s"))   # nothing to reopen it with
        self.assertIsNone(d.window_action("ui-window", ["list"]))

    def test_settings_changes(self):
        s = d.settings_action("settings__setVolume", {"id": "x", "percent": 40})
        self.assertEqual((d.settings_labels(s, {"id": "x", "percent": 40})[1], d.settings_show(s, "p")["target"]), ("Set volume to 40%", "sound"))
        self.assertEqual(d.settings_labels(d.settings_action("settings__connectWifi", {}), {"ssid": "Home"})[1], "Connected Wi-Fi Home")
        self.assertIsNone(d.settings_action("settings__setTheme", {"name": "x"}))   # a theme card instead
        self.assertIsNone(d.settings_action("settings__readNetwork", {}))


class Media(unittest.TestCase):
    def test_a_screenshot(self):
        f = Path(tempfile.mkdtemp()) / "shot.png"
        f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
        self.assertEqual(d.shot_path(f"{f}\n"), str(f))
        self.assertIsNone(d.shot_path("/nowhere/x.png\n"))
        with mock.patch.object(d, "thumb", return_value=None), mock.patch.object(d, "probe", return_value=(2560, 1440, None)):
            c = d.media_card(str(f), "m", "the whole screen")
        self.assertEqual((c["media"], c["width"], c["size"], c["of"]), ("image", 2560, 108, "the whole screen"))

    def test_a_recording_starts(self):
        self.assertEqual(d.recording("recording → /home/x/Videos/Recordings/a.mp4 (run ui-record again to stop)"), "/home/x/Videos/Recordings/a.mp4")
        c = d.recording_card("act-1", "2026-12-21T08:00:00-08:00", d.media_of(["--window"]))
        self.assertEqual((c["state"], c["canStop"], c["of"]), ("recording", True, "the focused window"))

    def test_text_read_or_heard(self):
        self.assertEqual(d.quote_card("ui-ocr", [], "Error: in use\n", "q")["source"], "window")
        self.assertEqual(d.quote_card("ui-ocr", ["/tmp/a.png"], "x", "q")["from"], "/tmp/a.png")
        self.assertIsNone(d.quote_card("ui-listen", [], "listening\n", "q"))   # it started listening: nothing heard yet
        self.assertEqual(d.quote_card("ui-listen", [], "Remind me on Friday.\n", "q")["source"], "mic")


class Usage(unittest.TestCase):
    def test_now(self):
        with mock.patch.object(d, "run", fake_run({("usage", "now"): USAGE_NOW})):
            c = d.usage_card("now", ["now"], "u")
        self.assertEqual([u["surface"] for u in c["surfaces"]], ["claude:cli:alpha", "gemini:gemini-3.8-flash", "local"])
        self.assertEqual(c["surfaces"][0]["windows"][0]["pct"], 6.0)
        line = d.usage_line(c)
        self.assertIn("claude:cli:alpha: ready; 5-hour 6%", line)
        self.assertIn("day 2 requests used", line)

    def test_pick(self):
        with mock.patch.object(d, "run", fake_run({("usage", "now"): USAGE_NOW, ("usage", "pick"): PICK})):
            c = d.usage_card("pick", ["pick", "8310"], "u", lambda ref: {"id": "83103508", "title": "Cards"})
        self.assertEqual((c["pick"]["surface"], c["pick"]["tokens"], c["task"]["title"]), ("claude:cli:alpha", 239146, "Cards"))
        self.assertEqual([u["surface"] for u in c["surfaces"]], ["claude:cli:alpha"])   # the ones that could take it

    def test_spent_is_a_chart(self):
        spent = {"surface": {"local:qwen3:8b": {"in": 4000, "out": 1000}, "claude:cli:alpha": {"in": 90000, "out": 10000}}}
        with mock.patch.object(d, "run", fake_run({("usage", "spent"): spent})):
            c = d.spent_card(["spent", "--since", "7"], "s")
        self.assertEqual((c["kind"], c["title"]), ("chart", "Tokens used, last 7 days"))
        self.assertEqual(c["series"][0]["data"][0], {"x": "claude:cli:alpha", "y": 100.0})


class Handoff(unittest.TestCase):
    def test_the_card(self):
        self.assertTrue(d.handoff("handoff", ["5b1e04c2"]))
        self.assertIsNone(d.handoff("handoff", ["run"]))
        self.assertEqual(d.with_json(["x"]), ["x", "--json"])
        c = d.handoff_card(json.dumps(HANDOFF), "h", {"id": "5b1e04c2", "title": "Summarise"})
        self.assertEqual((c["surface"], c["how"], c["conversation"], c["tokens"]), ("groq:openai/gpt-oss-120b", "agent", "c7d2a19e", 4000))
        waits = d.handoff_card(json.dumps({"choice": {"surface": None, "why": "none has room"}}), "h", {"id": "x"})
        self.assertEqual(d.handoff_line(waits), "not handed off: none has room")
        self.assertIsNone(d.handoff_card("not json", "h", {"id": "x"}))


class InATurn(unittest.TestCase):
    def turn(self, tool, args, output, said="Done.", **patches):
        import test_agent
        t = test_agent.Base()
        t.setUp()
        fake = t.gate

        async def gate(req):
            if req["op"] == "call" and req.get("tool") == tool:
                await fake(req)
                return {"status": "ok", "tier": "read", "output": output, "exit": 0}
            return await fake(req)
        t.gate = gate
        a = t.agent(("Let me.", [test_agent.run("run_tool", tool, args=args)]), (said, []))
        with mock.patch.multiple(d, **patches) if patches else mock.patch.object(d, "HOME", d.HOME):
            conv = asyncio.run(a.send("do it", t.emit))
        t.doCleanups()
        heard = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        return a, conv, conv["shown"][-1]["cards"], heard

    def test_usage_now_is_rings(self):
        _, _, cards, heard = self.turn("usage", "now", "local ready …", run=fake_run({("usage", "now"): USAGE_NOW}))
        self.assertEqual([c["kind"] for c in cards], ["usage"])
        self.assertTrue(heard.startswith("SHOWN"))
        self.assertIn("5-hour 6%", heard)

    def test_sessions_ls_is_a_sessions_card(self):
        listing = {"at": "2026-12-22T09:00:00+00:00", "sessions": [
            {"id": "2af9c9ac-1111", "kind": "agent", "surface": "assistant", "title": "what are your capabilities?", "state": "working", "model": "qwen3:8b", "lastAt": "2026-12-22T09:00:00Z", "activity": [{"text": "x"}], "transcript": "/t"},
            {"id": "a98684f3-4734", "kind": "claude", "surface": "app", "title": "Refs", "task": "adbd04ca", "account": "Alpha", "state": "waiting", "model": "claude-sonnet-5-5", "waiting": 2, "messageIds": ["9aff740a", "55556666"]}]}
        _, _, cards, heard = self.turn("sessions", "ls", "session:2af9c9ac ...", run=fake_run({("sessions", "ls"): listing, ("message", "ls"): [
            {"id": "9aff740a", "text": "later", "from": "claude", "to": "thread:alpha", "state": "queued"},
            {"id": "55556666", "text": "also", "from": "owner", "to": "task:adbd04ca", "state": "held"},
            {"id": "77778888", "text": "not for these", "from": "owner", "to": "task:99999999", "state": "held"}]}))
        self.assertEqual([c["kind"] for c in cards], ["sessions"])
        self.assertEqual([m["id"] for m in cards[0]["messages"]], ["9aff740a", "55556666"])   # only the ones its rows name
        self.assertEqual([x["id"] for x in cards[0]["sessions"]], ["2af9c9ac-1111", "a98684f3-4734"])
        self.assertEqual(cards[0]["sessions"][1]["waiting"], 2)   # the messages waiting for it ride on the row
        self.assertNotIn("activity", cards[0]["sessions"][0])   # the card carries the row, not the steps
        self.assertTrue(heard.startswith("SHOWN"))
        self.assertIn("session:a98684f3 waiting claude-sonnet-5-5 Alpha Refs", heard)

    def test_sessions_card_passes_the_history_flags_on(self):
        seen = []
        def run(*argv, timeout=20):
            seen.append(list(argv))
            return mock.Mock(stdout='{"sessions": []}', returncode=0)
        with mock.patch.object(d, "run", run):
            d.sessions_card("c1", ["ls"])
            d.sessions_card("c2", ["ls", "--recent"])
        self.assertNotIn("--recent", seen[0])
        self.assertIn("--recent", seen[1])

    def test_sessions_show_stays_text(self):
        self.assertFalse(d.sessions_sub("sessions", ["show", "a98684f3"]))
        self.assertTrue(d.sessions_sub("sessions", ["ls", "--minutes", "30"]))

    def test_an_empty_read_is_said_so(self):
        _, _, cards, heard = self.turn("ui-ocr", "/home/x/a.png", "", said="No text was read.")
        self.assertEqual(cards, [])
        self.assertIn("never make any up", heard)

    def test_text_read_is_quoted(self):
        _, _, cards, heard = self.turn("ui-ocr", "--window", "Port 11434 is already in use\n", said="It's in use.")
        self.assertEqual([(c["kind"], c["text"]) for c in cards], [("quote", "Port 11434 is already in use")])
        self.assertIn("Port 11434", heard)   # the model reads it too: it answers about it

    def test_a_recording_stops_from_its_card(self):
        a, conv, cards, _ = self.turn("ui-record", "--window", "recording → /home/x/Videos/Recordings/a.mp4 (run ui-record again to stop)")
        [rec] = cards
        self.assertTrue(rec["id"].startswith("act-") and rec["state"] == "recording")

        async def gate(req):   # Stop: ui-record again, which prints the file
            return {"status": "ok", "output": "/home/x/Videos/Recordings/a.mp4\n"}
        a.gate = gate
        with mock.patch.object(d, "shot_path", return_value="/home/x/Videos/Recordings/a.mp4"), \
                mock.patch.object(d, "media_card", side_effect=lambda p, i, of=None: {"kind": "media", "id": i, "media": "video", "state": "done", "path": p}):
            r = asyncio.run(a.build_answer(conv["id"], rec["id"], "stop"))
        self.assertEqual((r["status"], r["card"]["state"], r["card"]["id"]), ("ok", "done", rec["id"]))


if __name__ == "__main__":
    unittest.main()
