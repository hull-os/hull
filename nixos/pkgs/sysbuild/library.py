"""Apps follow the shared library only when they're changed (owner, 2026-12-13; docs/system-service.md → Apps and the
library).

sysbuild remembers each app repo's main at its last successful build (STATE). Before a build, an app whose main moved
since is "changed"; for those only, if their @chris/ui / @chris/tokens pin is behind the library's latest *pushed*
commit, they're pinned first (as the owner, with the `sysbuild bump … --pin-only --no-push --json` command). Apps nobody
touched stay on what they have. If the build then fails, the pins are reverted (never pushed) and the build tried
again without them; that library commit is remembered as blocked for the app until the library moves on.
"""

from __future__ import annotations

import json
import os
import subprocess

STATE = "/var/lib/sysbuild/apps.json"
APPS = {"calendar": "src/personal-calendar", "harness": "GitHub/application-harness", "settings": "src/settings",
        "browse": "src/browse", "assistant": "src/assistant"}
LIBS = {"ui": ("src/ui", 7), "tokens": ("src/design-system", 40)}


def load() -> dict:
    try:
        with open(STATE) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    return {"built": d.get("built", {}), "blocked": d.get("blocked", {})}


def save(state: dict):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, STATE)


def changed(state: dict, heads: dict[str, str | None]) -> list[str]:
    """Apps whose main moved since their last successful build. With no record yet (the first run) nothing counts as
    changed: the record starts from now."""
    if not state["built"]:
        return []
    return [a for a, h in heads.items() if h and state["built"].get(a) != h]


class Owner:
    """Runs git and the sysbuild command as the owner (never as root in their repos)."""

    def __init__(self, user: str, home: str, env: dict):
        self.user, self.home, self.env = user, home, env

    def run(self, *cmd: str, cwd: str | None = None, timeout=900) -> subprocess.CompletedProcess:
        return subprocess.run(["runuser", "-u", self.user, "--", *cmd], cwd=cwd, capture_output=True, text=True,
                              env=self.env, timeout=timeout)

    def head(self, app: str) -> str | None:
        r = self.run("git", "-C", f"{self.home}/{APPS[app]}", "rev-parse", "main")
        return r.stdout.strip() if r.returncode == 0 else None

    def pins(self) -> dict[str, dict[str, str]]:
        """Each app's library pins on its main (what its build used): {app: {ui: sha, tokens: sha}}."""
        out = {}
        for app, rel in APPS.items():
            r = self.run("git", "-C", f"{self.home}/{rel}", "show", "main:package.json")
            if r.returncode != 0:
                continue
            p = {}
            for lib, repo in (("ui", "ui"), ("tokens", "design-system")):
                m = __import__("re").search(rf"Kysetopher/{repo}/archive/([0-9a-f]+)", r.stdout)
                if m:
                    p[lib] = m.group(1)
            out[app] = p
        return out

    def heads(self) -> dict[str, str | None]:
        return {a: self.head(a) for a in APPS if os.path.isdir(f"{self.home}/{APPS[a]}")}

    def latest(self, lib: str) -> str | None:
        d, n = LIBS[lib]
        try:  # short: offline or on a bad link, use the last library commit seen rather than hold up the build
            self.run("git", "-C", f"{self.home}/{d}", "fetch", "-q", "origin", timeout=10)
        except subprocess.TimeoutExpired:
            pass
        r = self.run("git", "-C", f"{self.home}/{d}", "rev-parse", f"--short={n}", "origin/main")
        return r.stdout.strip() if r.returncode == 0 else None

    def pin(self, lib: str, apps: list[str], sha: str | None = None) -> tuple[list[dict], str | None]:
        """Pin these apps to a library commit (default: the latest pushed one); commits, not pushed.
        Returns (moved, problem)."""
        r = self.run(f"{self.home}/system/bin/sysbuild", "bump", lib, "--only", ",".join(apps), "--pin-only",
                     "--no-push", "--json", *(["--sha", sha] if sha else []))
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])["moved"], None
        except (ValueError, IndexError, KeyError):
            return [], (r.stderr or r.stdout).strip()[-300:] or f"exit {r.returncode}"

    def revert(self, pin: dict) -> str | None:
        r = self.run("git", "-C", pin["repo"], "revert", "--no-edit", pin["commit"])
        if r.returncode == 0:
            return None
        # a conflict (a later pin touched the same lines): never leave the repo mid-revert
        self.run("git", "-C", pin["repo"], "revert", "--abort")
        return "couldn't undo the pin (" + (r.stderr or r.stdout).strip()[-150:] + "); left as is"

    def push(self, repo: str) -> bool:
        return self.run("git", "-C", repo, "push", "-q", timeout=180).returncode == 0


def follow(owner: Owner, state: dict, apps: list[str]) -> tuple[list[dict], list[str]]:
    """Pin the changed apps to the latest pushed libraries, skipping a library commit blocked for an app.
    Returns (pins [{app, repo, commit, from, lib, sha}], problems)."""
    pins, problems = [], []
    for lib in LIBS:
        sha = owner.latest(lib)
        if not sha:
            continue
        todo = [a for a in apps if state["blocked"].get(a, {}).get(lib) != sha]
        if not todo:
            continue
        moved, problem = owner.pin(lib, todo)
        if problem:
            problems.append(f"pinning {lib}: {problem}")
        pins += [{**m, "lib": lib, "sha": sha} for m in moved]
    return pins, problems


def block(state: dict, pins: list[dict]):
    for p in pins:
        state["blocked"].setdefault(p["app"], {})[p["lib"]] = p["sha"]


def bump(owner: Owner, lib: str, apps: list[str] | None, sha: str | None) -> tuple[list[dict], list[str]]:
    """A requested bump (sysbuild bump): pin these apps (default: every app using the library) to `sha` (default: the
    latest pushed). Same pins as follow(): pushed after a good build, reverted if it fails."""
    target = sha or owner.latest(lib)
    moved, problem = owner.pin(lib, apps or list(APPS), sha)
    return [{**m, "lib": lib, "sha": target or ""} for m in moved], [f"pinning {lib}: {problem}"] if problem else []
