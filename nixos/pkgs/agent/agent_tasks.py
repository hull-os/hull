"""Tasks cards: what a planner command read (ls / next / show) or made or changed (add, edit, done…), as the planner's own
tasks, inside the command's action card (see the end of this file), so the chat window shows them as a tree the owner can check off and open right there (@chris/ui/agent → TasksCard; the window saves a
check through the planner app's server, 127.0.0.1:8770).

The tool's text output says which tasks and in what order (each line starts with a task's 8-character id and its
[ ] box, indented under its parent); the planner app's API gives each one's fields. Only the tasks the output named
are on the card, each under its nearest named ancestor."""
import datetime as dt
import json
import os
import re
import urllib.request

PLANNER_URL = os.environ.get("PLANNER_URL", "http://127.0.0.1:8770")
READS = {"ls": None, "next": "Next up", "show": None}   # the planner reads that list tasks → the card's title
LINE = re.compile(r"^\s*(?:task:)?([0-9a-f]{8})  \[[ x0-9/]*\]", re.M)
MAX = 300   # tasks on one card (the window takes up to 500)
# the statuses the window draws (TaskStatus in @chris/ui); any other is left out and follows from `done`
STATUSES = {"not started", "in progress", "paused", "testing", "queued", "checking", "building", "fixing hashes",
            "switching", "restarting", "verifying", "rolling back", "built", "build failed", "rolled back",
            "user check", "done"}


def ids_in(output):
    """The task ids (8 characters) the output names, in order, each once."""
    seen = []
    for m in LINE.finditer(output or ""):
        if m[1] not in seen:
            seen.append(m[1])
    return seen


def fetch():
    """Every planner task, in the API's shape (GET /api/personal/events: the series that are tasks)."""
    d = dt.date.today().isoformat()
    with urllib.request.urlopen(f"{PLANNER_URL}/api/personal/events?from={d}&to={d}", timeout=15) as r:
        return [s for s in json.loads(r.read())["series"] if s.get("isTask")]


def task_of(t):
    """One planner task as an AgentTask (its children added by tree())."""
    out = {"id": t["id"], "title": t.get("title") or "(untitled)", "done": bool(t.get("done"))}
    if t.get("status") in STATUSES:
        out["status"] = t["status"]
    b = t.get("build")
    if b and b.get("detail") and not t.get("done"):
        out["statusDetail"] = b["detail"]
    if t.get("priority"):
        out["priority"] = max(0.0, min(1.0, float(t["priority"])))
    if t.get("due"):
        out["due"] = t["due"]
    if t.get("assignee") and t["assignee"] != "owner":
        out["assignee"] = t["assignee"]
    return out


def tree(short_ids, items):
    """The named tasks as a forest: each under its nearest named ancestor, in the order the output named them."""
    by_short = {t["id"][:8]: t for t in items}
    by_id = {t["id"]: t for t in items}
    chosen = [by_short[s] for s in short_ids if s in by_short][:MAX]
    named = {t["id"]: task_of(t) for t in chosen}
    roots = []
    for t in chosen:
        p = by_id.get(t.get("parentId"))
        while p and p["id"] not in named:
            p = by_id.get(p.get("parentId"))
        (named[p["id"]].setdefault("children", []) if p else roots).append(named[t["id"]])
    return roots


def card(sub, output, items, card_id):
    """The tasks card for a planner read's output, or None when it named no task."""
    tasks = tree(ids_in(output), items)
    if not tasks:
        return None
    c = {"kind": "tasks", "id": card_id, "app": "planner", "tasks": tasks}
    title = READS.get(sub)
    if sub == "ls" and len(tasks) > 1:
        title = "Your plan"
    if title:
        c["title"] = title
    return c


# ---- action cards: the common planner commands shown as what they do (@chris/ui/agent → ActionCard) ----
# A planner command here isn't drawn as a command and its output: the window shows a line that runs like a command,
# then turns into what it did ("Created a task") with the task itself under it, checkable. The model is told the
# owner sees them, so it doesn't list them again.
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
# subcommand → (while it runs, once done, failed); reads say what they show
ACTIONS = {
    "add": ("Creating a task", "Created a task", "Couldn't create the task"),
    "edit": ("Updating the task", "Updated the task", "Couldn't update the task"),
    "done": ("Checking off the task", "Checked off", "Couldn't check off the task"),
    "note": ("Adding a note", "Added a note", "Couldn't add the note"),
    "start": ("Starting the task", "Started", "Couldn't start the task"),
    "pause": ("Pausing the task", "Paused", "Couldn't pause the task"),
    "resume": ("Resuming the task", "Resumed", "Couldn't resume the task"),
    "progress": ("Recording progress", "Recorded progress", "Couldn't record progress"),
    "link": ("Linking the tasks", "Linked", "Couldn't link the tasks"),
    "unlink": ("Unlinking the tasks", "Unlinked", "Couldn't unlink the tasks"),
    "rm": ("Removing the task", "Removed the task", "Couldn't remove the task"),
    "event add": ("Adding an event", "Added an event", "Couldn't add the event"),
    "event edit": ("Changing the event", "Changed the event", "Couldn't change the event"),
    "event rm": ("Removing the event", "Removed the event", "Couldn't remove the event"),
    "ls": ("Reading your plan", "Your plan", "Couldn't read your plan"),
    "next": ("Finding what's next", "Next up", "Couldn't find what's next"),
    "show": ("Looking up the task", "The task", "Couldn't find the task"),
}
WRITES = {"add", "edit", "done", "note", "start", "pause", "resume", "progress", "link", "unlink", "rm",
          "event add", "event edit", "event rm"}
