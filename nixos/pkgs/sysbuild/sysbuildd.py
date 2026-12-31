"""sysbuildd — the system service's daemon: one queue for every build, upgrade, rollback and cleanup (docs/system-service.md).

Runs as root (switching and system GC need it) from the Nix store, so changing it needs a rebuild. Listens on a Unix
socket; only the owner's uid (and root) may talk to it (SO_PEERCRED). The protocol is one JSON object per line, in
and out. A request names *what* (kind, repo, commit, why, tasks), never a command: anything else is refused.

  sysbuildd --socket PATH --state DIR --owner-uid N [--status-file PATH] [--executor nix|unbuilt|fake]

Ops: {"op":"submit","request":{…}} → {"ok":true,"job":ID,"merged":bool}
     {"op":"status"} → the queue and the running job      {"op":"job","id":ID} → one job
     {"op":"log","n":N} → the last N finished jobs
Merging: a build (or cleanup) request that arrives while another of the same kind is *queued* (not yet running) joins
that job: a build always takes everything committed, so one follow-up build covers every request made during a build.
The steps a job goes through, and what it runs, belong to the executor (the builder: next task in the planner).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pwd
import re
import socket
import struct
import sys
import time
import uuid

KINDS = {"build", "bump", "upgrade", "update", "rollback", "cleanup"}
MERGEABLE = {"build", "cleanup"}
# Where repos may be (docs/storage.md → Where repos live); the daemon never runs anything from them itself.
REPO_RE = re.compile(r"^/home/[a-z_][a-z0-9_-]*/(system|src/[A-Za-z0-9._-]+|GitHub/[A-Za-z0-9._-]+)$")
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
TASK_RE = re.compile(r"^[0-9a-f]{4,8}(-[0-9a-f]{4}){0,3}(-[0-9a-f]{1,12})?$")
BY_RE = re.compile(r"^(owner|agentd|sysbuild|claude(:[A-Za-z0-9._-]{1,64})?)$")
FIELDS = {"kind", "repo", "commit", "why", "by", "tasks", "target", "sha", "generation", "dry_run", "apps", "channel", "tag"}
APP_KEYS = {"calendar", "harness", "settings", "browse"}
KEEP_FINISHED = 200
# the owner's settings (Settings → System; `sysbuild settings`): name -> (default, check)
SETTINGS = {
    "downloads": (8, lambda v: isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 32),  # parallel downloads per build
    "notify_upgrades": (True, lambda v: isinstance(v, bool)),  # the weekly "upgrade available" notification
}


class Invalid(Exception):
    pass


def validate(req: object) -> dict:
    """Check a request; return a clean copy (only known fields, right types). Raise Invalid with the reason."""
    if not isinstance(req, dict):
        raise Invalid("a request is a JSON object")
    unknown = set(req) - FIELDS
    if unknown:
        raise Invalid(f"unknown field(s): {', '.join(sorted(unknown))}")
    kind = req.get("kind")
    if kind not in KINDS:
        raise Invalid(f"kind must be one of {', '.join(sorted(KINDS))}")
    out: dict = {"kind": kind}
    why = req.get("why", "")
    if not isinstance(why, str) or len(why) > 500 or any(ord(c) < 32 and c not in "\t" for c in why):
        raise Invalid("why must be one line of text, at most 500 characters")
    out["why"] = why
    by = req.get("by", "owner")
    if not isinstance(by, str) or not BY_RE.match(by):
        raise Invalid("by must be owner, agentd, sysbuild or claude[:session]")
    out["by"] = by
    if "repo" in req:
        if not isinstance(req["repo"], str) or not REPO_RE.match(req["repo"]):
            raise Invalid("repo must be ~/system, ~/src/<name> or ~/GitHub/<name> (absolute path)")
        out["repo"] = req["repo"]
    if "commit" in req:
        if not isinstance(req["commit"], str) or not SHA_RE.match(req["commit"]):
            raise Invalid("commit must be a hex commit id (7 to 40 characters)")
        out["commit"] = req["commit"]
    tasks = req.get("tasks", [])
    if not isinstance(tasks, list) or len(tasks) > 20:
        raise Invalid("tasks must be a list (at most 20)")
    clean_tasks = []
    for t in tasks:
        if not isinstance(t, dict) or set(t) - {"id", "completes", "check"} or not isinstance(t.get("id"), str) \
                or not TASK_RE.match(t["id"]) or not isinstance(t.get("completes", False), bool) \
                or not isinstance(t.get("check", False), bool):
            raise Invalid('each task is {"id": "<planner id or 4+ char prefix>", "completes": true|false, "check": true|false}')
        clean_tasks.append({"id": t["id"], "completes": t.get("completes", False), "check": t.get("check", False)})
    out["tasks"] = clean_tasks
    if kind == "bump":
        if req.get("target") not in ("ui", "tokens"):
            raise Invalid("bump needs target ui or tokens")
        out["target"] = req["target"]
        if "sha" in req:
            if not isinstance(req["sha"], str) or not SHA_RE.match(req["sha"]):
                raise Invalid("sha must be a hex commit id")
            out["sha"] = req["sha"]
        if "apps" in req:
            if not isinstance(req["apps"], list) or not req["apps"] or any(a not in APP_KEYS for a in req["apps"]):
                raise Invalid(f"apps is a list of: {', '.join(sorted(APP_KEYS))}")
            out["apps"] = sorted(set(req["apps"]))
    elif kind == "upgrade":
        # the release the owner was shown: its full nixpkgs revision (the builder maps it to that release's URL)
        if not isinstance(req.get("sha"), str) or not re.fullmatch(r"[0-9a-f]{40}", req["sha"]):
            raise Invalid("upgrade needs sha: the 40-character nixpkgs revision system-updates found")
        out["sha"] = req["sha"]
        if "target" in req:
            raise Invalid("target is only for bump")
    elif "target" in req or "sha" in req:
        raise Invalid("target and sha are only for bump and upgrade")
    if kind == "update":
        if "channel" in req:
            if req["channel"] not in ("stable", "testing"):
                raise Invalid("channel must be stable or testing")
            out["channel"] = req["channel"]
        if "tag" in req:
            if not isinstance(req["tag"], str) or not re.fullmatch(r"hull-\d+\.\d+\.\d+(-[a-z0-9.]+)?", req["tag"]):
                raise Invalid("tag must be a release tag, hull-X.Y.Z")
            out["tag"] = req["tag"]
    elif "channel" in req or "tag" in req:
        raise Invalid("channel and tag are only for update")
    if "apps" in req and kind != "bump":
        raise Invalid("apps is only for bump")
    if kind == "rollback":
        g = req.get("generation")
        if g is not None and (not isinstance(g, int) or isinstance(g, bool) or g < 1):
            raise Invalid("generation must be a positive number")
        if g is not None:
            out["generation"] = g
    elif "generation" in req:
        raise Invalid("generation is only for rollback")
    if "dry_run" in req:
        if kind != "cleanup" or not isinstance(req["dry_run"], bool):
            raise Invalid("dry_run is only for cleanup (true/false)")
        out["dry_run"] = req["dry_run"]
    return out


def now() -> float:
    return round(time.time(), 3)


class Queue:
    """Jobs, one running at a time. State on disk (queue survives a restart; finished jobs kept for the log)."""

    def __init__(self, state_dir: str, executor, status_file: str | None = None):
        self.dir = state_dir
        self.status_file = status_file or os.path.join(state_dir, "status.json")
        self.executor = executor
        self.jobs: list[dict] = []  # queued + running, in order
        self.finished: list[dict] = []
        self.running: dict | None = None
        # what waits for the owner after successful builds: running apps to restart (the bar's click), and whether a
        # log out / restart is needed. Accumulates over builds until the owner acts (docs/system-service.md → Visible)
        self.pending: dict = {"apps": [], "needs": None, "since": None, "kind": None}
        self.wake = asyncio.Event()
        self.after_job = None  # returns True when the daemon should restart (its own package changed)
        self.needs_fn = None  # what the running desktop needs to match the current system (restart.needs_now)
        self.link = None  # planner_link.PlannerLink: the requests' planner tasks follow the job
        self.after_success = None  # e.g. refresh the version check (what's newer changed: Settings → System)
        self.watch: dict = {}  # the watch's findings: name -> {ok, detail, label, since, checked} (watch.py)
        self.check_now = asyncio.Event()  # "Check now" (Settings → System → Health): run the health checks at once
        self.settings: dict = {k: d for k, (d, _) in SETTINGS.items()}
        self.offer: dict = {}  # the upgrade last offered: {revision, label, at, answer, until}
        os.makedirs(state_dir, exist_ok=True)
        self._load()

    # ---- persistence
    def _path(self, name):
        return os.path.join(self.dir, name)

    def _load(self):
        try:
            with open(self._path("jobs.json")) as f:
                data = json.load(f)
            self.finished = data.get("finished", [])[-KEEP_FINISHED:]
            self.pending = data.get("pending", self.pending)
            self.watch = data.get("watch", {})
            self.settings.update({k: v for k, v in data.get("settings", {}).items() if k in SETTINGS and SETTINGS[k][1](v)})
            self.offer = data.get("offer", {})
            for j in data.get("queue", []):
                if j["state"] == "running":  # the daemon stopped mid-job: say so, don't silently redo it
                    j.update(state="failed", finished=now(), result="interrupted: sysbuildd stopped during this job")
                    self.finished.append(j)
                else:
                    self.jobs.append(j)
        except FileNotFoundError:
            pass

    def save(self):
        tmp = self._path("jobs.json.tmp")
        with open(tmp, "w") as f:
            json.dump({"queue": self.jobs, "finished": self.finished[-KEEP_FINISHED:], "pending": self.pending, "watch": self.watch, "settings": self.settings, "offer": self.offer}, f)
        os.replace(tmp, self._path("jobs.json"))
        status = self.status()
        tmp = self.status_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(status, f)
        os.chmod(tmp, 0o644)  # the bar, Settings and system-check read it
        os.replace(tmp, self.status_file)

    # ---- queue
    def submit(self, req: dict) -> tuple[dict, bool]:
        req = {**req, "at": now(), "id": uuid.uuid4().hex[:12]}
        if req["kind"] in MERGEABLE:
            for j in self.jobs:
                if j["state"] == "queued" and j["kind"] == req["kind"] and \
                        j["requests"][0].get("dry_run") == req.get("dry_run"):
                    j["requests"].append(req)
                    self.save()
                    if self.link:
                        self.link.on_queued(j, req.get("tasks", []))
                    return j, True
        job = {"id": uuid.uuid4().hex[:8], "kind": req["kind"], "state": "queued", "created": now(),
               "requests": [req], "steps": [], "step": None, "detail": None, "progress": None, "result": None}
        self.jobs.append(job)
        self.save()
        if self.link:
            self.link.on_queued(job, req.get("tasks", []))
        self.wake.set()
        return job, False

    def refresh_needs(self):
        """A log out / restart is pending only while it's actually true (checked against what's running)."""
        if self.needs_fn:
            try:
                self.pending["needs"] = self.needs_fn()
            except Exception:
                pass
        if not self.pending["apps"] and not self.pending["needs"]:
            self.pending.update(since=None, kind=None)

    def record_generation(self, job: dict):
        """generations.json: what each system version contains (docs/system-service.md → Versions): the commits it was
        built from (~/system, each app, the library pins) and the planner tasks built into it, for regression tracing."""
        gen = job.get("generation_after")
        if job["state"] != "done" or not gen or not job.get("manifest"):
            return
        path = os.path.join(self.dir, "generations.json")
        try:
            with open(path) as f:
                gens = json.load(f)
        except (OSError, ValueError):
            gens = {}
        e = gens.setdefault(str(gen), {"manifest": job["manifest"], "jobs": [], "tasks": [], "at": job.get("finished")})
        e["manifest"] = job["manifest"]  # the latest build that ended on this version
        e["jobs"] = (e["jobs"] + [{"id": job["id"], "kind": job["kind"], "why": "; ".join(
            r.get("why", "") for r in job.get("requests", []) if r.get("why"))}])[-20:]
        for r in job.get("requests", []):
            for t in r.get("tasks", []):
                if t["id"] not in e["tasks"]:
                    e["tasks"].append(t["id"])
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(gens, f)
        os.chmod(tmp, 0o644)  # sysbuild diff / generations (the owner) read it
        os.replace(tmp, path)

    def add_pending(self, job: dict):
        r = job.get("restarts")
        if job["state"] == "done" and r:
            have = {a["comm"] for a in self.pending["apps"]}
            self.pending["apps"] += [a for a in r.get("apps", []) if a["comm"] not in have]
            if r.get("needs") and not self.needs_fn:
                self.pending["needs"] = r["needs"]
        self.refresh_needs()
        if not (self.pending["apps"] or self.pending["needs"]):
            return
        self.pending["since"] = self.pending["since"] or now()
        self.pending["kind"] = "upgrade" if job["kind"] == "upgrade" or self.pending["kind"] == "upgrade" else "build"

    def clear_pending(self, what: str):
        if what in ("apps", "all"):
            self.pending["apps"] = []
        if what == "all":
            self.pending["needs"] = None
        if not self.pending["apps"] and not self.pending["needs"]:
            self.pending.update(since=None, kind=None)
        self.save()

    def find(self, job_id: str) -> dict | None:
        for j in self.jobs + self.finished[::-1]:
            if j["id"] == job_id:
                return j
        return None

    def status(self) -> dict:
        return {"updated": now(), "running": self.running, "pending": self.pending, "watch": self.watch,
                "settings": self.settings, "offer": self.offer, "queued": [j for j in self.jobs if j["state"] == "queued"],
                "last": self.finished[-1] if self.finished else None}

    async def run_forever(self):
        while True:
            job = next((j for j in self.jobs if j["state"] == "queued"), None)
            if job is None:
                self.wake.clear()
                await self.wake.wait()
                continue
            job.update(state="running", started=now())
            self.running = job
            self.save()

            def report(step: str, detail: str | None = None, progress: float | None = None):
                if step != job["step"]:
                    job["steps"].append({"step": step, "at": now()})
                job.update(step=step, detail=detail, progress=progress)
                self.save()
                if self.link:
                    self.link.on_step(job, step, detail)

            try:
                outcome = await self.executor(job, report)
                job.update(state="done" if outcome.get("ok") else "failed", result=outcome.get("result"),
                           **{k: v for k, v in outcome.items() if k in ("generation_before", "generation_after", "commit", "hash_fixes", "rolled_back", "restarts", "manifest")})
            except Exception as e:  # an executor bug must not stop the queue
                job.update(state="failed", result=f"sysbuildd error: {type(e).__name__}: {e}")
            job["finished"] = now()
            self.add_pending(job)
            self.record_generation(job)
            if self.link:
                self.link.on_finish(job)
            if job["state"] == "done" and self.after_success:
                self.after_success(job)
            self.running = None
            self.jobs.remove(job)
            self.finished.append(job)
            self.finished = self.finished[-KEEP_FINISHED:]
            self.save()
            if self.after_job and self.after_job():
                print("sysbuildd: my own code changed in the new system; restarting into it", flush=True)
                if self.link:
                    await asyncio.to_thread(self.link.flush)  # the tasks' last statuses go out first
                os._exit(0)  # Restart=always starts the new one; queued jobs are in jobs.json


# ---- executors (what a job runs). The real one is the builder (planner: "Builder: build, switch, automatic hash
# fixes"); until it exists every job fails with a clear message rather than pretending.

async def executor_unbuilt(job, report):
    return {"ok": False, "result": f"{job['kind']}: not built yet (sysbuild queue only; the builder is the next task)"}


def make_fake_executor(seconds: float):
    async def run(job, report):  # for tests: walks the build steps, sleeping
        for step in ("checking", "building", "switching", "verifying", "restarting"):
            report(step, progress=None)
            await asyncio.sleep(seconds)
        return {"ok": True, "result": f"fake {job['kind']} ({len(job['requests'])} request(s))"}
    return run


# ---- the socket

def peer_uid(sock: socket.socket) -> int:
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", creds)
    return uid


async def handle(queue: Queue, allowed: set[int], reader, writer):
    async def reply(obj):
        writer.write((json.dumps(obj) + "\n").encode())
        await writer.drain()

    try:
        uid = peer_uid(writer.get_extra_info("socket"))
        if uid not in allowed:
            await reply({"ok": False, "error": "not allowed (only the owner's user may use sysbuild)"})
            return
        line = await asyncio.wait_for(reader.readline(), timeout=10)
        if len(line) > 16384:
            await reply({"ok": False, "error": "request too large"})
            return
        try:
            msg = json.loads(line)
        except ValueError:
            await reply({"ok": False, "error": "not JSON"})
            return
        op = msg.get("op") if isinstance(msg, dict) else None
        if op == "submit":
            try:
                req = validate(msg.get("request"))
            except Invalid as e:
                await reply({"ok": False, "error": f"refused: {e}"})
                return
            job, merged = queue.submit(req)
            await reply({"ok": True, "job": job["id"], "merged": merged, "position": queue.jobs.index(job)})
        elif op == "status":
            await reply({"ok": True, **queue.status()})
        elif op == "job":
            job = queue.find(str(msg.get("id", "")))
            await reply({"ok": True, "job": job} if job else {"ok": False, "error": "no such job"})
        elif op == "settings":
            change = msg.get("set") or {}
            if not isinstance(change, dict) or any(k not in SETTINGS or not SETTINGS[k][1](v) for k, v in change.items()):
                await reply({"ok": False, "error": "settings: downloads 1–32, notify_upgrades true/false"})
            else:
                queue.settings.update(change)
                queue.save()
                await reply({"ok": True, "settings": queue.settings})
        elif op == "clear":
            what = msg.get("what")
            if what not in ("apps", "all"):
                await reply({"ok": False, "error": "what must be apps or all"})
            else:
                queue.clear_pending(what)
                await reply({"ok": True, "pending": queue.pending})
        elif op == "check":
            # run the health checks now (not the update checks: they have their own Check now) and answer when done
            if queue.running is not None:
                await reply({"ok": False, "error": "a build is running: the checks run when it's done"})
                return
            asked = now()
            queue.check_now.set()
            end = time.time() + 300
            while time.time() < end and any((queue.watch.get(n) or {}).get("checked", 0) < asked
                                            for n in health_checks()):
                await asyncio.sleep(0.5)
            await reply({"ok": True, "watch": queue.watch})
        elif op == "log":
            n = msg.get("n", 10)
            n = n if isinstance(n, int) and 0 < n <= KEEP_FINISHED else 10
            await reply({"ok": True, "jobs": queue.finished[-n:][::-1]})
        else:
            await reply({"ok": False, "error": "op must be submit, status, job, log, clear, settings or check"})
    except (asyncio.TimeoutError, ConnectionError):
        pass
    finally:
        writer.close()


CLEANUP_EVERY = 6 * 3600  # a low disk asks for a cleanup at most this often


SNOOZE = 7 * 86400  # "Later" asks again in a week


async def offer_upgrade(queue, owner: str, env: dict):
    """The weekly upgrade notification (owner, 2026-12-13): when system-updates found a newer NixOS release and the
    owner's toggle is on, ask once per release (Later = again in a week). Approve queues exactly that release."""
    import watch
    if not queue.settings.get("notify_upgrades", True):
        return
    try:
        with open(f"/home/{owner}/.cache/system-updates.json") as f:
            ch = json.load(f).get("channel", {})
    except (OSError, ValueError):
        return
    rev, label = ch.get("latest_revision"), ch.get("latest", "")
    if not rev or rev == ch.get("installed_revision"):
        return
    o = queue.offer
    if o.get("revision") == rev and (o.get("answer") in ("asking", "approve") or now() < (o.get("until") or 0)):
        return
    queue.offer = {"revision": rev, "label": label, "at": now(), "answer": "asking"}
    queue.save()
    body = (f"NixOS {ch.get('installed', '?').rsplit('.', 1)[0]} → {label.rsplit('.', 1)[0]}: security and bug fixes. "
            "It builds first and switches only if every check passes (and rolls back if not). Details: system-updates")
    answer = await asyncio.to_thread(watch.ask, owner, env, "System upgrade available", body,
                                     [("approve", "Upgrade"), ("later", "Later")], 2 * 86400)
    queue.offer.update(answer=answer or "later", until=now() + SNOOZE)
    if answer == "approve":
        queue.submit({"kind": "upgrade", "sha": rev, "by": "owner", "tasks": [],
                      "why": f"upgrade to {label} (approved from the notification)"})
    queue.save()


