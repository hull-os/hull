"""Cleanup: old system generations and the Nix store, by one rule (docs/system-service.md → Cleanup).

Keep: the current and the booted generation, the newest KEEP_NEWEST (= the boot menu's configurationLimit), and one per
day (that day's last) for the last KEEP_DAYS days. When the root disk has under LOW_DISK free, the days are dropped
(newest + current + booted only). Then delete the rest, collect garbage, and refresh the boot menu. Runs as a queue
job, so never during a build. Owner, 2026-12-13: "this is fine, we can adjust later"; 2026-12-22: one per day, not
every generation of those days (33 builds in two days were all kept, 44G store for a 19G system).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import pwd
import re
import shutil

OWNER = os.environ.get("SYSBUILD_OWNER") or pwd.getpwuid(1000).pw_name   # the unit sets it from hull.owner
SWEEP_ROOTS = [f"/home/{OWNER}/src"]  # Rust projects whose target/ dirs get trimmed (system companions + apps)
SWEEP_DAYS = 14   # drop build artifacts nobody has touched for this long; 3 when the disk is low
SWEEP_DAYS_LOW = 3

PROFILE = "/nix/var/nix/profiles/system"
KEEP_NEWEST = 10
KEEP_DAYS = 14
LOW_DISK = 0.15  # free fraction of / below which the days are dropped
GEN_LINE = re.compile(r"^\s*(\d+)\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
FREED = re.compile(r"(\d+) store paths deleted, ([\d.]+ [KMGT]i?B) freed")


def generations(listing: str) -> list[tuple[int, dt.datetime]]:
    """`nix-env --list-generations` → [(number, created)], oldest first."""
    out = []
    for line in listing.splitlines():
        m = GEN_LINE.match(line)
        if m:
            out.append((int(m.group(1)), dt.datetime.strptime(m.group(2), "%Y-%m-%d %H:%M:%S")))
    return sorted(out)


def to_delete(gens: list[tuple[int, dt.datetime]], keep: set[int], now: dt.datetime, low_disk: bool) -> list[int]:
    """The generations the rule lets go."""
    newest = {n for n, _ in gens[-KEEP_NEWEST:]}
    daily: dict[dt.date, int] = {}  # each recent day → its last generation (gens is oldest first)
    if not low_disk:
        for n, t in gens:
            if now - t <= dt.timedelta(days=KEEP_DAYS):
                daily[t.date()] = n
    recent = set(daily.values())
    return [n for n, _ in gens if n not in newest | recent | keep]


def gen_of(path: str) -> int | None:
    """The generation number whose system is `path` (e.g. /run/booted-system), if it's still a generation."""
    target = os.path.realpath(path)
    d = os.path.dirname(PROFILE)
    for name in os.listdir(d):
        m = re.fullmatch(r"system-(\d+)-link", name)
        if m and os.path.realpath(os.path.join(d, name)) == target:
            return int(m.group(1))
    return None


def free_fraction(path: str = "/") -> float:
    u = shutil.disk_usage(path)
    return u.free / u.total


async def run(cmd: list[str]) -> tuple[int, str]:
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await p.communicate()
    return p.returncode, out.decode(errors="replace")


async def sweep_targets(days: int, dry: bool) -> str:
    """cargo-sweep over SWEEP_ROOTS, as the owner (their files): artifacts untouched for `days` go, the live cache stays."""
    total = []
    for root in SWEEP_ROOTS:
        if not os.path.isdir(root):
            continue
        cmd = ["runuser", "-u", OWNER, "--", "env", f"HOME=/home/{OWNER}", "RUSTUP_TOOLCHAIN=stable",
               "cargo-sweep", "sweep", "--recursive", "--time", str(days), *(["--dry-run"] if dry else []), root]
        rc, out = await run(cmd)
        m = re.findall(r"Total amount: ([\d.]+ [KMGT]i?B)", out)
        if rc != 0:
            return f"cargo-sweep failed ({out[-120:].strip()})"
        total += m
    return f"cargo target/ {'would free' if dry else 'freed'} {', '.join(total) or 'nothing'} (untouched > {days} days)"


async def run_cleanup(job: dict, report) -> dict:
    dry = any(r.get("dry_run") for r in job.get("requests", []))
    report("checking", "listing generations")
    rc, listing = await run(["nix-env", "-p", PROFILE, "--list-generations"])
    if rc != 0:
        return {"ok": False, "result": f"cleanup: couldn't list generations: {listing[-300:]}"}
    gens = generations(listing)
    keep = {g for g in (gen_of("/run/current-system"), gen_of("/run/booted-system")) if g}
    free_before = free_fraction()
    low = free_before < LOW_DISK
    drop = to_delete(gens, keep, dt.datetime.now(), low)
    rule = f"kept the newest {KEEP_NEWEST}" + ("" if low else f" + one per day for {KEEP_DAYS} days") + \
           f" + current/booted{' (low disk: days dropped)' if low else ''}"
    if dry:
        return {"ok": True, "result": f"cleanup (dry run): would delete {len(drop)} of {len(gens)} generations "
                                      f"({', '.join(map(str, drop[:30]))}{'…' if len(drop) > 30 else ''}); {rule}; "
                                      f"{free_before:.0%} free; "
                                      f"{await sweep_targets(SWEEP_DAYS_LOW if low else SWEEP_DAYS, True)}"}
    if drop:
        report("cleaning", f"deleting {len(drop)} generations")
        rc, out = await run(["nix-env", "-p", PROFILE, "--delete-generations", *map(str, drop)])
        if rc != 0:
            return {"ok": False, "result": f"cleanup: deleting generations failed: {out[-300:]}"}
    report("cleaning", "collecting garbage")
    rc, out = await run(["nix-collect-garbage"])
    if rc != 0:
        return {"ok": False, "result": f"cleanup: garbage collection failed: {out[-300:]}"}
    m = FREED.search(out)
    freed = f"{m.group(2)} freed ({m.group(1)} paths)" if m else "nothing freed"
    if drop:  # the boot menu still lists the deleted ones until the boot loader is written again
        report("cleaning", "refreshing the boot menu")
        rc, out = await run(["/run/current-system/bin/switch-to-configuration", "boot"])
        if rc != 0:
            return {"ok": False, "result": f"cleanup: deleted {len(drop)} generations and {freed}, but refreshing the "
                                           f"boot menu failed: {out[-300:]}"}
    report("cleaning", "trimming cargo target/ dirs")
    swept = await sweep_targets(SWEEP_DAYS_LOW if low else SWEEP_DAYS, False)
    free_after = free_fraction()
    return {"ok": True, "result": f"cleanup: deleted {len(drop)} of {len(gens)} generations, {freed}; {rule}; "
                                  f"{swept}; free space {free_before:.0%} → {free_after:.0%}"}
