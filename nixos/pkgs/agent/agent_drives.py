"""Drives as cards (@chris/ui/agent → DrivesCard, and an approval's partition layout).

`sys-disks`, `sys-mount` (list) and `ui-drives` show a drives card: each disk with its partitions as a bar, each
partition's label, filesystem, size, how full (statvfs of its mount point) and where it's mounted. ui-drives adds each
disk's health (its own report, parsed). `sys-mount mount|unmount DEVICE` is an action card ("Mounting /dev/sdb1" →
"Mounted STICK at /run/media/…") holding that disk; agentd gives its Undo (the other one). A `sys-partition` or
`sys-format` approval carries the disk as it is and as it will be (two partition bars) beside the text plan.

The disks come from `sys-disks --json` (a read, run here like the planner's API is read: no gate call of its own).
"""
import json
import os
import re
import subprocess

SYS_DISKS = "/run/current-system/sw/bin/sys-disks"   # the agent service's PATH is Nix store paths only
ACTIONS = {"mount": ("Mounting", "Mounted", "Couldn't mount"), "unmount": ("Unmounting", "Unmounted", "Couldn't unmount")}
UNITS = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}


def disks(timeout=20):
    """sys-disks --json → every disk with its partitions."""
    exe = SYS_DISKS if os.path.exists(SYS_DISKS) else "sys-disks"
    out = subprocess.run([exe, "--json"], capture_output=True, text=True, timeout=timeout, check=True)
    return json.loads(out.stdout)


def listing(tool_id, args):
    """A call whose answer is a drives card: "disks" (sys-disks, sys-mount list) or "health" (ui-drives), else None."""
    if not isinstance(args, list) or any(a in ("-h", "--help") for a in args):
        return None
    if tool_id == "sys-disks":
        return "disks"
    if tool_id == "sys-mount" and (not args or args[0] == "list"):
        return "disks"
    if tool_id == "ui-drives" and "--check" not in args:
        return "health"
    return None


def action(tool_id, args):
    """sys-mount mount|unmount DEVICE → "mount" / "unmount" (an action card), else None."""
    if tool_id == "sys-mount" and isinstance(args, list) and len(args) >= 2 and args[0] in ACTIONS \
            and not any(a in ("-h", "--help") for a in args):
        return args[0]
    return None


def labels(sub, args):
    run, done, failed = ACTIONS[sub]
    dev = args[1] if len(args) > 1 else "the drive"
    return f"{run} {dev}", f"{done} {dev}", f"{failed} {dev}"


def used(mount):
    """Bytes in use on a mounted filesystem, or None."""
    try:
        st = os.statvfs(mount)
    except OSError:
        return None
    return max(0, (st.f_blocks - st.f_bfree) * st.f_frsize)


def health(report):
    """ui-drives' report → {device: (good|warn|bad, note)}; device as it prints it (/dev/sda, /dev/nvme0)."""
    out, dev, note = {}, None, []
    for line in (report or "").splitlines():
        m = re.match(r"^(/dev/\S+)\s", line)
        if m:
            dev, note = m.group(1), []
            continue
        kv = re.match(r"^\s+(health|temperature|powered on|wear)\s+(.+)$", line)
        if not dev or not kv:
            continue
        k, v = kv.group(1), kv.group(2).strip()
        if k == "health":
            out[dev] = ("good" if v.lower() in ("good", "passed", "ok") else "bad" if re.search(r"fail|bad", v, re.I) else "warn", note)
        elif k == "temperature":
            note.append(v)
        elif k == "powered on":
            y = re.search(r"\(([^)]+)\)", v)
            note.append(f"{y.group(1)} on" if y else v)
        elif k == "wear":
            w = re.match(r"(\d+)% used", v)
            if w:
                note.append(f"{w.group(1)}% worn")
    return out


def drive_of(d, health_by=None):
    """A sys-disks disk → a Drive for the card (usage read from each mount point)."""
    parts = []
    for p in d.get("parts") or []:
        x = {"name": p["name"], "path": p["path"], "size": int(p.get("size") or 0), "mounts": list(p.get("mounts") or [])}
        for k in ("fstype", "label"):
            if p.get(k):
                x[k] = p[k]
        if x["mounts"] and x.get("fstype") != "swap":
            u = used(x["mounts"][0])
            if u is not None:
                x["used"] = min(u, x["size"]) if x["size"] else u
        parts.append(x)
    out = {"name": d["name"], "path": d["path"], "size": int(d.get("size") or 0), "parts": parts}
    for k in ("model", "tran"):
        if d.get(k):
            out[k] = str(d[k]).strip()
    if d.get("rm"):
        out["removable"] = True
    if d.get("system"):
        out["system"] = True
    for dev, (h, note) in (health_by or {}).items():
        if d["path"] == dev or d["path"].startswith(dev + "n"):   # ui-drives says /dev/nvme0 for /dev/nvme0n1
            out["health"] = h
            if note:
                out["healthNote"] = " · ".join(note)
    return out


