"""The Claude accounts this machine uses (the library behind `hull-accounts`; docs/claude.md → Accounts).

One file says which accounts exist and where each one lives: ~/.config/hull/accounts.toml (HULL_ACCOUNTS overrides the
path). Nothing about an account is written in the tools themselves, so the same tools run on any machine. Without a file
there is one account, "default": ~/.claude, tmux thread "claude", the desktop app's ~/.config/Claude.

    default = "main"            # the account a thread, hook or command uses when none is named
    [accounts.main]
    name    = "Main"            # how it is shown
    config  = "~/.claude"       # its Claude Code login (CLAUDE_CONFIG_DIR; the default account keeps ~/.claude itself)
    tmux    = "claude"          # its persistent thread's tmux session
    desktop = "~/.config/Claude"        # its desktop app's data folder (optional)
    org     = "…"               # its organisation id as the desktop app records it (optional)
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

HOME = Path(os.path.expanduser("~"))


@dataclass(frozen=True)
class Account:
    key: str
    name: str
    conf: Path          # the CLI login's config folder
    tmux: str
    desktop: Path | None = None
    org: str | None = None


def path() -> Path:
    return Path(os.environ.get("HULL_ACCOUNTS") or HOME / ".config" / "hull" / "accounts.toml")


def _p(text: str) -> Path:
    return Path(os.path.expanduser(text))


def load(file: Path | None = None) -> tuple[list[Account], str]:
    """([accounts], default key). A missing or unreadable file is the one-account default."""
    try:
        data = tomllib.loads((file or path()).read_text())
    except (OSError, tomllib.TOMLDecodeError):
        data = {}
    out = []
    for key, a in (data.get("accounts") or {}).items():
        out.append(Account(key=key, name=a.get("name") or key.capitalize(), conf=_p(a.get("config") or "~/.claude"),
                           tmux=a.get("tmux") or "claude", desktop=_p(a["desktop"]) if a.get("desktop") else None,
                           org=a.get("org") or None))
    if not out:
        out = [Account("default", "Default", HOME / ".claude", "claude", HOME / ".config" / "Claude")]
    default = data.get("default") if data.get("default") in [a.key for a in out] else out[0].key
    return out, default


ACCOUNTS, DEFAULT = load()
BY_KEY = {a.key: a for a in ACCOUNTS}


def keys() -> list[str]:
    return [a.key for a in ACCOUNTS]


def named(key: str | None) -> Account | None:
    return BY_KEY.get(key or "")


def key_for_conf(folder_name: str) -> str:
    """The account whose CLI login folder is called this (".claude", ".claude-second"); the folder's own name otherwise."""
    for a in ACCOUNTS:
        if a.conf.name == folder_name:
            return a.key
    return folder_name.removeprefix(".claude-").removeprefix(".claude") or DEFAULT


def main(argv: list[str]) -> int:
    """hull-accounts list | default | table | FIELD KEY  (field: name config tmux desktop org key)"""
    if not argv or argv[0] == "list":
        for a in ACCOUNTS:
            print(a.key + ("  (default)" if a.key == DEFAULT else ""))
        return 0
    if argv[0] == "table":   # key<TAB>name<TAB>desktop folder: for the window rules that name each Claude Desktop's tab
        for a in ACCOUNTS:
            print(f"{a.key}\t{a.name}\t{a.desktop or ''}")
        return 0
    if argv[0] == "default":
        print(DEFAULT)
        return 0
    if len(argv) == 2 and argv[0] in ("name", "config", "tmux", "desktop", "org", "key"):
        a = named(argv[1])
        if not a:
            print(f"hull-accounts: no account {argv[1]!r} (have: {', '.join(keys())})", file=__import__("sys").stderr)
            return 2
        v = {"name": a.name, "config": str(a.conf), "tmux": a.tmux, "desktop": a.desktop or "", "org": a.org or "", "key": a.key}[argv[0]]
        print(v)
        return 0
    print(__doc__.split("\n")[0], "\nusage:", main.__doc__.strip(), file=__import__("sys").stderr)
    return 2
