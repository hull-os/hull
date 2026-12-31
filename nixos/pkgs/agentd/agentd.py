"""agentd — the local agent's one gateway: every action it can take, checked against the policy compiled from the map.

    agentd serve                 the daemon (systemd user service agentd): a JSON-lines socket at
                                 $XDG_RUNTIME_DIR/agentd.sock
    agentd mcp                   the same catalogue and gate as an MCP server over stdio, for any harness
    agentd ls [--json]           the catalogue: every tool, its tier and touches, whether it can be called
    agentd call TOOL [ARG…]      ask the daemon to run a tool (a command's arguments, or one JSON object for MCP)
    agentd check TOOL [ARG…]     what the gate would decide, without running anything
    agentd pending               requests waiting for the owner's approval
    agentd approve ID | deny ID  answer one (the notification's click menu does the same)
    agentd sh 'COMMAND'          the shell tool: a read-only allowlisted pipeline runs, anything else asks
    agentd gate --harness claude|codex|gemini|opencode   the gate for a harness that runs its own tools (Claude Code,
                                 Codex, Gemini CLI, OpenCode): its PreToolUse / BeforeTool hook. Reads the hook's JSON on stdin, prints its
                                 decision: a command or MCP tool whose tier is apply/pay asks the person (Claude: its own
                                 prompt; Codex and Gemini: refused, with how to run it through `agentd call`, which asks
                                 them), a never-read path or an
                                 approval of its own is refused, anything else is left to the harness. Never runs anything.
    agentd history [-n N] [--changes] [--json]   what ran through agentd, newest first, with whether it can be
                                 undone (--changes: leave out reads, the read/show tiers)
    agentd undo [ID | last]      put back what an action did (its declared undo, run through the gate)

Socket requests (one JSON object per line, one reply per line):
    {"op": "catalogue"}
    {"op": "help", "tool": ID}   how to call it: usage (commands), params (app actions), input schema (MCP)
    {"op": "check" | "call", "tool": ID, "args": [...] or {...}, "by": "agent:local", "why": "...", "task": PLANNER_ID,
     "ref": TAG}   (ref: the caller's tag, shown in `pending`, so it can find its own held request)
    {"op": "pending"}    {"op": "answer", "id": ID, "answer": "approve" | "deny", "via": "cli"}
    {"op": "history", "n": 20, "changes": false}    {"op": "undo", "id": ID | "last", "by": ...}
Tool ids: `shell` (args {"command": "…"}: docs/local-agent.md → The shell tool), `ui-theme` (a command), `obs__obs_status` (MCP server obs, tool obs_status), `settings__readMicLevels`
(an app action). Replies: {"status": "ok" | "failed" | "refused" | "denied" | "needs_approval" (check
only), "tier", "touches", "local_only", "output", "exit", "reason", "request", "approval"}.

The policy (docs/local-agent.md → The policy): read/show run; do runs and is logged; apply/pay are not run but
held: the call waits while the owner is asked (a notification that stays; its click opens Approve / Deny; dismissing
it denies; `agentd approve/deny ID` too), first answer wins, no answer in 10 minutes = denied, and it runs only when
approved. With a planner task in the request, the wait and the answer are noted on it. Anything on the never-read
list is refused, and so is any path in agentd's own records (the log can't be changed through agentd); anything not
in the catalogue is refused. Undo: a command declares it in its header (`undo SUB, SUB: TEMPLATE`, `before:`/`after:`
commands whose first word fills {before}/{after}; {by}, {1}…, {args}); when an action that isn't read/show runs and
succeeds, its undo command is worked out and kept in its log line; `undo` runs that through the gate again. A tool's lower tier (`tier read: list`) applies only when
the first argument matches, so a doubtful call gets the higher tier. Touches screen/mic/camera/secrets mark the reply
local_only: it must not be sent to a cloud model. Every decision goes to ~/.local/state/agentd/audit.jsonl.
"""
import asyncio
import html
import json
import os
import re
import secrets
import shlex
import shutil
import sys
import time
from pathlib import Path, PurePath

HOME = Path.home()
MAP = Path(os.environ.get("AGENTD_MAP", HOME / ".config/ui/build/map.json"))
SOCKET = Path(os.environ.get("AGENTD_SOCKET", Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "agentd.sock"))
AUDIT = Path(os.environ.get("AGENTD_AUDIT", HOME / ".local/state/agentd/audit.jsonl"))
TIERS = ["read", "show", "do", "apply", "pay"]
RUNS = {"read", "show", "do"}
LOCAL_ONLY = {"screen", "mic", "camera", "secrets"}
NOT_OFFERED = {"agentd", "agent"}  # itself, and the agent: no calling the gateway (or a turn) through the gateway
RUN_TIMEOUT = 120
APPROVAL_TIMEOUT = float(os.environ.get("AGENTD_APPROVAL_TIMEOUT", 600))  # no answer by then = denied
OUTPUT_CAP = 64_000
SHELL_BIN = os.environ.get("AGENTD_SHELL_BIN", "/run/current-system/sw/bin")  # allowlisted programs come only from here
SHELL_TIMEOUT = 30


# ---- the catalogue ----

def load_catalogue(map_path=MAP):
    """{id: tool} from map.json: commands, app actions and MCP tools, each with tier, lower tiers and touches."""
    m = json.loads(Path(map_path).read_text())
    tools = {}
    for c in m.get("commands", []):
        if c["name"] in NOT_OFFERED or not c.get("tier"):
            continue
        tools[c["name"]] = {"id": c["name"], "kind": "command", "summary": c["summary"], "tier": c["tier"],
                            "tiers": c.get("tiers", {}), "touches": c.get("touches", []), "run": c["live"],
                            "help": c.get("help", []), "callable": True,
                            "undo": c.get("undo", []), "before": c.get("before"), "after": c.get("after"),
                            "dry_run": c.get("dry_run"), "cards": c.get("cards", [])}
    for app, a in (m.get("apps") or {}).items():
        for t in a.get("tools", []):
            e = {"id": f"{app}__{t['name']}", "kind": "app", "app": app, "summary": t["description"],
                 "tier": t["tier"], "tiers": {}, "touches": t.get("touches", []), "api": t.get("api"), "callable": False}
            call = parse_api(t.get("api"))
            if not a.get("door"):
                e["why_not"] = f"{app} has no outside door yet (home/config/ui/doors.toml)"
            elif not call:
                e["why_not"] = f"its api {t.get('api')!r} isn't an 'invoke CMD {{…}}' the door can run"
            else:
                e |= {"callable": True, "door": a["door"], **call}
            tools[e["id"]] = e
    for srv, s in (m.get("mcp") or {}).items():
        for name, t in s["tools"].items():
            tools[f"{srv}__{name}"] = {"id": f"{srv}__{name}", "kind": "mcp", "server": srv, "tool": name,
                                       "command": s["command"], "summary": "", "tier": t["tier"],
                                       "tiers": t.get("tiers", {}), "touches": t.get("touches", []), "callable": True}
    if m.get("shell"):
        allow = m["shell"]
        tools["shell"] = {"id": "shell", "kind": "shell", "tier": "apply", "tiers": {}, "touches": [], "callable": True,
                          "allow": allow, "summary": (
                              "Run a shell command (from ~). A pipeline joined only by | of these read-only programs runs "
                              "at once: " + ", ".join(sorted(allow)) + " (some with limits: git, systemctl, ip, hyprctl "
                              "only their read subcommands). No > < ; && $(…) ` or variables there. Anything else is shown "
                              "to the owner and runs (in bash) only if approved. Never-read paths are refused.")}
    return tools, never_read_patterns(m.get("never_read", []))


# ---- never-read ----

def parse_api(api):
    """'invoke CMD { action: build, arg: N, mac, password? } → …' → {invoke, fixed, params}: `key: word` is fixed
    (the model can't change it); `key: N` / `key: a|b` / `key` / `key?` are the model's to fill (`?` = optional)."""
    import re
    m = re.match(r"^invoke\s+([a-z_][a-z0-9_]*)\s*(?:\{([^}]*)\})?", (api or "").strip())
    if not m:
        return None
    fixed, params = {}, {}
    for part in filter(None, (x.strip() for x in (m.group(2) or "").split(","))):
        key, _, val = (x.strip() for x in part.partition(":"))
        optional = key.endswith("?")
        key = key.rstrip("?")
        if val and "|" not in val and not val.isupper() and re.fullmatch(r"[a-z][a-z0-9-]*", val):
            fixed[key] = val
        else:
            params[key] = {"required": not optional, "hint": val}
    return {"invoke": m.group(1), "fixed": fixed, "params": params}


