"""Shared by the sys-* commands: what the drives are, what's off limits, and how a plan is shown and run.

The safety rules live here and run every time, as the owner or as root (agentd-root runs the system's own copy of
these commands, from the Nix store, so they check again): never the disk the system runs from, never a mounted
filesystem. A target may also be a disk image file (no root needed: how the tests and a first try work).
docs/system-admin.md.
"""
import json
import os
import shlex
import stat
import subprocess
import sys

SYSTEM_MOUNTS = {"/", "/boot", "/nix", "/nix/store", "/home", "/var", "[SWAP]"}
ROOT_SOCKET = os.environ.get("AGENTD_ROOT_SOCKET", "/run/agentd-root.sock")


class Refused(Exception):
    """A request the rules don't allow (exit 2, with the reason)."""


def human(n):
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024 or unit == "T":
            return f"{n:.1f}{unit}" if unit != "B" else f"{n}B"
        n /= 1024


def lsblk():
    """Every block device as a tree (lsblk -J); SYSADMIN_LSBLK_JSON=file stands in for tests."""
    if f := os.environ.get("SYSADMIN_LSBLK_JSON"):
        return json.load(open(f))["blockdevices"]
    out = subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MOUNTPOINTS,RM,TRAN,MODEL,PKNAME"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)["blockdevices"]


def walk(devs, disk=None):
    for d in devs:
        top = disk or d
        yield d, top
        yield from walk(d.get("children") or [], top)


def mounts(d):
    return [m for m in (d.get("mountpoints") or []) if m]


def disks():
    """[{disk fields…, parts: [...], system: bool, mounted: [...]}] for every disk (not zram/loop)."""
    out = []
    for d in lsblk():
        # a loop device is a disk image attached as a disk (udisksctl loop-setup): a safe real-device test
        if d["type"] not in ("disk", "loop") or d["name"].startswith(("zram", "ram")):
            continue
        parts = [p for p, _ in walk(d.get("children") or [])]
        every = [d, *parts]
        mounted = sorted({m for x in every for m in mounts(x)})
        if d["type"] == "loop":
            d = {**d, "model": d.get("model") or "loop device (a disk image)"}
        out.append({**{k: d.get(k) for k in ("name", "path", "size", "model", "tran", "rm", "fstype", "label")},
                    "parts": [{k: p.get(k) for k in ("name", "path", "size", "type", "fstype", "label")} | {"mounts": mounts(p)}
                              for p in parts],
                    "mounted": mounted, "system": any(m in SYSTEM_MOUNTS for m in mounted)})
    return out


def find(target):
    """(disk, part or None) for a /dev path or name; None, None if it isn't a known block device."""
    name = os.path.basename(os.path.realpath(target)) if target.startswith("/dev/") else target
    for d in disks():
        if d["name"] == name or d["path"] == target:
            return d, None
        for p in d["parts"]:
            if p["name"] == name or p["path"] == target:
                return d, p
    return None, None


def is_image(target):
    try:
        return stat.S_ISREG(os.stat(target).st_mode)
    except OSError:
        return False


def describe(d):
    bits = [d["path"], d.get("model") or "", human(d["size"]) if d.get("size") else "", d.get("tran") or ""]
    return " · ".join(b.strip() for b in bits if b and b.strip())


def check_disk(target):
    """The disk to change, or Refused: not the system disk, nothing on it mounted, a whole disk (not a partition)."""
    if is_image(target):
        return {"path": target, "image": True, "size": os.path.getsize(target), "parts": [], "mounted": []}
    d, p = find(target)
    if not d:
        raise Refused(f"{target} isn't a disk here (sys-disks lists them)")
    if p:
        raise Refused(f"{target} is a partition; give the whole disk ({d['path']})")
    if d["system"]:
        raise Refused(f"{d['path']} holds the running system ({', '.join(d['mounted'])}): never changed from here")
    if d["mounted"]:
        raise Refused(f"{d['path']} has mounted filesystems ({', '.join(d['mounted'])}): unmount them first (sys-mount unmount)")
    return d


def check_part(target):
    """The partition (or image) to change, or Refused: not on the system disk, not mounted."""
    if is_image(target):
        return None, {"path": target, "image": True, "size": os.path.getsize(target)}
    d, p = find(target)
    if not d:
        raise Refused(f"{target} isn't a partition here (sys-disks lists them)")
    if d["system"]:
        raise Refused(f"{target} is on the disk the system runs from ({d['path']}): never changed from here")
    mounted = p["mounts"] if p else d["mounted"]  # a partition: its own mounts; a whole disk: anything on it
    if mounted:
        raise Refused(f"{target} is mounted ({', '.join(mounted)}): unmount it first (sys-mount unmount)")
    return d, p or d


def through_root():
    """Not root: hand this very command (same arguments) to agentd-root, which checks it again and runs the system's
    own copy as root. Only works from inside agentd (after its approval); the owner can use sudo directly."""
    if not os.path.exists(ROOT_SOCKET):
        raise Refused(f"this needs root, and agentd-root isn't there ({ROOT_SOCKET}); nothing was changed")
    import socket
    req = {"command": os.path.basename(sys.argv[0]), "args": sys.argv[1:]}
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(ROOT_SOCKET)
        s.sendall((json.dumps(req) + "\n").encode())
        reply = json.loads(s.makefile().readline() or "{}")
    if reply.get("status") == "refused":
        raise Refused(f"agentd-root: {reply.get('reason')}" + (f"\n{reply['output'].strip()}" if reply.get("output") else ""))
    print("(as root, through agentd-root:)")
    print((reply.get("output") or "").rstrip())
    return reply.get("exit", 1)


def run_plan(steps, root_needed):
    """Run argv steps in order, stopping at the first failure. A block device needs root: as root, run them;
    otherwise ask agentd-root to run this same command as root."""
    if root_needed and os.geteuid() != 0:
        return through_root()
    for argv, stdin in steps:
        print("+ " + shlex.join(argv), flush=True)
        r = subprocess.run(argv, input=stdin, text=True)
        if r.returncode != 0:
            print(f"failed ({r.returncode}): {shlex.join(argv)}; the steps after it didn't run", file=sys.stderr)
            return r.returncode
    return 0


def main(fn):
    try:
        sys.exit(fn(sys.argv[1:]) or 0)
    except Refused as e:
        print(f"{os.path.basename(sys.argv[0])}: refused: {e}", file=sys.stderr)
        sys.exit(2)
    except subprocess.CalledProcessError as e:
        print(f"{os.path.basename(sys.argv[0])}: {shlex.join(e.cmd)} failed: {(e.stderr or '').strip()}", file=sys.stderr)
        sys.exit(1)
