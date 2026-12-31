"""The code tool's job runner, with a fake OpenCode (a script that edits a file and prints its JSON events): worktree,
cards, accept / discard / hand over, and the repos it may not touch."""
import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import re
import agent_code
import ledger

FAKE = """#!/bin/sh
# the fake OpenCode: edits README in the worktree it runs in, and says so the way OpenCode does
case "$*" in *"long report"*) echo '{"type":"text","part":{"text":"'"$(printf 'line of the report %.0s' $(seq 200))"'END"}}'; exit 0;; esac
case "$*" in *"no change"*) echo '{"type":"text","part":{"text":"nothing to do"}}'; exit 0;; esac
printf 'hello\\nworld\\n' > README
echo '{"type":"step_start","part":{}}'
echo '{"type":"tool_use","part":{"partID":"p1","tool":"edit","state":{"status":"completed","input":{"path":"README"}}}}'
echo '{"type":"step_finish","part":{"tokens":{"input":2000,"output":50}}}'
echo '{"type":"text","part":{"text":"Added world to README."}}'
env > "$XDG_CONFIG_HOME/../seen-env"
"""


class CodeJobs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.repo = self.src / "demo"
        self.repo.mkdir(parents=True)
        g = lambda *a, cwd=self.repo: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
        g("init", "-q", "-b", "main")
        (self.repo / "README").write_text("hello\n")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "x", "--allow-empty")
        g("add", "README")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "readme")
        fake = self.tmp / "opencode"
        fake.write_text(FAKE)
        fake.chmod(0o755)
        self.saved = (agent_code.ROOTS, agent_code.STATE, agent_code.OPENCODE, agent_code.PLANNER)
        agent_code.ROOTS, agent_code.STATE, agent_code.OPENCODE = [self.src], self.tmp / "state", str(fake)
        agent_code.PLANNER = "true"
        os.environ["GIT_AUTHOR_NAME"] = os.environ["GIT_COMMITTER_NAME"] = "t"
        os.environ["GIT_AUTHOR_EMAIL"] = os.environ["GIT_COMMITTER_EMAIL"] = "t@t"
        self.jobs = agent_code.Jobs(self.tmp / "state")
        self.saved_spend, ledger.SPEND = ledger.SPEND, self.tmp / "spend.jsonl"
        self.cards = {}

    def tearDown(self):
        agent_code.ROOTS, agent_code.STATE, agent_code.OPENCODE, agent_code.PLANNER = self.saved
        ledger.SPEND = self.saved_spend

    def spent(self):
        return [json.loads(l) for l in ledger.SPEND.read_text().splitlines()]

    async def card(self, c):
        self.cards[c["id"]] = json.loads(json.dumps(c))

    def run_job(self, task="add world to README", backend=None, key="k"):
        b = backend or {"name": "gemini:g-flash", "provider": "gemini", "model": "g-flash"}
        return asyncio.run(self.jobs.run("0000abcd", "demo", task, b, key, [b], "http://127.0.0.1:11434", self.card))

    def test_accepting_a_planner_tasks_job_records_its_commit_as_output_and_finishes_it(self):
        log = self.tmp / "planner.log"
        fake = self.tmp / "planner"
        fake.write_text(f'#!/bin/sh\nprintf "%s|" "$@" >> {log}\necho >> {log}\n')
        fake.chmod(0o755)
        agent_code.PLANNER = str(fake)
        b = {"name": "gemini:g-flash", "provider": "gemini", "model": "g-flash"}
        asyncio.run(self.jobs.run("0000abcd", "demo", "add world to README", b, "k", [b], "http://127.0.0.1:11434",
                                  self.card, planner="task-1"))
        r = self.jobs.answer("0000abcd", "accept")
        self.assertEqual(r["status"], "ok")
        calls = [l.split("|")[:-1] for l in log.read_text().splitlines()]
        out = next(c for c in calls if c[0] == "output")
        self.assertEqual(out[1], "task-1")
        self.assertRegex(out[2], r"^commit [0-9a-f]{7,} on demo ")
        self.assertIn(["done", "task-1"], calls)

    def test_a_change_waits_as_a_diff_then_accept_commits_it(self):
        told = self.run_job()
        self.assertIn("1 file(s) changed", told)
        self.assertEqual(self.cards["code-0000abcd"]["state"], "done")
        self.assertEqual(self.cards["code-0000abcd"]["steps"][0]["title"], "edit README")
        diff = self.cards["code-0000abcd-0"]
        self.assertEqual((diff["before"], diff["after"]), ("hello\n", "hello\nworld\n"))
        self.assertEqual((self.repo / "README").read_text(), "hello\n")  # the owner's checkout untouched until Accept
        seen = (self.tmp / "state/opencode/seen-env").read_text()
        self.assertIn("GOOGLE_GENERATIVE_AI_API_KEY=k", seen)  # the key reaches OpenCode, in its provider's variable
        cfg = json.loads((self.tmp / "state/opencode/config/opencode/opencode.json").read_text())
        self.assertEqual(cfg["permission"]["*"], "deny")
        self.assertEqual(cfg["permission"]["shell"], "deny")
        r = self.jobs.answer("0000abcd", "accept")
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual((self.repo / "README").read_text(), "hello\nworld\n")
        self.assertNotIn("code/0000abcd", subprocess.run(["git", "branch"], cwd=self.repo, capture_output=True, text=True).stdout)
        self.assertEqual(self.jobs.answer("0000abcd", "discard")["status"], "refused")  # answered once

    def js_repo(self, check_ok, lock_differs=False):
        """Give the demo repo a package.json with a check script and a node_modules in the checkout. npm is a fake
        (the build sandbox has none): it passes when the worktree can see node_modules/marker and no `failmark` file."""
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "npm").write_text("#!/bin/sh\n[ -e node_modules/marker ] && [ ! -e failmark ]\n")
        (bindir / "npm").chmod(0o755)
        self.saved_path, os.environ["PATH"] = os.environ["PATH"], f"{bindir}:{os.environ['PATH']}"
        self.addCleanup(lambda: os.environ.__setitem__("PATH", self.saved_path))
        (self.repo / "package.json").write_text(json.dumps({"scripts": {"check": "x"}}))
        (self.repo / "package-lock.json").write_text("{}")
        if not check_ok:
            (self.repo / "failmark").write_text("1")
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "js"], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "node_modules").mkdir()
        (self.repo / "node_modules/marker").write_text("1")
        if lock_differs:
            (self.repo / "package-lock.json").write_text('{"x":1}')

    def test_checks_run_with_the_checkouts_node_modules(self):
        self.js_repo(True)
        told = self.run_job()
        self.assertIn("checks passed: npm run check ok", self.cards["code-0000abcd"]["detail"])
        self.assertIn("checks passed", told)
        self.assertNotIn("code-0000abcd-checks", self.cards)
        self.assertFalse((Path(self.tmp / "state/trees/0000abcd") / "node_modules").exists())  # the link is gone
        self.assertEqual(self.jobs.load("0000abcd")["checks"]["ok"], True)
        self.assertEqual(self.jobs.answer("0000abcd", "accept")["status"], "ok")
        self.assertFalse((self.repo / "node_modules").is_symlink())   # the checkout's own folder is untouched
        self.assertTrue((self.repo / "node_modules/marker").exists())

    def test_a_failing_check_shows_on_the_card(self):
        self.js_repo(False)
        told = self.run_job()
        self.assertIn("checks FAILED", self.cards["code-0000abcd"]["detail"])
        self.assertIn("checks failed", told)
        self.assertIn("failed", self.cards["code-0000abcd-checks"]["path"])
        self.assertEqual(self.jobs.load("0000abcd")["checks"]["ok"], False)

    def test_a_different_lockfile_means_no_checks_and_it_says_so(self):
        self.js_repo(True, lock_differs=True)
        self.run_job()
        self.assertIn("differs", self.cards["code-0000abcd"]["detail"])
        self.assertIsNone(self.jobs.load("0000abcd")["checks"]["ok"])

    def test_a_repo_without_scripts_says_nothing_about_checks(self):
        self.run_job()
        self.assertNotIn("check", self.cards["code-0000abcd"]["detail"])
        self.assertNotIn("checks", self.jobs.load("0000abcd"))

    def test_discard_leaves_nothing(self):
        self.run_job()
        self.assertEqual(self.jobs.answer("0000abcd", "discard")["status"], "ok")
        self.assertEqual((self.repo / "README").read_text(), "hello\n")
        out = subprocess.run(["git", "worktree", "list"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertEqual(len(out.splitlines()), 1)

    def test_a_discard_records_why(self):
        self.run_job()
        self.assertEqual(self.jobs.answer("0000abcd", "discard:approach")["status"], "ok")
        link = [r for r in self.spent() if r.get("kind") == "link"][-1]
        self.assertEqual((link["outcome"], link["reason"]), ("discarded", "approach"))

    def test_an_unknown_discard_reason_is_not_recorded(self):
        self.run_job()
        self.jobs.answer("0000abcd", "discard:because")
        link = [r for r in self.spent() if r.get("kind") == "link"][-1]
        self.assertEqual(link["outcome"], "discarded")
        self.assertNotIn("reason", link)

    def test_the_choice_card_offers_a_reason_for_each_discard(self):
        self.run_job()
        ids = [c["id"] for c in self.cards["code-0000abcd-choice"]["choices"]]
        self.assertEqual(ids, ["accept", "discard:failed", "discard:approach", "discard:mind", "claude"])

    def test_hand_to_claude_keeps_the_branch(self):
        self.run_job()
        r = self.jobs.answer("0000abcd", "claude")
        self.assertEqual(r["status"], "ok", r)
        self.assertIn("code/0000abcd", subprocess.run(["git", "branch"], cwd=self.repo, capture_output=True, text=True).stdout)

    def test_a_job_writes_what_it_cost(self):
        self.run_job()
        self.jobs.answer("0000abcd", "claude")
        run, news = self.spent()
        self.assertEqual((run["kind"], run["surface"], run["in"], run["out"], run["requests"], run["ref"], run["outcome"]),
                         ("code", "gemini:g-flash", 2000, 50, 1, "0000abcd", "waiting"))
        self.assertEqual((news["kind"], news["ref"], news["outcome"]), ("link", "0000abcd", "handed on"))

    def test_no_change_is_said_and_cleaned_up(self):
        told = self.run_job(task="no change please")
        self.assertIn("no change", told)
        self.assertEqual(self.cards["code-0000abcd"]["state"], "done")  # it finished: nothing needed changing
        self.assertNotIn("code/0000abcd", subprocess.run(["git", "branch"], cwd=self.repo, capture_output=True, text=True).stdout)

    def test_a_long_report_is_kept_whole_in_a_file(self):
        told = self.run_job(task="make no change; long report please")
        path = re.search(r"Its full report: (\S+?)\. ", told)[1]
        text = Path(path).read_text()
        self.assertTrue(text.strip().endswith("END"))
        self.assertGreater(len(text), agent_code.Jobs.REPORT_AT)
        self.assertIn("line of the report", told)                 # the model gets it too

    def test_what_it_may_not_touch(self):
        with self.assertRaises(agent_code.CodeError):
            agent_code.find_repo("nothere")
        with self.assertRaises(agent_code.CodeError):
            agent_code.find_repo(str(self.tmp))  # not under ~/src or ~/GitHub
        (self.src / "brand").mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.src / "brand", check=True)
        with self.assertRaises(agent_code.CodeError):  # private: a cloud model may not see it
            asyncio.run(self.jobs.run("0000abce", "brand", "x", {"name": "groq:m", "provider": "groq", "model": "m"},
                                      "k", [], "http://x", self.card))

    def test_model_names(self):
        self.assertEqual(agent_code.model_of({"name": "gemini:gemini-3.8-flash"}), "google/gemini-3.8-flash")
        self.assertEqual(agent_code.model_of({"name": "groq:openai/gpt-oss-120b"}), "groq/openai/gpt-oss-120b")
        self.assertEqual(agent_code.model_of({"name": "local:qwen3:8b"}), "ollama/qwen3:8b")

    def left_running(self, jid, change):
        """A job as a stopped agent leaves it: state running, its worktree there, maybe a change in it."""
        tree, branch = self.tmp / "state" / "trees" / jid, f"code/{jid}"
        tree.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "worktree", "add", "-q", "-b", branch, str(tree), "HEAD"], cwd=self.repo, check=True)
        if change:
            (tree / "README").write_text("hello\nhalf done\n")
        self.jobs.save({"id": jid, "repo": str(self.repo), "tree": str(tree), "branch": branch, "base": "x",
                        "task": "a change", "model": "gemini:g", "state": "running", "planner": "1234abcd"})
        return tree

    def test_jobs_left_running_are_ended_keeping_a_change(self):
        kept_tree = self.left_running("0000aaaa", change=True)
        gone_tree = self.left_running("0000bbbb", change=False)
        self.jobs.save({"id": "0000cccc", "state": "waiting"})   # not running: left alone
        out = {j["id"]: j for j in self.jobs.recover()}
        self.assertEqual(set(out), {"0000aaaa", "0000bbbb"})
        self.assertEqual(self.jobs.load("0000aaaa")["state"], "interrupted")
        self.assertTrue(self.jobs.load("0000aaaa")["commit"])
        self.assertFalse(kept_tree.exists() or gone_tree.exists())
        branches = subprocess.run(["git", "branch"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertIn("code/0000aaaa", branches)
        self.assertNotIn("code/0000bbbb", branches)
        shown = subprocess.run(["git", "show", "code/0000aaaa:README"], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertEqual(shown, "hello\nhalf done\n")
        self.assertEqual(self.jobs.load("0000cccc")["state"], "waiting")
        self.assertEqual(self.jobs.recover(), [])   # once
        self.assertIn("interrupted", [r.get("outcome") for r in self.spent()])

    def test_a_task_whose_job_a_restart_ended_goes_back_to_the_runner(self):
        log = self.tmp / "planner.log"
        fake = self.tmp / "planner"
        fake.write_text(f"#!/bin/sh\necho \"$*\" >> {log}\n")
        fake.chmod(0o755)
        agent_code.PLANNER = str(fake)
        for i in range(4):   # restarted four times: started again three times, then left for the owner
            self.left_running(f"0000000{i}", change=False)
            self.jobs.recover()
        calls = log.read_text().splitlines()
        self.assertEqual(calls.count("start 1234abcd --undo"), 3)
        self.assertEqual(sum("the runner will start it again" in c for c in calls), 3)
        kept = self.left_running("000000ff", change=True)   # a change kept on its branch: not started again
        self.jobs.recover()
        self.assertEqual(log.read_text().splitlines().count("start 1234abcd --undo"), 3)


if __name__ == "__main__":
    unittest.main()
