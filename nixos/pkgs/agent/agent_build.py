"""Build cards: a system build, upgrade, rollback, clean-up or library bump the agent asked for (through agentd, as
`sysbuild …`), followed live in the chat window (@chris/ui/agent → BuildCard) instead of a command that sits silent
for minutes and then prints a wall of output.

The model's `sysbuild request|upgrade|rollback|cleanup|bump` runs without --wait: it only queues the job and prints
its id. The agent then reads that job from the build service's socket (`{"op": "job"}`, the same read `sysbuild job`
makes) about once a second and sends the card again whenever it moved: queued, each step, Nix's built/total counts,
then what came of it. A build can restart the agent itself (when it changes the agent); the window then asks for the
card (op "build") until the job is finished, so the card still ends right.

The card's buttons are answers: `restart-apps` (sysbuild restart-apps) and `rollback` (sysbuild rollback BEFORE),
both through agentd like any call; a rollback asks for the owner's OK there and is followed as a card of its own."""
import datetime as dt
import json
import os
import re
import socket
import subprocess

SOCKET = os.environ.get("SYSBUILD_SOCKET", "/run/sysbuild/sysbuild.sock")
# subcommand → (while it runs, what the window's line says)
FOLLOW = {
    "request": "Building the system",
    "bump": "Moving the apps to the new library",
    "upgrade": "Upgrading NixOS",
    "rollback": "Rolling back",
    "cleanup": "Cleaning up old versions",
}
STEPS = ["checking", "building", "switching", "restarting", "verifying"]   # a build's steps, in order (sysbuildd)
JOB = re.compile(r"^job ([0-9a-f]{8})\b", re.M)
SERVICE = re.compile(r"^(.+?)\.service restarted$")


def follows(tool_id, args):
    """A sysbuild call that queues a job to follow: its subcommand, else None (reads, dry runs, --pin-only/--json)."""
    if tool_id != "sysbuild" or not args or args[0] not in FOLLOW:
        return None
    if any(a in args for a in ("--dry-run", "--pin-only", "--json")):
        return None
    return args[0]


def without_wait(args):
    """The call as it runs here: never --wait (the agent follows the job itself)."""
    return [a for a in args if a != "--wait"]


def job_id(output):
    """The job a sysbuild call queued ("job ea722c2c queued, position 1"), else None."""
    m = JOB.search(output or "")
    return m[1] if m else None


