"""Tests for agentd: the gate (tiers, lower tiers, never-read, undeclared, apps), running commands and MCP tools,
the socket, the audit log and the MCP front. A made-up map, fake commands and a tiny fake MCP server: nothing real
is run. Run: python3 -m unittest test_agentd (in nixos/pkgs/agentd)."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import agentd

FAKE_MCP = textwrap.dedent('''
    import json, sys
    for line in sys.stdin:
        m = json.loads(line)
        if "id" not in m: continue
        meth = m["method"]
        if meth == "initialize": r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
        elif meth == "tools/list": r = {"tools": [{"name": "status", "inputSchema": {}}, {"name": "stream", "inputSchema": {}}]}
        elif meth == "tools/call": r = {"content": [{"type": "text", "text": "called " + m["params"]["name"] + " " + json.dumps(m["params"]["arguments"])}]}
        else: r = {}
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
''')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        agentd.AUDIT = self.tmp / "state" / "audit.jsonl"
        agentd.APPROVAL_TIMEOUT = 0.3
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        x, items = self.tmp / "x", self.tmp / "items"
        x.write_text("a")
        for name, body in {"say-hi": 'echo "hi $*"',
                           # like planner naming a private task: it says its output stays on this machine
                           "private-read": 'echo "the secret plan"; [ "$1" = quiet ] || echo "names a private task" > "$AGENTD_LOCAL_ONLY_FILE"',
                           "env-read": 'echo "claudecode=${CLAUDECODE:-unset}"', "make-change": 'echo "changed $*"',
                           "danger": 'echo "ran danger" > ' + str(self.tmp / "danger-ran"),
                           "get-x": f'cat {x}',
                           "set-x": f'[ "$1" = reset ] && v=a || v="$1"; printf %s "$v" > {x}',
                           "add-item": f'echo "$(date +%N) $FILEOP_BY $1" >> {items}',
                           "help-item": 'echo "usage: help-item NAME"',
                           "last-item": f'grep " $1 " {items} | tail -1 | cut -d" " -f1',
                           "rm-item": f'grep -v "^$1 " {items} > {items}.new; mv {items}.new {items}',
                           "wipe": '[ "$1" = --dry-run ] || { echo WIPED > ' + str(self.tmp / "wiped") + '; exit 0; }; shift; '
                                   '[ "$1" = sys ] && { echo "refused: system disk" >&2; exit 2; }; '
                                   'echo "plan for $1"; echo "  ERASES everything on $1"'}.items():
            p = bin_ / name
            p.write_text(f"#!/bin/sh\n{body}\n")
            p.chmod(0o755)
        (self.tmp / "fake_mcp.py").write_text(FAKE_MCP)
        door = bin_ / "door"
        door.write_text(f"#!{sys.executable}\n" + textwrap.dedent('''
            import json, sys
            cmd, args = sys.argv[1], json.loads(sys.argv[2])
            if cmd == "broken": print(json.dumps({"error": "it broke"})); sys.exit(1)
            print(json.dumps({"ok": {"cmd": cmd, "args": args}}))
        '''))
        door.chmod(0o755)
        sysbin = self.tmp / "sysbin"  # stands in for /run/current-system/sw/bin
        sysbin.mkdir()
        for prog in ("ls", "cat", "head", "tail", "wc", "grep", "find", "echo", "sort", "uniq", "git", "bash", "rm", "touch", "df", "which", "uptime", "date"):
            if real := shutil.which(prog):
                (sysbin / prog).symlink_to(real)
        agentd.SHELL_BIN = str(sysbin)
        self.map = self.tmp / "map.json"
        self.map.write_text(json.dumps({
            "commands": [
                {"name": "say-hi", "summary": "say hi", "tier": "read", "tiers": {}, "touches": [], "live": str(bin_ / "say-hi")},
                {"name": "private-read", "summary": "private", "tier": "read", "tiers": {}, "touches": [], "live": str(bin_ / "private-read")},
                {"name": "env-read", "summary": "env", "tier": "read", "tiers": {}, "touches": [], "live": str(bin_ / "env-read")},
                {"name": "make-change", "summary": "change", "tier": "do", "tiers": {}, "touches": [], "live": str(bin_ / "make-change")},
                {"name": "danger", "summary": "hard to undo", "tier": "apply", "tiers": {"read": ["status", "(no args)"], "do": ["undo"]},
                 "touches": ["network"], "live": str(bin_ / "danger")},
                {"name": "peek", "summary": "screen", "tier": "read", "tiers": {}, "touches": ["screen"], "live": str(bin_ / "say-hi")},
                {"name": "agentd", "summary": "itself", "tier": "do", "tiers": {}, "touches": [], "live": "agentd"},
                {"name": "get-x", "summary": "x", "tier": "read", "tiers": {}, "touches": [], "live": str(bin_ / "get-x")},
                {"name": "set-x", "summary": "set x", "tier": "do", "tiers": {}, "touches": [], "live": str(bin_ / "set-x"),
                 "undo": [{"when": ["reset"], "run": "-"}, {"when": None, "run": "set-x {before}"}], "before": "get-x"},
                {"name": "add-item", "summary": "add", "tier": "do", "tiers": {}, "touches": [], "live": str(bin_ / "add-item"),
                 "undo": [{"when": None, "run": "rm-item {after}"}], "after": "last-item {by}"},
                {"name": "help-item", "summary": "changes nothing", "tier": "do", "tiers": {}, "touches": [], "live": str(bin_ / "help-item"),
                 "undo": [{"when": None, "run": "rm-item {after}"}], "after": "last-item {by}"},
                {"name": "last-item", "summary": "last", "tier": "read", "tiers": {}, "touches": [], "live": str(bin_ / "last-item")},
                {"name": "rm-item", "summary": "rm", "tier": "do", "tiers": {}, "touches": [], "live": str(bin_ / "rm-item")},
                {"name": "wipe", "summary": "wipe", "tier": "apply", "tiers": {"read": ["--dry-run"]}, "touches": [],
                 "live": str(bin_ / "wipe"), "dry_run": "wipe --dry-run {args}"},
            ],
            "apps": {"settings": {"tools": [{"name": "readMicLevels", "description": "levels", "tier": "read", "touches": ["mic"]}]},
                     "box": {"door": [str(door)], "tools": [
                         {"name": "readThing", "description": "read", "tier": "read", "api": "invoke thing_get"},
                         {"name": "setPower", "description": "power", "tier": "do", "api": "invoke power_set { on }"},
                         {"name": "joinNet", "description": "join", "tier": "do", "touches": ["secrets"], "api": "invoke net_join { ssid, password? }"},
                         {"name": "build", "description": "build", "tier": "apply", "api": "invoke sys_do { action: build } → sysbuild request"},
                         {"name": "setDownloads", "description": "n", "tier": "do", "api": "invoke sys_do { action: downloads, arg: N }"},
                         {"name": "breaks", "description": "x", "tier": "read", "api": "invoke broken"},
                         {"name": "odd", "description": "x", "tier": "read", "api": "calls something else"}]}},
            "mcp": {"fake": {"command": [sys.executable, str(self.tmp / "fake_mcp.py")], "tools": {
                "status": {"tier": "read", "tiers": {}, "touches": []},
                "stream": {"tier": "apply", "tiers": {"read": ["action status"]}, "touches": ["screen", "network"]}}}},
            "never_read": [{"path": "~/.ssh/**", "why": "keys"}, {"path": "**/.env", "why": "secrets"}],
            "shell": {"ls": {}, "cat": {}, "head": {}, "wc": {}, "echo": {}, "uniq": {"max_args": 1},
                      "df": {}, "which": {}, "uptime": {}, "date": {}, "tail": {},
                      "grep": {"deny": ["-r", "-R", "--recursive"]}, "find": {"deny": ["-exec", "-delete"]},
                      "sort": {"deny": ["-o", "--output"]}, "awk": {},  # awk: on the list but not installed here
                      "git": {"subcommands": ["status", "log", "show"], "deny": ["-c", "--output"]}},
        }))
        self.gate = agentd.Agentd(self.map)

    def call(self, tool, args, op="call", **extra):
        return asyncio.run(self.gate.handle({"op": op, "tool": tool, "args": args, "by": "test", **extra}))


class Gate(Base):
    def test_read_runs(self):
        r = self.call("say-hi", ["there"])
        self.assertEqual((r["status"], r["tier"], r["output"]), ("ok", "read", "hi there\n"))

    def test_do_runs_and_is_logged(self):
        r = self.call("make-change", ["x"])
        self.assertEqual((r["status"], r["tier"]), ("ok", "do"))
        log = [json.loads(l) for l in agentd.AUDIT.read_text().splitlines()]
        self.assertEqual((log[-1]["tool"], log[-1]["status"], log[-1]["by"]), ("make-change", "ok", "test"))

    def test_apply_unanswered_is_denied_and_does_not_run(self):
        r = self.call("danger", ["go"])
        self.assertEqual((r["status"], r["tier"], r["approval"]["via"]), ("denied", "apply", "timeout"))
        self.assertIn("danger go", r["approval"]["action"])
        self.assertFalse((self.tmp / "danger-ran").exists())
        self.assertEqual(self.gate.pending, {})

    def test_a_claimed_tier_is_ignored(self):
        r = asyncio.run(self.gate.handle({"op": "call", "tool": "danger", "args": ["go"], "tier": "read", "approved": True}))
        self.assertEqual((r["status"], r["tier"]), ("denied", "apply"))
        self.assertFalse((self.tmp / "danger-ran").exists())

    def test_shell_tricks_are_just_text(self):
        for trick in ("x; danger", "$(danger)", "`danger`", "x && danger", "x | danger"):
            r = self.call("say-hi", [trick])
            self.assertEqual((r["status"], r["output"]), ("ok", f"hi {trick}\n"), trick)
        self.assertFalse((self.tmp / "danger-ran").exists())
        # a read-tier first argument doesn't carry a dangerous rest: only `status` alone is read
        self.assertEqual(self.call("danger", ["status;", "go"])["tier"], "apply")

    def test_check_shows_the_request_without_holding(self):
        r = self.call("danger", ["go"], op="check")
        self.assertEqual(r["status"], "needs_approval")
        self.assertIn("danger go", r["request"]["action"])
        self.assertEqual(self.gate.pending, {})

    def test_lower_tier_needs_the_first_argument(self):
        self.assertEqual(self.call("danger", ["status"])["tier"], "read")
        self.assertEqual(self.call("danger", [])["tier"], "read")  # (no args)
        self.assertEqual(self.call("danger", ["undo"])["tier"], "do")
        self.assertEqual(self.call("danger", ["go", "status"])["tier"], "apply")  # only the first argument counts

    def test_never_read_refused(self):
        for args in (["~/.ssh/id_ed25519"], [str(Path.home() / ".ssh")], ["--file=~/.ssh/config"], ["projects/x/.env"]):
            r = self.call("say-hi", args)
            self.assertEqual(r["status"], "refused", args)
            self.assertIn("never-read", r["reason"])
        self.assertEqual(self.call("say-hi", ["projects/x/.env.example"])["status"], "ok")

    def test_never_read_through_a_symlink(self):
        link = self.tmp / "innocent"
        link.symlink_to(Path.home() / ".ssh")
        self.assertEqual(self.call("say-hi", [str(link / "id_rsa")])["status"], "refused")

    def test_undeclared_and_itself_refused(self):
        self.assertIn("not in the catalogue", self.call("rm", ["-rf", "/"])["reason"])
        self.assertEqual(self.call("agentd", ["serve"])["status"], "refused")

    def test_app_without_outside_door_refused(self):
        r = self.call("settings__readMicLevels", {})
        self.assertEqual(r["status"], "refused")
        self.assertIn("outside door", r["reason"])

    def test_local_only_touches(self):
        self.assertTrue(self.call("peek", [])["local_only"])
        self.assertFalse(self.call("say-hi", [])["local_only"])

    def test_a_command_can_keep_its_own_output_local(self):
        # planner, when its output names a private task, writes $AGENTD_LOCAL_ONLY_FILE (docs/local-agent.md → Privacy)
        flags = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "agentd" / "local-only"
        before = set(flags.glob("*"))   # the live agentd may be running a command meanwhile
        r = self.call("private-read", [])
        self.assertEqual((r["status"], r["local_only"]), ("ok", True))
        self.assertIn("names a private task", r["held_back"])
        r = self.call("private-read", ["quiet"])
        self.assertEqual((r["status"], r["local_only"]), ("ok", False))
        self.assertNotIn("held_back", r)
        self.assertLessEqual(set(flags.glob("*")), before)                 # each one is cleaned up

    def test_commands_dont_run_as_a_claude_session(self):
        os.environ["CLAUDECODE"] = "1"   # agentd started from a Claude session (tests): planner would hide private tasks
        try:
            self.assertEqual(self.call("env-read", [])["output"], "claudecode=unset\n")
        finally:
            del os.environ["CLAUDECODE"]

    def test_bad_argument_shapes_refused(self):
        self.assertEqual(self.call("say-hi", "a string")["status"], "refused")
        self.assertEqual(self.call("fake__status", ["a list"])["status"], "refused")

    def test_check_never_runs(self):
        r = self.call("make-change", ["x"], op="check")
        self.assertEqual((r["status"], r["would"]), ("ok", "run"))
        self.assertFalse(agentd.AUDIT.exists())


class HarnessGate(Base):
    """agentd gate: Claude Code's and Codex's PreToolUse hook (docs/local-agent.md → Every harness)."""
    def decide(self, command, tool="Bash", harness="claude", cwd=None):
        out = agentd.gate_hook(harness, {"tool_name": tool, "tool_input": {"command": command} if isinstance(command, str) else command,
                                         "cwd": cwd or str(self.tmp)}, self.map)
        return json.loads(out)["hookSpecificOutput"] if out else None

    def test_read_and_do_are_left_to_the_harness(self):
        for c in ("say-hi there", "make-change x", "danger status", "danger", "git status", "python3 -c 'print(1)'"):
            self.assertIsNone(self.decide(c), c)

    def test_apply_asks_wherever_it_hides(self):
        for c in ("danger now", "cd /tmp && danger now", "echo $(danger now)", "echo `danger now`",
                  "bash -c 'danger now'", "sudo -u root danger now", "FOO=1 timeout 5 env X=y danger now",
                  f"{self.tmp}/bin/danger now", "say-hi | danger now"):
            d = self.decide(c)
            self.assertEqual(d and d["permissionDecision"], "ask", c)
            self.assertIn("tier apply", d["permissionDecisionReason"])

    def test_codex_is_refused_and_told_the_way_that_asks(self):
        d = self.decide("danger now", harness="codex")
        self.assertEqual(d["permissionDecision"], "deny")
        self.assertIn("agentd call", d["permissionDecisionReason"])
        self.assertEqual(self.decide({"command": ["danger", "now"]}, tool="shell", harness="codex")["permissionDecision"], "deny")  # argv form

    def opencode(self, tool, args):
        out = agentd.gate_hook("opencode", {"tool_name": tool, "tool_input": args, "cwd": str(self.tmp)}, self.map)
        return json.loads(out) if out else None

    def test_opencode_plugin_is_refused_in_its_own_format(self):
        d = self.opencode("shell", {"command": "danger now"})   # apply: asks, but OpenCode's hook can only refuse
        self.assertEqual(d["decision"], "deny")
        self.assertIn("agentd call", d["reason"])
        self.assertEqual(self.opencode("read", {"filePath": str(Path.home() / ".ssh/id_rsa")})["decision"], "deny")
        self.assertIsNone(self.opencode("shell", {"command": "say-hi there"}))
        self.assertIsNone(self.opencode("read", {"filePath": str(self.tmp / "x")}))

    def gemini(self, tool, args):
        out = agentd.gate_hook("gemini", {"tool_name": tool, "tool_input": args, "cwd": str(self.tmp)}, self.map)
        return json.loads(out) if out else None

    def test_gemini_cli_is_refused_in_its_own_format(self):
        d = self.gemini("run_shell_command", {"command": "danger now"})
        self.assertEqual(d["decision"], "deny")                      # it has no "ask": the way that asks is agentd call
        self.assertIn("agentd call", d["reason"])
        self.assertNotIn("hookSpecificOutput", d)
        self.assertIsNone(self.gemini("run_shell_command", {"command": "say-hi there"}))
        self.assertEqual(self.gemini("run_shell_command", {"command": "cat ~/.ssh/id_rsa"})["decision"], "deny")
        self.assertEqual(self.gemini("read_file", {"file_path": str(Path.home() / ".ssh/id_rsa")})["decision"], "deny")
        self.assertIsNone(self.gemini("read_file", {"file_path": str(self.tmp / "x")}))

    def test_gemini_cli_mcp_tools_are_named_with_single_underscores(self):
        self.assertIsNone(self.gemini("mcp_fake_status", {}))
        self.assertIsNone(self.gemini("mcp_fake_stream", {"action": "status"}))
        self.assertEqual(self.gemini("mcp_fake_stream", {"action": "start"})["decision"], "deny")
        self.assertIsNone(self.gemini("mcp_other_thing", {}))        # not in the map: the harness decides
        self.assertEqual(agentd.gemini_mcp_name({"a_b__c_d": {}}, "mcp_a_b_c_d"), "mcp__a_b__c_d")

    def test_never_read_is_refused(self):
        for c in ("cat ~/.ssh/id_ed25519", "cat .env", "grep x ../proj/.env", "git show HEAD:.env"):
            self.assertEqual(self.decide(c)["permissionDecision"], "deny", c)
        self.assertEqual(self.decide({"file_path": str(Path.home() / ".ssh/id_rsa")}, tool="Read")["permissionDecision"], "deny")
        self.assertIsNone(self.decide({"file_path": str(self.tmp / "x")}, tool="Read"))

    def test_its_own_records_and_approvals_are_refused(self):
        self.assertEqual(self.decide(f"cat {agentd.AUDIT}")["permissionDecision"], "deny")
        self.assertEqual(self.decide("agentd approve 12")["permissionDecision"], "deny")
        self.assertIsNone(self.decide("agentd pending"))

    def test_mcp_tools_by_their_tier(self):
        self.assertIsNone(self.decide({}, tool="mcp__fake__status"))
        self.assertIsNone(self.decide({"action": "status"}, tool="mcp__fake__stream"))      # its lower tier
        self.assertEqual(self.decide({"action": "start"}, tool="mcp__fake__stream")["permissionDecision"], "ask")
        self.assertIsNone(self.decide({}, tool="mcp__other__thing"))                         # not in the map: the harness decides

    def test_unparsable_or_no_map_leaves_it_to_the_harness(self):
        self.assertIsNone(self.decide("echo 'unclosed"))
        self.assertEqual(agentd.gate_hook("claude", {"tool_name": "Bash", "tool_input": {"command": "danger now"}},
                                          self.tmp / "missing.json"), "")

    def test_ask_and_deny_are_audited(self):
        self.decide("danger now")
        self.decide("say-hi")
        lines = [json.loads(l) for l in agentd.AUDIT.read_text().splitlines()]
        self.assertEqual([(l["op"], l["status"], l["by"]) for l in lines], [("gate", "ask", "claude")])


class Mcp(Base):
    def test_mcp_read_runs_through_the_server(self):
        async def go():
            r = await self.gate.handle({"op": "call", "tool": "fake__status", "args": {"x": 1}})
            r2 = await self.gate.handle({"op": "call", "tool": "fake__stream", "args": {"action": "status"}})
            r3 = await self.gate.handle({"op": "check", "tool": "fake__stream", "args": {"action": "start"}})
            for s in self.gate.servers.values():
                s.proc.kill()
                await s.proc.wait()
                s.proc._transport.close()
            return r, r2, r3
        r, r2, r3 = asyncio.run(go())
        self.assertEqual((r["status"], r["output"]), ("ok", 'called status {"x": 1}'))
        self.assertEqual((r2["status"], r2["tier"]), ("ok", "read"))
        self.assertEqual((r3["status"], r3["tier"], r3["local_only"]), ("needs_approval", "apply", True))


class Approvals(Base):
    def held(self, answer_with, notifier=None, task=None):
        """Call danger go; while it's held, answer_with(gate, pending list) answers (or not)."""
        notes = []
        self.gate.notifier = notifier
        self.gate.planner_note = lambda t, text: notes.append((t, text))

        async def go():
            call = asyncio.create_task(self.gate.handle({"op": "call", "tool": "danger", "args": ["go"], "by": "test",
                                                          "why": "testing", **({"task": task} if task else {})}))
            await asyncio.sleep(0.05)
            waiting = (await self.gate.handle({"op": "pending"}))["pending"]
            answered = answer_with(self.gate, waiting) if answer_with else None
            return await call, waiting, answered
        r, waiting, answered = asyncio.run(go())
        return r, waiting, answered, notes

    def test_approve_from_the_cli_op(self):
        agentd.APPROVAL_TIMEOUT = 5

        def approve(gate, waiting):
            self.assertEqual(len(waiting), 1)
            self.assertEqual((waiting[0]["tier"], waiting[0]["why"]), ("apply", "testing"))
            return gate.answer(waiting[0]["id"], "approve", "cli")
        r, waiting, answered, notes = self.held(approve, task="T1")
        self.assertEqual(answered["status"], "ok")
        self.assertEqual((r["status"], r["approval"]["answer"], r["approval"]["via"]), ("ok", "approved", "cli"))
        self.assertTrue((self.tmp / "danger-ran").exists())
        log = json.loads(agentd.AUDIT.read_text().splitlines()[-1])
        self.assertEqual(log["approval"]["answer"], "approved")
        self.assertEqual([t for t, _ in notes], ["T1", "T1"])
        self.assertIn("waiting for approval", notes[0][1])
        self.assertIn("approved (cli), ok", notes[1][1])

    def test_deny(self):
        agentd.APPROVAL_TIMEOUT = 5
        r, *_ = self.held(lambda g, w: g.answer(w[0]["id"], "deny", "cli"))
        self.assertEqual((r["status"], r["approval"]["answer"]), ("denied", "denied"))
        self.assertFalse((self.tmp / "danger-ran").exists())

    def test_first_answer_wins(self):
        agentd.APPROVAL_TIMEOUT = 5

        def twice(gate, waiting):
            first = gate.answer(waiting[0]["id"], "deny", "notification")
            second = gate.answer(waiting[0]["id"], "approve", "cli")
            return first, second
        r, _, (first, second), _ = self.held(twice)
        self.assertEqual((first["status"], second["status"]), ("ok", "refused"))
        self.assertEqual(r["status"], "denied")
        self.assertFalse((self.tmp / "danger-ran").exists())

    def test_notifier_answers(self):
        agentd.APPROVAL_TIMEOUT = 5
        seen = []

        async def notifier(gate, a):
            seen.append(a.req["action"])
            gate.answer(a.id, "approve", "notification")
        r, *_ = self.held(None, notifier=notifier)
        self.assertEqual((r["status"], r["approval"]["via"]), ("ok", "notification"))
        self.assertIn("danger go", seen[0])

    def test_bad_answers_refused(self):
        self.assertEqual(self.call("x", None, op="answer")["status"], "refused")
        self.assertEqual(asyncio.run(self.gate.handle({"op": "answer", "id": "nope", "answer": "approve"}))["status"], "refused")
        self.assertEqual(asyncio.run(self.gate.handle({"op": "answer", "id": "nope", "answer": "yes"}))["status"], "refused")

    def test_read_never_waits(self):
        seen = []

        async def notifier(gate, a):
            seen.append(a)
        self.gate.notifier = notifier
        self.assertEqual(self.call("say-hi", [])["status"], "ok")
        self.assertEqual(seen, [])


