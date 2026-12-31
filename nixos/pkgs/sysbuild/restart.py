"""Restart only what changed (docs/system-service.md → Restart only what changed).

Compares the old and new system generations path by path, then:
  automatic   hyprtabs/hyprsnip (unload, load the NEW store path), the bar + menus (when their runtime ui-gtk-python
              changed), mako, the desktop wallpaper (greeter's `wallpaper`: its page only knows the splashes it was built
              with, so a running one from an older greeter shows nothing for a new splash), the owner's user services whose unit changed (not the session's core: those need a log out)
  pending     running apps whose package changed: they hold state (browse's tabs…), so they wait for the owner's click
              on the bar ("System updated" → `sysbuild restart-apps`)
  needs       "log out" (Hyprland or a core session service changed) or "restart" (kernel, kernel modules = driver)
Everything in the session runs as the owner with their session's environment; nothing here runs as root in it.
"""

from __future__ import annotations

import os
import subprocess
import time

# name, file in the generation, process name (ps comm, 15 chars), command to start it
APPS = [
    ("Settings", "sw/bin/settings", ".settings-wrapp", "settings"),
    ("Planner", "sw/bin/personal-calendar", ".personal-calen", "personal-calendar"),
    ("Job search", "sw/bin/application-harness", ".application-ha", "application-harness"),
    ("Browse", "sw/bin/browse", ".browse-wrapped", "browse"),
    ("Assistant", "sw/bin/assistant", ".assistant-wrap", "assistant"),
]
PLUGINS = ["hyprtabs", "hyprsnip"]
UI_RUNTIME = "sw/bin/ui-gtk-python"  # the bar and the menus run on it
UI_APPS = [("bar", "bar"), ("menus", "menu")]  # name, ~/.config/ui/apps/<dir>/<dir>, pid in $XDG_RUNTIME_DIR/<dir>.pid
MAKO = "sw/bin/mako"
WALLPAPER = "sw/bin/wallpaper"  # screenhost --bundle <greeter>/share/greeter --layer background --hash wallpaper
RELOGIN = ["sw/bin/Hyprland"]
REBOOT = ["kernel", "kernel-modules"]
# user services that are the session itself: restarting them under a running desktop breaks it → "log out to finish"
SESSION_CORE = ("dbus", "wayland-", "pipewire", "wireplumber", "nixos-activation", "systemd-", "xdg-desktop-portal")


def pids(comm: str) -> list[int]:
    """Processes with this exact name (/proc/<pid>/comm), like pgrep -x, without needing procps on PATH."""
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open(f"/proc/{d}/comm") as f:
                    if f.read().strip() == comm:
                        out.append(int(d))
            except OSError:
                pass
    return sorted(out)


def rp(gen: str, path: str) -> str | None:
    p = os.path.join(gen, path)
    return os.path.realpath(p) if os.path.lexists(p) else None


def changed(old: str, new: str, path: str) -> bool:
    a, b = rp(old, path), rp(new, path)
    return b is not None and a != b


def user_units(gen: str) -> dict[str, str]:
    d = os.path.join(gen, "etc/systemd/user")
    try:
        return {n: os.path.realpath(os.path.join(d, n)) for n in os.listdir(d) if n.endswith(".service")}
    except OSError:
        return {}


def app_maps(gen: str) -> dict[str, str]:
    """The installed apps' maps (share/ui-map/<app>.json) and their store files."""
    d = os.path.join(gen, "sw/share/ui-map")
    try:
        return {n: os.path.realpath(os.path.join(d, n)) for n in os.listdir(d)}
    except OSError:
        return {}


def stale(new: str, path: str, comm: str) -> bool:
    """A running app whose program isn't the new generation's: started before some earlier build changed it, so a
    build that didn't change it again still has to offer the restart (the Assistant ran a build from many generations
    back and dropped every card it didn't know yet, 2026-12-20)."""
    target = rp(new, path)
    if not target or not target.startswith("/nix/store/"):
        return False
    pkg = "/".join(target.split("/")[:4]) + "/"   # /nix/store/<hash>-<name>/: the wrapper and the program it runs
    for pid in pids(comm):
        try:
            if not os.readlink(f"/proc/{pid}/exe").startswith(pkg):
                return True
        except OSError:
            continue
    return False