def fetch(job, timeout=5):
    """The job as the build service has it (queued, running or finished), else None."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCKET)
        s.sendall((json.dumps({"op": "job", "id": job}) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    finally:
        s.close()
    r = json.loads(data)
    return r.get("job") if r.get("ok") else None


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat() if t else None


def steps_of(job):
    """The steps as the window draws them: what ran (done, the current one running, the last one failed when the job
    failed before rolling back), then the usual ones still to come."""
    seen = [s["step"] for s in job.get("steps") or []]
    state = job["state"]
    out = []
    for i, name in enumerate(seen):
        last = i == len(seen) - 1
        status = "running" if last and state == "running" else "done"
        if state == "failed" and name != "rolling back" and (last or seen[i + 1] == "rolling back"):
            status = "failed"
        out.append({"id": name, "title": name[:1].upper() + name[1:], "status": status})
    if state in ("queued", "running") and job["kind"] in ("build", "bump", "upgrade"):
        out += [{"id": n, "title": n[:1].upper() + n[1:], "status": "pending"} for n in STEPS if n not in seen]
    return out


def done_label(job):
    before, after = job.get("generation_before"), job.get("generation_after")
    result = " ".join((job.get("result") or "").split())
    if job["state"] == "failed":
        if job.get("rolled_back"):
            return f"Build failed: rolled back to generation {before}" if before else "Build failed: rolled back"
        return "Build failed: nothing changed"
    if job["kind"] == "cleanup":
        return result[:1].upper() + result[1:120] if result else "Cleaned up"
    if after and before and after != before:
        return f"Switched to generation {after}"
    if result.startswith("nothing changed"):
        return "Nothing changed: the system was already this"
    return result[:1].upper() + result[1:120] if result else "Done"


def card(job, card_id, sub, position=None, tasks=None):
    """The build card for a job as it is now."""
    state = job["state"]
    c = {"kind": "build", "id": card_id, "job": job["id"], "label": FOLLOW.get(sub, "Building the system"),
         "state": state, "steps": steps_of(job)}
    if state == "queued" and position:
        c["position"] = position
    if state == "running":
        if job.get("detail"):
            c["detail"] = job["detail"]
        if isinstance(job.get("progress"), (int, float)):
            c["progress"] = max(0.0, min(1.0, float(job["progress"])))
    if job.get("started"):
        c["startedAt"] = iso(job["started"])
    if state in ("done", "failed"):
        c["doneLabel"] = done_label(job)
        c["result"] = job.get("result") or ""
        if job.get("finished"):
            c["finishedAt"] = iso(job["finished"])
        before, after = job.get("generation_before"), job.get("generation_after")
        if before:
            c["before"] = before
        if after:
            c["generation"] = after
        if job.get("rolled_back"):
            c["rolledBack"] = True
        r = job.get("restarts") or {}
        # "agent.service restarted" → "agent service"; other notes ("system map merged") aren't restarts
        restarted = [SERVICE.sub(r"\1 service", x) for x in r.get("done") or [] if SERVICE.match(x)]
        if restarted:
            c["restarted"] = restarted
        apps = [a.get("name") for a in r.get("apps") or [] if a.get("name")]
        if apps:
            c["apps"] = apps
        if r.get("needs") in ("log out", "restart"):
            c["needs"] = r["needs"]
        c["canRollBack"] = bool(state == "done" and before and after and before != after and job["kind"] != "cleanup")
    if tasks:
        c["tasks"] = tasks
    return c


def task_ids(job):
    """The planner tasks the job's requests named."""
    out = []
    for r in job.get("requests") or []:
        for t in r.get("tasks") or []:
            if t.get("id") and t["id"] not in out:
                out.append(t["id"])
    return out


def changed(a, b):
    """Whether the window should get the card again (the clock it draws itself)."""
    return a is None or {k: v for k, v in a.items() if k != "tasks"} != {k: v for k, v in b.items() if k != "tasks"}


def line(c):
    """The card for the model (and a saved conversation's history)."""
    if c["state"] in ("queued", "running"):
        step = next((s["title"].lower() for s in c["steps"] if s["status"] == "running"), c["state"])
        return f"[{c['state']}] {c['label']} (job {c['job']}): {step}" + (f" {c['detail']}" if c.get("detail") else "")
    bits = [c.get("doneLabel") or c["state"]]
    if c.get("restarted"):
        bits.append("restarted " + ", ".join(c["restarted"]))
    if c.get("apps"):
        bits.append(", ".join(c["apps"]) + (" restarted" if c.get("appsRestarted") else " still run the old version (Restart on the card)"))
    if c.get("needs"):
        bits.append(f"needs a {c['needs']} to finish")
    return f"[{c['state']}] {c['label']} (job {c['job']}): " + "; ".join(bits) + (f"\n    {c['result']}" if c["state"] == "failed" else "")


# ---- what's newer (system-updates) and the kept versions (sysbuild generations): cards you act on ----
UPDATES_CACHE = os.path.expanduser("~/.cache/system-updates.json")   # system-updates keeps its last result here


def listing(tool_id, args):
    """A call whose answer is a card to act on: "updates" or "generations", else None (help, diff…)."""
    if not isinstance(args, list) or any(a in ("-h", "--help") for a in args):
        return None
    if tool_id == "system-updates":
        return "updates"
    if tool_id == "sysbuild" and args[:1] == ["generations"]:
        return "generations"
    return None


