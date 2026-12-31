"""The `Planner:` lines of new commits must name real planner tasks (docs/system-service.md → Versions).

A commit's `Planner: <id>` lines tie it to its tasks; a typo or an invented id silently breaks that link (it happened
on 2026-12-13). Before a build, every commit since the last build, in ~/system and each app repo, is read; an id that
matches no task refuses the build, naming the repo, the commit and the id. A git note with its own `Planner:` lines
replaces the message's (that is how a pushed commit is corrected without rewriting it)."""

import json
import re
import subprocess

PLANNER_LINE = re.compile(r"^Planner:\s*([0-9a-f][0-9a-f-]{3,35})\s*$", re.M | re.I)
SEP_FIELD, SEP_COMMIT = "\x1f", "\x1e"


def ids_in(text: str) -> list[str]:
    return [m.lower() for m in PLANNER_LINE.findall(text or "")]


def commit_ids(body: str, note: str) -> list[str]:
    """The task ids a commit names: its note's, when the note has any (a correction), else its message's."""
    return ids_in(note) or ids_in(body)


def parse_log(out: str) -> list[tuple[str, list[str]]]:
    """`git log --format=%H%x1f%B%x1f%N%x1e` → [(sha, ids)]."""
    commits = []
    for rec in out.split(SEP_COMMIT):
        rec = rec.strip("\n")
        if not rec:
            continue
        sha, body, note = (rec.split(SEP_FIELD) + ["", ""])[:3]
        commits.append((sha.strip(), commit_ids(body, note)))
    return commits


def unknown(commits: list[tuple[str, list[str]]], task_ids: set[str]) -> list[tuple[str, str]]:
    """Ids that are neither a task's full id nor a prefix of one (4+ characters, as the planner accepts)."""
    return [(sha, i) for sha, ids in commits for i in ids if not any(t.startswith(i) for t in task_ids)]


def check(run, ranges: dict[str, tuple[str, str | None, str | None]], task_ids: set[str] | None) -> list[str]:
    """ranges: {name: (repo path, last built commit, head)}. `run(*cmd)` runs as the owner. Returns problems (empty: fine).
    Without a task list (planner unreachable) nothing is refused: the check must never block a build on its own."""
    if not task_ids:
        return []
    problems = []
    for name, (repo, base, head) in ranges.items():
        if not base or not head or base == head:
            continue
        r = run("git", "-C", repo, "log", f"--format=%H{SEP_FIELD}%B{SEP_FIELD}%N{SEP_COMMIT}", f"{base}..{head}")
        if r.returncode != 0:  # the old commit is gone (history rewritten): nothing to compare against
            continue
        out = r.stdout if isinstance(r.stdout, str) else r.stdout.decode()
        for sha, bad in unknown(parse_log(out), task_ids):
            problems.append(f"{name} {sha[:7]}: 'Planner: {bad}' matches no planner task")
    return problems


def task_ids(run, planner: str) -> set[str] | None:
    try:
        r = run(planner, "ls", "--all", "--json")
        out = r.stdout if isinstance(r.stdout, str) else r.stdout.decode()
        return {t["id"].lower() for t in json.loads(out)} if r.returncode == 0 else None
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        return None