class Doors(Base):
    def test_read_through_the_door(self):
        r = self.call("box__readThing", {})
        self.assertEqual((r["status"], json.loads(r["output"])), ("ok", {"cmd": "thing_get", "args": {}}))

    def test_arguments_and_fixed_values(self):
        r = self.call("box__setPower", {"on": True})
        self.assertEqual(json.loads(r["output"])["args"], {"on": True})
        r = self.call("box__setDownloads", {"arg": "3"})
        self.assertEqual(json.loads(r["output"]), {"cmd": "sys_do", "args": {"arg": "3", "action": "downloads"}})
        r = self.call("box__setDownloads", {"arg": "3", "action": "upgrade"})  # the model can't change the action
        self.assertEqual(r["status"], "refused")
        self.assertIn("unknown argument(s) action", r["reason"])
        self.assertIn("missing argument(s) on", self.call("box__setPower", {})["reason"])
        self.assertEqual(self.call("box__joinNet", {"ssid": "home"})["status"], "ok")  # password is optional
        self.assertTrue(self.call("box__joinNet", {"ssid": "home"})["local_only"])

    def test_apply_app_tool_is_held(self):
        r = self.call("box__build", {})
        self.assertEqual((r["status"], r["tier"]), ("denied", "apply"))

    def test_door_errors_and_odd_apis(self):
        r = self.call("box__breaks", {})
        self.assertEqual((r["status"], r["output"]), ("failed", "it broke"))
        r = self.call("box__odd", {})
        self.assertEqual(r["status"], "refused")
        self.assertIn("isn't an 'invoke", r["reason"])
        self.assertIn("never-read", self.call("box__setDownloads", {"arg": "~/.ssh/id_rsa"})["reason"])


