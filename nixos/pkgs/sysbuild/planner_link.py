"""Planner tasks follow their build (docs/system-service.md → Planner tasks and builds).

A request's tasks ({id, completes}) get each step of the job as their status (`planner build`), and at the end:
  ok + completes  → a dated note (generation, commit, job) and `planner done`
  ok              → built (stays open: a build is often one step of several)
  failed          → build failed / rolled back, with a dated note saying why; never done
Runs the `planner` command as the owner (recorded as "sysbuild" in the planner's change log), from one worker thread so
a slow or unreachable planner never holds up a build; a planner problem is logged, never a build failure.
"""

from __future__ import annotations

import os
import queue
import subprocess
import threading
import time

DETAIL_EVERY = 15  # seconds between detail updates of the same step (Nix's counts change constantly)


class PlannerLink:
    def __init__(self, owner: str, home: str):
        self.owner, self.home = owner, home
        self.q: queue.Queue = queue.Queue()
        self.last: dict[str, tuple[str, float]] = {}  # job id -> (step, when the detail was last sent)
        threading.Thread(target=self._work, daemon=True).start()

    # ---- what the queue calls

    def on_step(self, job: dict, step: str, detail: str | None):
        tasks = tasks_of(job)
        if not tasks:
            return
        prev = self.last.get(job["id"])
        now = time.time()
        if prev and prev[0] == step and now - prev[1] < DETAIL_EVERY:
            return
        self.last[job["id"]] = (step, now)
        for t in tasks:
            self.q.put(["build", t["id"], step, *(["--detail", detail] if detail else []), "--job", job["id"]])

    def on_queued(self, job: dict, tasks: list[dict]):
        for t in tasks:
            self.q.put(["build", t["id"], "queued", "--job", job["id"]])

    def on_finish(self, job: dict):
        self.last.pop(job["id"], None)
        gen, commit = job.get("generation_after"), (job.get("commit") or "")[:7]
        where = ", ".join(x for x in (f"generation {gen}" if gen else "", f"~/system {commit}" if commit else "",
                                      f"job {job['id']}") if x)
        result = " ".join((job.get("result") or "").split())
        for t in tasks_of(job):
            # the system version this build produced, on the task (regression tracing: sysbuild diff)
            res = ("done" if t["completes"] else "user check" if t.get("check") else "built") if job["state"] == "done" \
                else ("rolled back" if job.get("rolled_back") else "build failed")
            self.q.put(["record-build", t["id"], "--result", res, "--job", job["id"],
                        *(["--generation", str(gen)] if gen and job["state"] == "done" else [])])
            if job["state"] == "done" and t["completes"]:
                self.q.put(["note", t["id"], f"Done (sysbuild, {where}): {result[:300]}"])
                self.q.put(["done", t["id"]])
            elif job["state"] == "done" and t.get("check"):
                # built: now the owner tries it; their click (or planner done) checks it off
                self.q.put(["build", t["id"], "user check", "--detail", where[:200], "--job", job["id"]])
                self.q.put(["note", t["id"], f"Built (sysbuild, {where}): waiting for the owner to check it. {result[:200]}"])
            elif job["state"] == "done":
                self.q.put(["build", t["id"], "built", "--detail", where[:200], "--job", job["id"]])
            else:
                status = "rolled back" if job.get("rolled_back") else "build failed"
                self.q.put(["build", t["id"], status, "--detail", result[:200], "--job", job["id"]])
                self.q.put(["note", t["id"], f"{status} (sysbuild, {where}): {result[:600]}"])

    def flush(self, timeout: float = 60):
        """Wait until every queued planner update has gone out (before the daemon restarts itself)."""
        end = time.time() + timeout
        while self.q.unfinished_tasks and time.time() < end:
            time.sleep(0.2)

    # ---- the worker

    def _work(self):
        while True:
            args = self.q.get()
            try:
                r = subprocess.run(
                    ["runuser", "-u", self.owner, "--", f"{self.home}/system/bin/planner", *args],
                    capture_output=True, text=True, timeout=120,
                    env={"HOME": self.home, "USER": self.owner, "PATH": os.environ.get("PATH", ""),
                         "PLANNER_ACTOR": "sysbuild"})
                if r.returncode != 0:
                    print(f"sysbuildd: planner {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[:300]}", flush=True)
            except Exception as e:  # never let the planner stop this thread
                print(f"sysbuildd: planner {' '.join(args[:3])}: {e}", flush=True)
            finally:
                self.q.task_done()


def tasks_of(job: dict) -> list[dict]:
    """The job's tasks, once each; a task asked to be completed by any merged request is completed."""
    done: dict[str, bool] = {}
    check: dict[str, bool] = {}
    for r in job.get("requests", []):
        for t in r.get("tasks", []):
            done[t["id"]] = done.get(t["id"], False) or t.get("completes", False)
            check[t["id"]] = check.get(t["id"], False) or t.get("check", False)
    return [{"id": k, "completes": v, "check": check[k] and not v} for k, v in done.items()]