# an event's line as `planner event add / edit` prints it: "d3cf444d  Dentist   · Fri Dec 25 10:00–10:45 · @ Main St"
EVENT_LINE = re.compile(r"^(?:event:)?[0-9a-f]{8}  (.+?)   · (.+)$", re.M)


def action(tool_id, args):
    """A planner command shown as an action card: its subcommand, else None (a --json read stays a plain result)."""
    if tool_id != "planner" or not args or "--json" in args or "--help" in args or "-h" in args:
        return None
    sub = f"event {args[1]}" if args[0] == "event" and len(args) > 1 else args[0]
    return sub if sub in ACTIONS else None


def labels(sub, args):
    """(running, done, failed) for a subcommand; `done --undo` reopens and `start --undo` un-starts."""
    if sub == "done" and "--undo" in args:
        return ("Reopening the task", "Reopened", "Couldn't reopen the task")
    if sub == "start" and "--undo" in args:
        return ("Clearing the start", "Not started", "Couldn't clear the start")
    return ACTIONS[sub]


def resolve(ref, items):
    """A task named by an id prefix, or by its title (exact, then a unique part of it), else None."""
    ref = (ref or "").strip()
    if not ref:
        return None
    hits = [t for t in items if t["id"].startswith(ref.lower())]
    if len(hits) == 1:
        return hits[0]
    low = ref.casefold()
    hits = [t for t in items if (t.get("title") or "").casefold() == low] or [t for t in items if low in (t.get("title") or "").casefold()]
    return hits[0] if len(hits) == 1 else None


def touched(sub, args, output, items):
    """The tasks a planner write made or changed, in the API's shape."""
    by_id = {t["id"]: t for t in items}
    if sub == "add":
        m = UUID.search(output or "")
        return [by_id[m[0]]] if m and m[0] in by_id else []
    if sub == "rm":
        return []
    refs = [a for a in args[1:3 if sub in ("link", "unlink") else 2] if not a.startswith("-")]
    out = []
    for r in refs:
        t = resolve(r, items)
        if t and t not in out:
            out.append(t)
    if not out:  # edit prints the task's line: its id
        out = [t for s in ids_in(output) for t in items if t["id"].startswith(s)][:5]
    return out


def action_card(sub, args, ok, output, items, card_id, tasks_id):
    """The action card for a planner command once it has run (ok or not): what it did, with the tasks it read, made
    or changed as a tasks card under it. `items` None = the planner's API couldn't be reached (then no tasks)."""
    run, done, failed = labels(sub, args)
    c = {"kind": "action", "id": card_id, "label": run, "doneLabel": done, "failedLabel": failed,
         "state": "done" if ok else "failed", "tool": "planner", "args": list(args), "output": output or ""}
    if ok and sub == "agenda":
        return c   # its agenda card comes from the planner's API (agent: calendar_card)
    if ok and sub.startswith("event "):
        # no event card yet: the line says what was set ("Added an event: Dentist · Fri Dec 25 10:00–10:45 · @ Main St")
        m = EVENT_LINE.search(output or "")
        r = re.search(r"^removed: (.+)$", output or "", re.M)
        if m:
            c["doneLabel"] = f"{done}: {m[1]} · {m[2]}"
        elif r:
            c["doneLabel"] = f"{done}: {r[1].strip()}"
        return c
    if ok and items is not None:
        inner = None
        if sub in READS:
            inner = card(sub, output, items, tasks_id)
            if inner:
                inner.pop("title", None)   # the action's line says what it is
        else:
            ts = touched(sub, args, output, items)
            if ts:
                inner = {"kind": "tasks", "id": tasks_id, "app": "planner", "tasks": [task_of(t) for t in ts]}
        if inner:
            c["card"] = inner
        if sub == "rm" or (sub in WRITES and not inner):
            m = re.search(r"^[a-z ]+: (.+)$", (output or "").strip(), re.M)
            if m:
                c["doneLabel"] = f"{done}: {m[1].strip()}"
    return c