def never_read_patterns(items):
    """Absolute glob patterns for the never-read list ('~/' from home, '//' from the root, '**/x' anywhere)."""
    pats = []
    for it in items:
        p = it["path"]
        if p.startswith("~/"):
            pats.append(str(HOME / p[2:]))
        elif p.startswith("//"):
            pats.append(p[1:])
        elif p.startswith("**/"):
            pats.append("/" + p)
    return pats


# ---- shell output that may go to a cloud model (docs/local-agent.md → Privacy) ----
# Shell output is local_only (a command can print any file). One narrow exception: a plain read-only pipeline whose every
# path is inside the owner's project folders, none named like a secret, no recursive content search, and whose output
# doesn't look like a secret once it has run. Owner, 2026-12-21: "yes proceed".

def cloud_roots():
    env = os.environ.get("AGENTD_CLOUD_ROOTS")
    roots = env.split(":") if env else [str(HOME / "src"), str(HOME / "system"), str(HOME / ".cache" / "agent-eval")]
    return [os.path.realpath(r) for r in roots if r]


SECRET_NAME = __import__("re").compile(
    r"(^|/)(\.env[^/]*|\.netrc|\.npmrc|\.pypirc|\.git-credentials|\.pgpass|id_[^/]*|[^/]*\.(pem|key|p12|pfx|kdbx|gpg|asc|ovpn)"
    r"|[^/]*(secret|credential|passw|token|api[-_]?key|vault|private)[^/]*)(/|$)|\.git/config$", __import__("re").I)
SECRET_TEXT = __import__("re").compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\bAIza[0-9A-Za-z_-]{30,}|\bxox[abp]-[0-9A-Za-z-]{10,}|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."
    r"|(?i:\b(?:api[_-]?key|secret|passwd|password|token|authorization|bearer)\b\s*[:=]\s*['\"]?\S{8,})")
INFO_CMDS = {"which", "lsblk", "findmnt", "df", "uptime", "date", "uname", "free", "nproc", "whoami"}   # they print facts about the machine, not file contents
FILTERS = {"grep", "head", "tail", "wc", "sort", "uniq", "cut", "tr", "cat"}                   # after one of them, reading its output only
CONTENT_SEARCH = {"grep", "egrep", "fgrep", "rg", "ag", "ack"}   # they print lines from every file under a folder


def shell_path(word):
    """The real path a shell word names (from ~, as agentd runs it), or None when it isn't an existing path."""
    if not word or word.startswith("-"):
        return None
    p = os.path.expanduser(word)
    p = p if os.path.isabs(p) else os.path.join(str(HOME), p)
    return os.path.realpath(p) if os.path.lexists(p) else None


def shell_cloud_ok(command, allow):
    """True when this shell command's output may go to a cloud model (before looking at the output itself)."""
    import re
    tier, stages, _, words = shell_plan(command, allow)
    if tier != "read" or not stages:
        return False
    if any(SECRET_NAME.search(w) for w in words):
        return False
    progs = [os.path.basename(a[0]) for a in stages]
    if progs[0] in INFO_CMDS and all(p in FILTERS for p in progs[1:]) \
            and not any(shell_path(w) for a in stages[1:] for w in a[1:]):
        return True   # `which planner`, `lsblk /dev/loop0`, `df -h | grep nvme`: facts about the machine, any path is just a name
    roots, found = cloud_roots(), False
    for argv in stages:
        prog, rest = os.path.basename(argv[0]), argv[1:]
        flags = [a for a in rest if a.startswith("-")]
        recursive = prog in {"rg", "ag", "ack"} or any(
            a in ("--recursive", "--dereference-recursive") or re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", a) for a in flags)
        for w in rest:
            p = shell_path(w)
            if p is None:
                continue
            found = True
            if not any(p == r or p.startswith(r + os.sep) for r in roots) or SECRET_NAME.search(p):
                return False
            if prog in CONTENT_SEARCH and (recursive or os.path.isdir(p)):
                return False
        if prog in CONTENT_SEARCH and recursive and not any(shell_path(w) for w in rest):
            return False   # a recursive search with no path searches the current folder: home
    return found


MOUNTINFO = "/proc/self/mountinfo"


def mount_aliases():
    """[(a, b)]: folders that are the same place under two paths because of a bind mount (here: ~/GitHub is
    /mnt/ssd/GitHub), so a never-read pattern written for one also covers the other. Read fresh each time (cheap):
    drives come and go."""
    def unescape(x):
        return __import__("re").sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), x)
    try:
        rows = [line.split() for line in Path(MOUNTINFO).read_text().splitlines()]
    except OSError:
        return []
    mounts = [(r[2], unescape(r[3]), unescape(r[4])) for r in rows if len(r) > 4]
    whole = {}  # device -> where its root is mounted
    for dev, root, target in mounts:
        if root == "/":
            whole.setdefault(dev, target)
    out = []
    for dev, root, target in mounts:
        if root != "/" and dev in whole:
            other = "/" + os.path.normpath(whole[dev] + root).lstrip("/")
            if other != target:
                out.append((target, other))
    return out


def with_aliases(pats, aliases):
    """Each pattern, plus the same pattern under the other path of any bind mount it starts in."""
    out = list(pats)
    for pat in pats:
        for a, b in aliases:
            for x, y in ((a, b), (b, a)):
                if pat == x or pat.startswith(x + "/"):
                    out.append(y + pat[len(x):])
    return out


def blocked(path, pats, aliases=None):
    """The never-read pattern a path falls under, or None: after ~, `..`, symlinks and file:// are resolved; bind
    mounts count as the same place; case doesn't matter (NTFS drives, and a .ENV is still secrets)."""
    if path.startswith("file://"):
        from urllib.parse import unquote, urlparse
        path = unquote(urlparse(path).path) or path
    full = Path(HOME, os.path.expanduser(path))  # relative = from home, where commands run
    pats = with_aliases(pats, mount_aliases() if aliases is None else aliases)
    for cand in {os.path.normpath(full), os.path.realpath(full)}:
        pp = PurePath(cand)
        for pat in pats:
            if pp.full_match(pat, case_sensitive=False) or (
                    pat.endswith("/**") and pp.full_match(pat[:-3], case_sensitive=False)):
                return pat
    return None


