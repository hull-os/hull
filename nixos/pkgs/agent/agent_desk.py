"""The desktop's own commands as cards (@chris/ui/agent → ThemeCard, ShowMeCard, MediaCard, QuoteCard, UsageCard,
HandoffCard, and action cards holding them).

- `ui-theme NAME` / settings__setTheme: an action card holding the old and new theme as swatches (agentd's Undo puts
  the old one back). `ui-theme list`: every theme as a swatch to pick (answer `theme:NAME`, through agentd).
- `ui-window open|focus APP`: an action card holding a show card for the place, when the Assistant can open it again.
  settings__set* / connect* / …: an action card holding a show card for that Settings page.
- `ui-screenshot`: the picture as a media card (a thumbnail, size; Copy / Open / Show in folder). `ui-record`: a
  recording card with a timer and Stop (answer `stop`, which runs ui-record again through agentd), then the video.
- `ui-ocr` / `ui-listen`: the text, quoted.
- `usage now` / `usage pick`: a ring per window of each model and account (pick: which one, and why not the others);
  `usage spent`: tokens per model or account as a bar chart.
- `handoff TASK`: an action card holding the task, where it went and how (run with --json, which the model never sees).

Theme colours come from the design system's files (~/src/design-system: tokens.toml, themes/NAME.toml); the rest from
the commands' own --json, run here as reads (like the drives), never through a second gate call.
"""
import base64
import json
import os
import re
import subprocess
import tomllib
import shlex
from datetime import datetime
from pathlib import Path

HOME = Path.home()
DESIGN = HOME / "src" / "design-system"


def exe(name):
    """A command by full path: the agent service's PATH is Nix store paths only."""
    for d in (HOME / ".local" / "bin", Path("/run/current-system/sw/bin")):
        if (d / name).exists():
            return str(d / name)
    return name


def child_env():
    """The service's environment with the system's bin folders on PATH: a command it runs runs others by name
    (ui-window → hyprctl, files → fd), and the service's PATH alone has none of them (2026-12-24: no windows card)."""
    extra = [str(HOME / ".local" / "bin"), "/run/current-system/sw/bin", "/etc/profiles/per-user/" + (os.environ.get("USER") or HOME.name) + "/bin"]
    have = os.environ.get("PATH", "").split(":")
    return {**os.environ, "PATH": ":".join([*have, *[d for d in extra if d not in have]])}


def run(*argv, timeout=20):
    return subprocess.run([exe(argv[0]), *argv[1:]], capture_output=True, text=True, timeout=timeout, env=child_env())


def helping(args):
    return isinstance(args, list) and any(a in ("-h", "--help") for a in args)


# ---- themes ----

THEME_SUBS = {"list", "colors", "overrides", "set-color", "reset-color"}


def theme_names():
    return ["mono"] + sorted(p.stem for p in (DESIGN / "themes").glob("*.toml"))


def swatch(name):
    """A theme's swatch: background, surface, text, accent, then good / warn / bad / info (the base tokens, with the
    theme's own file over them, as ui-build reads them)."""
    t = tomllib.loads((DESIGN / "tokens.toml").read_text())
    if name != "mono":
        own = tomllib.loads((DESIGN / "themes" / f"{name}.toml").read_text())
        for sec, vals in own.items():
            if isinstance(vals, dict):
                t[sec] = {**t.get(sec, {}), **vals}
    c, s = t["color"], t.get("status", {})
    colors = [c["desktop"], c["surface"], c["text"], c.get("brand", c["text"])] + [s[k] for k in ("good", "warn", "bad", "info") if k in s]
    return {"name": name, "colors": [x for x in colors if re.fullmatch(r"#[0-9a-fA-F]{6}", str(x))],
            "dark": t.get("meta", {}).get("scheme", "dark") != "light"}


