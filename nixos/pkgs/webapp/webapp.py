"""webapp — a hosted web page as its own desktop app: a plain GTK 4 window with a WebKit view, no browser around it.

  webapp --url URL --class NAME [--name TITLE] [--glass] [--debug]

--class is the window class (hyprtabs' tab name and icon, Hyprland rules) and names the data folder
~/.local/share/webapp/NAME (cookies, local storage, cache), so sign-ins survive restarts. Pages on the URL's own
host open in the window; links to other hosts go to the default browser. Back / forward: Alt+←/→ or the mouse's side
buttons; Ctrl+R reload; Ctrl+L copies the page's address. When the site can't be reached, an offline page in the
current theme's colours (from `ui-theme colors`) with a retry button.
"""
import argparse
import html
import json
import os
import shutil
import subprocess
import sys
import warnings
from urllib.parse import urlsplit

import gi

warnings.filterwarnings("ignore", category=DeprecationWarning)
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gio, GLib, Gtk, WebKit  # noqa: E402

DEFAULT = {"color.desktop": "#000000", "color.text": "#e0e0e0", "color.text_dim": "#808080",
           "color.hover": "#202020", "color.border": "#303030"}


def theme():
    """The current theme's colours by id; the defaults when ui-theme isn't there (it lives in ~/.local/bin)."""
    exe = shutil.which("ui-theme") or os.path.expanduser("~/.local/bin/ui-theme")
    try:
        out = subprocess.run([exe, "colors"], capture_output=True, text=True, timeout=3).stdout
        return {**DEFAULT, **{c["id"]: c["value"] for c in json.loads(out)}}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return dict(DEFAULT)


def glass_css():
    """The glass elevation ladder for a hosted page of ours (the design-system's `:root[data-glass]` block, tokens [glass]):
    the lower layers become see-through, in the page's own theme colours. The alphas come from ui-build's tokens.sh."""
    alpha = {}
    try:
        with open(os.path.expanduser("~/.config/ui/build/tokens.sh")) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k.startswith("UI_GLASS_"):
                    alpha[k[9:].lower()] = round(float(v) * 100)
    except (OSError, ValueError):
        return ""
    base = {"background": "desktop", "muted": "bar", "card": "surface-dim", "secondary": "surface"}
    vars_ = "".join(f"--color-{n}: color-mix(in srgb, var(--color-{b}) {alpha[n]}%, transparent) !important;"
                    for n, b in base.items() if n in alpha)
    return f":root {{ {vars_} }} html, body {{ background: var(--color-background) !important; }}"


def site(uri):
    """The host a page is on. Only the URL's own host stays in the window: a shared suffix (vercel.app,
    github.io) is many people's sites, so it is no sign of the same app."""
    return (urlsplit(uri).hostname or "").lower()


def offline_page(title, url, error, c):
    t = html.escape(title)
    return f"""<!doctype html><meta charset="utf-8"><title>{t}</title>
<style>
  html, body {{ margin: 0; height: 100%; background: {c['color.desktop']}; color: {c['color.text']};
    font: 13px Inter, sans-serif; }}
  body {{ display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; }}
  p {{ margin: 0; color: {c['color.text_dim']}; }}
  button {{ all: unset; margin-top: 8px; padding: 6px 14px; border: 1px solid {c['color.border']}; cursor: pointer; }}
  button:hover {{ background: {c['color.hover']}; }}
</style>
<div>{t} can't be reached</div>
<p>{html.escape(url)}</p><p>{html.escape(error)}</p>
<button onclick="location.href={json.dumps(url)}">Try again</button>"""


