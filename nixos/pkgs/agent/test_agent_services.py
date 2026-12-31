"""agent_services: services and health checks as cards (python3 -m unittest test_agent_services)."""
import asyncio
import unittest
from unittest import mock

import agent_services as a

UNIT = {"name": "ollama", "scope": "system", "state": "failed", "description": "ollama: Server for local models",
        "since": "2026-12-21T07:32:08-08:00", "logs": [{"text": "listen tcp: address already in use", "level": "error"}],
        "canRestart": True}

SYSTEM_CHECK = """System
  \x1b[32m✓\x1b[0m /etc/nixos → ~/system/nixos
  \x1b[32m✓\x1b[0m local model ready (Ollama, qwen3:8b)
  \x1b[31m✗\x1b[0m Ollama not answering on localhost:11434
      → systemctl status ollama (needs /mnt/backup mounted)
Repo
  \x1b[33m!\x1b[0m 2 uncommitted change(s) in ~/system
      → git -C ~/system status

1 problem(s).
"""
SYSBUILD_CHECK = """PROBLEM  Root disk space: 15 GB free (14%)
ok       NTFS drive (~/GitHub): mounted, 166 GB free (44%)
ok       System services: nothing failed
"""


class Services(unittest.TestCase):
    def test_which_calls(self):
        self.assertEqual(a.named("sys-service", ["status", "ollama"]), "ollama")
        self.assertIsNone(a.named("sys-service", ["logs", "ollama"]))
        self.assertEqual(a.action("sys-service", ["restart", "ollama"]), "restart")
        self.assertIsNone(a.action("sys-service", ["restart", "ollama", "--dry-run"]))   # a plan, not an action
        self.assertTrue(a.is_check("system-check", []))
        self.assertTrue(a.is_check("sysbuild", ["check"]))
        self.assertFalse(a.is_check("sysbuild", ["status"]))

    def test_the_card(self):
        c = a.card(UNIT, "svc-1")
        self.assertEqual((c["kind"], c["state"], c["description"]), ("service", "failed", "Server for local models"))
        self.assertIn("address already in use", a.service_line(c))

    def test_restart_holds_the_service(self):
        c = a.action_card("restart", ["restart", "ollama"], True, "", "c", "i", UNIT | {"state": "running"})
        self.assertEqual((c["doneLabel"], c["card"]["state"], c["card"]["canRestart"]), ("Restarted ollama", "running", False))
        bad = a.action_card("stop", ["stop", "ollama"], False, "refused", "c", "i", None)
        self.assertEqual((bad["state"], bad["failedLabel"]), ("failed", "Couldn't stop ollama"))
        self.assertNotIn("card", bad)


class Checks(unittest.TestCase):
    def test_system_check(self):
        ks = a.checks("system-check", SYSTEM_CHECK)
        self.assertEqual([k["state"] for k in ks], ["pass", "pass", "fail", "warn"])
        self.assertEqual(ks[1], {"label": "local model ready", "detail": "Ollama, qwen3:8b", "state": "pass", "group": "System"})
        self.assertEqual(ks[2]["hint"], "systemctl status ollama (needs /mnt/backup mounted)")
        self.assertEqual(ks[3]["group"], "Repo")

    def test_sysbuild_check(self):
        ks = a.checks("sysbuild", SYSBUILD_CHECK)
        self.assertEqual(ks[0], {"label": "Root disk space", "state": "fail", "detail": "15 GB free (14%)"})
        self.assertEqual(ks[1]["label"], "NTFS drive (~/GitHub)")
        self.assertIsNone(a.checks_card("sysbuild", "sysbuild: a build is running: the checks run when it's done", "k"))

    def test_the_model_hears_the_problems(self):
        line = a.checks_line(a.checks_card("system-check", SYSTEM_CHECK, "k"))
        self.assertTrue(line.startswith("2 of 4 checks passed."))
        self.assertIn("FAILED: Ollama not answering", line)
        self.assertNotIn("/etc/nixos", line)


class InATurn(unittest.TestCase):
    def turn(self, call, reply_output, said, **patch):
        import test_agent
        t = test_agent.Base()
        t.setUp()
        fake = t.gate

        async def gate(req):
            if req["op"] == "call" and req.get("tool") == call[0]:
                await fake(req)
                return {"status": "ok" if not reply_output[1] else "error", "tier": "read", "output": reply_output[0],
                        "exit": reply_output[1], **({"id": "a5"} if call[0] == "sys-service" and call[1][0] != "status" else {})}
            return await fake(req)
        t.gate = gate
        a_ = t.agent(("Let me look.", [test_agent.run("run_tool", call[0], args=call[1])]), (said, []))
        with mock.patch.object(a, "service", **patch):
            conv = asyncio.run(a_.send("how is it?", t.emit))
        t.doCleanups()
        heard = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        return conv["shown"][-1]["cards"], heard

    def test_a_failed_service_is_a_card(self):
        cards, heard = self.turn(("sys-service", ["status", "ollama"]), ("● ollama.service … failed", 3), "It failed.", return_value=UNIT)
        self.assertEqual([c["kind"] for c in cards], ["service"])
        self.assertTrue(cards[0]["id"].startswith("svc-"))   # the window answers its Restart through build_answer
        self.assertTrue(heard.startswith("SHOWN"))

    def test_a_check_with_problems_is_a_checklist(self):
        cards, heard = self.turn(("system-check", []), (SYSTEM_CHECK, 1), "One problem.", side_effect=OSError)
        self.assertEqual([c["kind"] for c in cards], ["checks"])
        self.assertIn("FAILED: Ollama", heard)


if __name__ == "__main__":
    unittest.main()