def strings(x):
    """Every string inside a JSON value."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from strings(k)
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)


def path_like(s):
    return s.startswith(("/", "~", "./", "../")) or "/" in s or s.startswith(".")


PATH_SPLIT = __import__("re").compile(r"""[\s,;:='"()<>|]+""")


def never_read_hit(args, pats, every=False):
    """The first string (or a path inside one: `--file=PATH`, `a,b`, `path: X`, a sentence) that is never-read.
    every: check each word, path-looking or not (the shell: a bare name is a file in ~, where it runs)."""
    aliases = mount_aliases()
    for s in strings(args):
        parts = {s, *(p for p in PATH_SPLIT.split(s) if p)}
        for part in sorted(parts, key=len):
            if (every or path_like(part)) and (hit := blocked(part, pats, aliases)):
                return part, hit
    return None


# ---- the gate ----

def effective_tier(tool, args):
    """The tool's tier for these arguments. A lower tier needs the first argument to match one of its entries
    ('(no args)' = none; for MCP: 'action status' = args.action == 'status', 'without X' = no X)."""
    best = tool["tier"]
    for tier, entries in tool.get("tiers", {}).items():
        for e in entries:
            if tool["kind"] == "mcp":
                words = e.split()
                ok = isinstance(args, dict) and (
                    (len(words) == 2 and words[0] == "without" and words[1] not in args) or
                    (len(words) == 2 and words[0] != "without" and str(args.get(words[0])) == words[1]))
            else:
                ok = (e == "(no args)" and not args) or (bool(args) and args[0] == e)
            if ok and TIERS.index(tier) < TIERS.index(best):
                best = tier
    return best


# ---- the shell tool ----

def tokenize(cmd):
    """Shell-like words and operators: [(kind, text, has_unquoted_glob)], whether it needs a real shell ($, backtick,
    brace or comment, which a read pipeline won't do), and an error for an unclosed quote."""
    toks, word, glob_, shellish, i, n = [], None, False, False, 0, len(cmd)

    def end():
        nonlocal word, glob_
        if word is not None:
            toks.append(("word", word, glob_))
        word, glob_ = None, False
    while i < n:
        c = cmd[i]
        if c in " \t":
            end(); i += 1
        elif c in "|&;<>()\n":
            end()
            j = i
            while j < n and cmd[j] in "|&;<>()\n":
                j += 1
            toks.append(("op", cmd[i:j], False)); i = j
        elif c == "'":
            k = cmd.find("'", i + 1)
            if k < 0:
                return None, True, "an unclosed '"
            word = (word or "") + cmd[i + 1:k]; i = k + 1
        elif c == '"':
            k, buf = i + 1, ""
            while k < n and cmd[k] != '"':
                if cmd[k] == "\\" and k + 1 < n and cmd[k + 1] in '"\\$`':
                    buf += cmd[k + 1]; k += 2; continue
                if cmd[k] in "$`":
                    shellish = True
                buf += cmd[k]; k += 1
            if k >= n:
                return None, True, 'an unclosed "'
            word = (word or "") + buf; i = k + 1
        elif c == "\\":
            word = (word or "") + cmd[i + 1:i + 2]; i += 2
        else:
            if c in "$`{}" or (c == "#" and word is None):
                shellish = True
            if c in "*?[":
                glob_ = True
            word = (word or "") + c; i += 1
    end()
    return toks, shellish, None


def expand(word, globbed):
    """~ and (unquoted) globs, from home like the commands run; a glob that matches nothing stays as written."""
    import glob as g
    if word == "~" or word.startswith("~/"):
        word = str(HOME) + word[1:]
    if globbed:
        hits = sorted(g.glob(word, root_dir=str(HOME)))
        if hits:
            return hits
    return [word]


def stage_problem(argv, rule):
    """Why this pipeline stage isn't read-only by its rule (None = fine)."""
    prog, args = argv[0], argv[1:]
    deny = rule.get("deny") or []
    for tok in args:
        for d in deny:
            if tok == d or (d.startswith("--") and tok.startswith(d + "=")):
                return f"{prog} {tok} isn't allowed in a read (shell.toml)"
            if len(d) == 2 and d[0] == "-" and tok.startswith("-") and not tok.startswith("--") and len(tok) > 2 and d[1] in tok[1:]:
                return f"{prog} {tok} includes {d}, which isn't allowed in a read (shell.toml)"
    rest = list(args)
    if prog == "git":  # global options before the subcommand
        while rest and rest[0] in ("-C", "--no-pager", "-P"):
            rest = rest[2:] if rest[0] == "-C" else rest[1:]
        if rest and rest[0].startswith("-"):
            return f"git option {rest[0]} before the subcommand"
    positional = [a for a in rest if not a.startswith("-")]
    if rule.get("subcommands") and positional and positional[0] not in rule["subcommands"]:
        return f"{prog} {positional[0]} isn't one of its read subcommands"
    if rule.get("max_args") is not None and len(positional) > rule["max_args"]:
        return f"{prog} takes at most {rule['max_args']} argument(s) here"
    return None


def shell_plan(cmd, allow):
    """(tier, stages or None, reason, words): tier read with the argv of each stage when it's an allowlisted read-only
    pipeline; else apply with the reason. `words` are every word as it would be used (for the never-read check)."""
    toks, shellish, err = tokenize(cmd)
    if err:
        return "apply", None, f"it doesn't parse ({err})", cmd.split()
    words = []
    for kind, text, globbed in toks:
        if kind == "word":
            for w in expand(text, globbed):
                words.append(w)
                if ":" in w and not w.startswith(("-", "/", "~", "http")):  # git REV:PATH
                    words.append(w.split(":", 1)[1])
    if shellish:
        return "apply", None, "it uses $, `, braces or a comment (needs a real shell)", words
    stages, cur = [], []
    for kind, text, globbed in toks:
        if kind == "op":
            if text != "|":
                return "apply", None, f"{text.strip() or 'a newline'} isn't a plain pipe", words
            stages.append(cur); cur = []
        else:
            cur += expand(text, globbed)
    stages.append(cur)
    if any(not st for st in stages):
        return "apply", None, "an empty pipeline stage", words
    out = []
    for st in stages:
        prog = st[0]
        if prog not in allow:
            return "apply", None, f"{prog} isn't on the read-only list", words
        exe = os.path.join(SHELL_BIN, prog)
        if not os.access(exe, os.X_OK):
            return "apply", None, f"{prog} isn't installed system-wide", words
        if why := stage_problem(st, allow[prog]):
            return "apply", None, why, words
        argv = [exe, *st[1:]]
        if prog == "git":  # a repo's own config can run programs (fsmonitor, pager): not for a read
            argv = [exe, "-c", "core.fsmonitor=false", "-c", "core.pager=cat", "--no-pager", *st[1:]]
        out.append(argv)
    return "read", out, None, words


def run_pipeline(stages):
    """Run argv stages joined by pipes, no shell; exit code of the last (like a shell). Stderr is appended."""
    import subprocess
    import tempfile
    refresh_session_env()
    env = {**os.environ, "PAGER": "cat", "GIT_PAGER": "cat", "SYSTEMD_PAGER": "", "SYSTEMD_COLORS": "0",
           "GIT_TERMINAL_PROMPT": "0", "NO_COLOR": "1"}
    with tempfile.TemporaryFile() as err:
        procs, prev = [], subprocess.DEVNULL
        try:
            for argv in stages:
                p = subprocess.Popen(argv, stdin=prev, stdout=subprocess.PIPE, stderr=err, cwd=str(HOME), env=env,
                                     start_new_session=True)
                if procs:
                    procs[-1].stdout.close()  # only the next stage holds it: an early exit gives SIGPIPE upstream
                procs.append(p)
                prev = p.stdout
            out, _ = procs[-1].communicate(timeout=SHELL_TIMEOUT)
            code = procs[-1].returncode
        except subprocess.TimeoutExpired:
            out, code = b"", 124
            out += f"(stopped after {SHELL_TIMEOUT} s)".encode()
        except OSError as e:
            out, code = str(e).encode(), 127
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                p.wait()
                if p.stdout and not p.stdout.closed:
                    p.stdout.close()
        err.seek(0)
        text = out.decode(errors="replace")
        e = err.read().decode(errors="replace")
    if e:
        text += ("\n" if text and not text.endswith("\n") else "") + e
    if len(text) > OUTPUT_CAP:
        text = text[:OUTPUT_CAP] + f"\n… ({len(text) - OUTPUT_CAP} more characters cut)"
    return code, text


def protected():
    """agentd's own records: never an argument of anything run through agentd."""
    return [str(AUDIT.parent.resolve()) + "/**"]


def decide(tools, pats, tool_id, args):
    """(decision, tool, tier, reason): decision is run | ask | refuse."""
    tool = tools.get(tool_id)
    if not tool:
        return "refuse", None, None, f"{tool_id!r} is not in the catalogue (undeclared actions are refused)"
    if tool["kind"] == "shell":
        if not (isinstance(args, dict) and set(args) == {"command"} and isinstance(args["command"], str) and args["command"].strip()):
            return "refuse", tool, None, 'the shell tool takes {"command": "…"}'
        tier, _, why, words = shell_plan(args["command"], tool["allow"])
        if hit := never_read_hit(words, protected(), every=True):
            return "refuse", tool, None, f"{hit[0]} is in agentd's own records"
        if hit := never_read_hit(words, pats, every=True):
            return "refuse", tool, None, f"{hit[0]} is on the never-read list ({hit[1]})"
        return ("run", tool, tier, None) if tier == "read" else ("ask", tool, tier, f"needs the owner's approval: {why}")
    if tool["kind"] in ("mcp", "app") and not isinstance(args, dict):
        return "refuse", tool, None, "an MCP or app tool takes one JSON object of arguments"
    if tool["kind"] == "app" and tool["callable"]:
        unknown = sorted(set(args) - set(tool["params"]))
        missing = sorted(k for k, p in tool["params"].items() if p["required"] and k not in args)
        if unknown or missing:
            want = ", ".join(k + ("" if p["required"] else "?") for k, p in tool["params"].items()) or "none"
            return "refuse", tool, None, (f"unknown argument(s) {', '.join(unknown)}" if unknown else
                                          f"missing argument(s) {', '.join(missing)}") + f" (takes: {want})"
    if tool["kind"] == "command" and not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
        return "refuse", tool, None, "a command takes a list of string arguments"
    if hit := never_read_hit(args, protected()):
        return "refuse", tool, None, f"{hit[0]} is in agentd's own records (the log is out of reach of what runs through it)"
    if hit := never_read_hit(args, pats):
        return "refuse", tool, None, f"{hit[0]} is on the never-read list ({hit[1]})"
    if not tool["callable"]:
        return "refuse", tool, tool["tier"], tool["why_not"]
    tier = effective_tier(tool, args)
    if tier in RUNS:
        return "run", tool, tier, None
    return "ask", tool, tier, f"tier {tier}: needs the owner's approval"


def audit(entry):
    """Append one line (append-only; nothing run through agentd may touch this folder). Returns its id."""
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    aid = secrets.token_hex(4)
    with open(AUDIT, "a") as f:
        f.write(json.dumps({"id": aid, "t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}, ensure_ascii=False) + "\n")
    return aid


def read_audit():
    if not AUDIT.exists():
        return []
    out = []
    for line in AUDIT.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


# ---- undo ----

UNDO_VAR = __import__("re").compile(r"\{([^}]*)\}")


def undo_rule(tool, args):
    """The header's undo template for this call (first matching `undo SUB:` line, else the plain `undo:`); None when
    there's none or it's declared '-' (can't be undone)."""
    rules = tool.get("undo") or []
    first = args[0] if args else None
    rule = next((r for r in rules if r["when"] and first in r["when"]), None) or next((r for r in rules if not r["when"]), None)
    return None if not rule or rule["run"].strip() == "-" else rule["run"]


def fill(template, values):
    """Split the template like a shell would, then fill {…} inside each word (no shell ever sees the result)."""
    def one(word):
        return UNDO_VAR.sub(lambda m: values.get(m.group(1), m.group(0)), word)
    words = []
    for w in shlex.split(template):
        if w == "{args}":
            words += values["args"]
        else:
            words.append(one(w))
    return words


# ---- MCP servers (agentd is their client) ----

# ---- the gate for other harnesses (docs/local-agent.md → Every harness): Claude Code's and Codex's PreToolUse hook ----
# They run their own shell, so agentd can't run their commands; it decides before each one, from the same map, tiers and
# never-read list. Honest limit: a shell can still reach around it (a script that does the same thing): the gate keeps
# the normal path safe and catches mistakes, it is not a sandbox.

WRAPPERS = {"sudo", "doas", "env", "nice", "ionice", "nohup", "time", "exec", "command", "timeout", "stdbuf", "setsid",
            "xargs", "watch", "flock", "systemd-run"}
SHELLS = {"bash", "sh", "zsh", "dash", "fish"}
WITH_VALUE = {"-u", "-g", "-C", "-D", "-p", "-n", "-c", "-k", "-s", "--user", "--group", "--signal", "--kill-after"}
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
INNER = re.compile(r"`([^`]+)`|\$\(([^()]+)\)")


def simple_commands(cmd, depth=0):
    """Each simple command in a shell line, as its words: split at | & ; ( ) and newlines (so $(…) is its own),
    with `VAR=x`, sudo / env / timeout… and their options dropped, and `bash -c '…'` read too. None: it doesn't parse."""
    toks, _, err = tokenize(cmd)
    if err or depth > 3:
        return None
    segs, cur = [], []
    for kind, text, _ in toks:
        if kind == "op":
            if any(c in text for c in "|&;\n()"):
                segs.append(cur); cur = []
            continue
        cur.append(text)
    segs.append(cur)
    out = []
    for w in segs:
        w = [x for x in w if x.strip("`")]
        if w and w[0].startswith("`"):
            w = []   # a `…` word: read whole below (INNER)
        while w:
            if ASSIGN.match(w[0]):
                w.pop(0)
            elif os.path.basename(w[0]) in WRAPPERS:
                prog = os.path.basename(w.pop(0))
                while w and (w[0].startswith("-") or ASSIGN.match(w[0])):
                    opt = w.pop(0)
                    if opt in WITH_VALUE and w and not (prog == "env" and opt == "-c"):
                        w.pop(0)
                if prog == "timeout" and w and re.match(r"^\d", w[0]):
                    w.pop(0)
            else:
                break
        if w and os.path.basename(w[0]) in SHELLS and "-c" in w[1:]:
            i = w.index("-c")
            inner = simple_commands(w[i + 1], depth + 1) if i + 1 < len(w) else None
            if inner is None:
                return None
            out += inner
        elif w:
            out.append(w)
    # `…` and $(…) inside a word (double quotes keep them whole): each is a command too
    for m in INNER.finditer(cmd):
        inner = simple_commands(m.group(1) or m.group(2) or "", depth + 1)
        out += inner or []
    return out


def gemini_mcp_name(tools, tool_name):
    """Gemini CLI names an MCP tool mcp_SERVER_TOOL (single underscores, which both parts may contain): the map's
    mcp__SERVER__TOOL it matches, else the name as it came."""
    rest = tool_name[4:]
    for i, ch in enumerate(rest):
        if ch == "_" and f"{rest[:i]}__{rest[i + 1:]}" in tools:
            return f"mcp__{rest[:i]}__{rest[i + 1:]}"
    return tool_name


def harness_gate(tools, pats, tool_name, tool_input, cwd=None):
    """(decision, reason, tier): decision "deny" (never-read, an approval of its own), "ask" (tier apply or pay), or
    None (left to the harness: its own rules and prompts still apply). tool_name: the harness's (Bash, shell,
    mcp__SERVER__TOOL, Read…); tool_input: its arguments."""
    cwd = cwd or str(HOME)
    if tool_name.startswith("mcp_") and not tool_name.startswith("mcp__"):
        tool_name = gemini_mcp_name(tools, tool_name)

    def absolute(word):
        if word.startswith(("~", "/", "file://")) or not path_like(word):
            return word
        return os.path.join(cwd, word)
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if isinstance(command, list):   # Codex gives argv
        command = shlex.join(command)
    if tool_name in ("Bash", "shell", "exec_command", "local_shell", "unified_exec", "run_shell_command") and isinstance(command, str):
        cmds = simple_commands(command)
        if cmds is None:
            return None, None, None   # it doesn't parse here: the harness's own prompt decides
        words = [absolute(x) for c in cmds for x in c]
        for x in list(words):
            if ":" in x and not x.startswith(("-", "/", "~", "http")):   # git REV:PATH
                words.append(absolute(x.split(":", 1)[1]))
        if hit := never_read_hit(words, protected()):
            return "deny", f"{hit[0]} is in agentd's own records: nothing may touch them", None
        if hit := never_read_hit(words, pats):
            return "deny", f"{hit[0]} is on the never-read list ({hit[1]}): keys, keyrings, tokens and sign-ins are never opened", None
        worst, why = None, []
        for c in cmds:
            name = os.path.basename(c[0])
            if name == "agentd" and len(c) > 1 and c[1] in ("approve", "deny"):
                return "deny", "answering an approval is the person's job, never an assistant's", None
            tool = tools.get(name)
            if not tool or tool["kind"] != "command":
                continue
            tier = effective_tier(tool, c[1:])
            if TIERS.index(tier) >= TIERS.index("apply"):
                why.append(f"`{shlex.join(c)[:80]}` is tier {tier} ({tool['summary'][:90]})")
                if worst is None or TIERS.index(tier) > TIERS.index(worst):
                    worst = tier
        if worst:
            return "ask", "; ".join(why) + ": it needs the person's OK", worst
        return None, None, None
    if tool_name.startswith("mcp__") and tool_name.count("__") >= 2:
        _, srv, name = tool_name.split("__", 2)
        tool = tools.get(f"{srv}__{name}")
        args = tool_input if isinstance(tool_input, dict) else {}
        if hit := never_read_hit(args, pats):
            return "deny", f"{hit[0]} is on the never-read list ({hit[1]})", None
        if tool and tool["kind"] == "mcp":
            tier = effective_tier(tool, args)
            if TIERS.index(tier) >= TIERS.index("apply"):
                return "ask", f"{srv} {name} is tier {tier}: it needs the person's OK", tier
        return None, None, None
    # file tools (Read, Edit, Write, Grep, Glob…): only the never-read list
    if hit := never_read_hit([absolute(x) for x in strings(tool_input) if isinstance(x, str)], pats):
        return "deny", f"{hit[0]} is on the never-read list ({hit[1]}): keys, keyrings, tokens and sign-ins are never opened", None
    return None, None, None


def gate_hook(harness, event, map_path=MAP):
    """A harness's PreToolUse hook event → the JSON it reads back ("" = no opinion). Each ask/deny is audited."""
    try:
        tools, pats = load_catalogue(map_path)
    except (OSError, ValueError) as e:
        print(f"agentd gate: no system map ({e}): not checking", file=sys.stderr)
        return ""
    name, inp = event.get("tool_name") or "", event.get("tool_input") or {}
    decision, reason, tier = harness_gate(tools, pats, name, inp, event.get("cwd"))
    if not decision:
        return ""
    if decision == "ask" and harness in ("codex", "gemini", "opencode"):
        # Codex's and Gemini CLI's hooks can refuse but not ask: send it the way the Assistant goes, where the person answers on screen
        decision = "deny"
        reason += ". Run it as `agentd call COMMAND ARG…` instead: that asks the person (a notification with Approve / Deny)"
    audit({"op": "gate", "by": harness, "tool": name, "args": inp, "status": decision, "tier": tier, "reason": reason})
    if harness in ("gemini", "opencode"):   # its hook reads {decision, reason} (exit 0); only allow/deny exist
        # (OpenCode: the plugin in nixos/pkgs/agentd/opencode-gate.js throws on deny)
        return json.dumps({"decision": "deny", "reason": f"agentd gate: {reason}"}, ensure_ascii=False)
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                              "permissionDecisionReason": f"agentd gate: {reason}"}}, ensure_ascii=False)


class McpServer:
    """One declared MCP server, started on first use and kept running; calls are serialised."""

    def __init__(self, command):
        self.command = [os.path.expanduser(c) for c in command]
        self.proc = None
        self.next_id = 0
        self.lock = asyncio.Lock()
        self.schemas = {}

    async def _rpc(self, method, params=None, timeout=RUN_TIMEOUT):
        self.next_id += 1
        i = self.next_id
        self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n").encode())
        await self.proc.stdin.drain()
        end = time.monotonic() + timeout
        while True:
            line = await asyncio.wait_for(self.proc.stdout.readline(), max(0.1, end - time.monotonic()))
            if not line:
                raise RuntimeError("the server stopped")
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == i:
                if "error" in msg:
                    raise RuntimeError(msg["error"].get("message", "error"))
                return msg.get("result", {})

    async def _start(self):
        if self.proc and self.proc.returncode is None:
            return
        self.proc = await asyncio.create_subprocess_exec(*self.command, stdin=asyncio.subprocess.PIPE,
                                                         stdout=asyncio.subprocess.PIPE,
                                                         stderr=asyncio.subprocess.DEVNULL, limit=2**24)
        await self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "agentd", "version": "1"}}, timeout=30)
        self.proc.stdin.write(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
        await self.proc.stdin.drain()
        listed = await self._rpc("tools/list", timeout=30)
        self.schemas = {t["name"]: t for t in listed.get("tools", [])}

    async def tools(self):
        async with self.lock:
            await self._start()
            return self.schemas

    async def call(self, name, args):
        async with self.lock:
            await self._start()
            return await self._rpc("tools/call", {"name": name, "arguments": args})


# ---- running ----

# The desktop session's variables: agentd starts at login, before Hyprland hands them to the user's service manager,
# so it never had them, and every command that talks to Hyprland (ui-window, hyprctl) failed with "is hyprland
# running?" (2026-12-21). They are read again from the service manager before each command (they also change at the
# next log in, while agentd keeps running).
SESSION_VARS = ("HYPRLAND_INSTANCE_SIGNATURE", "WAYLAND_DISPLAY", "DISPLAY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")


def refresh_session_env():
    import subprocess
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return
    for line in out.splitlines():
        name, _, value = line.partition("=")
        if name in SESSION_VARS and value:
            os.environ[name] = value

def local_only_file():
    """A fresh path a command may write to say its output must stay on this machine (AGENTD_LOCAL_ONLY_FILE)."""
    d = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "agentd" / "local-only"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d / secrets.token_hex(8)


async def run_command(tool, args, by="unknown", said=None):
    """Run a command. A command can say its own output must stay on this machine (planner, when it names a private
    task): it writes a line to the file $AGENTD_LOCAL_ONLY_FILE names; then said["local_only"] is that line."""
    exe = tool["run"]
    # who is acting, for the commands that keep their own history (fileop, planner): undo finds its own action
    refresh_session_env()
    flag = local_only_file()
    env = {**os.environ, "FILEOP_BY": by, "PLANNER_ACTOR": by, "AGENTD_LOCAL_ONLY_FILE": str(flag)}
    env.pop("CLAUDECODE", None)   # a command run for the agent isn't in a Claude Code session (planner hides private tasks there)
    proc = await asyncio.create_subprocess_exec(exe, *args, cwd=str(HOME), stdin=asyncio.subprocess.DEVNULL, env=env,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), RUN_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            return 124, f"(stopped after {RUN_TIMEOUT} s)"
    finally:
        try:
            why = flag.read_text(errors="replace").strip()[:200] or "the command said so"
            flag.unlink()
            if said is not None:
                said["local_only"] = why
        except OSError:
            pass
    text = out.decode(errors="replace")
    if len(text) > OUTPUT_CAP:
        text = text[:OUTPUT_CAP] + f"\n… ({len(text) - OUTPUT_CAP} more characters cut)"
    return proc.returncode, text


async def run_door(tool, args, by, said=None):
    """An app tool through its outside door: DOOR… CMD '{json}' → {"ok": …} / {"error": …}."""
    payload = {**args, **tool["fixed"]}  # fixed values win: the model can't turn `build` into something else
    door = {"run": tool["door"][0]}
    code, out = await run_command(door, [*tool["door"][1:], tool["invoke"], json.dumps(payload)], by, said)
    try:
        r = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return (code or 1), out
    if "error" in r:
        return (code or 1), str(r["error"])
    ok = r.get("ok")
    return 0, ("done" if ok is None else ok if isinstance(ok, str) else json.dumps(ok, ensure_ascii=False))


def mcp_text(result):
    """An MCP tool result as text (images are named, not inlined)."""
    parts = []
    for c in result.get("content", []):
        parts.append(c.get("text", "") if c.get("type") == "text" else f"[{c.get('type')} {c.get('mimeType', '')}]")
    return "\n".join(parts)[:OUTPUT_CAP]


class Agentd:
    def __init__(self, map_path=MAP, notifier=None, planner_note=None):
        self.map_path = Path(map_path)
        self.stamp = None
        self.tools, self.pats = {}, []
        self.servers = {}
        self.pending = {}  # id -> Approval
        self.notifier = notifier  # async fn(gate, approval): asks the owner (desktop_notice when serving)
        self.planner_note = planner_note  # fn(task, text), or None
        self.reload()

    def reload(self):
        """Re-read map.json when it changed (ui-map, a rebuild), so a new declaration needs no restart."""
        st = self.map_path.stat().st_mtime_ns
        if st != self.stamp:
            self.tools, self.pats = load_catalogue(self.map_path)
            self.stamp = st

    def server(self, tool):
        key = tool["server"]
        if key not in self.servers:
            self.servers[key] = McpServer(tool["command"])
        return self.servers[key]

    def catalogue(self):
        self.reload()
        return [{k: v for k, v in t.items() if k not in ("run", "command", "help", "undo", "before", "after", "door", "fixed", "allow")}
                | {"undoable": bool(t.get("undo"))} for t in self.tools.values()]

    def help(self, tool_id):
        """How to call one tool: its usage text (commands), its parameters (app actions), its input schema (MCP)."""
        t = self.tools.get(tool_id) if isinstance(tool_id, str) else None
        if not t or tool_id in NOT_OFFERED:
            return {"status": "refused", "reason": f"no tool {tool_id!r} (op catalogue lists them)"}
        out = {"tool": tool_id, "kind": t["kind"], "summary": t.get("summary", ""), "tier": t["tier"], "tiers": t.get("tiers", {})}
        if t["kind"] == "command":
            out["usage"] = "\n".join(t.get("help") or []) or f"{tool_id} (no usage declared)"
        elif t["kind"] == "app":
            out |= {"api": t.get("api"), "params": t.get("params", {})}
        else:
            out["usage"] = t.get("summary", "")
        return {"status": "ok", **out}

    async def mcp_help(self, out):
        """An MCP tool's description and input schema, asked of its server (tools/list)."""
        t = self.tools[out["tool"]]
        try:
            listed = await self.server(t).tools()
        except Exception as err:  # noqa: BLE001 — a server that won't start still gets an answer
            return out | {"usage": f"(its server didn't answer: {type(err).__name__})"}
        x = listed.get(t["tool"], {})
        return out | {"summary": x.get("description", ""), "input_schema": x.get("inputSchema", {})}

    async def handle(self, req):
        self.reload()
        op = req.get("op")
        if op == "catalogue":
            return {"status": "ok", "tools": self.catalogue()}
        if op == "pending":
            return {"status": "ok", "pending": [a.view() for a in self.pending.values()]}
        if op == "answer":
            return self.answer(req.get("id"), req.get("answer"), req.get("via", "cli"))
        if op == "history":
            return {"status": "ok", "history": self.history(int(req.get("n", 20)), bool(req.get("changes")))}
        if op == "help":
            r = self.help(req.get("tool"))
            return await self.mcp_help(r) if r.get("kind") == "mcp" else r
        if op == "undo":
            return await self.undo(req.get("id", "last"), req.get("by", "unknown"))
        if op not in ("check", "call"):
            return {"status": "refused", "reason": f"unknown op {op!r} (catalogue, help, check, call, pending, answer, history, undo)"}
        tool_id = req.get("tool")
        args = req.get("args", {} if "__" in str(tool_id) else [])
        by, why = req.get("by", "unknown"), req.get("why", "")
        decision, tool, tier, reason = decide(self.tools, self.pats, tool_id, args)
        touches = tool["touches"] if tool else []
        # shell output can be any file's contents: it stays on the local model
        shell_local = bool(tool and tool["kind"] == "shell") and not (
            decision == "run" and tier == "read" and shell_cloud_ok(args["command"], tool["allow"]))
        reply = {"tool": tool_id, "tier": tier, "touches": touches,
                 "local_only": bool(LOCAL_ONLY & set(touches)) or shell_local}
        if decision == "ask" and tool["kind"] == "command" and tool.get("dry_run"):
            # the declared dry run is the plan the owner approves; one that refuses means the real thing would too
            code, plan = await self.plan(tool, args, by)
            if plan is not None and code != 0:
                decision, reason = "refuse", f"its dry run refuses: {plan.strip()[-400:]}"
            elif plan is not None:
                req = {**req, "plan": plan}
        if decision == "refuse":
            reply |= {"status": "refused", "reason": reason}
        elif decision == "ask" and op == "check":
            reply |= {"status": "needs_approval", "reason": reason, "request": self.request(tool, tool_id, args, tier, touches, req)}
        elif decision == "run" and op == "check":
            reply |= {"status": "ok", "would": "run"}
        elif decision == "ask" and (answer := await self.ask_owner(tool, tool_id, args, tier, touches, req))["answer"] != "approved":
            reply |= {"status": "denied", "approval": answer,
                      "reason": "the owner denied it" if answer["via"] != "timeout" else f"no answer within {APPROVAL_TIMEOUT:g} s (denied)"}
        else:
            if decision == "ask":
                reply["approval"] = answer
            said = {}   # what the command said about its own output (run_command: local_only)
            try:
                if tool["kind"] == "command":
                    rule = undo_rule(tool, args) if tier not in ("read", "show") else None
                    values = {"by": by, "args": list(args), **{str(i + 1): a for i, a in enumerate(args[:9])}}
                    if rule and "{before}" in rule:
                        values["before"] = await self.probe(tool["before"], values)
                    # the after: probe finds this actor's latest change; read before too, so a call that changed
                    # nothing (`planner event add --help`) isn't given the undo of an older change (2026-12-19)
                    earlier = await self.probe(tool["after"], values) if rule and "{after}" in rule else None
                    code, out = await run_command(tool, args, by, said)
                    if rule and code == 0:
                        if "{after}" in rule:
                            values["after"] = await self.probe(tool["after"], values)
                            if values["after"] is not None and values["after"] == earlier:
                                values["after"] = None   # nothing new: nothing to undo
                        if all(values.get(v) for v in UNDO_VAR.findall(rule) if v != "args"):
                            reply["undo"] = fill(rule, values)
                elif tool["kind"] == "app":
                    code, out = await run_door(tool, args, by, said)
                elif tool["kind"] == "shell":
                    if tier == "read":
                        _, stages, _, _ = shell_plan(args["command"], tool["allow"])
                        code, out = await asyncio.to_thread(run_pipeline, stages)
                    else:  # approved by the owner: exactly what they saw, in bash
                        code, out = await run_command({"run": os.path.join(SHELL_BIN, "bash")}, ["-c", args["command"]], by)
                else:
                    res = await self.server(tool).call(tool["tool"], args)
                    code, out = (1 if res.get("isError") else 0), mcp_text(res)
                reply |= {"status": "ok" if code == 0 else "failed", "exit": code, "output": out}
                if said.get("local_only"):
                    reply["local_only"] = True   # the command says what it printed stays here (planner: a private task)
                    reply["held_back"] = f"{tool_id}: {said['local_only']}: it stays on this machine"
                if not reply["local_only"] and tool["kind"] == "shell" and SECRET_TEXT.search(out or ""):
                    reply["local_only"] = True   # it looked fine to run, but what it printed looks like a secret
                    reply["held_back"] = "the output looks like it holds a secret: it stays on this machine"
            except Exception as err:  # noqa: BLE001 — a tool failing must not take the gateway down
                reply |= {"status": "failed", "reason": f"{type(err).__name__}: {err}"}
        if op == "call":
            reply["id"] = audit({"by": by, "why": why, "tool": tool_id, "args": args, "tier": tier, "touches": touches,
                                 "status": reply["status"], "exit": reply.get("exit"), "reason": reply.get("reason"),
                                 **{k: reply[k] for k in ("approval", "undo") if k in reply},
                                 **({"undoes": req["undoes"]} if req.get("undoes") else {})})
            if "approval" in reply and req.get("task"):
                self.note(req["task"], f"agentd: {reply['approval']['answer']} ({reply['approval']['via']}), "
                                       f"{reply['status']}: {reply['approval']['action']}")
        return reply

    async def plan(self, tool, args, by):
        """Run the command's declared dry run (only if the gate says it's read for these arguments) → (exit, output)."""
        argv = fill(tool["dry_run"], {"by": by, "args": list(args), **{str(i + 1): a for i, a in enumerate(args[:9])}})
        dry = self.tools.get(argv[0])
        if not dry or dry["kind"] != "command" or effective_tier(dry, argv[1:]) not in ("read", "show"):
            return None, None
        code, out = await run_command(dry, argv[1:], by)
        return code, out[:4000]

    # ---- history and undo ----

    async def probe(self, command, values):
        """Run a declared before:/after: command (a catalogue command, read as declared) → first word of its output."""
        if not command:
            return None
        argv = fill(command, values)
        tool = self.tools.get(argv[0])
        if not tool or tool["kind"] != "command":
            return None
        code, out = await run_command(tool, argv[1:], values["by"])
        words = out.split()
        return words[0] if code == 0 and words else None

    def history(self, n=20, changes=False):
        """Newest first. changes: only what could have changed something (not read/show tiers): "what did you change"."""
        log = read_audit()
        undone = {e["undoes"]: e["id"] for e in log if e.get("undoes") and e.get("status") == "ok"}
        out = []
        for e in reversed(log):
            if len(out) >= n:
                break
            if changes and e.get("tier") in ("read", "show"):
                continue
            out.append({k: e.get(k) for k in ("id", "t", "by", "why", "tool", "args", "tier", "status", "undoes")}
                       | {"undo": e.get("undo"), "undone_by": undone.get(e.get("id"))})
        return out

    async def undo(self, aid, by):
        log = read_audit()
        undone = {e["undoes"] for e in log if e.get("undoes") and e.get("status") == "ok"}
        if aid in (None, "", "last"):
            entry = next((e for e in reversed(log) if e.get("undo") and e.get("id") not in undone and not e.get("undoes")), None)
            if not entry:
                return {"status": "refused", "reason": "nothing to undo (agentd history)"}
        else:
            entry = next((e for e in log if e.get("id") == aid), None)
            if not entry:
                return {"status": "refused", "reason": f"no action {aid!r} in the log (agentd history)"}
            if not entry.get("undo"):
                return {"status": "refused", "reason": f"{entry['tool']} {shlex.join(map(str, entry.get('args') or []))} "
                                                       "can't be undone (no undo declared for it, or it didn't succeed)"}
            if entry["id"] in undone:
                return {"status": "refused", "reason": f"{aid} was already undone"}
        argv = entry["undo"]
        r = await self.handle({"op": "call", "tool": argv[0], "args": argv[1:], "by": by,
                               "why": f"undo {entry['id']} ({entry['tool']})", "undoes": entry["id"]})
        return r | {"undid": {"id": entry["id"], "tool": entry["tool"], "args": entry.get("args")}}

    # ---- approvals ----

    @staticmethod
    def request(tool, tool_id, args, tier, touches, req):
        shown = (args["command"] if tool["kind"] == "shell"
                 else shlex.join([tool["run"], *args]) if tool["kind"] == "command"
                 else f"{tool['app']}: {tool['invoke']} {json.dumps({**args, **tool['fixed']}, ensure_ascii=False)}"
                 if tool["kind"] == "app"
                 else f"{tool['server']}.{tool['tool']} {json.dumps(args, ensure_ascii=False)}")
        return {"tool": tool_id, "action": shown, "tier": tier, "touches": touches,
                "why": req.get("why", ""), "by": req.get("by", "unknown"), "task": req.get("task"),
                # the caller's own tag for this request, so it can find it in `pending` while its call waits
                **({"ref": str(req["ref"])[:64]} if req.get("ref") else {}),
                **({"plan": req["plan"]} if req.get("plan") else {})}

    async def ask_owner(self, tool, tool_id, args, tier, touches, req):
        """Hold the call until the owner answers: first answer wins; none in APPROVAL_TIMEOUT = denied."""
        a = Approval(self.request(tool, tool_id, args, tier, touches, req))
        self.pending[a.id] = a
        if a.req["task"]:
            self.note(a.req["task"], f"agentd: waiting for approval ({a.id}): {a.req['action']}")
        watcher = asyncio.create_task(self.notifier(self, a)) if self.notifier else None
        try:
            answer, via = await asyncio.wait_for(asyncio.shield(a.future), APPROVAL_TIMEOUT)
        except TimeoutError:
            answer, via = "deny", "timeout"
        finally:
            self.pending.pop(a.id, None)
            if not a.future.done():
                a.future.set_result(("deny", "timeout"))
            if watcher:
                watcher.cancel()
            await close_notice(a)
        return {"id": a.id, "answer": "approved" if answer == "approve" else "denied", "via": via, "action": a.req["action"]}

    def answer(self, aid, answer, via):
        if answer not in ("approve", "deny"):
            return {"status": "refused", "reason": "answer is approve or deny"}
        a = self.pending.get(aid)
        if not a or a.future.done():
            return {"status": "refused", "reason": f"no request {aid!r} is waiting (agentd pending)"}
        a.future.set_result((answer, via))
        return {"status": "ok", "id": aid, "answer": answer, "action": a.req["action"]}

    def note(self, task, text):
        if self.planner_note:
            try:
                self.planner_note(task, text)
            except Exception as err:  # noqa: BLE001 — a planner hiccup must not block the action
                print(f"agentd: planner note failed: {err}", file=sys.stderr, flush=True)


class Approval:
    def __init__(self, req):
        self.id = secrets.token_hex(3)
        self.req = req
        self.created = time.time()
        self.future = asyncio.get_running_loop().create_future()
        self.nid = None  # the notification's id, while it's shown
        self.proc = None

    def view(self):
        return {"id": self.id, **self.req, "waiting_s": round(time.time() - self.created),
                "expires_s": round(self.created + APPROVAL_TIMEOUT - time.time())}


# ---- asking the owner on the desktop ----

async def desktop_notice(gate, a):
    """A notification that stays (mako category approval); clicking it opens Approve / Deny (ui-menu); dismissing it
    denies. A cancelled menu shows the notification again."""
    r = a.req
    title = f"Approve? {r['tool']}"
    body = "\n".join(html.escape(x) for x in [
        r["action"] if len(r["action"]) <= 160 else r["action"][:157] + "…",
        f"{r['tier']}" + (f" · touches {', '.join(r['touches'])}" if r["touches"] else "") + f" · asked by {r['by']}",
        *([f"why: {r['why']}"] if r["why"] else []),
        *[l.strip() for l in (r.get("plan") or "").splitlines()[1:5] if l.strip()]])  # the plan's key lines
    while not a.future.done():
        args = ["notify-send", "-a", "agentd", "-u", "critical", "-c", "approval", "-p", "--wait", "-A", "default=Review"]
        if a.nid:
            args += ["-r", a.nid]
        a.proc = await asyncio.create_subprocess_exec(*args, title, body, stdout=asyncio.subprocess.PIPE,
                                                      stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        a.nid = (await a.proc.stdout.readline()).decode().strip() or None
        action = (await a.proc.stdout.readline()).decode().strip()
        await a.proc.wait()
        a.proc = None
        if a.future.done():
            return
        if action != "default":  # dismissed (or closed): that's a no
            gate.answer(a.id, "deny", "notification")
            return
        menu = await asyncio.create_subprocess_exec(
            "ui-menu", "--placeholder", f"{r['tool']} ({r['tier']}): approve?", stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await menu.communicate(b"Approve\tapprove\nDeny\tdeny\n")
        choice = out.decode().strip()
        if choice in ("approve", "deny") and not a.future.done():
            gate.answer(a.id, choice, "notification")
        a.nid = None  # clicking closed it; a cancelled menu shows a new one


async def close_notice(a):
    if a.proc and a.proc.returncode is None:
        try:
            os.killpg(a.proc.pid, 15)
        except ProcessLookupError:
            pass
    if a.nid and shutil.which("makoctl"):
        p = await asyncio.create_subprocess_exec("makoctl", "dismiss", "-n", a.nid, stderr=asyncio.subprocess.DEVNULL)
        await p.wait()


def planner_note(task, text):
    import subprocess
    subprocess.run(["planner", "note", task, text], capture_output=True, timeout=30, check=True)


# ---- the socket ----

DESKTOP_PATH = [str(HOME / ".local/bin"), "/run/wrappers/bin", f"/etc/profiles/per-user/{os.environ.get('USER', '')}/bin",
                "/run/current-system/sw/bin"]


async def serve(path=SOCKET):
    # a NixOS user service gets a short PATH of its own; the commands run here expect the desktop's
    os.environ["PATH"] = ":".join(DESKTOP_PATH + [d for d in os.environ.get("PATH", "").split(":") if d and d not in DESKTOP_PATH])
    desktop = os.environ.get("AGENTD_NOTIFY", "1") != "0"
    gate = Agentd(notifier=desktop_notice if desktop else None, planner_note=planner_note if desktop else None)
    path = Path(path)
    if path.exists():
        path.unlink()

    async def client(reader, writer):
        try:
            while line := await reader.readline():
                try:
                    req = json.loads(line)
                    reply = await gate.handle(req) if isinstance(req, dict) else {"status": "refused", "reason": "send one JSON object"}
                except ValueError:
                    reply = {"status": "refused", "reason": "not JSON"}
                writer.write((json.dumps(reply, ensure_ascii=False) + "\n").encode())
                await writer.drain()
        finally:
            writer.close()

    srv = await asyncio.start_unix_server(client, path=str(path), limit=2**24)
    os.chmod(path, 0o600)  # this user only
    print(f"agentd: {len(gate.tools)} tools, listening on {path}", flush=True)
    async with srv:
        await srv.serve_forever()


def ask(req, path=SOCKET):
    """One request to the daemon (for the CLI and the MCP front)."""
    import socket
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(path))
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 16)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)