def wallpapers() -> list[tuple[int, str]]:
    """The running desktop wallpapers (screenhost on the background layer in wallpaper mode): pid, the bundle it shows."""
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/cmdline", "rb") as f:
                args = [a.decode(errors="replace") for a in f.read().split(b"\0")]
        except OSError:
            continue
        if not any(a.endswith("screenhost.py") or a.endswith("/screenhost") for a in args):
            continue
        if "--hash" in args and args[args.index("--hash") + 1:][:1] == ["wallpaper"] and "--bundle" in args:
            out.append((int(d), (args[args.index("--bundle") + 1:] or [""])[0]))
    return sorted(out)


def wallpaper_stale(new: str) -> bool:
    """A running wallpaper showing another greeter bundle than the new generation's (started before a build changed it)."""
    target = rp(new, WALLPAPER)
    if not target or not target.startswith("/nix/store/"):
        return False
    pkg = "/".join(target.split("/")[:4]) + "/"
    return any(not bundle.startswith(pkg) for _pid, bundle in wallpapers())


def plan(old: str, new: str, live: bool = False) -> dict:
    """What changed between two generations (store paths of the system) and what to do about it. live: also the
    running apps still on an older program than the new generation's (stale)."""
    p = {"plugins": [x for x in PLUGINS if changed(old, new, f"etc/hypr/plugins/lib{x}.so")],
         "ui": changed(old, new, UI_RUNTIME), "mako": changed(old, new, MAKO),
         "wallpaper": changed(old, new, WALLPAPER) or (live and wallpaper_stale(new)),
         "apps": [a for a in APPS if changed(old, new, a[1]) or (live and stale(new, a[1], a[2]))], "units": [], "core_units": [], "needs": None,
         "maps": app_maps(old) != app_maps(new)}
    ou, nu = user_units(old), user_units(new)
    for name, path in sorted(nu.items()):
        if name in ou and ou[name] != path:
            (p["core_units"] if name.startswith(SESSION_CORE) else p["units"]).append(name)
    if any(changed(old, new, x) for x in REBOOT):
        p["needs"] = "restart"
    elif any(changed(old, new, x) for x in RELOGIN) or p["core_units"]:
        p["needs"] = "log out"
    return p


def describe(p: dict) -> str:
    parts = [*(f"{x} plugin" for x in p["plugins"]), *(["bar + menus"] if p["ui"] else []), *(["mako"] if p["mako"] else []),
             *(["wallpaper"] if p.get("wallpaper") else []),
             *(["system map"] if p.get("maps") else []),
             *p["units"]]
    return ", ".join(parts) or "nothing"


# ---- doing it (as the owner, in their session)

def running_apps(p: dict) -> list[dict]:
    """The changed apps that are running now: name, process, how to start it again (with the same arguments)."""
    out = []
    for name, _path, comm, launch in p["apps"]:
        found = pids(comm)
        if not found:
            continue
        try:
            with open(f"/proc/{found[0]}/cmdline", "rb") as f:
                args = [a.decode(errors="replace") for a in f.read().split(b"\0") if a][1:]
        except OSError:
            args = []
        out.append({"name": name, "comm": comm, "launch": launch, "args": args})
    return out


