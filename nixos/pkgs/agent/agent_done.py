"""Run until done: has the request been carried out, by what the tools returned? (docs/orchestration.md → 7, step 1-2)

The Assistant's loop used to stop at 8 model rounds, or whenever the model wrote an answer, whether or not every part of
the request had been done. This reads the owner's request into its parts (a verb and what it applies to), and the turn's
record of tool calls (`evidence`: tool, tier, status, result), and says what has no call behind it. The loop sends that
back to the model as a reminder instead of ending the turn; the model, not this code, decides how to do it. Nothing
here runs anything. An approval card the owner denied counts as handled (the owner decided), a refusal too.
"""

from __future__ import annotations

import difflib
import re

# verbs that change something (the tools' `do` / `apply` / `pay` tiers) and verbs that look at something
CHANGE = ("add|make|create|save|write|set|move|copy|delete|remove|rename|restart|build|partition|format|install|schedule|"
          "book|put|edit|update|mount|unmount|trash|split|record|log")
LOOK = "read|check|look|find|show|tell|compare|list|open|get|see|inspect|search|summari[sz]e|work out|figure out"
_CONN = r"(?:(?:and|then|also|please|first|next|finally|(?:can|could) you)\s+)"
_VERB = rf"(?:{CHANGE}|{LOOK})"
_REST = rf"(?P<{{n}}>.*?)(?=[.;!?,]|\s+(?:and|then)\s+(?:then\s+)?{_VERB}\b|$)"
CLAUSE = re.compile(rf"(?:^|[.;:,!?]\s*){_CONN}*(?P<verb>{_VERB})\b" + _REST.format(n="rest")
                    + rf"|\b{_CONN}+(?P<verb2>{_VERB})\b" + _REST.format(n="rest2"), re.I)
MANY = re.compile(r"\b(?:each|every|per|one for each|subtasks?)\b", re.I)
MAX_NUDGES = 3


def parts(request: str) -> list[tuple[str, str, str]]:
    """The request as [(kind, verb, the words after it)], kind 'change' or 'look', in order. Questions ("which
    generation am I on") have no leading verb and give none: the model answers them from what it reads."""
    out = []
    for m in CLAUSE.finditer(request):
        verb = (m["verb"] or m["verb2"]).lower()
        rest = (m["rest"] if m["verb"] else m["rest2"]).strip()
        # "add a task ... and a calendar event ...": the second clause has no verb of its own
        out.append(("change" if re.fullmatch(CHANGE, verb) else "look", verb, rest[:120]))
    return out


def changed(ev: dict) -> bool:
    """A change reached its end: it ran, the owner was asked (and answered, yes or no), or the gate refused it (the
    decision is made; more rounds would only try the same thing again)."""
    if ev.get("status") == "refused":
        return True
    if ev.get("tier") in ("do", "apply", "pay"):
        return ev.get("status") in ("ok", "needs_approval") and not str(ev.get("result", "")).startswith(
            ("not run", "bad args", "no tool", "NOT RUN"))
    return False


STOP = {"with", "that", "this", "then", "them", "from", "into", "have", "make", "added", "show", "tell", "what", "when",
        "your", "their", "each", "every", "subtask", "subtasks", "question", "item", "items", "one"}
AND_THING = re.compile(r"\s+and\s+(?=(?:an?|the|my|his|her|their)\s)", re.I)


