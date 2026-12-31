"""File actions as cards (@chris/ui/agent → ActionCard holding a FilesCard).

`fileop copy|move|rename|trash|restore` is an action card: running, it looks like the command running (and, for a big
copy or move, a bar: the agent watches the destination fill up, since agentd hands the output back only at the end);
done, it says what fileop said ("Copied report.pdf") and holds the files as chips (name, folder, size, Open, Show in
folder; a trashed one struck through), with agentd's Undo (`fileop undo <id>`). The files come from fileop's own
history entry for the action (the id it prints), so the card shows what really happened, not what was asked.

agentd runs commands from the home folder, so fileop's relative paths are resolved against it.
"""
import json
import os
import re
import subprocess

FILEOP = "/run/current-system/sw/bin/fileop"   # the agent service's PATH is Nix store paths only
HOME = os.path.expanduser("~")
SUBS = ("copy", "move", "rename", "trash", "restore")
ACTION_ID = re.compile(r"\((\d{8}-\d{6}-[0-9a-f]{4})\)")
BIG = 64 * 1024 * 1024   # a copy this size or more shows a bar
VERBS = {"copy": ("Copying", "Copied", "Couldn't copy"), "move": ("Moving", "Moved", "Couldn't move"),
         "rename": ("Renaming", "Renamed", "Couldn't rename"), "trash": ("Moving to the trash", "Moved to the trash",
                                                                    "Couldn't move it to the trash"),
         "restore": ("Restoring from the trash", "Restored", "Couldn't restore")}


def split(args):
    """fileop's arguments → (subcommand, its own arguments); options before it (--by X, --json) skipped."""
    a = list(args or [])
    while a and a[0].startswith("-"):
        a = a[2:] if a[0] == "--by" else a[1:]
    return (a[0], a[1:]) if a else (None, [])


def action(tool_id, args):
    """fileop copy|move|rename|trash|restore → that subcommand (an action card), else None."""
    if tool_id != "fileop" or not isinstance(args, list) or any(x in ("-h", "--help") for x in args):
        return None
    sub, rest = split(args)
    return sub if sub in SUBS and rest else None


def full(path):
    """A path as fileop resolves it: ~ expanded, relative to the home folder (agentd's working directory)."""
    p = os.path.expanduser(path)
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(HOME, p))


def tilde(path):
    return "~" + path[len(HOME):] if path == HOME or path.startswith(HOME + "/") else path


def paths(sub, args):
    """The paths named, without options: (sources, destination or None)."""
    _, rest = split(args)
    plain = [x for x in rest if not x.startswith("-")]
    if sub in ("copy", "move") and len(plain) >= 2:
        return plain[:-1], plain[-1]
    return plain, None


def labels(sub, args):
    """(running, done, failed) for the call, from its arguments."""
    run, done, failed = VERBS[sub]
    src, dest = paths(sub, args)
    what = os.path.basename(src[0].rstrip("/")) if len(src) == 1 else f"{len(src)} items"
    if sub == "restore":
        what = "1 item" if len(src) == 1 else f"{len(src)} items"
    where = f" to {tilde(full(dest))}" if dest else ""
    if sub == "trash":
        return run, f"Moved {what} to the trash", f"Couldn't move {what} to the trash"
    if sub == "rename" and len(src) >= 2:
        return f"Renaming {os.path.basename(src[0])}", f"Renamed {os.path.basename(src[0])} to {os.path.basename(src[1])}", \
            f"Couldn't rename {os.path.basename(src[0])}"
    return f"{run} {what}{where}", f"{done} {what}{where}", f"{failed} {what}"