class App:
    def __init__(self, gapp, args):
        self.args = args
        self.home = site(args.url)
        self.colours = theme()
        data = os.path.join(GLib.get_user_data_dir(), "webapp", args.cls)
        cache = os.path.join(GLib.get_user_cache_dir(), "webapp", args.cls)
        session = WebKit.NetworkSession.new(data, cache)
        session.get_cookie_manager().set_persistent_storage(os.path.join(data, "cookies.sqlite"),
                                                            WebKit.CookiePersistentStorage.SQLITE)
        view = WebKit.WebView(network_session=session)
        s = view.get_settings()
        s.set_enable_developer_extras(args.debug)
        s.set_enable_back_forward_navigation_gestures(True)
        bg = Gdk.RGBA()
        bg.parse(self.colours["color.desktop"])
        if args.glass:
            # see-through: the page's lower layers are translucent (glass_css), and GTK paints no grey under it
            bg = Gdk.RGBA(0, 0, 0, 0)
            css = Gtk.CssProvider()
            css.load_from_data(b"window, window.background { background: transparent; }")
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_USER)
            view.get_user_content_manager().add_style_sheet(WebKit.UserStyleSheet(
                glass_css(), WebKit.UserContentInjectedFrames.TOP_FRAME, WebKit.UserStyleLevel.USER, None, None))
        view.set_background_color(bg)
        view.connect("decide-policy", self.on_policy)
        view.connect("load-failed", self.on_failed)
        view.connect("notify::title", lambda v, _p: self.win.set_title(v.get_title() or args.name))
        view.connect("web-process-terminated", lambda v, _r: v.reload())
        if not args.debug:
            view.connect("context-menu", self.on_menu)
        self.view = view

        win = Gtk.ApplicationWindow(application=gapp, title=args.name)
        win.set_default_size(1280, 800)
        win.set_decorated(False)  # Hyprland draws no frame anyway; this keeps GTK from adding its own
        win.set_child(view)
        self.win = win
        self.keys(win)
        view.load_uri(args.url)
        win.present()

    def keys(self, win):
        ctl = Gtk.EventControllerKey()
        ctl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctl.connect("key-pressed", self.on_key)
        win.add_controller(ctl)
        click = Gtk.GestureClick(button=0)  # the mouse's side buttons: 8 back, 9 forward
        click.connect("pressed", self.on_click)
        win.add_controller(click)

    def on_key(self, _ctl, key, _code, state):
        alt = state & Gdk.ModifierType.ALT_MASK
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        if alt and key == Gdk.KEY_Left:
            self.view.go_back()
        elif alt and key == Gdk.KEY_Right:
            self.view.go_forward()
        elif (ctrl and key in (Gdk.KEY_r, Gdk.KEY_R)) or key == Gdk.KEY_F5:
            self.view.reload()
        elif ctrl and key in (Gdk.KEY_l, Gdk.KEY_L):
            self.win.get_clipboard().set(self.view.get_uri() or self.args.url)
        elif ctrl and key in (Gdk.KEY_q, Gdk.KEY_Q, Gdk.KEY_w, Gdk.KEY_W):
            self.win.close()
        else:
            return False
        return True

    def on_click(self, gesture, _n, _x, _y):
        b = gesture.get_current_button()
        if b == 8:
            self.view.go_back()
        elif b == 9:
            self.view.go_forward()

    def on_policy(self, _view, decision, kind):
        if kind not in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            return False
        uri = decision.get_navigation_action().get_request().get_uri()
        scheme = urlsplit(uri).scheme
        if scheme in ("about", "data", "blob") or (scheme in ("http", "https") and site(uri) == self.home):
            if kind == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION:  # target=_blank on our own site: stay here
                decision.ignore()
                self.view.load_uri(uri)
                return True
            return False
        decision.ignore()  # another site (or mailto: …): the default browser / handler
        Gio.AppInfo.launch_default_for_uri_async(uri, None, None, None, None)
        return True

    def on_failed(self, view, _event, uri, error):
        if error.matches(WebKit.NetworkError.quark(), WebKit.NetworkError.CANCELLED) or \
                error.matches(WebKit.PolicyError.quark(), WebKit.PolicyError.FRAME_LOAD_INTERRUPTED_BY_POLICY_CHANGE):
            return False
        view.load_alternate_html(offline_page(self.args.name, uri, error.message, self.colours), uri, None)
        return True

    def on_menu(self, _view, menu, _hit):
        # keep the page's own actions (copy, open link …), drop the browser-ish ones
        keep = {WebKit.ContextMenuAction.COPY, WebKit.ContextMenuAction.CUT, WebKit.ContextMenuAction.PASTE,
                WebKit.ContextMenuAction.SELECT_ALL, WebKit.ContextMenuAction.COPY_LINK_TO_CLIPBOARD,
                WebKit.ContextMenuAction.COPY_IMAGE_TO_CLIPBOARD, WebKit.ContextMenuAction.COPY_IMAGE_URL_TO_CLIPBOARD,
                WebKit.ContextMenuAction.GO_BACK, WebKit.ContextMenuAction.GO_FORWARD, WebKit.ContextMenuAction.RELOAD}
        for item in list(menu.get_items()):
            if item.get_stock_action() not in keep:
                menu.remove(item)
        return menu.get_n_items() == 0  # nothing left: no menu at all


def main():
    ap = argparse.ArgumentParser(description="a hosted web page as its own desktop app")
    ap.add_argument("--url", required=True, help="the page to open (http or https)")
    ap.add_argument("--class", dest="cls", required=True, help="window class and data folder name, e.g. docs")
    ap.add_argument("--name", default="", help="window title until the page sets one (default: the class)")
    ap.add_argument("--glass", action="store_true", help="a see-through window: for pages of ours on the design system")
    ap.add_argument("--debug", action="store_true", help="web inspector (right-click → Inspect)")
    args = ap.parse_args()
    if urlsplit(args.url).scheme not in ("http", "https"):
        sys.exit("webapp: --url must be http or https")
    if not args.cls.replace("-", "").replace("_", "").isalnum():
        sys.exit("webapp: --class may hold letters, digits, - and _ only")
    args.name = args.name or args.cls
    # Wayland app_id (Hyprland's window class) comes from the program name when the app has no id
    GLib.set_prgname(args.cls)
    GLib.set_application_name(args.name)
    gapp = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    holder = {}
    gapp.connect("activate", lambda a: holder.setdefault("app", App(a, args)))
    sys.exit(gapp.run([]))


if __name__ == "__main__":
    main()