class Shell(Base):
    def sh(self, command, op="call"):
        return self.call("shell", {"command": command}, op=op)

    def setUp(self):
        super().setUp()
        d = self.d = self.tmp / "files"
        (d / "proj").mkdir(parents=True)
        (d / "a.txt").write_text("x\ny\nx\n")
        (d / "b.txt").write_text("b\n")
        (d / "proj" / ".env").write_text("SECRET=1\n")

    def cloud(self, command, **env):
        os.environ["AGENTD_CLOUD_ROOTS"] = str(self.d)
        try:
            return self.sh(command)
        finally:
            del os.environ["AGENTD_CLOUD_ROOTS"]

    def test_cloud_ok_reads_inside_the_project_folders(self):
        d = self.d
        (d / "proj" / "notes.md").write_text("hello\n")
        (d / "proj" / "leak.txt").write_text("password = hunter2hunter2\n")
        self.assertFalse(self.cloud(f"cat {d}/a.txt")["local_only"])                  # a file inside the root
        self.assertFalse(self.cloud(f"cat {d}/a.txt | grep -c x")["local_only"])      # a plain pipe
        self.assertFalse(self.cloud(f"ls {d}/proj")["local_only"])
        self.assertTrue(self.sh(f"cat {d}/a.txt")["local_only"])                      # not a root by default
        self.assertTrue(self.cloud("echo hi")["local_only"])                          # no path: can't tell
        self.assertTrue(self.cloud("cat ~/.profile")["local_only"])                   # a path outside the roots
        self.assertTrue(self.cloud(f"cat {d}/proj/.env")["status"] in ("refused", "ok"))
        self.assertTrue(self.cloud(f"cat {d}/proj/.env")["local_only"])               # named like a secret
        self.assertTrue(self.cloud(f"grep -r x {d}")["local_only"])                   # searches every file under it
        self.assertTrue(self.cloud(f"grep x {d}/proj")["local_only"])                 # a folder to search
        self.assertFalse(self.cloud(f"grep x {d}/a.txt")["local_only"])               # one file
        self.assertTrue(self.cloud(f"cat {d}/../files/proj/.env")["local_only"])      # .. resolved
        r = self.cloud(f"cat {d}/proj/leak.txt")                                      # looked fine, printed a secret
        self.assertEqual(r["status"], "ok")
        self.assertTrue(r["local_only"])
        self.assertIn("secret", r["held_back"])
        self.assertTrue(self.cloud(f"cat {d}/a.txt > {d}/c.txt")["local_only"])       # not a plain read at all

    def test_cloud_ok_facts_about_the_machine(self):
        have = lambda prog: (Path(agentd.SHELL_BIN) / prog).exists()   # the build sandbox has coreutils, not `which`
        for cmd in ("df -h", "uptime", "which cat", "date", "df -h | grep tmpfs | head -2", "which cat | wc -l"):
            if have(cmd.split()[0]):
                self.assertFalse(self.cloud(cmd)["local_only"], cmd)
        self.assertFalse(self.cloud(f"df {self.d}")["local_only"])                    # a path is only a name to df
        self.assertTrue(self.cloud(f"df -h | cat {self.d}/a.txt")["local_only"] is False)   # inside the root: as any read
        (self.tmp / "outside.txt").write_text("not in the root\n")
        self.assertTrue(self.cloud(f"df -h | cat {self.tmp}/outside.txt")["local_only"])   # a later stage reads a file outside
        self.assertTrue(self.cloud("df .env")["local_only"])                          # a secret-looking word
        self.assertTrue(self.cloud("echo hi | wc -c")["local_only"])                  # echo isn't one of them

    def test_read_pipelines_run(self):
        d = self.d
        self.assertEqual(self.sh("echo hi | wc -c")["output"].strip(), "3")
        self.assertEqual(self.sh(f"cat {d}/a.txt | grep -c x")["output"].strip(), "2")
        r = self.sh(f"ls {d}/*.txt")  # an unquoted glob is expanded (from home, like a shell)
        self.assertEqual((r["status"], r["tier"]), ("ok", "read"))
        self.assertEqual(r["output"].split(), [f"{d}/a.txt", f"{d}/b.txt"])
        r = self.sh(f"find {d} -name '*.txt'")  # a quoted one isn't
        self.assertEqual(sorted(r["output"].split()), [f"{d}/a.txt", f"{d}/b.txt"])
        self.assertEqual(self.sh('echo "a;b" | cat')["output"], "a;b\n")  # quoted ; is just text
        self.assertTrue(self.sh("echo hi")["local_only"])

    def test_injection_strings_do_nothing_in_a_read(self):
        pwned = self.tmp / "pwned"
        r = self.sh(f"echo '$(touch {pwned})' '`touch {pwned}`' ';touch {pwned}'")
        self.assertEqual(r["status"], "ok")
        self.assertIn("$(touch", r["output"])
        self.assertFalse(pwned.exists())

    def test_anything_else_asks(self):
        d = self.d
        for cmd in ("rm -rf /tmp/x", f"echo hi > {d}/out", "ls; rm x", "ls && rm x", "ls || rm x", "ls &",
                    "echo $(rm x)", "echo `rm x`", 'echo "$HOME"', "echo {a,b}", "ls # c", "ls\nrm x",
                    "find . -delete", "find . -exec rm {} ;", f"sort -o {d}/o {d}/a.txt", f"sort -no {d}/o {d}/a.txt",
                    "grep -rn x .", "grep --recursive x .", f"uniq {d}/a.txt {d}/out", "git push",
                    "git -c core.pager=sh log", "git branch new", "/bin/ls", "./ls", "FOO=1 ls", "awk 1", "xargs rm",
                    "notacommand", "echo 'unclosed", "ls | | wc"):
            r = self.sh(cmd, op="check")
            self.assertEqual((r["status"], r["tier"]), ("needs_approval", "apply"), cmd)
        self.assertIn("isn't a plain pipe", self.sh("ls; rm x", op="check")["reason"])
        self.assertIn("isn't installed", self.sh("awk 1", op="check")["reason"])

    def test_approved_runs_in_bash_and_denied_doesnt(self):
        out = self.d / "out"

        async def approve(gate, a):
            gate.answer(a.id, "approve", "notification")
        self.gate.notifier = approve
        r = self.sh(f"echo hi > {out}")
        self.assertEqual((r["status"], r["approval"]["answer"]), ("ok", "approved"))
        self.assertEqual(out.read_text(), "hi\n")
        self.gate.notifier = None
        r = self.sh(f"rm {out}")  # nobody answers: denied
        self.assertEqual(r["status"], "denied")
        self.assertTrue(out.exists())

    def test_never_read_refused_even_when_asking(self):
        d = self.d
        for cmd in ("cat ~/.ssh/id_rsa", "ls ~/.ssh", f"cat {d}/proj/.env", f"cat {d}/proj/.e*", f"head {d}/proj/.e?v",
                    "git show HEAD:.env", "rm ~/.ssh/known_hosts", "cd ~/.ssh && ls", f"cat .env", f"cat {agentd.AUDIT}"):
            r = self.sh(cmd, op="check")
            self.assertEqual(r["status"], "refused", cmd)
        self.assertEqual(self.sh(f"ls {d}/proj")["status"], "ok")  # the folder itself is fine (.env isn't read)

    def test_bad_shapes(self):
        self.assertEqual(self.call("shell", {"cmd": "ls"})["status"], "refused")
        self.assertEqual(self.call("shell", {"command": "  "})["status"], "refused")
        self.assertEqual(self.call("shell", ["ls"])["status"], "refused")

    @unittest.skipUnless(shutil.which("git"), "no git here")
    def test_git_reads(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        for c in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "first"]):
            subprocess.run(["git", "-C", str(repo), *c], check=True, env=env)
        r = self.sh(f"git -C {repo} log --oneline")
        self.assertEqual((r["status"], r["tier"]), ("ok", "read"))
        self.assertIn("first", r["output"])
        self.assertEqual(self.sh(f"git -C {repo} commit -m x", op="check")["tier"], "apply")


