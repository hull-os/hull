"""The builder: what a `build` job runs inside sysbuildd (docs/system-service.md → A build job).

  checking   note the running generation; export ~/system's committed HEAD (only nixos/) to a clean folder
  building   nix-build '<nixpkgs/nixos>' -A system from that export; progress from Nix's own counts
  fixing hashes  a fixed-output hash mismatch in nixos/pkgs/<pkg>/default.nix: write the new hash, commit that one
             file as the owner, export again, build again (once per package)
  switching  set the system profile, switch-to-configuration switch (skipped when nothing changed)
  verifying  system-check (as the owner, in their session) + the owner's failed user services, compared with the same
             checks before the build: anything newly failing → back to the previous generation (the bad one is deleted
             so it leaves the boot menu), and the job says which check failed

Builds only what is committed: the working tree of ~/system is never built and never touched (except the one-file hash
commit). App sources come from their repos' committed main already (their packages use fetchGit). Everything done in
the owner's repos (git) runs as the owner, never as root.   restarting what changed (restart.py), before verifying, so the checks also see the bar and plugins come back.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import tarfile

import library
import trailers
import restart
import seed
import updates

OWNER = os.environ.get("SYSBUILD_OWNER") or pwd.getpwuid(1000).pw_name   # the unit sets it from hull.owner
OWNER_HOME = f"/home/{OWNER}"
REPO = f"{OWNER_HOME}/system"
STATE = "/var/lib/sysbuild"
PROFILE = "/nix/var/nix/profiles/system"
NIX_PATH = "nixpkgs=/nix/var/nix/profiles/per-user/root/channels/nixos"
MAX_HASH_FIXES = 4
# How this machine's system is built. "channel" (the owner's desktop): nix-build '<nixpkgs/nixos>' with the root
# channel as nixpkgs, upgrades move the channel. "flake" (the release image): `nix build` of the host the flake names
# (SYSBUILD_HOST), nixpkgs from flake.lock; no channel exists there. Same queue, checks, switch and rollback for both.
ENGINE = os.environ.get("SYSBUILD_ENGINE", "channel")
FLAKE_HOST = os.environ.get("SYSBUILD_HOST", "vm")


def owner_workflow() -> bool:
    """True where this is the owner's development machine (the channel engine): commits must name planner tasks, the
    apps follow the UI library, npm/cargo caches are seeded, a stale dependency hash is fixed by a commit. None of that
    exists on the release image (no apps in ~/src, no planner history, hashes are upstream's): the flake engine skips it."""
    return ENGINE == "channel"

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
HASH = r"sha256-[A-Za-z0-9+/]{43}="
MISMATCH = re.compile(r"hash mismatch in fixed-output derivation '([^']+)':\s*specified:\s*(" + HASH + r")\s*got:\s*(" + HASH + r")")

# Nix's --log-format internal-json: activity types and result types (src/libutil/logging.hh)
ACT_COPY_PATHS, ACT_BUILDS = 103, 104
RES_PROGRESS = 105
RES_BUILD_LOG_LINE = 101
# a dependency hash that didn't change while the lockfile did: Nix reuses the old fetch, npm notices afterwards
STALE_DEPS = re.compile(r"npmDepsHash is out of date|ERR_PNPM_(?:LOCKFILE|OUTDATED_LOCKFILE|NO_OFFLINE_TARBALL)")
FAILED_DRV = re.compile(r"Cannot build '/nix/store/[a-z0-9]{32}-([^']+?)\.drv'\.\s*Reason: builder failed")
DUMMY_HASH = "sha256-" + "A" * 43 + "="
# downloads that failed on a flaky network (docs/apps.md → Incomplete downloads): build again after a minute, twice
NETWORK_TROUBLE = re.compile(r"INCOMPLETE PNPM FETCH|FetchError|EAI_AGAIN|ECONNRESET|ETIMEDOUT|Could not resolve host|"
                             r"seconds of silence|killed by signal|signal 15|Connection reset|timed out|"
                             r"cannot download .* from any mirror|Could not connect to server|Failed to connect|"
                             r"unable to download|Couldn't resolve host")
# a build step that says nothing this long is a dead download (prefetch-npm-deps has no timeout): Nix stops it
MAX_SILENT = 900
NETWORK_RETRIES = 2


class Progress:
    """Follows Nix's internal-json log: builds done/expected and paths fetched, plus error messages."""

    def __init__(self):
        self.acts: dict[int, int] = {}  # activity id -> type
        self.counts = {ACT_BUILDS: [0, 0], ACT_COPY_PATHS: [0, 0]}  # type -> [done, expected]
        self.errors: list[str] = []
        self.tail: list[str] = []
        self.log: list[str] = []  # builders' own output (last lines), where npm/pnpm say what went wrong

    def feed(self, line: str) -> bool:
        """One stderr line. Returns True when the counts changed."""
        if not line.startswith("@nix "):
            text = ANSI.sub("", line).rstrip()
            if text:
                self.tail = (self.tail + [text])[-40:]
            return False
        try:
            ev = json.loads(line[5:])
        except ValueError:
            return False
        action = ev.get("action")
        if action == "start":
            self.acts[ev.get("id")] = ev.get("type")
        elif action == "result" and ev.get("type") == RES_PROGRESS:
            kind = self.acts.get(ev.get("id"))
            if kind in self.counts:
                f = ev.get("fields") or [0, 0]
                self.counts[kind] = [int(f[0]), int(f[1])]
                return True
        elif action == "result" and ev.get("type") == RES_BUILD_LOG_LINE:
            text = ANSI.sub("", str((ev.get("fields") or [""])[0]))
            self.log = (self.log + [text])[-400:]
        elif action == "msg":
            text = ANSI.sub("", ev.get("msg", ""))
            if ev.get("level", 9) <= 0:
                self.errors.append(text)
            self.tail = (self.tail + text.splitlines())[-40:]
        return False

    def detail(self) -> str:
        b, c = self.counts[ACT_BUILDS], self.counts[ACT_COPY_PATHS]
        parts = []
        if b[1]:
            parts.append(f"{b[0]}/{b[1]} built")
        if c[1]:
            parts.append(f"{c[0]}/{c[1]} fetched")
        return ", ".join(parts) or "evaluating"

    def fraction(self) -> float | None:
        b, c = self.counts[ACT_BUILDS], self.counts[ACT_COPY_PATHS]
        total = b[1] + c[1]
        return round((b[0] + c[0]) / total, 3) if total else None

    def error_text(self) -> str:
        return "\n".join(self.errors) if self.errors else "\n".join(self.tail[-15:])


def find_mismatch(text: str) -> tuple[str, str, str] | None:
    """(derivation, specified, got) from a Nix error, or None."""
    m = MISMATCH.search(ANSI.sub("", text))
    return (m.group(1), m.group(2), m.group(3)) if m else None


def stale_deps_package(progress: "Progress", repo: str) -> str | None:
    """The nixos/pkgs/<pkg>/default.nix whose dependency hash is stale (npm/pnpm said so), or None."""
    if not STALE_DEPS.search("\n".join(progress.log)):
        return None
    for m in FAILED_DRV.finditer(progress.error_text() + "\n" + "\n".join(progress.tail)):
        name = re.sub(r"-\d.*$", "", m.group(1))  # personal-calendar-0.1.0 → personal-calendar
        path = os.path.join(repo, "nixos", "pkgs", name, "default.nix")
        if os.path.isfile(path):
            return path
    return None


def deps_hash(path: str) -> str | None:
    """The (first) dependency hash in a package file, as ui-bump set it."""
    with open(path, encoding="utf-8") as f:
        m = re.search(r'hash = "(' + HASH + r')";', f.read())
    return m.group(1) if m else None


def file_with_hash(repo: str, specified: str) -> str | None:
    """The one nixos/pkgs/*/default.nix in the repo that contains `specified` (None if none or several)."""
    pkgs = os.path.join(repo, "nixos", "pkgs")
    found = []
    for name in sorted(os.listdir(pkgs)):
        p = os.path.join(pkgs, name, "default.nix")
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                if specified in f.read():
                    found.append(p)
    return found[0] if len(found) == 1 else None


def owner_env() -> dict:
    return {"HOME": OWNER_HOME, "USER": OWNER, "LOGNAME": OWNER, "PATH": os.environ.get("PATH", "")}


def as_owner(*cmd: str, input: bytes | None = None, check=True, timeout=120) -> subprocess.CompletedProcess:
    return subprocess.run(["runuser", "-u", OWNER, "--", *cmd], input=input, capture_output=True, env=owner_env(),
                          timeout=timeout, check=check)


def owner_git(*args: str):
    """git in ~/system as the owner, in updates.py's shape: (returncode, stdout + stderr)."""
    p = as_owner("git", "-C", REPO, *args, check=False, timeout=300)
    return p.returncode, p.stdout.decode(errors="replace") + p.stderr.decode(errors="replace")


def export(sha: str, dest: str):
    """Write the committed nixos/ folder of ~/system at `sha` to dest (git runs as the owner; root only unpacks), and
    the never-read list (agentd's build tests every pattern of it)."""
    data = as_owner("git", "-C", REPO, "archive", "--format=tar", sha, "nixos", "home/claude/never-read.toml",
                    "flake.nix", "flake.lock").stdout
    if os.path.exists(dest):
        shutil.rmtree(dest)
    os.makedirs(dest)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")


def generation() -> int | None:
    m = re.search(r"system-(\d+)-link", os.readlink(PROFILE)) if os.path.islink(PROFILE) else None
    return int(m.group(1)) if m else None


def fix_hash(path: str, specified: str, got: str) -> str:
    """Put `got` in place of `specified` in the owner's file and commit just that file. Returns the short commit."""
    rel = os.path.relpath(path, REPO)
    if as_owner("git", "-C", REPO, "diff", "--quiet", "--", rel, check=False).returncode != 0 or \
            as_owner("git", "-C", REPO, "diff", "--cached", "--quiet", "--", rel, check=False).returncode != 0:
        raise RuntimeError(f"{rel} has uncommitted changes; not touching it (fix the hash by hand: {got})")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if text.count(specified) != 1:
        raise RuntimeError(f"{rel}: the old hash isn't there exactly once")
    as_owner("tee", path, input=text.replace(specified, got).encode())
    pkg = os.path.basename(os.path.dirname(path))
    as_owner("git", "-C", REPO, "commit", "-q", "-m", f"pkgs/{pkg}: dependency hash (fixed by sysbuild)", "--", rel)
    return as_owner("git", "-C", REPO, "rev-parse", "--short", "HEAD").stdout.decode().strip()


# ---- checks (docs/system-service.md → A build job)

# system-check lines that a build can change without anything being wrong (a hash-fix commit isn't pushed yet, …)
IGNORED_CHECKS = ("~/system committed", "pushed to GitHub")
CHECK_LINE = re.compile(r"^\s*([✓✗!])\s+(.*\S)\s*$")


def session_env() -> dict:
    """The owner's desktop session, as far as checks need it (systemctl --user, hyprctl, the bar's pid file)."""
    uid = pwd.getpwnam(OWNER).pw_uid
    run = f"/run/user/{uid}"
    env = {**owner_env(), "XDG_RUNTIME_DIR": run, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={run}/bus",
           "PATH": ":".join([f"{OWNER_HOME}/.local/bin", f"/etc/profiles/per-user/{OWNER}/bin", "/run/wrappers/bin",
                             "/run/current-system/sw/bin"])}
    hypr = os.path.join(run, "hypr")
    try:  # the newest Hyprland instance that answers (an exited nested one leaves its socket file behind)
        inst = sorted((os.path.join(hypr, d) for d in os.listdir(hypr)
                       if answers(os.path.join(hypr, d, ".socket.sock"))), key=os.path.getmtime)
        if inst:
            env["HYPRLAND_INSTANCE_SIGNATURE"] = os.path.basename(inst[-1])
    except OSError:
        pass
    return env


def answers(sock_path: str) -> bool:
    """A Unix socket someone is listening on (a stale socket file refuses the connection).
    2026-12-22: a nested Hyprland that had exited was picked; the bar, menus and mako were restarted into it and died."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1)
    try:
        s.connect(sock_path)
        return True
    except OSError:
        return False
    finally:
        s.close()


def parse_checks(text: str) -> set[str]:
    """The failing (✗) checks in system-check's output, minus the ones a build may change harmlessly."""
    failing = set()
    for line in ANSI.sub("", text).splitlines():
        m = CHECK_LINE.match(line)
        if m and m.group(1) == "✗" and not m.group(2).startswith(IGNORED_CHECKS):
            failing.add(m.group(2))
    return failing


def run_checks() -> set[str]:
    """What's failing now: system-check's ✗ lines + the owner's failed user services."""
    env = session_env()
    failing = set()
    try:
        out = subprocess.run(["runuser", "-u", OWNER, "--", f"{REPO}/bin/system-check"], capture_output=True,
                             env=env, timeout=120).stdout.decode(errors="replace")
        failing |= parse_checks(out)
    except subprocess.TimeoutExpired:
        failing.add("system-check didn't finish in 2 minutes")
    try:
        out = subprocess.run(["runuser", "-u", OWNER, "--", "systemctl", "--user", "--failed", "--no-legend", "--plain"],
                             capture_output=True, env=env, timeout=30).stdout.decode(errors="replace")
        for line in out.splitlines():
            if line.split():
                failing.add(f"user service failed: {line.split()[0]}")
    except subprocess.TimeoutExpired:
        pass
    return failing


async def verify(before: set[str]) -> set[str]:
    """Newly failing checks after a switch, given time to settle (services start, the bar restarts)."""
    new: set[str] = set()
    for wait in (5, 10, 15):  # checks at ~5 s, 15 s, 30 s; stop as soon as nothing new fails
        await asyncio.sleep(wait)
        new = (await asyncio.to_thread(run_checks)) - before
        if not new:
            return new
    return new


def switch_problem(rc: int, out: str) -> str:
    """One line for a failed switch: the units it names, else its last line."""
    m = re.search(r"the following units failed: ([^\n]+)", out)
    if m:
        return f"the switch failed to start: {m.group(1).strip()}"
    last = [l.strip() for l in out.splitlines() if l.strip()]
    return f"switch-to-configuration exited {rc}" + (f": {last[-1][:300]}" if last else "")


async def switch_to(path: str) -> tuple[int, str]:
    p = await asyncio.create_subprocess_exec(f"{path}/bin/switch-to-configuration", "switch",
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await p.communicate()
    return p.returncode, ANSI.sub("", out.decode(errors="replace"))


async def roll_back(gen_before: int, bad_gen: int | None) -> str:
    """Back to gen_before; delete the bad generation so it leaves the boot menu. Returns a problem, or ''."""
    for cmd in (["nix-env", "-p", PROFILE, "--switch-generation", str(gen_before)],
                *([["nix-env", "-p", PROFILE, "--delete-generations", str(bad_gen)]] if bad_gen and bad_gen != gen_before else [])):
        p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await p.communicate()
        if p.returncode != 0:
            return f"{' '.join(cmd[:3])}: {out.decode(errors='replace')[-300:]}"
    rc, out = await switch_to(f"/nix/var/nix/profiles/system-{gen_before}-link")
    return "" if rc == 0 else f"switching back failed: {out[-500:]}"


def downloads() -> int:
    """The owner's parallel-downloads setting (Settings → System; sysbuild settings), read at each build."""
    try:
        with open(os.path.join(STATE, "jobs.json")) as f:
            n = json.load(f).get("settings", {}).get("downloads", 8)
        return n if isinstance(n, int) and 1 <= n <= 32 else 8
    except (OSError, ValueError):
        return 8


def build_argv(src: str, out_link: str, engine: str = ENGINE, host: str = FLAKE_HOST) -> list[str]:
    """The Nix command that builds the exported ~/system at `src` into `out_link`, for the engine in use."""
    common = ["--out-link", out_link, "--log-format", "internal-json", "-v", "--option", "max-silent-time", str(MAX_SILENT),
              # parallel downloads (the owner's setting): Nix's own connections and substitution jobs
              "--option", "http-connections", str(downloads()), "--option", "max-substitution-jobs", str(downloads())]
    if engine == "flake":
        # --impure: the packages still read the owner's checkouts with fetchGit until the companion repos are pinned
        # public inputs (docs/iso.md → Build); the export is a plain folder, so a path: flake
        return ["nix", "build", "--impure", f"path:{src}#nixosConfigurations.{host}.config.system.build.toplevel",
                "--no-write-lock-file", *common]
    return ["nix-build", "<nixpkgs/nixos>", "-A", "system", "-I", f"nixos-config={src}/nixos/configuration.nix", *common]


async def nix_build(src: str, out_link: str, progress: Progress, report, nix_path: str = NIX_PATH) -> int:
    proc = await asyncio.create_subprocess_exec(
        *build_argv(src, out_link),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        # SUDO_UID: libgit2 (fetchGit of the app repos) only opens repos owned by the caller, or by SUDO_UID when
        # root; this is exactly how `sudo nixos-rebuild` built them before (the owner's repos, nobody else's).
        env={**os.environ, "NIX_PATH": nix_path, "SUDO_UID": str(pwd.getpwnam(OWNER).pw_uid)})
    last = None
    async for raw in proc.stderr:
        if progress.feed(raw.decode(errors="replace")):
            d = progress.detail()
            if d != last:
                last = d
                report("building", d, progress.fraction())
    return await proc.wait()


def seed_caches() -> dict:
    """Before a build: put the apps' npm packages and crates that npm's / cargo's caches already have into the store
    (seed.py), so the build downloads only what neither has. Cheap when nothing is missing."""
    npm, cargo = [], []
    for rel in library.APPS.values():
        repo = os.path.join(OWNER_HOME, rel)
        for root, dirs, files in os.walk(repo):
            dirs[:] = [d for d in dirs if d not in ("node_modules", "target", ".git", "dist", ".next")]
            if "package-lock.json" in files:
                npm.append(os.path.join(root, "package-lock.json"))
            if "Cargo.lock" in files:
                cargo.append(os.path.join(root, "Cargo.lock"))
            if root.count(os.sep) - repo.count(os.sep) >= 3:
                dirs[:] = []
    return seed.seed(npm, f"{OWNER_HOME}/.npm/_cacache", cargo, f"{OWNER_HOME}/.cargo/registry/cache")


async def build_committed(report, head: str, out_link: str | None = None, nix_path: str = NIX_PATH) -> dict:
    """Build ~/system's committed HEAD (from a clean export), fixing stale dependency hashes by committing the right
    ones (as the owner) and building again. Returns {ok, head, out_link, fixes, error}. Switches nothing."""
    src = os.path.join(STATE, "src")
    out_link = out_link or os.path.join(STATE, "result")
    fixes: list[str] = []
    fixed_paths: set[str] = set()
    dummies: dict[str, str] = {}  # repo file → its real (stale) hash, replaced by DUMMY_HASH in the export only
    retries = 0
    while True:
        export(head, src)
        for path, real in dummies.items():  # make Nix fetch again (and say the right hash) for a stale one
            copy = os.path.join(src, os.path.relpath(path, REPO))
            with open(copy, encoding="utf-8") as f:
                text = f.read()
            with open(copy, "w", encoding="utf-8") as f:
                f.write(text.replace(real, DUMMY_HASH))
        progress = Progress()
        report("building", "evaluating", None)
        rc = await nix_build(src, out_link, progress, report, nix_path)
        if rc == 0:
            break
        mm = find_mismatch(progress.error_text() + "\n" + "\n".join(progress.tail))
        if mm and mm[1] == DUMMY_HASH:  # the refetch of a stale hash: fix the real one in the repo
            path = next((p for p in dummies if p not in fixed_paths), None)
            mm = (mm[0], dummies.pop(path), mm[2]) if path else None
        else:
            path = file_with_hash(REPO, mm[1]) if mm else None
        if not mm and retries < NETWORK_RETRIES and NETWORK_TROUBLE.search(
                "\n".join(progress.log + progress.tail) + progress.error_text()):
            retries += 1
            report("building", f"downloads failed; trying again in a minute ({retries}/{NETWORK_RETRIES})")
            await asyncio.sleep(60)
            continue
        if not owner_workflow():  # a stale hash on the image is upstream's to fix, not a commit in the user's repo
            seen = "\n".join(progress.log + progress.tail) + progress.error_text()
            return {"ok": False, "head": head, "fixes": fixes, "network": bool(NETWORK_TROUBLE.search(seen)),
                    "error": "build failed, nothing changed: " + progress.error_text()[-1500:]}
        if not mm:
            stale = stale_deps_package(progress, REPO)
            real = deps_hash(stale) if stale else None
            if stale and real and stale not in dummies and stale not in fixed_paths:
                report("fixing hashes", os.path.basename(os.path.dirname(stale)))
                dummies[stale] = real
                continue
        if not mm or not path or path in fixed_paths or len(fixes) >= MAX_HASH_FIXES:
            seen = "\n".join(progress.log + progress.tail) + progress.error_text()
            return {"ok": False, "head": head, "fixes": fixes, "network": bool(NETWORK_TROUBLE.search(seen)),
                    "error": "build failed, nothing changed: " + progress.error_text()[-1500:]}
        report("fixing hashes", os.path.basename(os.path.dirname(path)))
        try:
            commit = await asyncio.to_thread(fix_hash, path, mm[1], mm[2])
        except (RuntimeError, subprocess.CalledProcessError) as e:
            return {"ok": False, "head": head, "fixes": fixes, "error": f"build failed (hash fix): {e}"}
        fixes.append(f"{os.path.basename(os.path.dirname(path))} ({commit})")
        fixed_paths.add(path)
        head = as_owner("git", "-C", REPO, "rev-parse", "HEAD").stdout.decode().strip()

    return {"ok": True, "head": head, "out_link": out_link, "fixes": fixes, "error": None}


TRAILERS = f"{STATE}/trailers.json"  # the last commit checked in each repo


def check_planner_lines(owner) -> str | None:
    """Every commit since the last check, in ~/system, the apps and the libraries, must name real tasks in its
    `Planner:` lines (trailers.py). Returns the refusal, or None (then the checked heads are remembered)."""
    repos = {"system": REPO, **{a: f"{OWNER_HOME}/{p}" for a, p in library.APPS.items()},
             "ui": f"{OWNER_HOME}/src/ui", "design-system": f"{OWNER_HOME}/src/design-system"}
    heads = {}
    for name, repo in repos.items():
        if os.path.isdir(repo):
            r = owner.run("git", "-C", repo, "rev-parse", "HEAD", timeout=30)
            if r.returncode == 0:
                heads[name] = r.stdout.strip()
    try:
        with open(TRAILERS) as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = {}
    run = lambda *cmd: owner.run(*cmd, timeout=60)
    problems = trailers.check(run, {n: (repos[n], last.get(n), h) for n, h in heads.items()},
                              trailers.task_ids(run, f"{OWNER_HOME}/.local/bin/planner"))
    if problems:
        return ("refused: commits name tasks that don't exist (" + "; ".join(problems[:6]) +
                "). Correct each with a git note, e.g. git -C <repo> notes add -m 'Planner: <real id>' <commit> "
                "&& git push origin refs/notes/commits, then build again")
    tmp = TRAILERS + ".tmp"
    with open(tmp, "w") as f:
        json.dump({**last, **heads}, f)
    os.replace(tmp, TRAILERS)
    return None


async def run_build(job: dict, report, nix_path: str = NIX_PATH, after_success=None) -> dict:
    """Build + switch + check (+ roll back). `nix_path` picks the nixpkgs (an upgrade passes the new release's);
    `after_success` runs once the new system passed its checks (an upgrade moves the channel there)."""
    report("checking", "noting the running system and what already fails")
    gen_before = generation()
    failing_before = await asyncio.to_thread(run_checks)
    current = os.path.realpath("/run/current-system")
    head = as_owner("git", "-C", REPO, "rev-parse", "HEAD").stdout.decode().strip()

    owner = library.Owner(OWNER, OWNER_HOME, {**owner_env(), "NIX_PATH": NIX_PATH})
    if owner_workflow():
        report("checking", "the Planner: lines of new commits")
        refused = await asyncio.to_thread(check_planner_lines, owner)
        if refused:
            return {"ok": False, "commit": head, "generation_before": gen_before, "result": refused}

    # apps that changed since their last build follow the library first (library.py)
    lib_state = library.load() if owner_workflow() else {"built": {}}
    heads = await asyncio.to_thread(owner.heads) if owner_workflow() else {}
    if owner_workflow() and not lib_state["built"]:
        lib_state["built"] = heads  # the first run: the record starts from now
        library.save(lib_state)
    changed_apps = library.changed(lib_state, heads) if owner_workflow() else []
    pins, lib_problems, lib_note = [], [], ""
    if job["kind"] == "bump" and not owner_workflow():
        return {"ok": False, "commit": head, "generation_before": gen_before,
                "result": "bump: the app library pins are this machine's development workflow; there are none here"}
    if job["kind"] == "bump":  # sysbuild bump: pin what was asked, then the same build as always
        for r in job.get("requests", []):
            lib = "ui" if r.get("target") == "ui" else "tokens"
            report("checking", f"pinning {', '.join(r.get('apps') or ['the apps'])} to @chris/{lib}")
            more, probs = await asyncio.to_thread(library.bump, owner, lib, r.get("apps"), r.get("sha"))
            pins += more
            lib_problems += probs
        if not pins and not lib_problems:
            lib_note = "; every app asked for was already on that library commit"
    elif changed_apps:
        report("checking", f"library for {', '.join(changed_apps)}")
        pins, lib_problems = await asyncio.to_thread(library.follow, owner, lib_state, changed_apps)

    report("checking", "packages already on disk")
    try:
        seeded = await asyncio.to_thread(seed_caches) if owner_workflow() else {}
    except Exception as e:  # seeding only saves downloads; never a reason to fail a build
        seeded = {"error": str(e)}
    b = await build_committed(report, head, nix_path=nix_path)
    if not b["ok"] and pins and not b.get("network"):
        # maybe the new library breaks a changed app: undo the pins (never pushed) and build what was there before
        report("checking", "the new library breaks the build; trying without it")
        for p in pins:
            if (err := await asyncio.to_thread(owner.revert, p)):
                lib_problems.append(f"reverting {p['app']}'s pin: {err}")
        library.block(lib_state, pins)
        library.save(lib_state)
        lib_note = (f"; kept {', '.join(sorted({p['app'] for p in pins}))} on the old library (the new one doesn't "
                    f"build: {' '.join(b['error'].split())[:200]})")
        pins = []
        b = await build_committed(report, head, nix_path=nix_path)
    head, fixes = b["head"], b["fixes"]
    if not b["ok"]:
        return {"ok": False, "commit": head, "hash_fixes": fixes, "generation_before": gen_before,
                "result": b["error"] + lib_note}
    out_link = b["out_link"]
    new = os.path.realpath(out_link)
    note = f"; hash fixed: {', '.join(fixes)}" if fixes else ""
    if new == current:
        if after_success:
            note += await after_success()
        if owner_workflow():
            lib_state["built"] = await asyncio.to_thread(owner.heads)
            library.save(lib_state)
        manifest = {"system": head, "apps": lib_state["built"],
                    "pins": await asyncio.to_thread(owner.pins) if owner_workflow() else {}}
        return {"ok": True, "commit": head, "manifest": manifest, "hash_fixes": fixes, "generation_before": gen_before,
                "generation_after": gen_before,
                "result": f"nothing changed (~/system {head[:7]}){note}{lib_note}"}
    report("switching", f"generation {(gen_before or 0) + 1}")
    p = await asyncio.create_subprocess_exec("nix-env", "-p", PROFILE, "--set", new,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await p.communicate()
    if p.returncode != 0:
        return {"ok": False, "commit": head, "generation_before": gen_before,
                "result": "switch failed (nix-env --set): " + out.decode(errors="replace")[-1000:]}
    gen_after = generation()
    rc, out = await switch_to(new)
    problems = [switch_problem(rc, out)] if rc != 0 else []
    rplan = restart.plan(current, new, live=True)
    done, restart_problems = [], []
    if not problems:
        report("restarting", restart.describe(rplan))
        try:
            done, restart_problems = await asyncio.to_thread(
                restart.apply_auto, rplan, current, new, session_env, OWNER, OWNER_HOME)
        except Exception as e:  # a restart bug must not skip the checks (and the rollback they may call for)
            restart_problems = [f"restart step crashed: {type(e).__name__}: {e}"]
        report("verifying", "checking the new system")
        problems = sorted(await verify(failing_before))
    if problems:
        report("rolling back", f"to generation {gen_before}")
        trouble = await roll_back(gen_before, gen_after)
        for pin in pins:  # the apps' pins go back too (never pushed); the next build of them tries again
            await asyncio.to_thread(owner.revert, pin)
        if not trouble:  # put back what was restarted onto the new code
            try:
                await asyncio.to_thread(restart.apply_auto, restart.plan(new, current), new, current, session_env,
                                        OWNER, OWNER_HOME)
            except Exception as e:
                problems.append(f"restarting back crashed: {e}")
        return {"ok": False, "rolled_back": not trouble, "commit": head, "hash_fixes": fixes,
                "generation_before": gen_before, "generation_after": generation(),
                "result": (f"rolled back to generation {gen_before}: " if not trouble else
                           f"ROLLBACK FAILED ({trouble}); after: ") + "; ".join(problems)[:1500]}
    still = sorted(failing_before)
    note += f"; already failing before: {'; '.join(still)}" if still else ""
    note += lib_note
    if seeded.get("added"):
        note += f"; {seeded['added']} package(s) taken from npm/cargo caches instead of downloading"
    if pins:
        pushed = [p["app"] for p in pins if await asyncio.to_thread(owner.push, p["repo"])]
        note += "; library followed: " + ", ".join(f"{p['app']} {p['lib']} {p['from']}→{p['sha'][:7]}" for p in pins)
        if len(pushed) < len({p["app"] for p in pins}):
            note += " (some pin commits not pushed)"
    if lib_problems:
        note += "; library: " + "; ".join(lib_problems)
    if owner_workflow():
        lib_state["built"] = await asyncio.to_thread(owner.heads)  # what this generation was built from
        library.save(lib_state)
    manifest = {"system": head, "apps": lib_state["built"],
                "pins": await asyncio.to_thread(owner.pins) if owner_workflow() else {}}
    try:
        pending = restart.running_apps(rplan)
    except Exception as e:
        pending, restart_problems = [], restart_problems + [f"finding open apps failed: {e}"]
    if done:
        note += f"; restarted: {', '.join(done)}"
    if restart_problems:
        note += f"; restart problems: {'; '.join(restart_problems)}"
    if pending:
        note += f"; waiting for your click: {', '.join(a['name'] for a in pending)}"
    if rplan["needs"]:
        note += f"; {rplan['needs']} to finish"
    note += await asyncio.to_thread(refresh_hyprland_src, current, new)
    if after_success:
        note += await after_success()
    return {"ok": True, "commit": head, "manifest": manifest, "restarts": {"done": done, "problems": restart_problems, "apps": pending,
                                                      "needs": rplan["needs"]}, "hash_fixes": fixes, "generation_before": gen_before, "generation_after": gen_after,
            "result": f"switched to generation {gen_after} (~/system {head[:7]}){note}"}


# ---- the Hyprland source the plugins are read against (~/src/hyprland-src)

HYPRLAND_SRC = os.path.join(OWNER_HOME, "src", "hyprland-src")


def hyprland_version(system: str) -> str | None:
    """Hyprland's version in a system (from its store path, e.g. hyprland-0.57.2)."""
    m = re.search(r"-hyprland-([\d.]+)/", os.path.realpath(os.path.join(system, "sw/bin/Hyprland")) + "/")
    return m.group(1) if m else None


def refresh_hyprland_src(old: str, new: str) -> str:
    """When a build changed Hyprland's version, move ~/src/hyprland-src (a git checkout at a release tag, for working
    on hyprtabs/hyprsnip) to the new version's tag, as the owner. Best effort; returns a note for the job's result."""
    a, b = hyprland_version(old), hyprland_version(new)
    if not b or a == b or not os.path.isdir(os.path.join(HYPRLAND_SRC, ".git")):
        return ""
    git = lambda *args, timeout=60: as_owner("git", "-C", HYPRLAND_SRC, *args, check=False)
    if git("status", "--porcelain", "--untracked-files=no").stdout.strip():
        return f"; Hyprland {a} → {b}: ~/src/hyprland-src has local changes, left at {a}"
    git("fetch", "-q", "--tags", "origin")
    r = git("checkout", "-q", f"v{b}")
    if r.returncode != 0:
        return f"; Hyprland {a} → {b}: couldn't move ~/src/hyprland-src to v{b} (offline?)"
    return f"; ~/src/hyprland-src moved to v{b} (Hyprland {a} → {b})"


# ---- upgrade and rollback (docs/system-service.md → Upgrades)

CHANNEL = "nixos"
OWNER_CACHE = os.path.join(OWNER_HOME, ".cache", "system-updates.json")
RELEASE_URL = re.compile(r"^https://releases\.nixos\.org/nixos/\d\d\.\d\d/nixos-[\d.]+[0-9a-f.]*$")


def release_for(revision: str) -> str | None:
    """The release directory URL (with nixexprs.tar.xz) for a nixpkgs revision: the one system-updates recorded (the
    upgrade the owner was shown), or the running system's own release."""
    try:
        with open(OWNER_CACHE) as f:
            ch = json.load(f).get("channel", {})
        if ch.get("latest_revision") == revision and ch.get("nixexprs"):
            url = ch["nixexprs"].removesuffix("/nixexprs.tar.xz")
            return url if RELEASE_URL.match(url) else None
    except (OSError, ValueError):
        pass
    return release_of_generation("/run/current-system") if revision_of("/run/current-system") == revision else None


def revision_of(system: str) -> str | None:
    try:
        with open(os.path.join(system, "nixos-version")) as f:
            return None if not f.read().strip() else subprocess.run(
                [os.path.join(system, "sw/bin/nixos-version"), "--revision"], capture_output=True, text=True).stdout.strip()
    except OSError:
        return None


def release_of_generation(system: str) -> str | None:
    """releases.nixos.org URL of the release a system was built from (its nixos-version, e.g. 26.11.937.dd3cfcafd316)."""
    try:
        with open(os.path.join(system, "nixos-version")) as f:
            v = f.read().strip()
    except OSError:
        return None
    m = re.match(r"^(\d\d\.\d\d)\.\d+\.[0-9a-f]+$", v)
    return f"https://releases.nixos.org/nixos/{m.group(1)}/nixos-{v}" if m else None


CHANNEL_TRIES = 12      # set_channel right after a switch: NetworkManager may just have restarted (no DNS yet)
CHANNEL_RETRY_S = 10    # → up to 2 minutes (2026-12-22: the move failed on DNS and the next build went back to the old release)


async def set_channel(url: str) -> str:
    """Point root's nixos channel at a release, so later builds use the same nixpkgs. Returns a note. Retries the
    download for a while: it runs just after a switch, which often restarts the network."""
    for cmd in (["nix-channel", "--add", url, CHANNEL], ["nix-channel", "--update", CHANNEL]):
        for attempt in range(CHANNEL_TRIES):
            p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.STDOUT)
            out, _ = await p.communicate()
            if p.returncode == 0:
                break
            if attempt + 1 < CHANNEL_TRIES:
                await asyncio.sleep(CHANNEL_RETRY_S)
        else:
            return f"; CHANNEL NOT MOVED ({' '.join(cmd[:2])}: {out.decode(errors='replace')[-200:]})"
    return f"; channel now {url.rsplit('/', 1)[-1]}"


async def run_upgrade(job: dict, report) -> dict:
    """Build exactly the release the owner was offered, switch, check, roll back on failure; on success move the
    channel to it (else the next ordinary build would build against the old release again)."""
    if ENGINE != "channel":
        return {"ok": False, "result": "upgrade: this system's nixpkgs comes from flake.lock, not a channel; moving it "
                                       "(a lock update, built and checked like any change) is not built yet"}
    revs = [r.get("sha") for r in job.get("requests", []) if r.get("sha")]
    if not revs:
        return {"ok": False, "result": "upgrade: no release given (sysbuild upgrade sends the one system-updates found)"}
    url = release_for(revs[-1])
    if not url:
        return {"ok": False, "result": f"upgrade: {revs[-1][:12]} isn't the release system-updates offered; run "
                                       "system-updates, then sysbuild upgrade again"}
    report("checking", f"upgrading to {url.rsplit('/', 1)[-1]}")
    return await run_build(job, report, nix_path=f"nixpkgs={url}/nixexprs.tar.xz",
                           after_success=lambda: set_channel(url))


async def run_update(job: dict, report) -> dict:
    """The release image's update (docs/iso.md → Updates): fetch the release repo, verify the channel's signed tag,
    merge it into ~/system's main, build, switch, check; on any failure the generation goes back AND main is put back
    where it was, so the repo always matches the running system. A conflict is aborted: nothing changes, and the
    result names the files for the agent to propose a resolution."""
    if ENGINE != "flake":
        return {"ok": False, "result": "update: this is the owner's desktop (channel engine); it has no release repo to follow"}
    gen_before = generation()
    git = lambda *a: owner_git(*a)
    try:
        req = job["requests"][0]   # channel and tag are fields of the request (the queue wraps it in the job)
        report("checking", "fetching the release repo")
        await asyncio.to_thread(updates.fetch, git)
        tag = await asyncio.to_thread(updates.resolve, git, req.get("channel", "stable"), req.get("tag"))
        report("checking", f"verifying {tag}")
        await asyncio.to_thread(updates.verify, git, tag, os.environ.get("SYSBUILD_SIGNERS", updates.SIGNERS))
        if await asyncio.to_thread(updates.state, git, tag) == "current":
            return {"ok": True, "generation_before": gen_before, "generation_after": gen_before,
                    "result": f"already on {tag.replace('hull-', 'hull ')}; nothing to update"}
        report("building", f"merging {tag}")
        m = await asyncio.to_thread(updates.merge, git, tag)
    except updates.UpdateError as e:
        return {"ok": False, "generation_before": gen_before, "result": f"update: {e}"}
    if m["status"] == "conflict":
        return {"ok": False, "generation_before": gen_before, "conflicts": m["files"],
                "result": f"update to {tag}: it conflicts with your changes in {', '.join(m['files'])}. Nothing was changed. "
                          "The agent can read both sides and propose a resolution for you to approve."}
    b = await run_build({**job, "kind": "build"}, report)
    if not b.get("ok"):
        try:
            await asyncio.to_thread(updates.undo, git, m["before"])
            b["result"] = f"update to {tag} failed; ~/system is back at {m['before'][:7]}: " + b.get("result", "")
        except updates.UpdateError as e:
            b["result"] = f"update to {tag} failed AND {e}: " + b.get("result", "")
        return b
    b["result"] = f"updated to {tag.replace('hull-', 'hull ')}: " + b.get("result", "")
    await regenerate_theme()
    return b


async def regenerate_theme():
    """A release can change the theme templates: run the image's theme generation (hull-ui-build, nixos/modules/home-links.nix)
    again after an update. Best effort; the unit only exists on the release image."""
    p = await asyncio.create_subprocess_exec("systemctl", "start", "hull-ui-build.service",
                                             stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await p.communicate()


async def run_rollback(job: dict, report) -> dict:
    """Switch to another generation (default: the previous one), restart what changed, and point the channel at that
    generation's release so the next build matches it."""
    gen_before = generation()
    gens = [r.get("generation") for r in job.get("requests", []) if r.get("generation")]
    target = gens[-1] if gens else (gen_before - 1 if gen_before else None)
    link = f"/nix/var/nix/profiles/system-{target}-link" if target else None
    if not link or not os.path.exists(link):
        return {"ok": False, "result": f"rollback: generation {target} doesn't exist (sysbuild status lists them)"}
    if target == gen_before:
        return {"ok": True, "result": f"rollback: generation {target} is already the running one"}
    current = os.path.realpath("/run/current-system")
    new = os.path.realpath(link)
    report("switching", f"to generation {target}")
    p = await asyncio.create_subprocess_exec("nix-env", "-p", PROFILE, "--switch-generation", str(target),
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await p.communicate()
    if p.returncode != 0:
        return {"ok": False, "result": f"rollback: {out.decode(errors='replace')[-300:]}"}
    rc, sw = await switch_to(new)
    report("restarting", "what changed")
    rplan = restart.plan(current, new, live=True)
    try:
        done, problems = await asyncio.to_thread(restart.apply_auto, rplan, current, new, session_env, OWNER, OWNER_HOME)
    except Exception as e:
        done, problems = [], [f"restart step crashed: {e}"]
    note = ""
    url = release_of_generation(new) if ENGINE == "channel" else None
    if url and url.rsplit("/", 1)[-1] != (release_of_generation(current) or "").rsplit("/", 1)[-1]:
        report("switching", "channel to that generation's release")
        note += await set_channel(url)
    pending = restart.running_apps(rplan)
    result = f"rolled back to generation {target} (from {gen_before})" + (f"; switch said: {switch_problem(rc, sw)}" if rc else "")
    result += f"; restarted: {', '.join(done)}" if done else ""
    result += f"; restart problems: {'; '.join(problems)}" if problems else ""
    result += f"; waiting for your click: {', '.join(a['name'] for a in pending)}" if pending else ""
    return {"ok": rc == 0, "generation_before": gen_before, "generation_after": generation(), "result": result + note,
            "restarts": {"done": done, "problems": problems, "apps": pending, "needs": rplan["needs"]}}


async def executor(job: dict, report) -> dict:
    if job["kind"] == "build":
        return await run_build(job, report)
    if job["kind"] == "upgrade":
        return await run_upgrade(job, report)
    if job["kind"] == "bump":
        return await run_build(job, report)
    if job["kind"] == "update":
        return await run_update(job, report)
    if job["kind"] == "rollback":
        return await run_rollback(job, report)
    if job["kind"] == "cleanup":
        import cleanup
        return await cleanup.run_cleanup(job, report)
    return {"ok": False, "result": f"{job['kind']}: not built yet (the builder does builds so far)"}