def words(text: str) -> set[str]:
    """The distinctive words of a text: camelCase and `-` / `__` split ("settings__setVolume" → settings, set, volume)."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return {w for w in re.findall(r"[a-z0-9]{4,}", text.lower())} - STOP


# what a request calls the things a tool changes ("add a task" → planner), so a part and its call are found together
TOOL_WORDS = {
    "sys-service": {"service", "services", "restart", "start", "stop"},
    "sys-partition": {"partition", "partitions", "disk", "drive", "table", "split"},
    "sys-format": {"format", "disk", "drive", "filesystem"},
    "sys-mount": {"mount", "unmount", "drive", "disk"},
    "sysbuild": {"build", "rebuild", "system", "switch", "cleanup", "rollback"},
    "ui-theme": {"theme", "themes", "colors", "colour"},
    "ui-window": {"window", "windows", "open", "close", "focus"},
    "fileop": {"copy", "move", "rename", "trash", "delete", "file", "files", "folder"},
    "handoff": {"hand", "claude", "assign"},
}


def tool_words(e: dict) -> set[str]:
    """The nouns a call is about: its tool's (TOOL_WORDS), and for the planner by subcommand (`event add` → events, `add` →
    tasks), so "a task and a calendar event" are two parts for two calls."""
    if e["tool"] == "planner":
        sub = str(e.get("brief", "")).lower().split(" ", 1)[0]
        return {"event", "events", "calendar", "agenda"} if sub in ("event", "agenda") else {"task", "tasks", "project", "projects", "milestone"}
    return TOOL_WORDS.get(e["tool"], set())


def related(a: set, b: set) -> bool:
    """Words in common, a word and its longer form counting ("restart" / "restarting")."""
    return any(x == y or x.startswith(y) or y.startswith(x) for x in a for y in b)


def pieces(request: str) -> list[dict]:
    """The request as a checklist: one item per verb clause, a change clause split where it names a second thing
    ("add a task X and a calendar event Y" → two). Each: {part, kind, words, done, evidence}."""
    out = []
    for kind, verb, rest in parts(request):
        things = AND_THING.split(rest) if kind == "change" else [rest]
        for t in things:
            out.append({"part": f"{verb} {t}".strip()[:140], "kind": kind, "words": sorted(words(t)), "done": False, "evidence": ""})
    return out


def part_done(item: dict, evidence: list[dict]) -> str:
    """The call that did this part ('' when none): a look needs a call that ran; a change needs a finished change call that is
    about it: its tool or arguments share a word with the part (any finished change if the part has no distinctive word)."""
    if item["kind"] == "look":
        ran = [e for e in evidence if e.get("status") == "ok" and not str(e.get("result", "")).startswith(("not run", "bad args", "no tool", "NOT RUN"))]
        return f"{ran[-1]['tool']} {ran[-1].get('brief', '')}".strip() if ran else ""   # a look needs a call that ran
    verb = item["part"].split(" ", 1)[0].lower()
    for e in evidence:
        if e["tool"] == "shell" and verb[:5] not in str(e.get("brief", "")).lower():
            continue   # a shell command is anything: it does a part only if it does what the part's verb says (restart → systemctl restart)
        if changed(e) and (not item["words"] or related(set(item["words"]), words(f"{e['tool']} {e.get('brief', '')}") | tool_words(e))):
            return f"{e['tool']} {e.get('brief', '')}".strip()
    return ""


def new_work(request: str) -> dict:
    """The work record of one request, kept in the conversation file (docs/orchestration.md → 7): the goal, what it is done
    when (the parts, below), what's known, what's left, and a log of every step. Written by the code from the request:
    the same checklist for every model, small ones included. Never makes a planner task."""
    return {"goal": request.strip()[:400], "done_when": pieces(request), "known": [], "left": [], "log": []}


def update(work: dict, evidence: list[dict], who: str = "") -> dict:
    """After a round: log the new calls, tick the parts that have a call behind them, say what's known and what's left."""
    for e in evidence[len(work["log"]):]:
        work["log"].append({"n": len(work["log"]) + 1, "who": who, "tool": e["tool"], "what": e.get("brief", ""),
                            "tier": e.get("tier"), "status": e.get("status"), "result": str(e.get("result", ""))[:160]})
    for item in work["done_when"]:
        if not item["done"]:
            item["evidence"] = part_done(item, evidence)
            item["done"] = bool(item["evidence"])
    work["left"] = [i["part"] for i in work["done_when"] if not i["done"]]
    work["known"] = [f"{e['tool']} {e.get('brief', '')}: {str(e.get('result', ''))[:80]}".strip() for e in evidence[-5:]]
    return work


def unfinished(request: str, evidence: list[dict], nudges: int = 0, work: dict | None = None) -> str | None:
    """What the model should be told before it may end the turn, or None when every part has a call behind it."""
    if nudges >= MAX_NUDGES:
        return None
    work = update(work if work is not None else new_work(request), evidence)
    if not work["done_when"]:
        return None
    missing = list(work["left"])
    made = [e for e in evidence if changed(e)]
    if not missing and made and any(i["kind"] == "change" for i in work["done_when"]) and MANY.search(request) and len(made) < 2:
        missing.append("the request says each / every / subtasks: that is one call per item, and only one call was made")
    if not missing:
        return None
    done = "; ".join(f"{e['tool']} {e.get('brief', '')}".strip() for e in evidence) or "no tool calls"
    return ("(from the agent, not the owner) You are not done yet. The request's parts with no tool call behind them: "
            + " | ".join(missing)[:600] + f". Calls so far: {done[:400]}. Do the missing parts now with the tools "
            "(call tool_help if unsure how), then answer. Say a part is done only when a tool result shows it. If something "
            "truly can't be done, say which part and why.")


def stuck(evidence: list[dict], limit: int = 3) -> bool:
    """The same call (tool and arguments) made `limit` times: more rounds won't change anything."""
    seen: dict[str, int] = {}
    for e in evidence:
        key = f"{e['tool']} {e.get('brief', '')}"
        seen[key] = seen.get(key, 0) + 1
        if seen[key] >= limit:
            return True
    return False


