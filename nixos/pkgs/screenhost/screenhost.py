"""screenhost — shows a screen bundle (a static web page from @chris/ui/screens) full-screen, with a message bridge to
this process. A GTK 4 layer-shell window (full-screen window where there is no layer-shell, e.g. cage) with a
WebKit view, the way the bar is drawn. Runs from the Nix store as any user: nothing is read from ~/.config.

  screenhost --bundle DIR [--greetd] [--user NAME] [--theme CSS] [--layer background] [--hash H] [--windowed | --fullscreen] [--debug]

DIR holds index.html. The page gets `window.host`:
  host.call(type, data) → Promise   ask this process (below); resolves with {ok, value} or {ok: false, error}
  host.on(type, fn)                 listen for what this process pushes
Calls: ping · info {greetd, layer_shell, user, theme} · quit · power {action: restart|poweroff} · greetd.begin {user} · greetd.respond {answer} ·
greetd.start {cmd} · greetd.cancel. The greetd calls need --greetd (greetd's socket is $GREETD_SOCK).
The page cannot leave its bundle: any navigation to a non-file address is refused. A crashed page exits non-zero.

tier: apply
touches: secrets
run-by: greetd (the login greeter); onboarding runs it in the user's session
see: docs/screenhost.md
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import warnings

import gi

warnings.filterwarnings("ignore", category=DeprecationWarning)
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gio, GLib, Gtk, WebKit  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell as LayerShell  # noqa: E402
except (ValueError, ImportError):
    LayerShell = None

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import firstboot  # noqa: E402
import harness  # noqa: E402
import model  # noqa: E402
import theme  # noqa: E402
from greetd import GreetdError, Login  # noqa: E402

# runs before the page: the page's whole view of this process
SHIM = """
(() => {
  let seq = 0; const pending = {}, listeners = {};
  window.host = {
    call(type, data) {
      return new Promise((resolve) => {
        const id = ++seq; pending[id] = resolve;
        window.webkit.messageHandlers.host.postMessage(JSON.stringify({ id, type, data }));
      });
    },
    on(type, fn) { (listeners[type] ||= []).push(fn); },
    _reply(id, value) { const r = pending[id]; delete pending[id]; if (r) r(value); },
    _emit(type, data) { (listeners[type] || []).forEach((f) => f(data)); },
  };
})();
"""


class Host:
    def __init__(self, app, args):
        self.app, self.args = app, args
        self.login = Login(os.environ["GREETD_SOCK"]) if args.greetd else None
        self.wins = []
        self.background = args.layer == "background"
        self.layer = LayerShell is not None and LayerShell.is_supported() and not args.windowed and not args.fullscreen
        mons = Gdk.Display.get_default().get_monitors()
        # a window (not a layer) is one window on the monitor the compositor picks: no covers for the others
        for i in range(max(mons.get_n_items(), 1) if self.layer else 1):
            # the first monitor carries the page and the keyboard; the others are plain black covers.
            # A background layer (the wallpaper) has no keyboard and shows its page on every monitor.
            self.add_window(mons.get_item(i) if mons.get_n_items() else None, page=(i == 0 or self.background))

    def add_window(self, mon, page):
        win = Gtk.Window(application=self.app, title="screenhost")
        if self.layer:
            LayerShell.init_for_window(win)
            LayerShell.set_namespace(win, "wallpaper" if self.background else "screenhost")
            LayerShell.set_layer(win, LayerShell.Layer.BACKGROUND if self.background else LayerShell.Layer.OVERLAY)
            if mon is not None:
                LayerShell.set_monitor(win, mon)
            for e in (LayerShell.Edge.TOP, LayerShell.Edge.BOTTOM, LayerShell.Edge.LEFT, LayerShell.Edge.RIGHT):
                LayerShell.set_anchor(win, e, True)
            LayerShell.set_exclusive_zone(win, -1)
            LayerShell.set_keyboard_mode(win, LayerShell.KeyboardMode.EXCLUSIVE if page and not self.background else LayerShell.KeyboardMode.NONE)
        elif page:
            if self.args.windowed:
                win.set_default_size(1280, 720)
            else:
                win.fullscreen()
        win.set_child(self.make_view() if page else Gtk.Box())
        win.present()
        self.wins.append(win)

    def make_view(self):
        ucm = WebKit.UserContentManager()
        ucm.add_script(WebKit.UserScript.new(SHIM, WebKit.UserContentInjectedFrames.TOP_FRAME, WebKit.UserScriptInjectionTime.START, None, None))
        if self.args.theme and os.path.exists(self.args.theme):
            with open(self.args.theme) as f:
                css = f.read()
            ucm.add_style_sheet(WebKit.UserStyleSheet.new(css, WebKit.UserContentInjectedFrames.TOP_FRAME, WebKit.UserStyleLevel.USER, None, None))
        ucm.register_script_message_handler("host", None)
        ucm.connect("script-message-received::host", lambda u, v: self.on_message(view, v))
        view = WebKit.WebView(user_content_manager=ucm)
        s = view.get_settings()
        s.set_enable_developer_extras(self.args.debug)
        s.set_allow_file_access_from_file_urls(True)  # a bundle's module scripts load from file://
        s.set_allow_universal_access_from_file_urls(True)
        view.connect("context-menu", lambda *_: True)
        view.connect("decide-policy", self.on_policy)
        view.connect("web-process-terminated", self.on_crash)
        view.set_background_color(Gdk.RGBA(0, 0, 0, 1))
        self.view = view
        view.load_uri("file://" + os.path.join(os.path.realpath(self.args.bundle), "index.html") + (("#" + self.args.hash) if self.args.hash else ""))
        return view

    def on_policy(self, _view, decision, kind):
        if kind in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri = decision.get_navigation_action().get_request().get_uri()
            if not uri.startswith(("file://", "about:", "data:")):
                decision.ignore()
                return True
        return False

    def on_crash(self, _view, reason):
        print(f"screenhost: the page died ({reason.value_nick})", file=sys.stderr)
        os._exit(3)  # non-zero: greetd's greeter command fails and the fallback takes over

    # page → us (handlers run off the UI thread: PAM takes seconds on a wrong password)
    def on_message(self, view, value):
        try:
            msg = json.loads(value.to_string())
        except (json.JSONDecodeError, AttributeError):
            return
        threading.Thread(target=self.handle, args=(view, msg), daemon=True).start()

    def handle(self, view, msg):
        try:
            result = {"ok": True, "value": self.dispatch(msg.get("type", ""), msg.get("data") or {})}
        except (GreetdError, OSError, subprocess.SubprocessError) as e:
            result = {"ok": False, "error": str(e)}
        except Exception as e:  # a bad call must not take the screen down
            result = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        GLib.idle_add(self.reply, view, msg.get("id"), result)

    def reply(self, view, id_, result):
        view.evaluate_javascript(f"window.host._reply({json.dumps(id_)}, {json.dumps(result)})", -1, None, None, None, None, None)
        return False

    def read_theme(self):
        """{theme, colors} from --theme-file (ui-build writes it), read at each call so a change shows on the next
        screen; None when absent (the page keeps its default)."""
        try:
            with open(self.args.theme_file) as f:
                d = json.load(f)
            return {"theme": str(d.get("theme", "")), "colors": {str(k): str(v) for k, v in (d.get("colors") or {}).items()},
                    "wallpaper": str(d.get("wallpaper") or "")}
        except (OSError, ValueError, AttributeError):
            return None

    def need_greetd(self):
        if not self.login:
            raise GreetdError("not running under greetd (start with --greetd)")
        return self.login

    def dispatch(self, kind, data):
        if kind == "ping":
            return {"pong": data, "pid": os.getpid()}
        if kind == "info":
            return {"greetd": bool(self.login), "layer_shell": self.layer, "user": self.args.user, "theme": self.read_theme(),
                    "firstboot": firstboot.pending(self.args.firstboot_sock, self.args.firstboot_flag)}
        if kind == "harness.status":
            return harness.status(str(data.get("id", "")))
        if kind == "harness.login":
            harness.login(str(data.get("id", "")), bool(data.get("window")))
            return True
        if kind == "model.check":
            return model.check()
        if kind == "model.pull":
            model.pull(data.get("model"))
            return True
        if kind == "model.installed":
            return model.installed()
        if kind == "model.status":
            return model.status()
        if kind == "voice.pull":
            model.voice_pull()
            return True
        if kind == "voice.status":
            return model.voice_status()
        if kind == "app.open":
            harness.open_app(str(data.get("id", "")))
            return True
        if kind == "theme.list":
            return theme.listing()
        if kind == "theme.set":
            theme.set_theme(data.get("name"))
            return True
        if kind == "welcome.finish":
            harness.finish()
            GLib.idle_add(self.app.quit)
            return True
        if kind == "firstboot.set_password":
            firstboot.set_password(self.args.firstboot_sock, data.get("password"))
            return True
        if kind == "quit":
            GLib.idle_add(self.app.quit)
            return True
        if kind == "power":
            cmd = {"restart": "reboot", "poweroff": "poweroff"}.get(data.get("action"))
            if not cmd:
                raise GreetdError("unknown power action")
            subprocess.run(["systemctl", cmd], check=True, timeout=10)
            return True
        if kind == "greetd.begin":
            return self.need_greetd().begin(str(data.get("user", "")))
        if kind == "greetd.respond":
            return self.need_greetd().respond(data.get("answer"))
        if kind == "greetd.cancel":
            self.need_greetd().cancel()
            return True
        if kind == "greetd.start":
            self.need_greetd().start(data.get("cmd") or self.args.session_cmd.split(), data.get("env") or [])
            GLib.idle_add(self.app.quit)  # greetd starts the session once the greeter exits
            return True
        raise GreetdError(f"unknown call: {kind}")


def main():
    ap = argparse.ArgumentParser(description="show a screen bundle full-screen")
    ap.add_argument("--bundle", required=True, help="directory holding index.html")
    ap.add_argument("--greetd", action="store_true", help="speak greetd IPC on $GREETD_SOCK")
    ap.add_argument("--theme", default="/etc/ui/theme.css", help="CSS of the theme tokens (default /etc/ui/theme.css)")
    ap.add_argument("--theme-file", default="/var/lib/ui/theme.json", help="JSON {theme, colors} the page follows (ui-build writes it)")
    ap.add_argument("--user", default="", help="who signs in (a one-user machine: the page does not ask)")
    ap.add_argument("--firstboot-sock", default="", help="the first-boot helper's socket (docs/iso.md → First boot); empty: no onboarding")
    ap.add_argument("--firstboot-flag", default="/var/lib/hull/onboarded", help="exists once the machine is onboarded")
    ap.add_argument("--session-cmd", default="Hyprland", help="what greetd starts after a login")
    ap.add_argument("--layer", choices=["overlay", "background"], default="overlay", help="background = the desktop wallpaper: behind every window, no keyboard, the page on every monitor")
    ap.add_argument("--hash", default="", help="the page's location.hash (the greeter bundle shows only the wallpaper for 'wallpaper')")
    ap.add_argument("--fullscreen", action="store_true", help="one real full-screen window (covers the bar), not a layer: the first-run welcome, so the windows it opens (a sign-in terminal) still show")
    ap.add_argument("--windowed", action="store_true", help="a normal window, not full-screen (development)")
    ap.add_argument("--debug", action="store_true", help="web inspector")
    args = ap.parse_args()
    if not os.path.exists(os.path.join(args.bundle, "index.html")):
        sys.exit(f"screenhost: no index.html in {args.bundle}")
    if args.greetd and not os.environ.get("GREETD_SOCK"):
        sys.exit("screenhost: --greetd needs $GREETD_SOCK")
    app = Gtk.Application(application_id="local.ui.screenhost", flags=Gio.ApplicationFlags.NON_UNIQUE)
    holder = {}
    app.connect("activate", lambda a: holder.setdefault("host", Host(a, args)))
    sys.exit(app.run([]))


if __name__ == "__main__":
    main()
