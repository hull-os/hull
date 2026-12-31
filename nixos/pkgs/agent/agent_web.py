"""Web search and the agentic browser as cards (@chris/ui/agent → SourcesCard, BrowserCard).

web-search's text ends with "Sources (<model>):" and one "- title: url" line a page (agent_search.text): the card
shows those as numbered chips, the answer folded under them. The browser tools (browser__browser_*) answer in JSON;
each call is one step of a turn's trail, in words ("Opened <page>", "Read 9 form fields"), instead of a card of JSON.
"""
import json
import re

SOURCES = re.compile(r"\n*Sources \(([^)\n]*)\):\n((?:- .+\n?)+)\s*$")
SOURCE = re.compile(r"^- (.*): (https?://\S+)$")


def sources_card(query, output, card_id):
    """web-search's output → a sources card, or None when it found no sources (a failed search stays a result)."""
    m = SOURCES.search(output or "")
    if not m:
        return None
    links, seen = [], set()
    for line in m.group(2).splitlines():
        s = SOURCE.match(line.strip())
        if s and s.group(2) not in seen:
            seen.add(s.group(2))
            links.append({"title": s.group(1).strip() or s.group(2), "url": s.group(2)})
    if not links:
        return None
    c = {"kind": "sources", "id": card_id, "sources": links[:50], "by": m.group(1)}
    if query:
        c["query"] = query[:300]
    answer = output[: m.start()].strip()
    if answer:
        c["answer"] = answer
    return c


SHOWN_SOURCES = ("SHOWN: the owner sees the sources as numbered chips [1]…[{n}] (numbered as below) that open the "
                 "pages. Answer in your own words and cite a source as [n] where it helps. Don't end with a list of "
                 "sources or links; write a link out only if the owner asked for a link.\n")


def browser_args(args):
    """The browser tool's arguments as a dict (the gate gets a dict, or one JSON string in a list)."""
    if isinstance(args, dict):
        a = args
    elif isinstance(args, list) and len(args) == 1 and isinstance(args[0], str):
        try:
            a = json.loads(args[0])
        except ValueError:
            return {}
    else:
        return {}
    a = a.get("args", a) if isinstance(a, dict) else {}   # models wrap them as {"args": {…}}
    return a if isinstance(a, dict) else {}


def short(text, n=80):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def site(url):
    m = re.match(r"https?://(?:www\.)?([^/:?#]+)", url or "")
    return m.group(1) if m else None


