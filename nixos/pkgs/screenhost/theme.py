"""The theme step of first-run onboarding: the themes the desktop has (with four colours of each, for a preview) and
switching with the desktop's own `ui-theme`. The page names a theme; only a name from the list is ever run."""
import os
import subprocess
import tomllib

from greetd import GreetdError

SWATCH = ("desktop", "surface", "text", "focus")


def _root() -> str:
    return os.environ.get("DESIGN_SYSTEM") or os.path.expanduser("~/src/design-system")


def _read(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def themes(root: str | None = None) -> list[dict]:
    """[{name, scheme, colors: [4 hex strings]}], the default (the base tokens) first, the rest by name."""
    root = root or _root()
    base = _read(os.path.join(root, "tokens.toml")).get("color", {})
    out = [{"name": "mono", "scheme": "dark", "colors": [str(base.get(k, "")) for k in SWATCH]}]
    d = os.path.join(root, "themes")
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not fn.endswith(".toml") or fn[:-5] == "mono":
            continue
        t = _read(os.path.join(d, fn))
        c = {**base, **t.get("color", {})}
        out.append({"name": fn[:-5], "scheme": str(t.get("meta", {}).get("scheme", "dark")), "colors": [str(c.get(k, "")) for k in SWATCH]})
    return out


def active() -> str:
    try:
        with open(os.path.expanduser("~/.config/ui/theme")) as f:
            return f.read().strip() or "mono"
    except OSError:
        return "mono"


def listing() -> dict:
    return {"active": active(), "themes": themes()}


def set_theme(name, root: str | None = None) -> None:
    if name not in {t["name"] for t in themes(root)}:
        raise GreetdError(f"unknown theme: {name!r}")
    p = subprocess.run(["ui-theme", name], capture_output=True, text=True, timeout=90)
    if p.returncode != 0:
        raise GreetdError("the theme could not be switched")
