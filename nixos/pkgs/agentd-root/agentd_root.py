"""agentd-root — the local agent's only way to root: runs a declared system-admin command, nothing else.

A system service (root), socket-activated on /run/agentd-root.sock. The socket belongs to the owner (mode 600), and
each request is checked again here:
  - the caller is the owner's uid (SO_PEERCRED), from inside agentd's service (its cgroup), so the request came
    through agentd's gate, and so its approval (sys-partition, sys-format and sys-service are tier apply);
  - the command is one of ROOT_COMMANDS, run from the system's own copy in the Nix store (never a path the caller
    names, never a shell), with a clean environment;
  - the command's own dry run runs first, as root: if it refuses (the system disk, anything mounted, a protected
    service), nothing runs.
The commands check their rules again themselves when they run (nixos/pkgs/sysadmin/sysadmin.py).

Request (one JSON line): {"command": "sys-partition", "args": ["/dev/sdb", "--table", "gpt", "--part", "rest:linux"]}
Reply: {"status": "ok" | "failed" | "refused", "exit": N, "output": "...", "reason": "..."}
Every request is logged to the journal (journalctl -u agentd-root). docs/system-admin.md → agentd-root.
"""
import json
import os
import socket
import struct
import subprocess
import sys
import threading

ROOT_COMMANDS = {"sys-partition", "sys-format", "sys-service"}
DRY_RUN_FIRST = {"sys-partition": ["--dry-run"], "sys-format": ["--dry-run"], "sys-service": ["--dry-run"]}
CLEAN_ENV = {"PATH": "/run/current-system/sw/bin", "LANG": "C.UTF-8"}
TIMEOUT = 600


def log(msg):
    print(msg, flush=True)


def peer(conn):
    """(pid, uid) of the process on the other end."""
    pid, uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    return pid, uid


def cgroup_of(pid, proc="/proc"):
    try:
        return open(f"{proc}/{pid}/cgroup").read().strip().split("::", 1)[-1]
    except OSError:
        return ""


def check(req, uid, cgroup, owner_uid, unit="agentd.service"):
    """(command, args) or raises ValueError with the reason."""
    if uid != owner_uid:
        raise ValueError(f"uid {uid} isn't the owner's")
    if not (cgroup.endswith("/" + unit) or f"/{unit}/" in cgroup):
        raise ValueError(f"only through agentd (its gate and approval); this came from {cgroup or 'an unknown process'} "
                         "(the owner can use sudo directly)")
    if not isinstance(req, dict) or set(req) - {"command", "args"}:
        raise ValueError('send {"command": ..., "args": [...]}')
    cmd, args = req.get("command"), req.get("args", [])
    if cmd not in ROOT_COMMANDS:
        raise ValueError(f"{cmd!r} isn't one of {', '.join(sorted(ROOT_COMMANDS))}")
    if not (isinstance(args, list) and all(isinstance(a, str) for a in args)) or len(args) > 64:
        raise ValueError("args is a list of strings")
    if any("\0" in a or "\n" in a for a in args):
        raise ValueError("an argument with a NUL or newline")
    return cmd, args


def run(bindir, cmd, args, runner=subprocess.run):
    """Dry run first (as root); then the real thing. Returns the reply."""
    exe = os.path.join(bindir, cmd)
    dry = runner([exe, *DRY_RUN_FIRST[cmd], *[a for a in args if a != "--dry-run"]], capture_output=True, text=True,
                 env=CLEAN_ENV, timeout=60, stdin=subprocess.DEVNULL)
    if dry.returncode != 0:
        return {"status": "refused", "exit": dry.returncode, "reason": "its dry run refuses (as root)",
                "output": (dry.stdout + dry.stderr)[-4000:]}
    if "--dry-run" in args:
        return {"status": "ok", "exit": 0, "output": dry.stdout[-64000:]}
    r = runner([exe, *args], capture_output=True, text=True, env=CLEAN_ENV, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    return {"status": "ok" if r.returncode == 0 else "failed", "exit": r.returncode,
            "output": (r.stdout + r.stderr)[-64000:]}


def handle(conn, bindir, owner_uid):
    with conn:
        pid, uid = peer(conn)
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 65536:
            chunk = conn.recv(65536)
            if not chunk:
                break
            buf += chunk
        try:
            req = json.loads(buf)
            cmd, args = check(req, uid, cgroup_of(pid), owner_uid)
            log(f"pid {pid}: {cmd} {json.dumps(args)}")
            reply = run(bindir, cmd, args)
        except (ValueError, json.JSONDecodeError) as e:
            reply = {"status": "refused", "reason": str(e)}
        except subprocess.TimeoutExpired:
            reply = {"status": "failed", "reason": f"stopped after {TIMEOUT} s"}
        log(f"pid {pid}: {reply['status']}" + (f" ({reply.get('reason')})" if reply.get("reason") else ""))
        conn.sendall((json.dumps(reply) + "\n").encode())


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="agentd-root")
    ap.add_argument("--owner-uid", type=int, required=True)
    ap.add_argument("--commands", required=True, help="the folder holding the sys-* commands (the Nix store)")
    ap.add_argument("--socket", help="listen here instead of systemd's socket (tests)")
    a = ap.parse_args(argv)
    if os.environ.get("LISTEN_FDS") == "1" and not a.socket:
        srv = socket.socket(fileno=3)
    else:
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if os.path.exists(a.socket):
            os.unlink(a.socket)
        srv.bind(a.socket)
        os.chmod(a.socket, 0o600)
        srv.listen()
    log(f"agentd-root: {', '.join(sorted(ROOT_COMMANDS))} from {a.commands}, for uid {a.owner_uid}")
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle, args=(conn, a.commands, a.owner_uid), daemon=True).start()


if __name__ == "__main__":
    main(sys.argv[1:])