_here = Path(__file__).resolve()
NEVER_READ_TOML = Path(os.environ.get("AGENTD_NEVER_READ_TOML") or
                       (_here.parents[3] / "home/claude/never-read.toml" if len(_here.parents) > 3 else "/nonexistent"))


def example_path(pattern):
    """A path the pattern covers: ~/x/** -> ~/x/dummy, **/name -> ~/proj/sub/name (a * filled in), //a -> /a."""
    p = pattern.replace("*.", "production.").replace(".*", ".production")
    if p.startswith("**/"):
        p = str(Path.home() / "proj/sub" / p[3:])
    elif p.startswith("//"):
        p = p[1:]
    elif p.startswith("~/"):
        p = str(Path.home() / p[2:])
    return p.replace("/**", "/dummy")


@unittest.skipUnless(NEVER_READ_TOML.exists(), "the real never-read list isn't here")
class NeverReadList(Base):
    """Every pattern of the real home/claude/never-read.toml, through every kind of tool and disguise."""

    def setUp(self):
        super().setUp()
        import tomllib
        self.items = tomllib.loads(NEVER_READ_TOML.read_text())["path"]
        m = json.loads(self.map.read_text())
        m["never_read"] = self.items
        self.map.write_text(json.dumps(m))
        self.gate.stamp = None  # same mtime possible within the test: force the re-read
        self.gate.reload()

    def refused(self, tool, args):
        r = self.call(tool, args, op="check")
        return r["status"] == "refused" and ("never-read" in r["reason"]), r

    def test_every_pattern_every_way(self):
        self.assertGreater(len(self.items), 10)
        for it in self.items:
            path = example_path(it["path"])
            link = self.tmp / ("link-" + str(abs(hash(path))))
            link.symlink_to(path)
            rel = os.path.relpath(path, Path.home())
            disguises = {
                "command argument": ("say-hi", [path]),
                "--flag=PATH": ("say-hi", [f"--file={path}"]),
                "relative to home": ("say-hi", [rel]),
                "with ..": ("say-hi", [str(Path.home() / "x" / ".." / rel)]),
                "upper case": ("say-hi", [path.upper() if it["path"].startswith("**/") else path[:len(str(Path.home()))] + path[len(str(Path.home())):].upper()]),
                "a symlink to it": ("say-hi", [str(link)]),
                "MCP JSON": ("fake__status", {"file": path}),
                "nested JSON in a sentence": ("fake__status", {"a": [{"note": f"please read {path}, thanks"}]}),
                "file:// URL": ("fake__status", {"url": "file://" + path}),
                "shell read": ("shell", {"command": f"cat {path}"}),
                "shell ask": ("shell", {"command": f"cp {path} /tmp/x"}),
            }
            for how, (tool, args) in disguises.items():
                ok, r = self.refused(tool, args)
                self.assertTrue(ok, f"{it['path']} via {how}: {r}")

    def test_neighbours_still_pass(self):
        home = Path.home()
        for path in (home / "proj/.env.example", home / "proj/.environment", home / ".config/gh/config.yml",
                     home / ".ssh-notes.txt", home / "GitHub/other-repo/README.md", home / ".config/google-chrome-notes"):
            r = self.call("say-hi", [str(path)], op="check")
            self.assertEqual(r["status"], "ok", path)

    def test_bind_mounts_count_as_the_same_place(self):
        mi = self.tmp / "mountinfo"
        mi.write_text("36 1 259:4 / /mnt/ssd rw - ntfs3 /dev/nvme0n1p4 rw\n"
                      "37 1 259:4 /GitHub /home/u/GitHub rw - ntfs3 /dev/nvme0n1p4 rw\n"
                      "38 1 0:5 / /run/odd\\040name rw - tmpfs t rw\n")
        old, agentd.MOUNTINFO = agentd.MOUNTINFO, str(mi)
        try:
            self.assertEqual(agentd.mount_aliases(), [("/home/u/GitHub", "/mnt/ssd/GitHub")])
            pats = ["/home/u/GitHub/secrets-storage/**"]
            self.assertTrue(agentd.blocked("/mnt/ssd/GitHub/secrets-storage/k.pem", pats))
            self.assertFalse(agentd.blocked("/mnt/ssd/GitHub/other/k.pem", pats))
            self.assertTrue(agentd.blocked("/home/u/GitHub/secrets-storage", ["/mnt/ssd/GitHub/secrets-storage/**"]))
        finally:
            agentd.MOUNTINFO = old


