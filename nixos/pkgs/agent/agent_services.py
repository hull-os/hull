"""Services and health checks as cards (@chris/ui/agent → ServiceCard, ChecksCard).

`sys-service status NAME` shows a service card: its state in a word, since when, what it is, its last log lines, and
Restart (Start when it isn't running), which the window answers through build_answer like a build card's buttons.
`sys-service start|stop|restart NAME` is an action card ("Restarting ollama" → "Restarted ollama") holding the
service as it is after. `system-check` and `sysbuild check` are a checklist: a line each, pass / warn / fail, the
problems unfolded with what to do.

The service comes from `sys-service status NAME --json` (a read, run here like the drives: no gate call of its own).
"""
import json
import os
import re
import subprocess

SYS_SERVICE = "/run/current-system/sw/bin/sys-service"   # the agent service's PATH is Nix store paths only
VERBS = {"start": ("Starting", "Started", "Couldn't start"), "stop": ("Stopping", "Stopped", "Couldn't stop"),
         "restart": ("Restarting", "Restarted", "Couldn't restart")}
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def helping(args):
    return any(a in ("-h", "--help") for a in args)


def service(name, timeout=15):
    """sys-service status NAME --json → the service as the card shows it."""
    exe = SYS_SERVICE if os.path.exists(SYS_SERVICE) else "sys-service"
    out = subprocess.run([exe, "status", name, "--json"], capture_output=True, text=True, timeout=timeout, check=True)
    return json.loads(out.stdout)


def named(tool_id, args):
    """sys-service status NAME → NAME (a service card), else None."""
    if tool_id == "sys-service" and isinstance(args, list) and len(args) >= 2 and args[0] == "status" and not helping(args):
        return args[1]
    return None


def action(tool_id, args):
    """sys-service start|stop|restart NAME → the verb (an action card), else None (a dry run stays a result)."""
    if tool_id == "sys-service" and isinstance(args, list) and len(args) >= 2 and args[0] in VERBS \
            and not helping(args) and "--dry-run" not in args:
        return args[0]
    return None


def labels(verb, args):
    run, done, failed = VERBS[verb]
    name = args[1] if len(args) > 1 else "the service"
    return f"{run} {name}", f"{done} {name}", f"{failed} {name}"


def card(unit, card_id):
    c = {"kind": "service", "id": card_id, **{k: v for k, v in unit.items() if v is not None}}
    if isinstance(c.get("description"), str):   # "agent: the local agent's …" → the part after the name
        d = c["description"]
        c["description"] = d.split(": ", 1)[1] if d.lower().startswith(c["name"].lower() + ": ") else d
    return c


def action_card(verb, args, ok, output, card_id, inner_id, unit):
    run, done, failed = labels(verb, args)
    c = {"kind": "action", "id": card_id, "label": run, "doneLabel": done, "failedLabel": failed,
         "state": "done" if ok else "failed", "tool": "sys-service", "args": list(args), "output": output or ""}
    if unit:
        c["card"] = card(unit, inner_id) | {"canRestart": False}   # its buttons are on the card it came from
    return c


def is_check(tool_id, args):
    return (tool_id == "system-check" or (tool_id == "sysbuild" and isinstance(args, list) and args[:1] == ["check"])) \
        and not helping(args or [])


def checks(tool_id, output):
    """The checks a run printed, as the card's lines. system-check: section headings, `✓ / ! / ✗ label`, `→ hint`.
    sysbuild check: `ok       Label: detail` / `PROBLEM  Label: detail`."""
    out = []
    group = None
    text = ANSI.sub("", output or "")
    # sysbuild check's lines ("ok       Label: detail"), whichever command prints them; else system-check's (✓ / ! / ✗)
    flat = tool_id == "sysbuild" or bool(re.search(r"^(ok|PROBLEM)\s{2,}\S", text, re.M))
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        s = line.strip()
        if flat:
            m = re.match(r"(ok|PROBLEM)\s+(.+)", s)
            if m:
                label, _, detail = m.group(2).partition(": ")
                out.append({"label": label, "state": "pass" if m.group(1) == "ok" else "fail", **({"detail": detail} if detail else {})})
            continue
        if s.startswith("→") and out:
            out[-1]["hint"] = s[1:].strip()
        elif s[:1] in ("✓", "!", "✗") and line.startswith(" "):
            label = s[1:].strip()
            detail = None
            m = re.match(r"(.+?) \(([^()]+)\)$", label)   # "local model ready (Ollama, qwen3:8b)" → label, detail
            if m:
                label, detail = m.group(1), m.group(2)
            out.append({"label": label, "state": {"✓": "pass", "!": "warn", "✗": "fail"}[s[0]],
                        **({"detail": detail} if detail else {}), **({"group": group} if group else {})})
        elif not line.startswith(" ") and not s.startswith(("All good", "Problems", "Some")) and len(s) < 40 and not s.endswith("."):
            group = s
    return out[:200]


def checks_card(tool_id, output, card_id, checked_at=None):
    ks = checks(tool_id, output)
    if not ks:
        return None
    c = {"kind": "checks", "id": card_id, "title": "System check" if tool_id == "system-check" else "Build service check",
         "checks": ks}
    if checked_at:
        c["checkedAt"] = checked_at
    return c


def checks_line(c):
    """What the model hears: the problems in full, the passes as a count (it repeated 29 green lines otherwise)."""
    bad = [k for k in c["checks"] if k["state"] != "pass"]
    n = len(c["checks"]) - len(bad)
    lines = [f"{n} of {len(c['checks'])} checks passed."]
    for k in bad:
        lines.append(f"- {'FAILED' if k['state'] == 'fail' else 'to look at'}: {k['label']}"
                     + (f" ({k['detail']})" if k.get("detail") else "") + (f" → {k['hint']}" if k.get("hint") else ""))
    return "\n".join(lines)


def service_line(c):
    """What the model hears: the card's facts, and the last log lines (where a failure's reason is)."""
    head = f"{c['name']} is {c['state']}" + (f" since {c['since']}" if c.get("since") else "")
    logs = "\n".join(l["text"] for l in (c.get("logs") or [])[-8:])
    return head + (f"\nlast log lines:\n{logs}" if logs else "")


SHOWN_SERVICE = ("SHOWN: the owner sees the service as a card (its state, since when, its last log lines, and a Restart "
                 "button). Don't repeat them: say in a sentence what matters (why it failed, if it did), or nothing more.\n")
SHOWN_CHECKS = ("SHOWN: the owner sees every check as a checklist, the problems unfolded with what to do. Don't list "
                "them: say in a sentence or two whether all is well and what needs doing, or nothing more.\n")