# --- a change call with arguments the tool doesn't have (small models invent them: `planner create --subtasks`) ---

def subcommands(tool: str, usage: str) -> list[str]:
    """The words that follow the tool's name at the start of a usage line (`  planner add TITLE …` → add)."""
    seen: list[str] = []
    for m in re.finditer(rf"^\s+{re.escape(tool)}\s+([a-z][\w-]*)\b", usage, re.M):
        if m[1] not in seen:
            seen.append(m[1])
    return seen


def synopsis(tool: str, usage: str, budget: int) -> str:
    """A long usage cut to its first lines hides the subcommands (planner's `add` is 3 000 characters in). With four or
    more `tool sub …` lines, show those lines alone, each cut short; otherwise the head, as before."""
    lines = [ln.rstrip()[:78] for ln in usage.splitlines() if re.match(rf"^\s+{re.escape(tool)}\s+[a-z]", ln)]
    if len(lines) < 4:
        return usage[:budget]
    out = ""
    for ln in lines:
        if len(out) + len(ln) + 1 > budget:
            break
        out += ln + "\n"
    return out + f"(for one subcommand's options: tool_help {tool})"


def check_usage(tool: str, args: list, usage: str) -> str | None:
    """None when the call looks like the tool's usage; else a line saying what isn't, and what is."""
    if not usage or not isinstance(args, list):
        return None
    known = set(re.findall(r"--[a-z][\w-]*", usage)) | {"--json", "--help"}   # the agent drops --json itself
    subs = subcommands(tool, usage)
    words = [a for a in args if isinstance(a, str)]
    first = next((a for a in words if not a.startswith("-")), None)
    if len(subs) >= 2 and first is not None and words and not words[0].startswith("-") and first not in subs \
            and not re.search(r"^\s+%s\s+[A-Z\[<]" % re.escape(tool), usage, re.M):
        near = difflib.get_close_matches(first, subs, n=1)
        return (f"not run: `{tool} {first}` is not a subcommand of {tool}"
                + (f" (did you mean `{near[0]}`?)" if near else "") + f". Subcommands: {', '.join(subs)}. "
                f"Call tool_help for {tool} to see each one's options.")
    bad = []
    for a in words if known - {"--json", "--help"} else []:   # a usage that documents no options can't judge any
        flag = a.split("=")[0]
        if flag.startswith("--") and re.fullmatch(r"--[a-z][\w-]*", flag) and flag not in known and flag not in bad:
            bad.append(flag)
    if bad:   # all of them at once: one at a time, a small model gives up on the command after the second try
        mains = [f for f in sorted(known) if f not in ("--json", "--help")]
        return (f"not run: {tool} has no option {', '.join(bad)}. Run it again WITHOUT {'it' if len(bad) == 1 else 'them'} "
                f"(put that information in the title or notes instead), or use one of its real options: "
                + ", ".join(mains)[:500] + ".")
    return None