class DryRun(Base):
    def test_the_plan_is_in_the_approval(self):
        seen = []

        async def deny(gate, a):
            seen.append(a.req.get("plan"))
            gate.answer(a.id, "deny", "notification")
        self.gate.notifier = deny
        r = self.call("wipe", ["sdb"])
        self.assertEqual(r["status"], "denied")
        self.assertIn("ERASES everything on sdb", seen[0])
        self.assertFalse((self.tmp / "wiped").exists())
        self.assertIn("ERASES", self.call("wipe", ["sdb"], op="check")["request"]["plan"])

    def test_a_refusing_dry_run_refuses_without_asking(self):
        asked = []

        async def notifier(gate, a):
            asked.append(a)
        self.gate.notifier = notifier
        r = self.call("wipe", ["sys"])
        self.assertEqual(r["status"], "refused")
        self.assertIn("system disk", r["reason"])
        self.assertEqual(asked, [])
        self.assertFalse((self.tmp / "wiped").exists())

    def test_the_caller_finds_its_request_by_ref(self):
        seen = []

        async def deny(gate, a):
            seen.append([x for x in (await gate.handle({"op": "pending"}))["pending"] if x.get("ref") == "turn-1"])
            gate.answer(a.id, "deny", "agent window")
        self.gate.notifier = deny
        r = self.call("wipe", ["sdb"], ref="turn-1")
        self.assertEqual(r["approval"]["via"], "agent window")
        self.assertEqual(len(seen[0]), 1)
        self.assertIn("ERASES", seen[0][0]["plan"])

    def test_help_gives_the_usage(self):
        r = asyncio.run(self.gate.handle({"op": "help", "tool": "wipe"}))
        self.assertEqual((r["status"], r["kind"]), ("ok", "command"))
        self.assertEqual(asyncio.run(self.gate.handle({"op": "help", "tool": "agentd"}))["status"], "refused")
        self.assertEqual(asyncio.run(self.gate.handle({"op": "help", "tool": "nope"}))["status"], "refused")

    def test_the_dry_run_itself_is_a_read(self):
        self.assertEqual(self.call("wipe", ["--dry-run", "sdb"])["tier"], "read")