def updates_card(card_id, path=UPDATES_CACHE):
    """system-updates' last result → an updates card (Upgrade offered when a newer OS release is out)."""
    with open(path) as f:
        d = json.load(f)
    entries = []
    for e in d.get("entries") or []:
        if not all(isinstance(e.get(k), str) and e.get(k) for k in ("group", "name", "installed", "available")):
            continue
        x = {k: e[k] for k in ("group", "name", "installed", "available")}
        for k in ("kind", "note"):
            if isinstance(e.get(k), str) and e[k]:
                x[k] = e[k]
        entries.append(x)
    c = {"kind": "updates", "id": card_id, "entries": entries[:100]}
    if d.get("checked_at"):
        c["checkedAt"] = d["checked_at"]
    if any(e.get("kind") == "release" and e["installed"] != e["available"] for e in entries):
        c["upgrade"] = "offered"
    return c


def generations(timeout=30):
    """sysbuild generations --json → the kept versions, newest first."""
    exe = os.path.expanduser("~/.local/bin/sysbuild")   # the service's PATH is Nix store paths only
    out = subprocess.run([exe if os.path.exists(exe) else "sysbuild", "generations", "--json"], capture_output=True, text=True, timeout=timeout, check=True)
    return json.loads(out.stdout)


def generations_card(gens, card_id):
    """The kept versions as a generations card, each with the tasks it was built for; Roll back on the others."""
    rows = []
    for g in sorted(gens, key=lambda g: -int(g["number"]))[:500]:
        r = {"number": int(g["number"]), "date": str(g.get("date") or ""), "version": str(g.get("version") or "")}
        if not r["date"] or not r["version"]:
            continue
        if g.get("current"):
            r["current"] = True
        if g.get("booted"):
            r["booted"] = True
        ts = [{"id": t["id"], "title": t["title"]} for t in g.get("tasks") or [] if t.get("id") and t.get("title")]
        if ts:
            r["tasks"] = ts
        rows.append(r)
    return {"kind": "generations", "id": card_id, "generations": rows, "canRollBack": len(rows) > 1}


SHOWN_LISTING = {
    "updates": "SHOWN: the owner sees what's newer as a card (the OS release with an Upgrade button, then each app or "
               "library line). Don't list them again; say in a sentence what matters (is there a release worth "
               "taking now?). Upgrading is the owner's button: don't run sysbuild upgrade unless they ask.\n",
    "generations": "SHOWN: the owner sees the kept system versions as a card (date, NixOS version, the tasks each was "
                   "built for, a Roll back button on each). Don't list them again; answer what they asked in a "
                   "sentence. Rolling back is the owner's button: don't run sysbuild rollback unless they ask.\n",
}


def listing_line(c):
    """An updates or generations card as history text."""
    if c["kind"] == "updates":
        if not c["entries"]:
            return "[updates] everything is up to date"
        return "[updates]" + (" (upgrade asked for)" if c.get("upgrade") == "started" else "") + "\n" + "\n".join(
            f"    {e['group']}: {e['name']} {e['installed']} → {e['available']}" + (f" ({e['note']})" if e.get("note") else "")
            for e in c["entries"][:20])
    return "[generations]" + (f" (rolling back to {c['rollingBackTo']})" if c.get("rollingBackTo") else "") + "\n" + "\n".join(
        f"    {g['number']}  {g['date']}  NixOS {g['version']}" + ("  (current)" if g.get("current") else "")
        + "".join(f"\n        task {t['id'][:8]}  {t['title']}" for t in g.get("tasks", []))
        for g in c["generations"][:15])


def updates_summary(c):
    """What the model hears of an updates card: what matters in two lines, not the lines the owner already sees
    (a small model listed them all again despite being told not to, 2026-12-19)."""
    if not c["entries"]:
        return "Everything is up to date."
    rel = [e for e in c["entries"] if e.get("kind") == "release"]
    rest = [e for e in c["entries"] if e.get("kind") != "release"]
    out = [f"{e['name']}: {e['installed']} → {e['available']}" + (f" ({e['note']})" if e.get("note") else "") for e in rel]
    groups = {}
    for e in rest:
        groups.setdefault(e["group"], []).append(e["name"].split(": ")[0])
    out += [(f"{len(ns)} app(s) run an older UI library: {', '.join(ns[:6])} (each catches up the next time it's changed)"
             if g == "Libraries" else f"{g}: {len(ns)} newer ({', '.join(ns[:6])})") for g, ns in groups.items()]
    return "\n".join(out)
