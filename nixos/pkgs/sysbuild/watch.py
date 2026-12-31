"""The watch: read-only checks on timers (docs/system-service.md → Watch).

Each check returns (ok, detail). The daemon keeps the findings in its status file (the bar, Settings → About and
system-check read it) and notifies once when a problem appears and once when it clears. A low root disk also asks
the queue for a cleanup (at most every 6 hours). Nothing here changes the system.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

LOW_DISK = 0.15          # root: below this free, a problem, and a cleanup is asked for
LOW_DISK_SSD = 0.10      # the NTFS drive
SSD = "/mnt/ssd"


def _run(cmd: list[str], env: dict | None = None, timeout=60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)


def gb(n: int) -> str:
    return f"{n / 1e9:.0f} GB"


def disk_root() -> tuple[bool, str]:
    u = shutil.disk_usage("/")
    free = u.free / u.total
    return free >= LOW_DISK, f"{gb(u.free)} free ({free:.0%})"


def ssd() -> tuple[bool, str]:
    if not os.path.ismount(SSD):
        return False, ("not mounted: after a power cut the NTFS drive stays 'dirty' and won't mount "
                       "(docs/troubleshooting.md); ~/GitHub is unavailable")
    u = shutil.disk_usage(SSD)
    free = u.free / u.total
    return free >= LOW_DISK_SSD, f"mounted, {gb(u.free)} free ({free:.0%})"


def failed_system() -> tuple[bool, str]:
    r = _run(["systemctl", "--failed", "--no-legend", "--plain"])
    units = [line.split()[0] for line in r.stdout.splitlines() if line.split()]
    return not units, ("failed: " + ", ".join(units)) if units else "nothing failed"


def failed_user(owner: str, env: dict) -> tuple[bool, str]:
    r = _run(["runuser", "-u", owner, "--", "systemctl", "--user", "--failed", "--no-legend", "--plain"], env=env)
    if r.returncode not in (0, 1):
        return True, "no user session"
    units = [line.split()[0] for line in r.stdout.splitlines() if line.split()]
    return not units, ("failed: " + ", ".join(units)) if units else "nothing failed"


def drives() -> tuple[bool, str]:
    """SMART on every drive: overall health, NVMe critical warnings / media errors, SATA reallocated / pending sectors."""
    scan = _run(["smartctl", "--scan", "-j"])
    try:
        devices = [d["name"] for d in json.loads(scan.stdout).get("devices", [])]
    except (ValueError, KeyError):
        return True, "couldn't list drives"
    problems, names = [], []
    for dev in devices:
        r = _run(["smartctl", "-a", "-j", "-n", "standby", dev], timeout=60)
        try:
            d = json.loads(r.stdout)
        except ValueError:
            continue
        name = d.get("model_name") or dev
        names.append(name)
        if d.get("smart_status", {}).get("passed") is False:
            problems.append(f"{name}: SMART health check FAILED")
        nv = d.get("nvme_smart_health_information_log") or {}
        if nv.get("critical_warning"):
            problems.append(f"{name}: critical warning {nv['critical_warning']}")
        if nv.get("media_errors"):
            problems.append(f"{name}: {nv['media_errors']} media errors")
        for a in (d.get("ata_smart_attributes") or {}).get("table", []):
            if a.get("id") in (5, 197, 198) and (a.get("raw") or {}).get("value", 0) > 0:
                problems.append(f"{name}: {a['raw']['value']} {a.get('name', 'bad sectors').replace('_', ' ').lower()}")
    if problems:
        return False, "; ".join(problems) + " (details: ui-drives)"
    return True, f"{len(names)} drive(s) healthy"


def map_drift(owner: str, home: str, env: dict) -> tuple[bool, str]:
    r = _run(["runuser", "-u", owner, "--", f"{home}/.config/ui/components/ui-map", "--check"], env=env, timeout=120)
    last = (r.stdout.strip().splitlines() or [""])[-1]
    return r.returncode == 0, last[:200] or f"exit {r.returncode}"


def versions(owner: str, home: str, env: dict, full: bool) -> tuple[bool, str]:
    """What's newer (system-updates, as the owner; it keeps ~/.cache/system-updates.json for Settings → System).
    Never a problem: available updates are offered, not alarmed about (the upgrade notification is its own step)."""
    cmd = ["runuser", "-u", owner, "--", f"{home}/system/bin/system-updates", *(["--full"] if full else [])]
    r = _run(cmd, env={**env, "NIX_PATH": "nixpkgs=/nix/var/nix/profiles/per-user/root/channels/nixos"},
             timeout=6 * 3600 if full else 600)
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    if r.returncode != 0:
        return True, f"the check didn't finish: {(r.stderr or r.stdout).strip()[-200:]}"
    if lines == ["everything is current"]:
        return True, "everything is current"
    return True, f"{len(lines)} update line(s): " + "; ".join(l.split("  (")[0] for l in lines[:3])[:240]


def release(owner: str, home: str, env: dict) -> tuple[bool, str]:
    """The release image's update check (docs/iso.md → Updates): is a newer signed release on the channel? An anonymous
    `git ls-remote`; never a problem (an update is offered, not alarmed about), and a repo with no `upstream` remote or
    no network just says so."""
    import updates
    git = lambda *a: (lambda r: (r.returncode, r.stdout + r.stderr))(
        _run(["runuser", "-u", owner, "--", "git", "-C", f"{home}/system", *a], env={**env, "GIT_TERMINAL_PROMPT": "0"}, timeout=60))
    try:
        c = updates.check(git)
    except updates.UpdateError as e:
        return True, f"couldn't check: {e}"
    name = lambda t: (t or "?").replace("hull-", "hull ")
    if c["available"]:
        return True, f"update available: {name(c['latest'])} ({c['channel']}); now {name(c['installed'])}"
    return True, f"up to date: {name(c['installed'])} ({c['channel']})"


# checks that may take long: run in the background so the others keep their timers
BACKGROUND = {"versions-full"}

# the update checks: Settings shows them as Updates (their own Check now), not under Health
UPDATE_CHECKS = {"versions", "versions-full", "release"}

# name, label (for notifications), every N seconds
CHECKS = [
    ("disk", "Root disk space", 600),
    ("ssd", "NTFS drive (~/GitHub)", 600),
    ("services", "System services", 600),
    ("user-services", "Your services", 600),
    ("drives", "Drive health", 1800),
    ("map", "System map", 86400),
    ("versions", "Updates", 86400),               # quick: channel, Hyprland, our apps, library pins
    ("versions-full", "Updates (full)", 7 * 86400),  # weekly: also the next channel's package list, advisories
]


# the release image checks for a new Hull release (weekly, and Check now) instead of the owner's channel/library versions
if os.environ.get("SYSBUILD_ENGINE", "channel") == "flake":
    CHECKS = [c for c in CHECKS if c[0] not in ("versions", "versions-full")] + [("release", "Hull updates", 7 * 86400)]


def run_check(name: str, owner: str, home: str, env: dict) -> tuple[bool, str]:
    try:
        if name == "release":
            return release(owner, home, env)
        if name == "disk":
            return disk_root()
        if name == "ssd":
            return ssd()
        if name == "services":
            return failed_system()
        if name == "user-services":
            return failed_user(owner, env)
        if name == "drives":
            return drives()
        if name == "map":
            return map_drift(owner, home, env)
        if name in ("versions", "versions-full"):
            return versions(owner, home, env, full=name == "versions-full")
    except (OSError, subprocess.TimeoutExpired) as e:
        return True, f"check didn't run: {e}"  # a check that can't run isn't a problem with the system
    return True, "unknown check"


def notify(owner: str, env: dict, title: str, body: str, urgent: bool):
    """A desktop notification in the owner's session (mako)."""
    try:
        _run(["runuser", "-u", owner, "--", "notify-send", "-a", "System", "-u", "critical" if urgent else "normal",
              *(["-h", "string:category:drive"] if urgent and "Drive" in title else []), title, body], env=env, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        pass


def ask(owner: str, env: dict, title: str, body: str, actions: list[tuple[str, str]], timeout: int) -> str | None:
    """A notification with buttons, in the owner's session; returns the chosen action's key (None if closed/expired)."""
    args = [a for key, label in actions for a in ("-A", f"{key}={label}")]
    try:
        r = _run(["runuser", "-u", owner, "--", "notify-send", "-a", "System", "-u", "normal", *args, title, body],
                 env=env, timeout=timeout)
        return r.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None