def apply_auto(p: dict, old: str, new: str, as_owner_env, owner: str, home: str) -> tuple[list[str], list[str]]:
    """Restart what can restart by itself. Returns (done, problems)."""
    env = as_owner_env()
    done, problems = [], []

    def run(*cmd, timeout=30) -> subprocess.CompletedProcess:
        return subprocess.run(["runuser", "-u", owner, "--", *cmd], capture_output=True, text=True, env=env, timeout=timeout)

    hyprland = "HYPRLAND_INSTANCE_SIGNATURE" in env
    # Plugins: hyprland.lua loads each by its store path (what /etc/hypr/plugins/… points to), so after a switch a
    # config reload swaps them: Hyprland unloads the path no longer in the config and loads the new one. Counted as
    # reloaded only when the new file is mapped into Hyprland and the old one isn't (never two copies).
    swap = []
    for plug in p["plugins"]:
        new_path = rp(new, f"etc/hypr/plugins/lib{plug}.so")
        if not hyprland:
            problems.append(f"{plug}: Hyprland isn't running; it loads at the next log in")
        elif loaded(new_path):
            done.append(f"{plug} plugin already current")
        else:
            swap.append(plug)
    if swap:
        run("hyprctl", "reload", "config-only")
        time.sleep(1.5)
        for plug in swap:
            new_path, old_path = rp(new, f"etc/hypr/plugins/lib{plug}.so"), rp(old, f"etc/hypr/plugins/lib{plug}.so")
            if loaded(new_path) and not (old_path and loaded(old_path)):
                done.append(f"{plug} plugin reloaded")
            else:
                problems.append(f"{plug}: the config reload didn't swap it; log out to load the new one")
                p["needs"] = p["needs"] or "log out"
    if p["ui"]:
        for label, d in UI_APPS:
            pidfile = os.path.join(env["XDG_RUNTIME_DIR"], f"{d}.pid")
            try:
                with open(pidfile) as f:
                    pid = int(f.read().strip())
                os.kill(pid, 15)
                for _ in range(30):
                    if not os.path.exists(f"/proc/{pid}"):
                        break
                    time.sleep(0.1)
            except (OSError, ValueError):
                pass
            if hyprland:
                exe = f"{home}/.config/ui/apps/{d}/{d}"
                run("hyprctl", "dispatch", f'hl.dsp.exec_cmd("{exe}")')
                done.append(f"{label} restarted")
    if p["mako"] and hyprland:
        for pid in pids("mako"):
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        run("hyprctl", "dispatch", 'hl.dsp.exec_cmd("mako")')
        done.append("mako restarted")
    if p.get("wallpaper") and hyprland:
        running = wallpapers()
        for pid, _bundle in running:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        if running:  # only one that was showing: no wallpaper started where the owner runs none (or not yet: login)
            time.sleep(0.5)
            run("hyprctl", "dispatch", f'hl.dsp.exec_cmd("{rp(new, WALLPAPER)}")')
            done.append("wallpaper restarted")
    if p.get("maps"):  # an app's map changed: merge it into the system map (else the checks see a stale map.json)
        r = run(f"{home}/.config/ui/components/ui-map", "--merge", timeout=60)
        (done if r.returncode == 0 else problems).append(
            "system map merged" if r.returncode == 0 else f"system map not merged: {(r.stderr or r.stdout).strip()[:200]}")
    for unit in p["units"]:
        if run("systemctl", "--user", "is-active", "--quiet", unit).returncode == 0:
            r = run("systemctl", "--user", "restart", unit, timeout=60)
            (done if r.returncode == 0 else problems).append(
                f"{unit} restarted" if r.returncode == 0 else f"{unit} didn't restart: {r.stderr.strip()[:200]}")
    return done, problems


def store_root(path: str | None) -> str | None:
    """/nix/store/<hash>-<name> of a path inside the store."""
    if not path or not path.startswith("/nix/store/"):
        return None
    return "/".join(path.split("/")[:4])


def needs_now(current: str = "/run/current-system", booted: str = "/run/booted-system") -> str | None:
    """What it takes for the running desktop to match the current system, from what is actually running:
    'restart' (booted kernel/modules aren't the current ones), 'log out' (the running Hyprland or a loaded plugin
    isn't the current one), or None."""
    if any(rp(booted, x) != rp(current, x) for x in REBOOT if rp(current, x)):
        return "restart"
    hypr = pids(".Hyprland-wrapp")
    if hypr:
        try:
            running = store_root(os.path.realpath(f"/proc/{hypr[0]}/exe"))
        except OSError:
            running = None
        if running and running != store_root(rp(current, "sw/bin/Hyprland")):
            return "log out"
        for plug in PLUGINS:
            want = rp(current, f"etc/hypr/plugins/lib{plug}.so")
            if want and not loaded(want):
                return "log out"
    return None


def loaded(path: str) -> bool:
    """Is this exact .so mapped into the running Hyprland?"""
    for pid in pids(".Hyprland-wrapp"):
        try:
            with open(f"/proc/{pid}/maps") as f:
                if path in f.read():
                    return True
        except OSError:
            pass
    return False