def drives_card(ds, card_id, health_by=None, only=None, focus=None):
    """The drives card: every disk (or only the one holding `only`, a device), loop devices left out unless asked."""
    pick = [d for d in ds if not d["name"].startswith("loop")] if not only else \
        [d for d in ds if d["path"] == only or any(p["path"] == only for p in d.get("parts") or [])]
    c = {"kind": "drives", "id": card_id, "drives": [drive_of(d, health_by) for d in pick][:64]}
    if focus:
        c["focus"] = focus
    return c if c["drives"] else None


def mount_card(sub, args, ok, output, card_id, inner_id, ds):
    """sys-mount mount|unmount's action card, done or failed, with the disk under it."""
    run, done, failed = labels(sub, args)
    dev = args[1] if len(args) > 1 else ""
    c = {"kind": "action", "id": card_id, "label": run, "doneLabel": done, "failedLabel": failed,
         "state": "done" if ok else "failed", "tool": "sys-mount", "args": list(args), "output": output or ""}
    if not ok:
        return c
    part = next((p for d in ds or [] for p in d.get("parts") or [] if p["path"] == dev or dev in (p.get("mounts") or [])), None)
    name = (part or {}).get("label") or dev
    m = re.search(r" at (\S+?)\.?$", (output or "").strip(), re.M)
    c["doneLabel"] = (f"Mounted {name}" + (f" at {m.group(1)}" if m else "")) if sub == "mount" else f"Unmounted {name}"
    inner = drives_card(ds or [], inner_id, only=(part or {}).get("path") or dev, focus=(part or {}).get("path") or dev)
    if inner:
        c["card"] = inner
    return c


def size_of(text, total):
    """A sys-partition size (10G, 500M, rest) in bytes; rest = what's left."""
    if text == "rest":
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT])", text or "")
    return int(float(m.group(1)) * UNITS[m.group(2)]) if m else None


def layout(tool_id, args, ds):
    """For a sys-partition or sys-format approval: {before, after} partition layouts, else None."""
    if tool_id not in ("sys-partition", "sys-format") or not isinstance(args, list):
        return None
    pos = [a for i, a in enumerate(args) if not a.startswith("-") and (i == 0 or args[i - 1] not in ("--table", "--part", "--fs", "--label"))]
    if not pos:
        return None
    target = pos[0]
    disk = next((d for d in ds or [] if d["path"] == target or any(p["path"] == target for p in d.get("parts") or [])), None)
    if disk:
        size = int(disk.get("size") or 0)
        now = [{"name": p.get("label") or p["name"], "size": int(p.get("size") or 0), **({"fs": p["fstype"]} if p.get("fstype") else {}),
                "_path": p["path"]} for p in disk.get("parts") or []]
        label = f"{disk['path']}" + (f" · {disk['model'].strip()}" if disk.get("model") else "")
    elif os.path.isfile(target):   # an image file: one block, as it is
        size = os.path.getsize(target)
        now = [{"name": os.path.basename(target), "size": size, "_path": target}]
        label = target
    else:
        return None
    if not size:
        return None
    if tool_id == "sys-partition":
        before = [dict(p, erased=True) for p in now]
        after, left = [], size
        for i, a in enumerate(args):
            if a == "--part" and i + 1 < len(args):
                bits = args[i + 1].split(":")
                n = size_of(bits[0], size)
                n = left if n is None else min(n, left)
                left -= n
                after.append({"name": bits[2] if len(bits) > 2 else f"part {len(after) + 1}", "size": n,
                              **({"fs": bits[1]} if len(bits) > 1 else {}), "isNew": True})
        if not after:
            return None
    else:
        fs = args[args.index("--fs") + 1] if "--fs" in args and args.index("--fs") + 1 < len(args) else None
        name = args[args.index("--label") + 1] if "--label" in args and args.index("--label") + 1 < len(args) else None
        before = [dict(p, erased=True) if p["_path"] == target else p for p in now]
        after = [({"name": name or p["name"], "size": p["size"], **({"fs": fs} if fs else {}), "isNew": True}
                  if p["_path"] == target else p) for p in now]
    clean = lambda ps: [{k: v for k, v in p.items() if k != "_path"} for p in ps]
    return {"before": {"label": label, "size": size, "parts": clean(before)}, "after": {"size": size, "parts": clean(after)}}


SHOWN = ("SHOWN: the owner sees the drives as a card (each disk's partitions, sizes, how full, where they're mounted"
         "{health}). Don't list them again; answer what they asked in a sentence or two.\n")


def line(c):
    """A drives card as history text."""
    out = ["[drives]"]
    for d in c["drives"][:8]:
        out.append(f"    {d['path']} {d.get('model') or ''} {d['size'] // 1024 ** 3}G" + (" (system)" if d.get("system") else "")
                   + (f" health {d['health']}" + (f" ({d['healthNote']})" if d.get("healthNote") else "") if d.get("health") else ""))
        for p in d["parts"][:12]:
            out.append(f"        {p['path']} {p.get('label') or ''} {p.get('fstype') or '-'} {p['size'] // 1024 ** 3}G"
                       + (f" used {p['used'] // 1024 ** 3}G of {p['size'] // 1024 ** 3}G ({round(100 * p['used'] / p['size'])}% full)"
                          if p.get("used") is not None and p["size"] else "")
                       + (f" → {', '.join(p['mounts'])}" if p["mounts"] else ""))
    return "\n".join(out)
