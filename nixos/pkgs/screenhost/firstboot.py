"""The login screen's side of first-boot onboarding: ask the root helper (hull-firstboot, nixos/pkgs/firstboot) to set the
user's password. One JSON line over its socket. The page never sees anything but ok / an error message."""
import json
import os
import socket

from greetd import GreetdError


def pending(sock: str, flag: str) -> bool:
    """True when this is the first boot: the helper's socket is there and the machine isn't onboarded yet."""
    return bool(sock) and os.path.exists(sock) and not os.path.exists(flag)


def _ask(sock: str, req: dict) -> dict:
    if not sock:
        raise GreetdError("first-boot setup is not enabled (start with --firstboot-sock)")
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(40)
    try:
        s.connect(sock)
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError as e:
        raise GreetdError(f"the first-boot helper isn't answering ({e})")
    finally:
        s.close()
    try:
        return json.loads(buf.decode() or "{}")
    except ValueError:
        raise GreetdError("the first-boot helper sent something unreadable")


def set_password(sock: str, password) -> None:
    r = _ask(sock, {"op": "set_password", "password": password})
    if not r.get("ok"):
        raise GreetdError(str(r.get("error") or "the password could not be set"))