def step(tool_id, args, ok, output, step_id):
    """One browser call → a step of the trail: {id, tool, text, detail?, url?, title?, ok}."""
    name = tool_id.split("__", 1)[-1]
    a = browser_args(args)
    try:
        r = json.loads(output) if (output or "").lstrip().startswith("{") else {}
    except ValueError:
        r = {}
    if not isinstance(r, dict):
        r = {}
    s = {"id": step_id, "tool": name, "ok": ok and not r.get("error")}
    url, title = r.get("url"), r.get("title")
    verb = {
        "browser_open": "Open " + (site(a.get("url")) or "a page"),
        "browser_state": "Read the page", "browser_fields": "Read the form", "browser_actions": "Read the links and buttons",
        "browser_fill": "Fill in the form", "browser_click": "Click", "browser_press": f"Press {a.get('key') or 'a key'}",
        "browser_scroll": "Scroll", "browser_wait": "Wait", "browser_back": "Go back",
        "browser_await_login": "Wait for you to sign in", "browser_tabs": "Read the open tabs",
        "browser_screenshot": "Take a screenshot", "browser_recipe": "Read what's known about the site",
        "browser_note": "Note how the site works",
    }.get(name, name.replace("browser_", "").replace("_", " ").capitalize())
    if not s["ok"]:
        s["text"] = verb
        first = next(iter((output or "").strip().splitlines()), "")
        s["detail"] = short(r.get("error") or first or "failed", 160)
        return s
    detail = None
    if name in ("browser_open", "browser_back"):
        text = ("Opened " if name == "browser_open" else "Went back to ") + short(title or url or "the page", 70)
        detail = site(url)
    elif name == "browser_state":
        text = "Read " + short(title or "the page", 70)
    elif name == "browser_fields":
        fields = r.get("fields") or []
        text = f"Read {len(fields)} form field{'' if len(fields) == 1 else 's'}"
        need = sum(1 for f in fields if isinstance(f, dict) and f.get("required"))
        detail = "sign-in needed" if r.get("loginRequired") else f"{need} required" if need else None
    elif name == "browser_actions":
        n = len(r.get("actions") or [])
        text = f"Read {n} link{'' if n == 1 else 's'} and button{'' if n == 1 else 's'}"
        detail = "sign-in needed" if r.get("loginRequired") else None
    elif name == "browser_fill":
        res = r.get("results") or []
        bad = [x for x in res if isinstance(x, dict) and x.get("error")]
        text = f"Filled {len(res) - len(bad)} field{'' if len(res) - len(bad) == 1 else 's'}"
        if bad:
            s["ok"] = len(bad) < len(res)
            detail = f"{len(bad)} failed: " + short(bad[0]["error"], 80)
    elif name == "browser_click":
        what = a.get("label") or a.get("text") or a.get("name")
        text = "Clicked" + (f" {short(what, 40)}" if what else "") + (f" → {short(title, 60)}" if title else "")
    elif name == "browser_scroll":
        to = r.get("scrolled") or a.get("to")
        text = "Scrolled " + ({"down": "down", "up": "up", "top": "to the top", "bottom": "to the bottom"}.get(to, "to it") if to or r.get("scrolledTo") else "")
        text = text.strip()
    elif name == "browser_await_login":
        text = {"signed_in": "You signed in", "timeout": "No sign-in in time"}.get(r.get("status"), "Waited for you to sign in")
        s["ok"] = r.get("status") != "timeout"
    elif name == "browser_recipe":
        text = "No notes for this site" if r.get("none") else "Read what's known about the site"
    else:
        text = {"browser_wait": "Waited", "browser_tabs": "Read the open tabs", "browser_screenshot": "Took a screenshot",
                "browser_note": "Noted how the site works", "browser_press": f"Pressed {a.get('key') or 'a key'}"}.get(name, verb)
    s["text"] = text
    if detail:
        s["detail"] = detail
    if url:
        s["url"] = url
    if title:
        s["title"] = title
    return s


def running_step(tool_id, args, step_id):
    """The step shown while the call runs: what it's doing ("Open support.claude.com")."""
    s = step(tool_id, args, False, "", step_id)
    return {"id": step_id, "tool": s["tool"], "text": s["text"], "ok": True, "running": True}


def trail(card_id, steps, state="running"):
    """The turn's browser card: its steps, and the page it's on (the last step that said)."""
    c = {"kind": "browser", "id": card_id, "state": state,
         "steps": [{k: v for k, v in x.items() if k != "title"} for x in steps][-200:]}
    for x in reversed(steps):
        if x.get("url"):
            c["url"] = x["url"]
            if x.get("title"):
                c["title"] = x["title"]
            break
    if state != "running" and steps and not any(x["ok"] for x in steps):
        c["state"] = "failed"
    return c


def line(c):
    """A browser or sources card as history text (what the model sees of an earlier turn)."""
    if c["kind"] == "sources":
        return (f"[sources] {c.get('query') or ''}".rstrip() + "\n"
                + "\n".join(f"    [{i + 1}] {s['title']}: {s['url']}" for i, s in enumerate(c["sources"][:12])))
    head = f"[browser] {c['state']}" + (f", on {c['title']} ({c['url']})" if c.get("title") else f", on {c['url']}" if c.get("url") else "")
    return head + "\n" + "\n".join(f"    {'✓' if s['ok'] else '✗'} {s['text']}" + (f" ({s['detail']})" if s.get("detail") else "")
                                   for s in c["steps"][-20:])


def for_model(c):
    """The search as the model hears it: its answer, then the sources numbered as the chips are."""
    return ((c.get("answer") or "") + f"\n\nSources ({c.get('by') or 'web search'}), as the owner's chips number them:\n"
            + "\n".join(f"[{i + 1}] {s['title']}: {s['url']}" for i, s in enumerate(c["sources"])))