WATCH_HISTORY = 40  # state changes kept per check: Settings → System draws a check's problems on the time axis


def watch_history(prev: dict | None, ok: bool, detail: str) -> list[dict]:
    """A check's state changes, oldest first: [{at, ok, detail}], one entry each time it went bad or good again."""
    hist = list((prev or {}).get("history") or [])
    if prev is None or prev["ok"] != ok:
        hist.append({"at": now(), "ok": ok, "detail": detail})
    return hist[-WATCH_HISTORY:]


def health_checks() -> list[str]:
    """The watch's checks that Settings shows under Health (the update checks are its Updates section)."""
    import watch
    return [name for name, _, _ in watch.CHECKS if name not in watch.UPDATE_CHECKS]


async def background_check(queue, watch, name: str, label: str, owner: str, home: str, env: dict):
    """A slow watch check (the weekly full version check), run beside the others; it only records its finding."""
    ok, detail = await asyncio.to_thread(watch.run_check, name, owner, home, env)
    prev = queue.watch.get(name)
    queue.watch[name] = {"ok": ok, "detail": detail, "label": label, "checked": now(),
                         "since": prev["since"] if prev and prev["ok"] == ok else now()}
    queue.save()


async def watch_loop(queue: Queue, owner: str):
    """Run the watch's checks on their timers (never during a job), keep the findings, notify on changes, and ask for
    a cleanup when the root disk is low (docs/system-service.md → Watch)."""
    import builder
    import watch
    home = f"/home/{owner}"
    last: dict[str, float] = {}
    background: dict[str, asyncio.Task] = {}
    # a restart doesn't rerun the slow checks early: they continue from when they last ran
    for name, v in queue.watch.items():
        last[name] = v.get("checked") or 0
    await asyncio.sleep(20)  # let the system settle after a (re)start
    while True:
        if queue.check_now.is_set() and queue.running is None:
            queue.check_now.clear()
            for name in health_checks():
                last[name] = 0
        if queue.running is None:
            env = builder.session_env()
            changed = False
            for name, label, every in watch.CHECKS:
                if time.time() - last.get(name, 0) < every:
                    continue
                last[name] = time.time()
                if name in watch.BACKGROUND:
                    if name not in background or background[name].done():
                        background[name] = asyncio.create_task(background_check(queue, watch, name, label, owner, home, env))
                    continue
                ok, detail = await asyncio.to_thread(watch.run_check, name, owner, home, env)
                if name == "versions" and "offer" not in background or name == "versions" and background["offer"].done():
                    background["offer"] = asyncio.create_task(offer_upgrade(queue, owner, env))
                prev = queue.watch.get(name)
                if prev is None or prev["ok"] != ok:
                    if not ok:
                        await asyncio.to_thread(watch.notify, owner, env, f"{label}: problem", detail, True)
                    elif prev is not None:
                        await asyncio.to_thread(watch.notify, owner, env, f"{label}: OK again", detail, False)
                extra = {}
                if name == "release":
                    # a new Hull release: one notification per release (the bar item stays until it is applied)
                    extra["notified"] = (prev or {}).get("notified")
                    if detail.startswith("update available"):
                        tag = detail.split(":", 1)[1].split("(")[0].strip()
                        if extra["notified"] != tag:
                            await asyncio.to_thread(watch.notify, owner, env, f"{tag.capitalize()} is available",
                                                    "`sysbuild changes` shows what is in it; ask the assistant to update, or run `sysbuild update`.",
                                                    False)
                            extra["notified"] = tag
                queue.watch[name] = {"ok": ok, "detail": detail, "label": label, "checked": now(),
                                     "since": prev["since"] if prev and prev["ok"] == ok else now(),
                                     "history": watch_history(prev, ok, detail), **extra}
                changed = True
                if name == "disk" and not ok:
                    recent = [j for j in queue.jobs + queue.finished
                              if j["kind"] == "cleanup" and now() - (j.get("finished") or now()) < CLEANUP_EVERY]
                    if not recent:
                        queue.submit({"kind": "cleanup", "by": "sysbuild", "tasks": [],
                                      "why": f"the root disk is low ({detail})"})
            if changed:
                queue.save()
        try:
            await asyncio.wait_for(queue.check_now.wait(), 30)
        except asyncio.TimeoutError:
            pass