# ---- events and the agenda: the planner's calendar side (@chris/ui/agent → EventCard, AgendaCard) ----
ACTIONS["agenda"] = ("Reading your calendar", "Your calendar", "Couldn't read your calendar")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def calendar(frm, to):
    """The planner API's occurrences between two days (inclusive) and every series: (events, series)."""
    with urllib.request.urlopen(f"{PLANNER_URL}/api/personal/events?from={frm}&to={to}", timeout=15) as r:
        d = json.loads(r.read())
    return d["events"], d["series"]


def repeat_words(r):
    """A series' repeat in words, as `planner event` prints it ("every week on mon, wed until 2027-03-31")."""
    if not r:
        return None
    every = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}.get(r.get("freq"), r.get("freq"))
    n = r.get("interval") or 1
    out = "every " + (f"{n} {every}s" if n > 1 else every)
    if r.get("byDay"):
        out += " on " + ", ".join(x.lower() for x in r["byDay"])
    if r.get("until"):
        out += f" until {r['until']}"
    return out


def event_of(s):
    """A series (an event) as an AgentEvent."""
    e = {"id": s["id"], "title": s.get("title") or "(untitled)", "start": s["start"], "allDay": bool(s.get("allDay"))}
    if s.get("end"):
        e["end"] = s["end"]
    for k in ("location",):
        if s.get(k):
            e[k] = s[k]
    if (r := repeat_words(s.get("repeat"))):
        e["repeat"] = r
    if s.get("reminders"):
        e["reminders"] = [m for m in s["reminders"] if isinstance(m, int)]
    return e


def event_card(output, card_id):
    """After `planner event add / edit`: the event it printed (its 8-character id), as an event card; else None."""
    m = EVENT_LINE.search(output or "")
    if not m:
        return None
    short = (output or "")[m.start(): m.start() + 8]
    today = dt.date.today().isoformat()
    _, series = calendar(today, today)
    s = next((x for x in series if x["id"].startswith(short) and not x.get("isTask") and x.get("start")), None)
    return {"kind": "event", "id": card_id, "app": "planner", "events": [event_of(s)]} if s else None


def agenda_range(args, today=None):
    """`planner agenda [DAY|week] [--days N]` → (first day, days), as the planner reads it."""
    today = today or dt.date.today()
    rest = list(args[1:])
    days = 1
    if "--days" in rest:
        i = rest.index("--days")
        try:
            days = max(1, min(62, int(rest[i + 1])))
        except (IndexError, ValueError):
            pass
        del rest[i:i + 2]
    words = " ".join(a for a in rest if not a.startswith("-")).strip().lower()
    if words in ("week", "this week"):
        return today, 7
    if words in ("", "today", "tonight"):
        return today, days
    if words == "tomorrow":
        return today + dt.timedelta(days=1), days
    if words[:3] in WEEKDAYS:
        return today + dt.timedelta(days=(WEEKDAYS.index(words[:3]) - today.weekday()) % 7), days
    try:
        return dt.date.fromisoformat(words), days
    except ValueError:
        pass
    for fmt in ("%b %d", "%d %b", "%B %d", "%d %B"):
        try:
            d = dt.datetime.strptime(f"{words} {today.year}", fmt + " %Y").date()
            return (d if d >= today - dt.timedelta(days=7) else d.replace(year=today.year + 1)), days
        except ValueError:
            continue
    return today, days


def agenda_card(args, card_id):
    """After `planner agenda …`: what's on over those days as an agenda card (events by time, task deadlines;
    --tasks: scheduled tasks too), as the command lists them."""
    frm, days = agenda_range(args)
    to = frm + dt.timedelta(days=days - 1)
    occ, series = calendar(frm.isoformat(), to.isoformat())
    by_id = {s["id"]: s for s in series}
    entries = []
    for ev in occ:
        m = ev.get("meta") or {}
        s = by_id.get(m.get("seriesId"), {})
        if m.get("kind") == "due":
            if s.get("done"):
                continue
            kind = "due"
        elif m.get("isTask"):
            if m.get("done") or "--tasks" not in args:
                continue
            kind = "task"
        else:
            kind = "event"
        e = {"id": m.get("seriesId") or str(ev["id"]), "title": ev["title"], "allDay": bool(ev.get("allDay"))}
        if ev.get("allDay"):
            e["start"] = ev["start"][:10]
            last = dt.date.fromisoformat(ev["end"][:10]) - dt.timedelta(days=1) if ev.get("end") else None
            if last and last.isoformat() > e["start"]:
                e["end"] = last.isoformat()
        else:
            e["start"] = ev["start"]
            if ev.get("end") and kind != "due":
                e["end"] = ev["end"]
        if ev.get("location"):
            e["location"] = ev["location"]
        if kind != "event":
            e["kind"] = kind
        elif (r := repeat_words(s.get("repeat"))):
            e["repeat"] = r
        entries.append(e)
    return {"kind": "agenda", "id": card_id, "app": "planner", "from": frm.isoformat(), "days": days, "entries": entries[:300]}