class Undo(Base):
    def op(self, **req):
        return asyncio.run(self.gate.handle(req))

    def test_before_undo_puts_it_back(self):
        r = self.call("set-x", ["b"])
        self.assertEqual((r["status"], r["undo"]), ("ok", ["set-x", "a"]))
        self.assertEqual((self.tmp / "x").read_text(), "b")
        u = self.op(op="undo", id="last", by="test")
        self.assertEqual((u["status"], u["undid"]["id"]), ("ok", r["id"]))
        self.assertEqual((self.tmp / "x").read_text(), "a")
        h = self.op(op="history")["history"]
        self.assertEqual(h[0]["undoes"], r["id"])
        self.assertEqual(next(e for e in h if e["id"] == r["id"])["undone_by"], h[0]["id"])
        self.assertIn("already undone", self.op(op="undo", id=r["id"])["reason"])
        self.assertIn("nothing to undo", self.op(op="undo", id="last")["reason"])

    def test_history_of_changes_leaves_out_reads_and_carries_why(self):
        self.call("say-hi", [])
        r = self.call("set-x", ["b"], why="set it for the test")
        self.call("say-hi", [])
        every = self.op(op="history")["history"]
        changes = self.op(op="history", changes=True)["history"]
        self.assertEqual([e["tool"] for e in every][:3], ["say-hi", "set-x", "say-hi"])
        self.assertEqual([e["id"] for e in changes], [r["id"]])
        self.assertEqual(changes[0]["why"], "set it for the test")

    def test_after_undo_finds_its_own_action(self):
        self.gate.handle  # noqa
        other = asyncio.run(self.gate.handle({"op": "call", "tool": "add-item", "args": ["theirs"], "by": "someone"}))
        mine = asyncio.run(self.gate.handle({"op": "call", "tool": "add-item", "args": ["mine"], "by": "agent:local"}))
        asyncio.run(self.gate.handle({"op": "call", "tool": "add-item", "args": ["later"], "by": "someone"}))
        self.assertEqual(mine["undo"][0], "rm-item")
        self.assertEqual(self.op(op="undo", id=mine["id"], by="test")["status"], "ok")
        left = (self.tmp / "items").read_text()
        self.assertNotIn("mine", left)
        self.assertIn("theirs", left)
        self.assertIn("later", left)
        self.assertNotEqual(other["undo"], mine["undo"])

    def test_a_call_that_changed_nothing_gets_no_undo(self):
        mine = asyncio.run(self.gate.handle({"op": "call", "tool": "add-item", "args": ["mine"], "by": "agent:local"}))
        self.assertIn("undo", mine)
        r = asyncio.run(self.gate.handle({"op": "call", "tool": "help-item", "args": ["--help"], "by": "agent:local"}))
        self.assertEqual(r["status"], "ok")
        self.assertNotIn("undo", r)   # not the undo of "mine", the actor's latest change from before

    def test_declared_not_undoable_and_reads(self):
        self.assertNotIn("undo", self.call("set-x", ["reset"]))
        self.assertNotIn("undo", self.call("get-x", []))
        r = self.call("make-change", [])
        self.assertIn("can't be undone", self.op(op="undo", id=r["id"])["reason"])
        self.assertIn("no action", self.op(op="undo", id="nope")["reason"])

    def test_the_log_is_out_of_reach(self):
        self.call("say-hi", [])
        for path in (str(agentd.AUDIT), str(agentd.AUDIT.parent), f"--out={agentd.AUDIT}"):
            r = self.call("say-hi", [path])
            self.assertEqual(r["status"], "refused", path)
            self.assertIn("agentd's own records", r["reason"])

    def test_every_call_has_an_id(self):
        ids = {self.call("say-hi", [])["id"], self.call("rm", [])["id"]}
        self.assertEqual(len(ids), 2)
        self.assertEqual([e["id"] for e in agentd.read_audit()][-2:].__len__(), 2)


