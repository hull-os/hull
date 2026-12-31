"""The harness step of first-run onboarding (in the user's session): is a harness installed and signed in, and start its own
login. Only the harnesses listed here, only the commands listed here; the page names a harness, never a command.
Signing in is the harness's own flow: it opens the browser (this machine's own, by xdg-open) and the page it shows hands the
result back to the harness through a local address, so no terminal is needed. For the case where the browser does not open,
`window` shows the same sign-in in a terminal window with its link (and, for Codex, a device code). No credential ever passes
through this program or the page, and nothing is written for the harness."""
import json
import os
import shutil
import subprocess

from greetd import GreetdError

HARNESSES = {
    "claude": {
        "name": "Claude Code",
        "binary": "claude",
        "status": ["claude", "auth", "status", "--json"],
        "login": ["claude", "auth", "login"],
        "login_window": ["kitty", "--title", "Sign in to Claude Code", "claude", "auth", "login"],
    },
    # `codex login status` prints "Not logged in" and exits 1 when signed out, exits 0 when signed in. `codex login` opens the
    # browser and waits for it on a local address; the window form uses --device-auth: a code and a link in the terminal, which
    # works even when the browser is not on this machine.
    "codex": {
        "name": "Codex",
        "binary": "codex",
        "status": ["codex", "login", "status"],
        "exit_status": True,
        "login": ["codex", "login"],
        "login_window": ["kitty", "--title", "Sign in to Codex", "codex", "login", "--device-auth"],
    },
    # Gemini CLI has no login or status command: the sign-in is a screen inside its own interface ("Sign in with Google": the
    # browser, or a code to paste), so it always opens in a terminal. It keeps the sign-in as ~/.gemini/oauth_creds.json; signed in
    # = that file exists (a user who gives it an API key instead shows as not signed in here). Only its existence is checked, it
    # is never opened.
    "gemini": {
        "name": "Gemini CLI",
        "binary": "gemini",
        "signed_in_file": "~/.gemini/oauth_creds.json",
        "login": ["gemini"],
        "login_window": ["kitty", "--title", "Sign in to Gemini CLI", "gemini"],
        "window_only": True,
    },
    # OpenCode: `opencode auth list --format json` prints [] when signed out and the signed-in integrations as a list when
    # signed in (checked against OpenCode 2.3.0 signed out; the signed-in shape is not checked here). --standalone runs its
    # own server for the one command, so the managed service isn't started. Its sign-in is a picker in the terminal, so it
    # opens in one.
    "opencode": {
        "name": "OpenCode",
        "binary": "opencode",
        "status": ["opencode", "auth", "list", "--format", "json", "--standalone"],
        "json_list": True,
        "login": ["opencode", "auth", "login"],
        "login_window": ["kitty", "--title", "Sign in to OpenCode", "opencode", "auth", "login"],
        "window_only": True,
    },
}


def _known(id_):
    h = HARNESSES.get(id_)
    if not h:
        raise GreetdError(f"unknown harness: {id_!r}")
    return h


def status(id_) -> dict:
    """{installed, signed_in}: installed = its program is on PATH; signed_in = its own status command says so. A harness that
    signs in only in a terminal adds window_only, so the welcome says "the window that opened", not "the browser page"."""
    h = _known(id_)
    if not shutil.which(h["binary"]):
        return {"installed": False, "signed_in": False}
    if "signed_in_file" in h:
        st = {"installed": True, "signed_in": os.path.exists(os.path.expanduser(h["signed_in_file"]))}
        if h.get("window_only"):
            st["window_only"] = True
        return st
    try:
        p = subprocess.run(h["status"], capture_output=True, text=True, timeout=8)
        if h.get("json_list"):
            signed = p.returncode == 0 and bool(json.loads(p.stdout or "[]"))
        else:
            signed = p.returncode == 0 if h.get("exit_status") else bool(json.loads(p.stdout or "{}").get("loggedIn"))
    except subprocess.TimeoutExpired:
        # offline, the status command can wait on the network: say it could not be checked, not "checking" forever
        return {"installed": True, "signed_in": False, "unchecked": True}
    except (OSError, ValueError, subprocess.SubprocessError):
        signed = False
    st = {"installed": True, "signed_in": signed}
    if h.get("window_only"):
        st["window_only"] = True
    return st


_running = {}   # harness id -> the sign-in process still waiting for the browser


def _log_path(id_) -> str:
    return os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "hull", f"login-{id_}.log")


def login(id_, window=False) -> None:
    """Start the harness's own sign-in. Without `window` nothing is shown but the browser page (the sign-in's own output goes
    to a log file); with `window` it runs in a terminal the user can read and answer in."""
    h = _known(id_)
    window = window or h.get("window_only", False)
    argv = h["login_window"] if window else h["login"]
    if not shutil.which(h["binary"]) or not shutil.which(argv[0]):
        raise GreetdError(f"{h['name']} isn't installed here")
    old = _running.pop(id_, None)
    if old is not None and old.poll() is None:
        old.terminate()   # a second click starts over: the old one still holds its local address
    if window:
        subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    path = _log_path(id_)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as log:
        _running[id_] = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)


def welcomed_flag() -> str:
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "hull", "welcomed")


def finish() -> None:
    """The welcome is done (or skipped): it doesn't open again."""
    p = welcomed_flag()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write("welcomed\n")


APPS = {"assistant": ["assistant"], "terminal": ["kitty"]}


def open_app(id_) -> None:
    """Open one of the few apps the welcome window offers (a fixed list, never a command from the page)."""
    argv = APPS.get(id_)
    if not argv:
        raise GreetdError(f"unknown app: {id_!r}")
    if not shutil.which(argv[0]):
        raise GreetdError(f"{id_} isn't installed here")
    subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