# ---- the MCP front (stdio) ----

def mcp_front():
    """The catalogue as an MCP server: tools/list from the daemon, tools/call through its gate. A refused or
    approval-needing call comes back as the tool's result, so the harness sees why."""
    cache = {}

    def tools():
        cat = ask({"op": "catalogue"})["tools"]
        out = []
        for t in cat:
            if not t["callable"]:
                continue
            cache[t["id"]] = t
            desc = f"{t['summary']} [tier {t['tier']}" + (f"; touches {', '.join(t['touches'])}" if t["touches"] else "") + "]"
            if t["kind"] == "command":
                schema = {"type": "object", "properties": {"args": {"type": "array", "items": {"type": "string"},
                                                                     "description": "command-line arguments"}}}
            elif t["kind"] == "shell":
                schema = {"type": "object", "required": ["command"], "additionalProperties": False,
                          "properties": {"command": {"type": "string", "description": "the command line"}}}
            elif t["kind"] == "app":
                schema = {"type": "object", "additionalProperties": False,
                          "properties": {k: {"description": p["hint"] or k} for k, p in t["params"].items()},
                          "required": [k for k, p in t["params"].items() if p["required"]]}
            else:
                schema = {"type": "object", "additionalProperties": True}
            out.append({"name": t["id"], "description": desc, "inputSchema": schema})
        out += [{"name": "agentd_history", "description": "What ran through agentd, newest first: id, who, tool, "
                 "arguments, result, and the undo command when it can be undone [tier read]",
                 "inputSchema": {"type": "object", "properties": {"n": {"type": "integer"}}}},
                {"name": "agentd_undo", "description": "Undo an action from agentd_history by its id, or the last "
                 "undoable one (id 'last'); the undo goes through the same gate [tier do]",
                 "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}}}]
        return out

    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue
        if method == "initialize":
            res = {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                   "capabilities": {"tools": {}}, "serverInfo": {"name": "agentd", "version": "1"}}
        elif method == "tools/list":
            res = {"tools": tools()}
        elif method == "tools/call":
            p = msg.get("params", {})
            name, a = p.get("name"), p.get("arguments") or {}
            kind = (cache.get(name) or {}).get("kind")
            args = a.get("args", []) if kind == "command" else a
            if name == "agentd_history":
                r = {"status": "ok", "output": json.dumps(ask({"op": "history", "n": a.get("n", 20)})["history"], ensure_ascii=False)}
            elif name == "agentd_undo":
                r = ask({"op": "undo", "id": a.get("id", "last"), "by": "mcp"})
            else:
                r = ask({"op": "call", "tool": name, "args": args, "by": "mcp"})
            text = r.get("output") if r["status"] in ("ok", "failed") and r.get("output") is not None else json.dumps(r, ensure_ascii=False)
            res = {"content": [{"type": "text", "text": text or ""}], "isError": r["status"] != "ok"}
        elif method == "ping":
            res = {}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}) + "\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