def size(path, limit=20000):
    """Bytes at a path: a file's size, or a folder's (up to `limit` files counted); None when it isn't there."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not os.path.isdir(path) or os.path.islink(path):
        return st.st_size
    total, n = 0, 0
    for root, dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
            n += 1
            if n >= limit:
                return total
    return total


def targets(sub, args):
    """For a copy or move: [(source, where it lands)], resolved; [] for anything else."""
    if sub not in ("copy", "move"):
        return []
    src, dest = paths(sub, args)
    if not dest:
        return []
    d = full(dest)
    into = len(src) > 1 or os.path.isdir(d)
    return [(full(s), os.path.join(d, os.path.basename(full(s))) if into else d) for s in src]


def watch_total(sub, args):
    """A big copy or move worth a bar (not a move within one drive: that's a rename, done at once): its pairs and
    total bytes, else None."""
    pairs = targets(sub, args)
    if not pairs:
        return None
    if sub == "move":
        try:
            if all(os.stat(s).st_dev == os.stat(os.path.dirname(t) or "/").st_dev for s, t in pairs):
                return None
        except OSError:
            return None
    total = sum(size(s) or 0 for s, _ in pairs)
    return (pairs, total) if total >= BIG else None


def progress(pairs, total):
    """(fraction, words) of a copy under way: what has arrived at its targets so far."""
    done = sum(size(t) or 0 for _, t in pairs)
    frac = max(0.0, min(1.0, done / total)) if total else 0.0
    name = os.path.basename(pairs[0][0]) if len(pairs) == 1 else f"{len(pairs)} items"
    return frac, f"{human(done)} of {human(total)} · {name}"


def human(n):
    for unit in ("B", "K", "M", "G", "T"):
        if n < 1000 or unit == "T":
            return f"{n:.0f}{unit}" if unit == "B" or n >= 10 else f"{n:.1f}{unit}"
        n /= 1024


def entry(action_id, timeout=10):
    """fileop's history entry for an action id, else None."""
    exe = FILEOP if os.path.exists(FILEOP) else "fileop"
    out = subprocess.run([exe, "--json", "history", "-n", "50"], capture_output=True, text=True, timeout=timeout, check=True)
    return next((e for e in json.loads(out.stdout) if e.get("id") == action_id), None)


def chips(e):
    """A history entry's items as file chips (where each is now; a trashed one where it was)."""
    out = []
    for it in (e or {}).get("items") or []:
        if not isinstance(it, dict):
            continue
        trashed = e.get("op") == "trash"
        now = it.get("from") if trashed else it.get("to") or it.get("from")
        if not now:
            continue
        p = full(now)
        c = {"path": p}
        if not trashed:
            if os.path.isdir(p):
                c["kind"] = "folder"
            elif os.path.exists(p):
                c["kind"] = "file"
            n = size(p)
            if n is not None:
                c["size"] = n
        else:
            c["trashed"] = True
            t = it.get("trash")
            if t:   # the trashed file sits in …/Trash/files/<name>; its info file names it
                f = re.sub(r"/info/([^/]+)\.trashinfo$", r"/files/\1", t)
                n = size(f)
                if n is not None:
                    c["size"] = n
                    c["kind"] = "folder" if os.path.isdir(f) else "file"
        if it.get("from") and not trashed and e.get("op") in ("copy", "move", "rename"):
            c["from"] = full(it["from"])
        out.append(c)
    return out[:500]


def done_card(sub, args, ok, output, card_id, inner_id):
    """The action card once fileop has run: its own words for what it did, and the files as chips."""
    run, done, failed = labels(sub, args)
    c = {"kind": "action", "id": card_id, "label": run, "doneLabel": done, "failedLabel": failed,
         "state": "done" if ok else "failed", "tool": "fileop", "args": list(args), "output": output or ""}
    if not ok:
        return c
    m = ACTION_ID.search(output or "")
    said = (output or "").strip().splitlines()[0] if (output or "").strip() else ""
    said = ACTION_ID.sub("", said).strip()
    if said and sub != "rename":   # fileop's own summary ("Copied report.pdf"), with where it went (a rename's own
        # summary drops the old name: ours says both)
        _, dest = paths(sub, args)
        c["doneLabel"] = said + (f" to {tilde(full(dest))}" if sub == "copy" and dest and " to " not in said else "")
    if m:
        try:
            files = chips(entry(m.group(1)))
        except (OSError, ValueError, subprocess.SubprocessError):
            files = []
        if files:
            c["card"] = {"kind": "files", "id": inner_id, "files": files}
    return c


SHOWN = ("SHOWN: the owner sees what was done as a card with the files in it (Open, Show in folder) and Undo. Say it "
         "in a few words, or nothing more.\n")
