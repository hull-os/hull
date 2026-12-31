"""Spend records: what a piece of work cost, one JSON line each in ~/.local/state/usage/spend.jsonl (the usage ledger,
docs/orchestration.md). The agent writes one per turn and one per code job; Claude Code sessions write theirs through
`usage hook`; `usage spent` reads them all.

A record: {"at", "kind" (chat | code | claude), "surface" (as `usage now` names it), "model", "in", "out",
"requests", "seconds", "task" (planner id or prefix, or null), "ref" (conversation / job / session id),
"outcome" (done | failed | cancelled | waiting | handed on)}. Lines are only appended, each in one write.
"""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

SPEND = Path(os.environ.get("USAGE_SPEND") or
             Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "usage" / "spend.jsonl")


def spend(kind, surface, model, tokens_in, tokens_out, requests=1, seconds=None, task=None, ref=None,
          outcome="done", path=None, **extra):
    """Append one spend record; never raises (a cost that couldn't be written mustn't break the work)."""
    rec = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, "surface": surface,
           "model": model, "in": int(tokens_in or 0), "out": int(tokens_out or 0), "requests": int(requests or 0),
           "seconds": round(seconds, 1) if seconds is not None else None, "task": task, "ref": ref,
           "outcome": outcome, **extra}
    try:
        p = Path(path or SPEND)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass
    return rec


class Meter:
    """Tokens and requests of one run, per surface (a turn can fall through from one model to the next)."""

    def __init__(self):
        self.start, self.by = time.time(), {}

    def add(self, surface, model, tokens_in, tokens_out, requests=1):
        s = self.by.setdefault(surface, {"model": model, "in": 0, "out": 0, "requests": 0})
        s["in"] += int(tokens_in or 0)
        s["out"] += int(tokens_out or 0)
        s["requests"] += requests

    def write(self, kind, task=None, ref=None, outcome="done", path=None):
        took = time.time() - self.start
        return [spend(kind, name, s["model"], s["in"], s["out"], s["requests"], took, task, ref, outcome, path)
                for name, s in self.by.items() if s["requests"]]


def link(ref, task=None, outcome=None, path=None, reason=None):
    """Later news about an earlier run (ref): the planner task it turned out to be for, or how it ended (a code job
    accepted, discarded, handed to Claude). `usage spent` applies the latest link to the run's records."""
    rec = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": "link", "ref": ref,
           **({"task": task} if task else {}), **({"outcome": outcome} if outcome else {}),
           **({"reason": reason} if reason else {})}
    try:
        p = Path(path or SPEND)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass
    return rec
