"""Which card a command's call becomes, as the command declares it in its header (docs/system-map.md → Cards).

    card: KIND                          every call (that no `card SUB:` line names)
    card SUB, SUB: KIND                 calls whose first argument is one of these; `-` is a call with no arguments
    card SUB: action [HOLDS] [— RUNNING / DONE / FAILED]
                                        an action card (shown at once, then what it did), holding a HOLDS card when
                                        done; its words, with {1}…{9} for the call's arguments (like undo's)
    card SUB: -                         no card: the plain result

ui-map reads these lines (with this module's parser, so there is one grammar) into the system map; agentd passes
them on in its catalogue; the agent picks the builder by the card's kind, never by the command's name. A new
command whose card is a kind below needs only its header line. A plain `action` with words works for any command.

KINDS is every kind the agent can build, with where its data comes from: ui-map refuses a declaration of any other.
"""
import re

# kind → where the agent gets what the card shows (a declaration of a kind not here is refused by ui-map)
KINDS = {
    "action": "the call itself: its words (declared, or the command's own), then the card it holds",
    "tasks": "the planner's API: the tasks the call read, made or changed",
    "event": "the planner's API: the event as it is now",
    "agenda": "the planner's API: what's on over those days",
    "build": "the build service: the job the call queued, followed live",
    "updates": "system-updates' own report",
    "generations": "sysbuild generations --json",
    "checks": "the call's output: one line a check (system-check's ✓ / ! / ✗, sysbuild check's ok / PROBLEM)",
    "service": "sys-service status NAME --json, NAME the call's second argument",
    "drives": "sys-disks --json (and the call's own health report)",
    "files": "fileop's history entry for the action the call printed",
    "sources": "a web search's output: its numbered sources",
    "theme": "the design system's theme files",
    "show": "the place the call opened",
    "media": "the picture or video whose path the call printed (or the recording it started)",
    "quote": "the call's output, as text",
    "usage": "usage now --json (and usage pick --json)",
    "chart": "usage spent --json",
    "handoff": "handoff --json (the agent adds --json)",
    "sessions": "sessions ls --json: the conversations alive now (the agent runs it again with --json)",
    "messages": "message ls --json: the messages waiting (queued or held), each with Cancel",
    "found": "files find … --json: the files and folders a search by name found, newest first, as file chips (a files card)",
    "windows": "ui-window list --json: the open windows, last used first, a window ref each (app, title, workspace, tab strip)",
    "jobs": "jobsearch ls / summary --json: the Job Search app's leads, a job ref each (status, fit, when applied, what waits), with counts on a summary",
    "repos": "repos ls --json: the git checkouts in ~/system, ~/src and ~/GitHub, a repo ref each (branch, uncommitted, last commit)",
    "videos": "studio ls --json: Studio's video projects, a video ref each (format, song, clips)",
}
HOLDS = {"tasks", "event", "agenda", "drives", "files", "service", "theme", "show", "handoff"}
TAG = re.compile(r"^card(?: ([^:]+))?:\s*(.*)$")
VAR = re.compile(r"\{([^}]*)\}")


def parse(key_rest, value):
    """One `card …:` line → (rule, problem). key_rest: what follows 'card' before the colon ('' or 'SUB, SUB')."""
    when = [w.strip() for w in (key_rest or "").split(",") if w.strip()] or None
    words, _, said = value.partition(" — ")
    parts = words.split()
    if not parts:
        return None, "card: no kind"
    kind = parts[0]
    if kind == "-":
        return {"when": when, "kind": None}, None if len(parts) == 1 else "card: '-' takes nothing after it"
    if kind not in KINDS:
        return None, f"card: unknown kind {kind!r} (one of {', '.join(KINDS)}, or -)"
    rule = {"when": when, "kind": kind}
    if len(parts) > 1:
        if kind != "action" or len(parts) > 2:
            return None, f"card: only an action holds a card ({value!r})"
        if parts[1] not in HOLDS:
            return None, f"card: an action can't hold {parts[1]!r} (one of {', '.join(sorted(HOLDS))})"
        rule["holds"] = parts[1]
    if said:
        if kind != "action":
            return None, "card: only an action card has words (— RUNNING / DONE / FAILED)"
        labels = [s.strip() for s in said.split(" / ")]
        if len(labels) != 3 or not all(labels):
            return None, f"card: words are RUNNING / DONE / FAILED, three of them ({said!r})"
        for var in VAR.findall(said):
            if not (var.isdigit() and var != "0"):
                return None, f"card: unknown {{{var}}} in its words ({{1}}…{{9}}: the call's arguments)"
        rule["labels"] = labels
    return rule, None


def parse_line(line):
    """A header line → (rule, problem), or (None, None) when it isn't a card line."""
    m = TAG.match(line.strip())
    return parse(m.group(1), m.group(2)) if m else (None, None)


def rule(entry, args):
    """The card rule for a call: the first `card SUB:` line naming its first argument (`-`: none), else the plain
    `card:` line; None when the command declares none or `-` (no card)."""
    rules = (entry or {}).get("cards") or []
    first = args[0] if isinstance(args, list) and args else "-"
    if not isinstance(args, list):
        first = None   # an app's or MCP tool's arguments: only a plain `card:` line applies
    r = next((r for r in rules if r.get("when") and first in r["when"]), None) or next((r for r in rules if not r.get("when")), None)
    return r if r and r.get("kind") else None


def wants(entry, args, kind, holds=None):
    """Does the call declare this card (and, for an action, this held card)?"""
    r = rule(entry, args)
    return bool(r) and r["kind"] == kind and (holds is None or r.get("holds") == holds)


def words(r, args):
    """An action rule's (running, done, failed), {N} filled from the call's arguments; None when it declares none."""
    if not r or not r.get("labels"):
        return None
    a = args if isinstance(args, list) else []

    def fill(s):
        return VAR.sub(lambda m: a[int(m.group(1)) - 1] if int(m.group(1)) <= len(a) else "", s).replace("  ", " ").strip()
    return tuple(fill(s) for s in r["labels"])