def current_theme():
    try:
        return run("ui-theme", timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def theme_change(tool_id, args):
    """The theme a call switches to (ui-theme NAME, settings__setTheme {name}), else None."""
    if tool_id == "ui-theme" and isinstance(args, list) and args and not helping(args) \
            and args[0] not in THEME_SUBS and not args[0].startswith("-"):
        return args[0]
    if tool_id == "settings__setTheme" and isinstance(args, dict) and isinstance(args.get("name"), str):
        return args["name"]
    return None


def theme_list(tool_id, args):
    """ui-theme list, or bare ui-theme (which only prints the current one): every theme, the current one marked."""
    return tool_id == "ui-theme" and isinstance(args, list) and args in ([], ["list"])


def theme_card(card_id, current, before=None, pick=False):
    names = theme_names() if pick else [n for n in (before, current) if n]
    themes = []
    for n in names:
        try:
            themes.append(swatch(n))
        except (OSError, KeyError, tomllib.TOMLDecodeError):
            continue
    if not themes:
        return None
    c = {"kind": "theme", "id": card_id, "themes": themes}
    if current:
        c["current"] = current
    if before and before != current:
        c["before"] = before
    if pick:
        c["canPick"] = True
    return c


def theme_labels(name):
    if name == "next":   # ui-theme next: the next one in the list (its name is known once it's done)
        return "Switching to the next theme", "Switched to the next theme", "Couldn't switch the theme"
    return f"Switching the theme to {name}", f"Switched the theme to {name}", f"Couldn't switch the theme to {name}"


# ---- windows and Settings ----

SETTINGS_PAGES = [("Theme", "appearance"), ("Volume", "sound"), ("Mute", "sound"), ("Output", "sound"), ("Wifi", "network"),
                  ("Vpn", "network"), ("Bluetooth", "bluetooth"), ("Camera", "inputs"), ("Mic", "inputs"),
                  ("Usage", "usage")]
SETTINGS_VERBS = {"set": ("Setting", "Set"), "connect": ("Connecting", "Connected"), "disconnect": ("Disconnecting", "Disconnected"),
                  "forget": ("Forgetting", "Forgot"), "pair": ("Pairing", "Paired")}
PAGE_WORDS = {"appearance": "Themes & Appearance", "bluetooth": "Bluetooth & Devices", "home": "Home", "inputs": "Mic & Camera",
              "keyboard": "Keyboard & Mouse", "network": "Network & Connections", "sound": "Sound", "system": "System", "usage": "Usage"}


def window_action(tool_id, args):
    """ui-window open|focus APP [--at PLACE] → (verb, app, place), else None."""
    if tool_id != "ui-window" or not isinstance(args, list) or len(args) < 2 or helping(args) or args[0] not in ("open", "focus"):
        return None
    rest = [a for a in args[2:] if a != "--new"]
    place = rest[rest.index("--at") + 1] if "--at" in rest and rest.index("--at") + 1 < len(rest) else (rest[0] if rest and not rest[0].startswith("-") else None)
    return args[0], args[1], place


def window_labels(w):
    verb, app, place = w
    name = {"settings": "Settings", "planner": "the planner", "files": "Files", "assistant": "the Assistant"}.get(app.lower(), app)
    at = f" at {PAGE_WORDS.get(place, place)}" if place and app.lower() == "settings" else ""
    if verb == "focus":
        return f"Bringing up {name}", f"Brought up {name}", f"Couldn't find {name}"
    return f"Opening {name}{at}", f"Opened {name}{at}", f"Couldn't open {name}"


def show_card(w, card_id):
    """A show card for where a window opened, when the Assistant can open it again (Settings, the planner, Files)."""
    _, app, place = w
    a = app.lower()
    if a == "settings":
        page = place or "home"
        return {"kind": "show", "id": card_id, "label": f"Settings › {PAGE_WORDS.get(page, page)}", "app": "settings", "target": page}
    if a == "planner":
        return {"kind": "show", "id": card_id, "label": "Planner" + (f" › {place}" if place else ""), "app": "planner", "target": place or "calendar"}
    if a == "files" and place and place.startswith("/"):
        return {"kind": "show", "id": card_id, "label": f"Files › {place}", "app": "browse", "target": place}
    return None


def settings_action(tool_id, args):
    """A Settings change (settings__setVolume, connectWifi…) → (verb, noun, page), else None. setTheme is a theme card."""
    m = re.fullmatch(r"settings__(set|connect|disconnect|forget|pair)([A-Z]\w*)", tool_id)
    if not m or tool_id == "settings__setTheme":
        return None
    noun = re.sub(r"(?<!^)(?=[A-Z])", " ", m.group(2)).lower().replace("wifi", "Wi-Fi").replace("vpn", "VPN")
    page = next((p for k, p in SETTINGS_PAGES if k in m.group(2)), "system")
    return m.group(1), noun, page


def settings_labels(s, args):
    verb, noun, _ = s
    run_w, done_w = SETTINGS_VERBS[verb]
    a = args if isinstance(args, dict) else {}
    if isinstance(a.get("on"), bool) and verb == "set":
        done = f"Turned {noun} {'on' if a['on'] else 'off'}"
    elif "percent" in a and verb == "set":
        done = f"Set {noun} to {a['percent']}%"
    elif isinstance(a.get("ssid"), str):
        done = f"{done_w} {noun} {a['ssid']}"
    else:
        done = f"{done_w} {noun}"
    return f"{run_w} {noun}", done, f"Couldn't {verb} {noun}"


def settings_show(s, card_id):
    page = s[2]
    return {"kind": "show", "id": card_id, "label": f"Settings › {PAGE_WORDS.get(page, page)}", "app": "settings", "target": page}


# ---- screenshots and recordings ----

OF = {"--full": "the whole screen", "--region": "a region", "--window": "the focused window"}
PATH_LINE = re.compile(r"^(/\S+\.(?:png|jpe?g|webp|mp4|mkv|webm))\s*$", re.M)


def media_of(args):
    return next((OF[a] for a in (args or []) if a in OF), None)


def shot_path(output):
    m = PATH_LINE.findall(output or "")
    return m[-1] if m and os.path.isfile(m[-1]) else None


def thumb(path, video=False):
    """A small JPEG of a picture or a video's first second, as a data: URL (None if it can't be made)."""
    try:
        if video:
            p = subprocess.run([exe("ffmpeg"), "-v", "error", "-ss", "1", "-i", path, "-frames:v", "1", "-vf", "scale=384:-2",
                                "-f", "image2pipe", "-vcodec", "mjpeg", "-"], capture_output=True, timeout=20)
        else:
            p = subprocess.run([exe("magick"), f"{path}[0]", "-thumbnail", "384x216>", "-quality", "70", "jpg:-"],
                               capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode or not p.stdout or len(p.stdout) > 250_000:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(p.stdout).decode()


def probe(path, video=False):
    """(width, height, seconds) of a picture or video, any of them None when unknown."""
    try:
        if video:
            p = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                    "-of", "json", path)
            d = json.loads(p.stdout)
            s = (d.get("streams") or [{}])[0]
            dur = d.get("format", {}).get("duration")
            return s.get("width"), s.get("height"), round(float(dur)) if dur else None
        w, h = run("magick", "identify", "-format", "%w %h", f"{path}[0]").stdout.split()[:2]
        return int(w), int(h), None
    except (OSError, ValueError, subprocess.SubprocessError, IndexError):
        return None, None, None


def media_card(path, card_id, of=None):
    video = path.lower().endswith((".mp4", ".mkv", ".webm"))
    w, h, secs = probe(path, video)
    c = {"kind": "media", "id": card_id, "media": "video" if video else "image", "state": "done", "path": path}
    for k, v in (("thumb", thumb(path, video)), ("width", w), ("height", h), ("seconds", secs), ("of", of)):
        if v is not None:
            c[k] = v
    try:
        c["size"] = os.path.getsize(path)
    except OSError:
        pass
    return c


def recording(output):
    """ui-record's start ("recording → PATH (run ui-record again to stop)") → PATH, else None."""
    m = re.search(r"recording → (/\S+)", output or "")
    return m.group(1) if m else None


def recording_card(card_id, started, of=None):
    c = {"kind": "media", "id": card_id, "media": "video", "state": "recording", "startedAt": started, "canStop": True}
    if of:
        c["of"] = of
    return c


# ---- text read or heard ----

def quote_card(tool_id, args, output, card_id):
    text = (output or "").strip()
    if tool_id == "ui-listen":
        text = "\n".join(l for l in text.splitlines() if l.strip() != "listening").strip()
        source, frm = "mic", None
    elif tool_id == "ui-ocr":
        a = [x for x in (args or []) if isinstance(x, str)]
        frm = next((x for x in a if not x.startswith("-")), None)
        source = "image" if frm else {"--full": "screen", "--region": "region"}.get(next((x for x in a if x in OF), ""), "window")
    else:   # another command that declares `card: quote`: its output, quoted
        source, frm = None, None
    if not text or helping(args):
        return None
    c = {"kind": "quote", "id": card_id, "text": text[:20000], **({"source": source} if source else {})}
    if frm:
        c["from"] = frm
    return c


# ---- usage ----

def usage_sub(tool_id, args):
    """usage now / pick / spent → the sub, else None (learn, predict, capacity, live stay text)."""
    if tool_id != "usage" or helping(args) or not isinstance(args, list):
        return None
    sub = args[0] if args else "now"
    return sub if sub in ("now", "pick", "spent") else None


def surfaces(d):
    out = []
    for s in d.get("surfaces", []):
        ws = []
        for w in s.get("windows", []):
            x = {"window": str(w.get("window")), "pct": w.get("used_pct")}
            for k in ("used", "total", "unit", "resets", "estimated"):
                if w.get(k) is not None:
                    x[k] = w[k]
            ws.append(x)
        u = {"surface": s["surface"], "kind": s.get("kind") or "other", "available": bool(s.get("available")), "windows": ws}
        for k in ("account", "until", "stale", "note"):
            if s.get(k) is not None:
                u[k] = s[k]
        out.append(u)
    return out


def usage_card(sub, args, card_id, tasks=None):
    """A usage card from the command's own --json (run here: a read)."""
    now = json.loads(run("usage", "now", "--json").stdout)
    c = {"kind": "usage", "id": card_id, "surfaces": surfaces(now)}
    if now.get("at"):
        c["at"] = now["at"]
    if sub == "pick":
        p = json.loads(run("usage", *[a for a in args if a != "--json"], "--json").stdout)
        c["pick"] = {"surface": p.get("surface"), "why": p.get("why") or "",
                     "considered": [{"surface": k["surface"], "fit": bool(k.get("fit")), "why": k.get("why") or ""} for k in p.get("considered", [])]}
        if (p.get("prediction") or {}).get("tokens"):
            c["pick"]["tokens"] = p["prediction"]["tokens"]
        ref = next((a for a in args[1:] if not a.startswith("-")), None)
        if ref:
            t = tasks(ref) if tasks else None
            c["task"] = {"id": t["id"] if t else ref, **({"title": t["title"]} if t and t.get("title") else {})}
        if c["pick"]["surface"]:   # the one picked, then the rest that could have taken it
            fits = {k["surface"] for k in c["pick"]["considered"] if k["fit"]} | {c["pick"]["surface"]}
            c["surfaces"] = [u for u in c["surfaces"] if u["surface"] in fits] or c["surfaces"]
    return c


def spent_card(args, card_id):
    """usage spent [--task ID] [--since DAYS] → tokens (in + out, thousands) per model or account, as a bar chart."""
    d = json.loads(run("usage", *[a for a in args if a != "--json"], "--json").stdout)
    rows = sorted(((s, (v.get("in", 0) + v.get("out", 0)) / 1000) for s, v in (d.get("surface") or {}).items()), key=lambda r: -r[1])
    if not rows:
        return None
    since = next((args[i + 1] for i, a in enumerate(args) if a == "--since" and i + 1 < len(args)), None)
    task = next((args[i + 1] for i, a in enumerate(args) if a == "--task" and i + 1 < len(args)), None)
    title = "Tokens used" + (f" on task {task[:8]}" if task else "") + (f", last {since} days" if since else "")
    return {"kind": "chart", "id": card_id, "title": title, "chart": "bar", "yLabel": "thousand tokens (in + out)",
            "series": [{"id": "tokens", "label": "tokens", "data": [{"x": s, "y": round(y, 1)} for s, y in rows[:16]]}]}


def usage_line(c):
    """What the model hears: each surface's windows in a few words (the card has the rings)."""
    lines = []
    if c.get("pick"):
        p = c["pick"]
        lines.append(f"picked: {p['surface']} ({p['why']})" if p["surface"] else f"none has room: {p['why']}")
    for u in c["surfaces"]:
        ws = ", ".join(f"{w['window']} {round(w['pct'])}%" if isinstance(w.get("pct"), (int, float)) else f"{w['window']} {w.get('used', '?')} {w.get('unit', '')} used"
                       for w in u["windows"])
        lines.append(f"- {u['surface']}: {'ready' if u['available'] else 'no room' + (' until ' + u['until'] if u.get('until') else '')}"
                     + (f"; {ws}" if ws else ""))
    return "\n".join(lines)


# ---- sessions ----

def sessions_sub(tool_id, args):
    """sessions ls (no --json asked for) → True: the listing as a sessions card; show stays text."""
    return tool_id == "sessions" and isinstance(args, list) and args[:1] == ["ls"] and not helping(args)


def sessions_card(card_id, args=()):
    """A sessions card from the command's own --json (run here: a read); the call's --recent / --minutes / --kind / --all carry over (the command is live-only without them)."""
    rest = [a for a in args if a != "--json"]
    d = json.loads(run("sessions", "ls", *rest, "--json").stdout)
    rows = []
    for r in d.get("sessions", [])[:100]:
        x = {"id": r["id"]}
        for k in ("title", "task", "model", "account", "surface", "state", "since", "lastAt", "waiting", "messageIds"):
            if r.get(k):
                x[k] = r[k]
        rows.append(x)
    c = {"kind": "sessions", "id": card_id, "sessions": rows}
    want = {i for r in rows for i in r.get("messageIds", [])}
    if want:   # the waiting messages once, under the card: a row's "N waiting" opens the ones it names (Cancel: messages_answer)
        try:
            c["messages"] = [m for m in messages_card("", ())["messages"] if m["id"] in want]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if d.get("at"):
        c["at"] = d["at"]
    return c


def sessions_line(c):
    """What the model is told is on the card, one line a session, so it can answer about them."""
    return "\n".join(f"- session:{s['id'][:8]} {s.get('state', '')} {s.get('model', '')} {s.get('account', '')} {s.get('title', '')[:60]}".rstrip()
                     for s in c["sessions"][:30])


# ---- messages ----

def messages_sub(tool_id, args):
    """message ls (no --json asked for) → True: the waiting messages as a messages card; send / show / cancel stay text."""
    return tool_id == "message" and isinstance(args, list) and args[:1] == ["ls"] and not helping(args)


def messages_card(card_id, args=()):
    """A messages card from the command's own --json (run here: a read): the messages not delivered yet (--all: the
    delivered and failed of the last week too). Cancel on a waiting one is the card's answer, `cancel:ID`."""
    rest = [a for a in args if a != "--json"]
    rows = []
    for m in json.loads(run("message", "ls", *rest, "--json").stdout)[:100]:
        x = {k: m[k] for k in ("id", "text", "from", "to", "state", "at") if m.get(k)}
        if m.get("how") or m.get("note"):
            x["note"] = m.get("how") or m.get("note")
        rows.append(x)
    return {"kind": "messages", "id": card_id, "messages": rows}


def messages_line(c):
    """What the model is told is on the card, one line a message."""
    return "\n".join(f"- message:{m['id']} {m['state']} {m['from']} → {m['to']}: {m['text'][:60]}" for m in c["messages"][:30]) \
        or "- nothing is waiting"


# ---- videos (Studio's projects) ----

def videos_sub(tool_id, args):
    """studio ls (no --json asked for) → True: the projects as a videos card; show / open stay text."""
    return tool_id == "studio" and isinstance(args, list) and args[:1] == ["ls"] and not helping(args)


def videos_card(card_id):
    """A videos card from the command's own --json (run here: a read): every Studio project, newest change first."""
    keep = ("id", "title", "width", "height", "fps", "aspect", "song", "beats", "tracks", "clips", "notes", "updated", "render")
    rows = [{k: v[k] for k in keep if v.get(k) is not None} for v in json.loads(run("studio", "ls", "--json").stdout)[:300]]
    return {"kind": "videos", "id": card_id, "videos": rows}


def render_words(r):
    """ · rendered / rendering 300/1800 frames / render failed (+ changed since): what the row shows of its last render."""
    if not r:
        return ""
    w = {"running": f"rendering {r.get('progress') or ''}".strip(), "failed": "render failed", "done": "rendered"}.get(r.get("status"), "")
    return f" · {w}" + (", changed since" if r.get("stale") else "") if w else ""


def videos_line(c):
    """What the model is told is on the card: a ref a project, so its reply can name one (`video:ID` draws as a chip)."""
    return "\n".join(f'- video:{v["id"]} "{v["title"]}" {v.get("aspect", "")} · {v.get("song", "")} · {v.get("clips", 0)} clips' + render_words(v.get("render"))
                     for v in c["videos"][:60]) or "- Studio has no projects"


# ---- found (files find: a search by name) ----

def found_sub(tool_id, args):
    """files find … (no --json asked for, no help) → True: what it found as a files card."""
    return tool_id == "files" and isinstance(args, list) and bool(args) and not helping(args)   # `files WORDS` is `files find WORDS`


def found_card(card_id, args):
    """A files card from the command's own --json, the call's words and options carried over (run here: a read)."""
    rest = [a for a in args if a != "--json"]
    d = json.loads(run("files", *(rest if rest[:1] == ["find"] else ["find", *rest]), "--json", timeout=90).stdout)   # a cold disk cache: up to a minute
    keep = ("path", "kind", "size", "mtime", "media")
    files = [{k: f[k] for k in keep if f.get(k) is not None} for f in d.get("files", [])[:100]]
    c = {"kind": "files", "id": card_id, "files": files, "query": d.get("query", ""), "total": d.get("total", len(files))}
    if d.get("kind"):
        c["searched"] = d["kind"]
    return c


def found_line(c):
    """What the model is told is on the card: a file ref each with its kind, size and when it changed (local time)."""
    def one(f):
        name = os.path.basename(f["path"])
        when = datetime.fromisoformat(f["mtime"]).astimezone().strftime("%Y-%m-%d %H:%M") if f.get("mtime") else ""
        bits = [f.get("media") or f.get("kind", "file"), size_words(f["size"]) if f.get("size") is not None else None, when]
        return f'- file:{f["path"]} "{name}" ' + " · ".join(b for b in bits if b)
    head = f"{c.get('total', len(c['files']))} matched, newest first" + (f" (the newest {len(c['files'])} shown)" if c.get("total", 0) > len(c["files"]) else "")
    return (head + "\n" + "\n".join(one(f) for f in c["files"][:40])) if c["files"] else "- nothing matched"


# ---- repos (the git checkouts) ----

def repos_sub(tool_id, args):
    """repos ls (no --json asked for) → True: the checkouts as a repos card; show / open stay text."""
    return tool_id == "repos" and isinstance(args, list) and args[:1] == ["ls"] and not helping(args)


def repos_card(card_id):
    """A repos card from the command's own --json (run here: a read): every checkout, latest commit first."""
    keep = ("id", "title", "path", "place", "branch", "upstream", "ahead", "behind", "changed", "last", "week", "remote", "size")
    rows = [{k: r[k] for k in keep if r.get(k) is not None} for r in json.loads(run("repos", "ls", "--json").stdout)[:300]]
    return {"kind": "repos", "id": card_id, "repos": rows}


def size_words(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def repos_line(c):
    """What the model is told is on the card: a ref a checkout with its state, so its reply can name one (`repo:NAME`)."""
    def one(r):
        last = r.get("last") or {}
        bits = [r.get("branch") or "detached", f"{r['changed']} uncommitted" if r.get("changed") else "clean",
                *[f"{r[k]} {k}" for k in ("ahead", "behind") if r.get(k)],
                f"last commit {last['date'][:10]}: {last.get('subject', '')[:60]}" if last.get("date") else "no commits",
                (f"{r['week']} commit" + ("s" if r["week"] > 1 else "") + " this week") if r.get("week") else None, size_words(r["size"]) if r.get("size") else None]
        return f'- repo:{r["id"]} "{r["title"]}" ' + " · ".join(b for b in bits if b)
    return "\n".join(one(r) for r in c["repos"][:80]) or "- no git checkouts"


# ---- jobs (the Job Search app's leads: jobsearch ls / summary) ----

JOBS_SEEN = 15    # rows the model reads; the card holds up to JOBS_CARD (the rest it doesn't need to answer)
JOBS_CARD = 100


def jobs_sub(tool_id, args):
    """jobsearch ls … / summary (no --json asked for, no help) → True: the leads as a jobs card; show / open stay text."""
    return tool_id == "jobsearch" and isinstance(args, list) and args[:1] not in (["show"], ["open"]) and not helping(args)   # bare words / flags are ls


def jobs_card(card_id, args):
    """A jobs card from the command's own --json, the call's filters carried over (run here: a read). A list gets up to
    JOBS_CARD rows (more than the model reads); a summary is its counts and what waits on the owner."""
    rest = [a for a in args if a != "--json"] or ["summary"]
    if rest[0] not in ("summary", "ls"):
        rest = ["ls", *rest]
    if rest[0] == "summary":
        d = json.loads(run("jobsearch", "summary", "--json").stdout)
        g = d["groups"]
        counts = [("discovery", g["discovery"]), ("active", g["active"]), ("in history", g["history"]),
                  ("applied this week", d["applied7"]), ("applied in 30 days", d["applied30"]),
                  ("deadlines this week", d["due7"]), ("follow-ups due", d["followups"])]
        c = {"kind": "jobs", "id": card_id, "title": "Waiting on you", "counts": [{"label": k, "n": n} for k, n in counts],
             "matched": d["action"], "jobs": d["waiting"], "summary": {k: v for k, v in d.items() if k != "waiting"}}
    else:
        if "--limit" not in rest:
            rest += ["--limit", str(JOBS_CARD)]
        d = json.loads(run("jobsearch", *rest, "--json").stdout)
        c = {"kind": "jobs", "id": card_id, "matched": d["matched"], "jobs": d["jobs"][:JOBS_CARD], "total": d["total"]}
    if d.get("source") == "cache":
        c["cached"] = d.get("asOf")
    return c


def jobs_line(c):
    """What the model is told: the counts (a summary) and the first JOBS_SEEN rows, a job ref each with where it stands,
    so its reply can name one (`job:ID`). Never the whole list: a search can match thousands."""
    out = []
    if s := c.get("summary"):
        g, h = s["groups"], s.get("history") or {}
        out += [f'- {s["total"]} leads: {g["discovery"]} in discovery (found, not yet approved), {g["active"]} active, '
                f'{g["history"]} in history (' + ", ".join(f"{n} {w}" for w, n in h.items()) + ")",
                f'- applied: {s["applied7"]} in the last 7 days, {s["applied30"]} in the last 30; found in the last 7 days: '
                f'{s.get("found7", 0)}; posted deadlines in the next 7 days: {s["due7"]}',
                f'- waiting on the owner: {s["action"]} ({s["action"] - s["followups"]} active leads with a next step, '
                f'{s["followups"]} follow-ups whose date has come); the first of them:']
    else:
        n = c.get("matched", len(c["jobs"]))
        out.append((f'- COUNT: {n} lead{"s" if n != 1 else ""} match this search (of {c.get("total", "?")}); that number answers '
                    f'"how many". ' + ("All of them below, newest first:" if n <= JOBS_SEEN else f"The newest {JOBS_SEEN} below:"))
                   if c["jobs"] else "- COUNT: 0: no leads match this search")
    for j in c["jobs"][:JOBS_SEEN]:
        bits = [j.get("status"), f'fit {j["fit"]}' if j.get("fit") is not None else None,
                f'applied {j["dateApplied"]}' if j.get("dateApplied") else f'found {j["dateFound"]}' if j.get("dateFound") else None,
                f'apply by {j["applyBy"]}' if j.get("applyBy") and j.get("group") != "history" else None,
                f'next: {j["nextAction"][:80]}' if j.get("nextAction") and not j["nextAction"].lower().startswith("none") else None]
        label = " — ".join(x for x in (j.get("company"), j.get("title")) if x).replace('"', "'")
        out.append(f'- job:{j["id"]} "{label}" ' + " · ".join(b for b in bits if b))
    more = c.get("matched", len(c["jobs"])) - min(len(c["jobs"]), JOBS_SEEN)
    if more > 0 and c.get("summary"):
        out.append(f"- ({more} more wait; `jobsearch ls --action` lists them)")
    elif more > 0:
        out.append(f"- ({more} more match; the card shows up to {len(c['jobs'])}. To narrow: jobsearch ls WORDS / --status / --since DAYS / --group)")
    if c.get("cached"):
        out.append(f'- (the Job Search app isn\'t running: this is its cache from {c["cached"]})')
    return "\n".join(out)


# ---- windows (ui-window list) ----

def windows_sub(tool_id, args):
    """ui-window list (no --json asked for) → True: the open windows as a windows card; the other subcommands stay theirs."""
    return tool_id == "ui-window" and isinstance(args, list) and args[:1] == ["list"] and not helping(args)


def windows_card(card_id):
    """A windows card from the command's own --json (run here: a read): every window, last used first."""
    keep = ("address", "app", "class", "title", "workspace", "tabs", "focused")
    rows = [{k: w[k] for k in keep if w.get(k) not in (None, "")} | {"title": w.get("title") or ""}
            for w in json.loads(run("ui-window", "list", "--json").stdout)[:300]]
    return {"kind": "windows", "id": card_id, "windows": rows}


BROWSER_TAIL = re.compile(r"\s+[-—–]\s+(Google Chrome|Chromium|Mozilla Firefox|Visual Studio Code)$")


def window_title(w):
    """"Chrome — auth - Google Sheets" (the app, then the title without the app repeated), as the chip draws it."""
    t = BROWSER_TAIL.sub("", w.get("title") or "").strip()
    return w["app"] if not t or t.lower() == w["app"].lower() else f'{w["app"]} — {t}'


def windows_line(c):
    """What the model is told is on the card: a ref a window with where it is, so its reply can name one (`window:0x…`)."""
    def one(w):
        ws = w.get("workspace") or ""
        bits = [f"hidden workspace {ws[8:]}" if ws.startswith("special:") else f"workspace {ws}" if ws else None,
                f"a tab of {w['tabs']}" if (w.get("tabs") or 0) > 1 else None, "focused" if w.get("focused") else None]
        return f'- window:{w["address"]} "{window_title(w)}" ' + " · ".join(b for b in bits if b)
    return "\n".join(one(w) for w in c["windows"][:120]) or "- no windows open"


# ---- history (agentd's log: what ran through the gate) ----

def call_text(tool, args):
    """A logged call as a command line: `ui-theme oasis`; shell: its command; app and MCP tools: tool + JSON."""
    if isinstance(args, list):
        return shlex.join([tool, *map(str, args)])
    if isinstance(args, dict) and set(args) == {"command"}:
        return str(args["command"])
    return f"{tool} {json.dumps(args, ensure_ascii=False)}" if args else tool


def history_entry(e):
    """One row of agentd history → a history card entry (the card's shape: camelCase, the undo as a command line)."""
    u = e.get("undo")
    out = {"id": e.get("id") or "-", "t": e.get("t") or "", "by": e.get("by") or "unknown", "tool": e.get("tool") or "?",
           "action": call_text(e.get("tool") or "?", e.get("args")), "status": e.get("status") or "?",
           "undo": shlex.join(map(str, u)) if isinstance(u, list) else u}
    for k, key in (("why", "why"), ("tier", "tier"), ("undoneBy", "undone_by"), ("undoes", "undoes")):
        if e.get(key):
            out[k] = e[key]
    return out


def history_line(c, now=None, undo=False):
    """What the model is told is on the card: an entry a line, newest first, with its audit id (what `undo` takes)."""
    now = now or datetime.now().astimezone()

    def ago(t):
        try:
            m = int((now - datetime.fromisoformat(t.replace("Z", "+00:00"))).total_seconds() // 60)
        except ValueError:
            return t
        return "just now" if m < 1 else f"{m} min ago" if m < 60 else f"{m // 60} h ago" if m < 2880 else f"{m // 1440} days ago"

    def one(e):
        state = (f"undone (by {e['undoneBy']})" if e.get("undoneBy") else f"it undid {e['undoes']}" if e.get("undoes")
                 else f"undo: {e['undo']}" if e.get("undo") and e["status"] == "ok"
                 else "changed nothing" if e["status"] != "ok" else "can't be undone")
        return (f'- {e["id"]} {ago(e["t"])} by {e["by"]}: {e["action"]}' + (f' ("{e["why"]}")' if e.get("why") else "")
                + f' · {e["status"]} · {state}')
    if not c["entries"]:
        return "- nothing changed through the gate yet" if c.get("changes") else "- nothing ran yet"
    # tries that changed nothing (failed, refused, denied) stay on the card, out of the lines: qwen3:8b kept taking the
    # newest failed one as "the last thing" and said there was nothing to undo (9 runs of 9, 2026-12-25)
    rows = [e for e in c["entries"] if e["status"] == "ok"]
    tried = len(c["entries"]) - len(rows)
    note = f"\n({tried} more on the card tried and changed nothing: failed, refused or denied)" if tried else ""
    if not rows:
        return "- nothing here changed anything" + note
    # first, the answer to "undo the last thing": qwen3:8b took the newest row (a failed call) as it, in 3 runs of 3
    can = next((e for e in rows if e.get("undo") and e["status"] == "ok" and not e.get("undoneBy") and not e.get("undoes")), None)
    if not undo:
        return "\n".join(one(e) for e in rows) + note
    top = (f'The newest action that can be undone: {can["id"]}, {can["action"]} ({ago(can["t"])}).' if can
           else "None of these can be undone.")
    return top + "\n" + "\n".join(one(e) for e in rows) + note


# ---- handoff ----

def handoff(tool_id, args):
    """handoff TASK … → True (an action card; run with --json), else None. The runner (`handoff run`) stays text."""
    if tool_id == "handoff" and isinstance(args, list) and args and not helping(args) and args[0] not in ("run", "--help"):
        return True
    return None


def with_json(args):
    return args if "--json" in args else [*args, "--json"]


def handoff_labels(args, title=None):
    what = f"“{title}”" if title else (args[0] if args else "a task")
    dry = "--dry-run" in args
    return (f"Handing off {what}", f"{'Would hand off' if dry else 'Handed off'} {what}", f"Couldn't hand off {what}")


def handoff_card(output, card_id, task, dry=False):
    """handoff --json's answer → a handoff card, else None."""
    try:
        res = json.loads(output)
    except (TypeError, ValueError):
        return None
    if not isinstance(res, dict) or not isinstance(res.get("choice"), dict):
        return None
    ch, r = res["choice"], res.get("route") or {}
    c = {"kind": "handoff", "id": card_id, "task": task, "surface": ch.get("surface")}
    if r.get("how"):
        c["how"] = r["how"]
    if ch.get("why"):
        c["why"] = ch["why"]
    if (ch.get("prediction") or {}).get("tokens"):
        c["tokens"] = ch["prediction"]["tokens"]
    ref = res.get("ref")
    if isinstance(ref, str) and re.fullmatch(r"[0-9a-zA-Z-]{4,40}", ref) and r.get("how") in ("agent", "job"):
        c["conversation"] = ref
    if dry:
        c["wouldGo"] = True
    return c


def handoff_line(c):
    if not c["surface"]:
        return f"not handed off: {c.get('why', '')}"
    return f"{'would go' if c.get('wouldGo') else 'went'} to {c['surface']} ({c.get('why', '')}) as {c.get('how', '?')}"


SHOWN = {
    "theme": "SHOWN: the owner sees the theme change as swatches (old → new) with Undo. Say it in a few words, or nothing more.\n",
    "themes": "SHOWN: the owner sees every theme as a swatch they can press to switch to it. Don't list them: a sentence at most.\n",
    "window": "SHOWN: the owner sees what opened (and a button to open it again). Say nothing more than a few words.\n",
    "settings": "SHOWN: the owner sees what changed and a button to that Settings page. Say it in a few words, or nothing more.\n",
    "media": "SHOWN: the owner sees the picture or video as a card with Copy / Open / Show in folder. Don't repeat its path.\n",
    "recording": "SHOWN: the owner sees a recording card with a timer and a Stop button. Say it's recording, in a few words.\n",
    "quote": "SHOWN: the owner sees the text quoted, with Copy. Don't repeat it: answer what they asked about it.\n",
    "nothing": ("NOTHING READ: the tool found no text at all (an empty answer). Tell the owner no text was read; never "
                "make any up.\n"),
    "usage": "SHOWN: the owner sees a ring per window of each model and account. Don't list them: say what matters in a sentence.\n",
    "spent": "SHOWN: the owner sees the tokens per model or account as a bar chart. Say what stands out in a sentence.\n",
    "messages": "SHOWN: the owner sees the waiting messages as rows (who sent it, where it goes, why it waits), each with a Cancel button that asks for their OK. Don't list them again; to cancel one yourself call `message cancel ID` (it asks for their OK too).\n",
    "found": "SHOWN: the owner sees what the search found as file chips (name, folder, size, how long ago it changed) with Open and Show in folder. Answer from the lines below: newest first, so 'the latest X' is the first one that fits. Name a file by its ref exactly as given (file:PATH \"NAME\"), as plain text, never in backticks: it draws as a chip. Never name a path that isn't in the lines. Nothing matched: say so, and try fewer or other words, or another --kind, before giving up.\n",
    "history": "SHOWN: the owner sees these actions as rows, newest first, each with an Undo button where it can be undone. Answer what was asked from the lines below; don't repeat the whole list. Only undo when the owner asked you to: call `undo` with the audit id (or \"last\"), never a command of your own. When they asked to undo \"the last thing\" or \"that\", undo the newest row that has an undo: rows that \"changed nothing\" (failed, denied) don't count; call `undo` now, they already asked, don't ask again. A row marked \"can't be undone\" or \"undone\" can't be undone.\n",
    "windows": "SHOWN: the owner sees every open window as a row, by workspace (app, title, tab strip), last used first; clicking one brings it to the front. Answer what was asked from the lines below; don't repeat the whole list. Name a window by its ref exactly as given (window:0x… \"App — title\"), as plain text, never in backticks: it draws as a chip. To bring one up yourself: `ui-window focus 0x…`.\n",
    "jobs": "SHOWN: the owner sees these job-search leads as rows (status, fit, when applied, what waits), with the counts above them on a summary; clicking one opens the posting. Answer what was asked from the lines below; for “how many”, give the COUNT line's number (the search already did the date and status filtering: don't recount or re-filter the rows). Don't repeat the whole list. Name a lead by its ref exactly as given (job:ID \"Company — Title\"), as plain text, never in backticks: it draws as a chip. Read only: nothing here applies, edits or sends anything. To narrow or find one: `jobsearch ls WORDS --status S --since DAYS`; one in full: `jobsearch show ID`.\n",
    "repos": "SHOWN: the owner sees every git checkout on this machine as a row (branch, uncommitted, ahead/behind, last commit) they can hover and open. Answer what was asked from the lines below (newest commit first; size is git history); don't repeat the whole list. Name a repo by its ref exactly as given (repo:NAME \"NAME\"), as plain text, never in backticks: it draws as a chip. You need no other call to answer; `repos show NAME` reads one repo's last commits and changed files.\n",
    "videos": "SHOWN: the owner sees every Studio project as a row (title, format, song, clips) they can hover and open. Answer what was asked from the lines below; don't repeat the whole list. Name a project by its ref exactly as given (video:ID \"Title\"), as plain text, never in backticks: it draws as a chip. `studio show ID` reads one project's last render. These are projects, not files: when the owner wants a video file (a render, an mp4, \"the latest X video\") and no project here is named like it, call `files find WORDS --kind video` next.\n",
    "sessions": "SHOWN: the owner sees every agent session as a row (state, title, model, account, task) they can hover and open. Don't list them again: say what matters in a sentence.\n",
    "handoff": "SHOWN: the owner sees the task, where it went and how, as a card. Say it in a few words, or nothing more.\n",
}