# ---- CLI ----

def parse_args(tool, rest):
    """A command's arguments as given; an MCP or app tool's as one JSON object."""
    if "__" in tool or tool == "shell":
        return json.loads(" ".join(rest)) if rest else {}
    return rest


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "serve":
        asyncio.run(serve())
        return 0
    if cmd == "mcp":
        mcp_front()
        return 0
    if cmd == "ls":
        cat = ask({"op": "catalogue"})["tools"] if SOCKET.exists() else Agentd().catalogue()
        if "--json" in rest:
            print(json.dumps(cat, indent=2, ensure_ascii=False))
            return 0
        w = max(len(t["id"]) for t in cat)
        for t in cat:
            extra = (" · " + ", ".join(t["touches"]) if t["touches"] else "") + ("" if t["callable"] else "  (not callable yet)")
            print(f"{t['id']:<{w}}  {t['tier']:<5}{extra}")
        return 0
    if cmd == "pending":
        waiting = ask({"op": "pending"})["pending"]
        if "--json" in rest:
            print(json.dumps(waiting, indent=2, ensure_ascii=False))
        for w in waiting:
            print(f"{w['id']}  {w['tier']:<5}  {w['action']}  (by {w['by']}, {w['waiting_s']} s, denied in {w['expires_s']} s)")
            if w.get("plan"):
                print("".join("      " + l + "\n" for l in w["plan"].rstrip().splitlines()), end="")
        if not waiting and "--json" not in rest:
            print("nothing waiting")
        return 0
    if cmd == "sh":
        if not rest:
            sys.exit("usage: agentd sh 'COMMAND'")
        rest = ["shell", json.dumps({"command": " ".join(rest)})]
        cmd = "call"
    if cmd == "history":
        n = int(rest[rest.index("-n") + 1]) if "-n" in rest else 20
        hist = ask({"op": "history", "n": n, "changes": "--changes" in rest})["history"]
        if "--json" in rest:
            print(json.dumps(hist, indent=2, ensure_ascii=False))
            return 0
        for h in hist:
            args = h["args"] if isinstance(h["args"], list) else [json.dumps(h["args"], ensure_ascii=False)]
            mark = (f"undone by {h['undone_by']}" if h["undone_by"] else f"(undoes {h['undoes']})" if h["undoes"]
                    else "undo: " + shlex.join(h["undo"]) if h["undo"] else "")
            print(f"{h['id'] or '-':<8}  {h['t'][5:16].replace('T', ' ')}  {h['by']:<12} {h['status']:<8} "
                  f"{shlex.join([h['tool'], *map(str, args)])[:70]}  {mark}")
        if not hist:
            print("nothing yet")
        return 0
    if cmd == "undo":
        r = ask({"op": "undo", "id": rest[0] if rest else "last", "by": "cli"})
        if r["status"] == "ok":
            u = r["undid"]
            print(f"undone {u['id']} ({shlex.join([u['tool'], *map(str, u['args'] if isinstance(u['args'], list) else [])])})")
        else:
            print(json.dumps({k: v for k, v in r.items() if k != "output"}, ensure_ascii=False), file=sys.stderr)
        return 0 if r["status"] == "ok" else 1
    if cmd in ("approve", "deny"):
        if len(rest) != 1:
            sys.exit(f"usage: agentd {cmd} ID   (ids: agentd pending)")
        r = ask({"op": "answer", "id": rest[0], "answer": cmd, "via": "cli"})
        print(f"{'approved' if cmd == 'approve' else 'denied'}: {r['action']}" if r["status"] == "ok" else r["reason"])
        return 0 if r["status"] == "ok" else 1
    if cmd == "gate":
        harness = rest[rest.index("--harness") + 1] if "--harness" in rest and rest.index("--harness") + 1 < len(rest) else "claude"
        try:
            event = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            return 0
        out = gate_hook(harness, event)
        if out:
            print(out)
        return 0
    if cmd in ("call", "check"):
        if not rest:
            sys.exit(f"usage: agentd {cmd} TOOL [ARG…]")
        req = {"op": cmd, "tool": rest[0], "args": parse_args(rest[0], rest[1:]), "by": "cli"}
        if cmd == "call" and ask({**req, "op": "check"})["status"] == "needs_approval":
            print(f"agentd: waiting for the owner's approval (notification; or agentd pending / approve ID); "
                  f"denied after {APPROVAL_TIMEOUT:g} s", file=sys.stderr, flush=True)
        r = ask(req)
        if r.get("output") is not None:
            sys.stdout.write(r["output"] if r["output"].endswith("\n") else r["output"] + "\n")
        print(json.dumps({k: v for k, v in r.items() if k != "output"}, ensure_ascii=False), file=sys.stderr)
        return 0 if r["status"] == "ok" else 1
    sys.exit(f"agentd: unknown {cmd!r} (agentd --help)")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
