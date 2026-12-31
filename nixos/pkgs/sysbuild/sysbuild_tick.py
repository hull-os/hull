"""sysbuild-tick — ask sysbuildd for a job from a timer (root, from the Nix store): `sysbuild-tick cleanup`.
The timers' side of the queue (docs/system-service.md); the owner and agents use the `sysbuild` command instead."""

import json
import socket
import sys

SOCKET = "/run/sysbuild/sysbuild.sock"
JOBS = {"cleanup": {"kind": "cleanup", "by": "sysbuild", "why": "weekly cleanup (timer)"}}


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in JOBS:
        print(f"usage: sysbuild-tick {'|'.join(JOBS)}", file=sys.stderr)
        return 2
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(15)
    s.connect(SOCKET)
    s.sendall((json.dumps({"op": "submit", "request": JOBS[sys.argv[1]]}) + "\n").encode())
    r = json.loads(s.makefile().readline())
    print(json.dumps(r))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