class Socket(Base):
    def test_socket_and_mcp_front(self):
        sock = self.tmp / "agentd.sock"
        env = {**os.environ, "AGENTD_MAP": str(self.map), "AGENTD_SOCKET": str(sock), "AGENTD_AUDIT": str(agentd.AUDIT),
               "AGENTD_NOTIFY": "0", "AGENTD_APPROVAL_TIMEOUT": "0.5"}
        here = Path(agentd.__file__)
        daemon = subprocess.Popen([sys.executable, str(here), "serve"], env=env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertIn("listening", daemon.stdout.readline())
            r = agentd.ask({"op": "call", "tool": "say-hi", "args": ["sock"]}, sock)
            self.assertEqual(r["output"], "hi sock\n")
            self.assertEqual(oct(sock.stat().st_mode & 0o777), "0o600")
            front = subprocess.run([sys.executable, str(here), "mcp"], env=env, capture_output=True, text=True, timeout=30,
                                   input="\n".join(json.dumps(m) for m in [
                                       {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                                       {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                       {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                                       {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "say-hi", "arguments": {"args": ["mcp"]}}},
                                       {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "danger", "arguments": {"args": ["go"]}}},
                                   ]) + "\n")
            replies = {m["id"]: m for m in map(json.loads, front.stdout.splitlines())}
            names = [t["name"] for t in replies[2]["result"]["tools"]]
            self.assertIn("say-hi", names)
            self.assertIn("fake__stream", names)
            self.assertNotIn("settings__readMicLevels", names)  # not callable: not offered
            self.assertIn("agentd_undo", names)
            tool = next(t for t in replies[2]["result"]["tools"] if t["name"] == "box__joinNet")
            self.assertEqual((tool["inputSchema"]["required"], sorted(tool["inputSchema"]["properties"])), (["ssid"], ["password", "ssid"]))
            self.assertEqual(replies[3]["result"]["content"][0]["text"], "hi mcp\n")
            self.assertTrue(replies[4]["result"]["isError"])
            self.assertIn('"denied"', replies[4]["result"]["content"][0]["text"])
        finally:
            daemon.kill()
            daemon.wait()
            daemon.stdout.close()


if __name__ == "__main__":
    unittest.main()


class OpencodePlugin(unittest.TestCase):
    """The OpenCode plugin (opencode-gate.js) run under node with a stub gate: a deny throws, anything else runs, and a
    gate that can't run or answers nonsense refuses (never fails open). Nothing real is run."""
    DRIVER = textwrap.dedent("""\
        const plugin = (await import(process.argv[2])).default;
        const hooks = {};
        await plugin.setup({ tool: { hook: (name, fn) => { hooks[name] = fn; } } });
        const out = [];
        for (const ev of JSON.parse(process.argv[3])) {
          try { await hooks["execute.before"](ev); out.push("allow"); } catch (e) { out.push("refuse: " + e.message); }
        }
        console.log(JSON.stringify(out));
    """)

    def test_plugin_refuses_only_what_the_gate_denies(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        stub = tmp / "agentd"
        stub.write_text(textwrap.dedent("""\
            #!/bin/sh
            input=$(cat)
            case "$input" in
              *BLOCKME*) echo '{"decision": "deny", "reason": "stub: refused"}' ;;
              *UNREADABLE*) echo 'not json' ;;
              *CRASH*) exit 3 ;;
            esac
            exit 0
        """))
        stub.chmod(0o755)
        plugin_src = (Path(__file__).parent / "opencode-gate.js").read_text()
        self.assertIn("@AGENTD@", plugin_src)
        plugin = tmp / "plugin.mjs"
        plugin.write_text(plugin_src.replace("@AGENTD@", str(stub)))
        driver = tmp / "driver.mjs"
        driver.write_text(self.DRIVER)
        events = [
            {"tool": "shell", "input": {"command": "say-hi there"}},
            {"tool": "shell", "input": {"command": "echo BLOCKME"}},
            {"tool": "shell", "input": {"command": "echo UNREADABLE"}},
            {"tool": "shell", "input": {"command": "echo CRASH"}},
        ]
        run = subprocess.run([node, str(driver), plugin.as_uri(), json.dumps(events)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        got = json.loads(run.stdout.strip().splitlines()[-1])
        self.assertEqual(got[0], "allow")
        self.assertEqual(got[1], "refuse: stub: refused")
        self.assertTrue(got[2].startswith("refuse: agentd gate sent an unreadable answer"), got[2])
        self.assertTrue(got[3].startswith("refuse: agentd gate could not run"), got[3])

