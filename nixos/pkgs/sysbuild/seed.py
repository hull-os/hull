"""Seed the Nix store from npm's and cargo's own caches, so the apps' packages and crates don't download again
(docs/system-service.md → Offline builds).

The apps' packages fetch each npm package on its own (nixpkgs importNpmLock: `fetchurl { url = resolved; hash =
integrity; }`), so a package's store path depends only on its tarball's name and sha512. npm keeps the same tarballs in
~/.npm/_cacache, addressed by that sha512. For every package a lockfile lists whose store path is missing but whose
tarball is in npm's cache, add it to the store (`nix-store --add-fixed sha512`: Nix checks the hash itself, so a wrong
file can't get in). Then the build finds it there and downloads only what neither has.

Crates the same way: nixpkgs' importCargoLock fetches `crate-<name>-<version>.tar.gz` checked by Cargo.lock's sha256,
and cargo keeps the identical `.crate` files in ~/.cargo/registry/cache/<registry>/<name>-<version>.crate.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile

STORE = "/nix/store"
B32 = "0123456789abcdfghijklmnpqrsvwxyz"  # Nix's base-32 alphabet


def nix_base32(data: bytes) -> str:
    n = len(data) * 8 // 5 + (1 if len(data) * 8 % 5 else 0)
    out = []
    for i in range(n - 1, -1, -1):
        b = i * 5
        j, k = divmod(b, 8)
        c = data[j] >> k
        if j + 1 < len(data):
            c |= data[j + 1] << (8 - k)
        out.append(B32[c & 0x1F])
    return "".join(out)


def fixed_path(hash_hex: str, name: str, algo: str = "sha512") -> str:
    """The store path of a flat fixed-output file called `name` (what fetchurl with that hash makes)."""
    inner = hashlib.sha256(f"fixed:out:{algo}:{hash_hex}:".encode()).hexdigest()
    s = f"output:out:sha256:{inner}:{STORE}:{name}"
    h = hashlib.sha256(s.encode()).digest()
    folded = bytearray(20)  # compress the 32-byte hash to 20 bytes (Nix's compressHash)
    for i, byte in enumerate(h):
        folded[i % 20] ^= byte
    return f"{STORE}/{nix_base32(bytes(folded))}-{name}"


def wanted(lockfile: str) -> list[tuple[str, str]]:
    """(sha512 hex, tarball name) for every fetched package in a package-lock.json."""
    with open(lockfile) as f:
        lock = json.load(f)
    out = []
    for key, p in (lock.get("packages") or {}).items():
        url, integrity = p.get("resolved"), p.get("integrity")
        if not key or not url or not integrity or not url.startswith(("http://", "https://")):
            continue
        for part in integrity.split():
            if part.startswith("sha512-"):
                out.append((base64.b64decode(part[7:]).hex(), url.rsplit("/", 1)[-1].split("?")[0]))
                break
    return out


def crates(cargo_lock: str) -> list[tuple[str, str, str]]:
    """(sha256 hex, store name, cargo cache file name) for every crates.io crate in a Cargo.lock."""
    out, cur = [], {}
    with open(cargo_lock) as f:
        for line in f.read().splitlines() + ["[[package]]"]:
            if line.startswith("[[package]]"):
                if cur.get("checksum") and "crates.io-index" in cur.get("source", ""):
                    n, v = cur["name"], cur["version"]
                    out.append((cur["checksum"], f"crate-{n}-{v}.tar.gz", f"{n}-{v}.crate"))
                cur = {}
            elif " = " in line:
                k, v = line.split(" = ", 1)
                cur[k.strip()] = v.strip().strip('"')
    return out


def add(items: list[tuple[str, str]], algo: str) -> tuple[int, int]:
    """Add (source file, store name) pairs as flat fixed-output paths. Returns (added, refused)."""
    added = 0
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(0, len(items), 100):  # a batch per call
            files = []
            for n, (src, name) in enumerate(items[i:i + 100]):
                d = os.path.join(tmp, str(i + n))
                os.makedirs(d)
                shutil.copyfile(src, os.path.join(d, name))
                files.append(os.path.join(d, name))
            r = subprocess.run(["nix-store", "--add-fixed", algo, *files], capture_output=True, text=True, timeout=600)
            added += len([l for l in r.stdout.splitlines() if l.startswith(STORE)])
    return added, len(items) - added


def seed(lockfiles: list[str], npm_cache: str, cargo_locks: list[str] = (), cargo_cache: str = "") -> dict:
    """Add what's missing from the store and present in npm's / cargo's caches.
    Returns {there, added, missing} (counted over both)."""
    there = missing = 0
    npm_todo, cargo_todo, seen = [], [], set()
    for lf in lockfiles:
        if not os.path.isfile(lf):
            continue
        for hx, name in wanted(lf):
            path = fixed_path(hx, name)
            if path in seen:
                continue
            seen.add(path)
            if os.path.exists(path):
                there += 1
                continue
            cached = os.path.join(npm_cache, "content-v2", "sha512", hx[:2], hx[2:4], hx[4:])
            if os.path.isfile(cached):
                npm_todo.append((cached, name))
            else:
                missing += 1
    registries = [os.path.join(cargo_cache, d) for d in os.listdir(cargo_cache)] if os.path.isdir(cargo_cache) else []
    for cl in cargo_locks:
        if not os.path.isfile(cl):
            continue
        for hx, name, file in crates(cl):
            path = fixed_path(hx, name, "sha256")
            if path in seen:
                continue
            seen.add(path)
            if os.path.exists(path):
                there += 1
                continue
            cached = next((os.path.join(r, file) for r in registries if os.path.isfile(os.path.join(r, file))), None)
            if cached:
                cargo_todo.append((cached, name))
            else:
                missing += 1
    a1, r1 = add(npm_todo, "sha512")
    a2, r2 = add(cargo_todo, "sha256")
    return {"there": there, "added": a1 + a2, "missing": missing + r1 + r2}
