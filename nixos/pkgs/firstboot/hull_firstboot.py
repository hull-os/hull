#!/usr/bin/env python3
"""hull-firstboot — the one thing first-boot onboarding needs root for: giving the user their password.

Run by systemd for each connection to /run/hull-firstboot.sock (socket activation, Accept=yes): stdin and stdout are
the connection. One JSON line in, one JSON line out:
    {"op": "status"}                          -> {"ok": true, "onboarded": false}
    {"op": "set_password", "password": "…"}   -> {"ok": true}   (sets it, then marks the machine onboarded)
It only works until the machine is onboarded (the flag file exists): hull-firstboot-done stops the socket then, and this
program refuses anyway. The socket belongs to the `greeter` user (the login screen), 0660.

    hull-firstboot --user NAME [--flag FILE] [--chpasswd CMD]

tier: apply
touches: secrets
run-by: systemd (hull-firstboot.socket)
see: docs/iso.md → First boot
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys

MIN, MAX = 8, 128


class Refused(Exception):
    pass


def check_password(pw) -> str:
    if not isinstance(pw, str):
        raise Refused("the password must be text")
    if len(pw) < MIN:
        raise Refused(f"the password needs at least {MIN} characters")
    if len(pw) > MAX:
        raise Refused(f"the password can be at most {MAX} characters")
    if any(c in pw for c in "\n\r\0"):
        raise Refused("the password can't contain a line break")
    return pw


def set_password(user: str, pw: str, flag: str, chpasswd: list[str]) -> None:
    """Set the user's password and mark the machine onboarded; refuse if it already is. Serialised by a lock."""
    check_password(pw)
    os.makedirs(os.path.dirname(flag), exist_ok=True)
    with open(flag + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.exists(flag):
            raise Refused("this machine is already set up")
        p = subprocess.run(chpasswd, input=f"{user}:{pw}\n", text=True, capture_output=True, timeout=30)
        if p.returncode != 0:
            raise Refused("the password could not be set")
        with open(flag, "w") as f:
            f.write("onboarded\n")
        os.chmod(flag, 0o644)


def handle(line: str, user: str, flag: str, chpasswd: list[str]) -> dict:
    try:
        req = json.loads(line)
        op = req.get("op")
        if op == "status":
            return {"ok": True, "onboarded": os.path.exists(flag)}
        if op == "set_password":
            set_password(user, req.get("password"), flag, chpasswd)
            return {"ok": True}
        return {"ok": False, "error": "unknown request"}
    except Refused as e:
        return {"ok": False, "error": str(e)}
    except (ValueError, AttributeError):
        return {"ok": False, "error": "bad request"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", required=True)
    ap.add_argument("--flag", default="/var/lib/hull/onboarded")
    ap.add_argument("--chpasswd", default="chpasswd")
    a = ap.parse_args()
    line = sys.stdin.readline(4096)
    print(json.dumps(handle(line, a.user, a.flag, a.chpasswd.split())), flush=True)


if __name__ == "__main__":
    main()