def refresh_versions(owner: str):
    """After a successful job, re-run the quick version check (as the owner, in the background): what's newer just
    changed (an app built, a library bumped, an upgrade), and Settings → System shows it."""
    import subprocess
    import threading

    def run():
        try:
            subprocess.run(["runuser", "-u", owner, "--", f"/home/{owner}/system/bin/system-updates"],
                           capture_output=True, timeout=300, env={"HOME": f"/home/{owner}", "PATH": os.environ.get("PATH", "")})
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def code_changed() -> bool:
    """True when the running system's sysbuildd unit points at a different copy of this code than the one running."""
    unit = "/run/current-system/etc/systemd/system/sysbuildd.service"
    try:
        with open(unit) as f:
            return os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))) not in f.read()
    except OSError:
        return False


async def main_async(args):
    if args.executor == "fake":
        executor = make_fake_executor(args.fake_seconds)
    elif args.executor == "nix":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import builder
        executor = builder.executor
    else:
        executor = executor_unbuilt
    queue = Queue(args.state, executor, args.status_file)
    if args.executor == "nix":
        import planner_link
        import restart
        queue.needs_fn = restart.needs_now
        queue.link = planner_link.PlannerLink(args.owner, f"/home/{args.owner}")
        queue.after_success = lambda job: refresh_versions(args.owner)
    queue.refresh_needs()
    if args.executor == "nix":
        queue.after_job = code_changed
    allowed = {0, args.owner_uid}
    if os.path.exists(args.socket):
        os.unlink(args.socket)
    server = await asyncio.start_unix_server(lambda r, w: handle(queue, allowed, r, w), path=args.socket)
    os.chmod(args.socket, 0o666)  # the uid check (SO_PEERCRED) is the guard, so any local user can be told no
    queue.save()
    print(f"sysbuildd: listening on {args.socket}, state in {args.state}", flush=True)
    async with server:
        loops = [server.serve_forever(), queue.run_forever()]
        if args.executor == "nix":
            loops.append(watch_loop(queue, args.owner))
        await asyncio.gather(*loops)


def main(argv=None):
    p = argparse.ArgumentParser(prog="sysbuildd")
    p.add_argument("--socket", required=True)
    p.add_argument("--state", required=True)
    p.add_argument("--owner-uid", type=int, required=True)
    p.add_argument("--owner", default=None, help="the owner's user name (default: the owner uid's; runs the planner command as them)")
    p.add_argument("--status-file", help="where readers find the status (default: STATE/status.json)")
    p.add_argument("--executor", choices=["unbuilt", "fake", "nix"], default="unbuilt")
    p.add_argument("--fake-seconds", type=float, default=1.0)
    args = p.parse_args(argv)
    args.owner = args.owner or pwd.getpwuid(args.owner_uid).pw_name
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
