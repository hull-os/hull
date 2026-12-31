"""agent_cards: the card a call becomes, from its command's `card` lines (python3 -m unittest test_agent_cards)."""
import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import agent_cards as c


def rules(*lines):
    return {"cards": [c.parse_line(l)[0] for l in lines]}


class Grammar(unittest.TestCase):
    def test_lines(self):
        self.assertEqual(c.parse_line("card: drives")[0], {"when": None, "kind": "drives"})
        self.assertEqual(c.parse_line("card mount, unmount: action drives")[0],
                         {"when": ["mount", "unmount"], "kind": "action", "holds": "drives"})
        self.assertEqual(c.parse_line("card colors: -")[0], {"when": ["colors"], "kind": None})
        r, _ = c.parse_line("card: action — Setting the volume to {1} / Set the volume to {1} / Couldn't set the volume")
        self.assertEqual(r["labels"], ["Setting the volume to {1}", "Set the volume to {1}", "Couldn't set the volume"])
        self.assertEqual(c.parse_line("tier: do"), (None, None))   # not a card line

    def test_mistakes_are_named(self):
        for line, says in (("card: pie", "unknown kind"), ("card: drives files", "only an action holds"),
                           ("card: action pie", "can't hold"), ("card: drives — a / b / c", "only an action card has words"),
                           ("card: action — Doing / Done", "three of them"), ("card: action — Doing {x} / Done / Failed", "unknown {x}")):
            r, problem = c.parse_line(line)
            self.assertIsNone(r, line)
            self.assertIn(says, problem, line)


class Matching(unittest.TestCase):
    THEME = rules("card list, -: theme", "card colors, set-color: -", "card: action theme")

    def test_first_argument_then_the_plain_line(self):
        self.assertEqual(c.rule(self.THEME, ["list"])["kind"], "theme")
        self.assertEqual(c.rule(self.THEME, [])["kind"], "theme")             # `-`: no arguments
        self.assertIsNone(c.rule(self.THEME, ["set-color", "x", "#fff"]))      # `-`: the plain result
        self.assertEqual(c.rule(self.THEME, ["oasis"])["holds"], "theme")     # every other call
        self.assertIsNone(c.rule({"cards": []}, ["x"]))                       # declares none
        self.assertIsNone(c.rule({}, ["x"]))
        self.assertTrue(c.wants(self.THEME, ["nord"], "action", "theme"))
        self.assertFalse(c.wants(self.THEME, ["nord"], "action", "files"))

    def test_words_take_the_arguments(self):
        r = c.rule(rules("card: action — Setting the volume to {1}% / Set the volume to {1}% / Couldn't set the volume"), ["40"])
        self.assertEqual(c.words(r, ["40"]), ("Setting the volume to 40%", "Set the volume to 40%", "Couldn't set the volume"))
        self.assertIsNone(c.words(c.rule(rules("card: action files"), ["x"]), ["x"]))


class InATurn(unittest.TestCase):
    def turn(self, entry, args, output="ok\n", patches=()):
        import test_agent
        t = test_agent.Base()
        t.setUp()
        for p in patches:   # after Base's own patches, which they replace
            p.start()
            t.addCleanup(p.stop)
        fake = t.gate

        async def gate(req):
            if req["op"] == "catalogue":
                return {"status": "ok", "tools": test_agent.with_cards(test_agent.CATALOGUE) + [entry]}
            if req.get("tool") == entry["id"] and req["op"] in ("check", "call"):
                return {"status": "ok", "tier": entry["tier"], "output": output, "exit": 0, **({"id": "a3"} if req["op"] == "call" else {})}
            return await fake(req)
        t.gate = gate
        a = t.agent(("Let me.", [test_agent.run("run_tool", entry["id"], args=args)]), ("Done.", []))
        conv = asyncio.run(a.send("do it", t.emit))
        t.doCleanups()
        return conv["shown"][-1]["cards"]

    def test_a_new_command_gets_an_action_card_from_its_header_alone(self):
        e = {"id": "ui-volume", "kind": "command", "tier": "do", "summary": "set the volume", "callable": True,
             **rules("card: action — Setting the volume to {1}% / Set the volume to {1}% / Couldn't set the volume")}
        [card] = self.turn(e, "40")
        self.assertEqual((card["kind"], card["state"], card["doneLabel"]), ("action", "done", "Set the volume to 40%"))

    def test_a_known_kind_on_another_command(self):
        e = {"id": "disk-report", "kind": "command", "tier": "read", "summary": "the disks", "callable": True, **rules("card: drives")}
        disks = [{"name": "sda", "path": "/dev/sda", "size": 1000, "type": "disk", "children": []}]
        import agent_drives
        cards = self.turn(e, "", patches=(mock.patch.object(agent_drives, "disks", return_value=disks),))
        self.assertEqual([x["kind"] for x in cards], ["drives"])

    def test_no_declaration_no_card(self):
        e = {"id": "sys-disks-2", "kind": "command", "tier": "read", "summary": "the disks", "callable": True}
        self.assertEqual([x["kind"] for x in self.turn(e, "")], ["result"])


MAP = Path.home() / ".config" / "ui" / "build" / "map.json"


@unittest.skipUnless(MAP.exists() and os.environ.get("HOME", "").startswith("/home/"), "the live system map (not in a build)")
class Headers(unittest.TestCase):
    def test_the_tests_declare_what_the_headers_do(self):
        import test_agent
        live = {e["name"]: e.get("cards") or [] for e in json.loads(MAP.read_text())["commands"]}
        for name, lines in test_agent.CARD_LINES.items():
            self.assertEqual([c.parse_line(l)[0] for l in lines], live.get(name), name)
        declared = {n for n, cs in live.items() if cs}
        self.assertEqual(declared - set(test_agent.CARD_LINES), set(), "a header declares a card the tests don't know")


if __name__ == "__main__":
    unittest.main()
