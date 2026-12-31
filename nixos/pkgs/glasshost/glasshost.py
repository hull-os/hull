"""glasshost — a window for a web front end, with a transparent background, so the wallpaper shows through (docs/glasshost.md).

A GTK 4 window with a WebKit 6 view (the bar's and screenhost's stack). Tauri's GTK 3 window cannot paint a transparent
page here, so a "glass" app's front end runs in this host instead. The page is unchanged: a shim gives it Tauri's
`invoke` and `listen` (`window.__TAURI_INTERNALS__`), and commands go to a long-running bridge process.

  glasshost (--bundle DIR | --url URL) [--bridge "CMD ARGS" | --relay-sock PATH] [--title T] [--class C] [--size WxH] [--sock NAME]
            [--start VALUE] [--start-cmd NAME] [--start-json] [--event NAME] [--asset-root DIR]

--bundle   directory holding index.html (a vite build with a relative base)
--url      instead of --bundle: load the front end from this http://127.0.0.1:PORT/ address (a local service that serves it and
           its own API, same origin: the Studio Harness). Links to other sites open in the browser (xdg-open).
--bridge   (optional: an app whose front end only uses HTTP needs none) a command that speaks JSON lines on stdin/stdout: {"id","cmd","args"} -> {"id","ok"|"error"} (e.g. `settings-core --serve`)
--relay-sock  instead of --bridge: a unix socket of a Tauri app that keeps a hidden window and relays every command, plugin
           call and event (browse: src-tauri/src/relay.rs); this window then exits when the app does, and the other way round
--asset-root  serve local files as asset://localhost/<urlencoded path> (Tauri's convertFileSrc), under DIR only, with
           Range requests (video); also dropped files and a native drag-out (plugin:drag) work like Tauri's
--class    the Wayland app id (what hyprtabs names the tab from; default: the title, lower case)
--sock     one window per name: a second launch hands --start to the running one (it raises, and emits the event `goto`) and exits
--start    the value the page reads with the command --start-cmd (default `start_page`; the planner: `open_target`, once)
--start-json  --start and what a later launch hands over are JSON (the planner's {"tab","task"}), not a plain string
--event    the event a later launch emits to the page (default `goto`; the planner: `open-at`)

Built in, for the front ends that use them: `plugin:opener|open_url` (xdg-open, http/https only) and the window plugin's
`is_visible` / `is_minimized` (the window is always on screen while it exists: closing it quits).

tier: apply
touches: nothing
run-by: the app's launcher (e.g. `settings`)
see: docs/glasshost.md
"""
import argparse
import json
import mimetypes
import os
import shlex
import re
import socket
import subprocess
import sys
import threading
import urllib.parse
import warnings

import gi

warnings.filterwarnings("ignore", category=DeprecationWarning)
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
gi.require_version("Soup", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Soup, WebKit  # noqa: E402

# runs before the page: Tauri's side of the API, as far as the front ends use it (invoke, listen)
SHIM = """
(() => {
  let seq = 0; const pending = {}; const listeners = {};
  window.__GLASSHOST__ = true;
  window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
  window.__TAURI_INTERNALS__ = {
    metadata: { currentWindow: { label: "main" }, currentWebview: { windowLabel: "main", label: "main" } },
    transformCallback(cb) { const id = ++seq; window["_cb" + id] = cb; return id; },
    unregisterCallback(id) { delete window["_cb" + id]; },
    convertFileSrc(path, protocol) { return (protocol || "asset") + "://localhost/" + encodeURIComponent(path); },
    invoke(cmd, args) {
      if (cmd === "plugin:event|listen") {
        (listeners[args.event] ||= []).push(args.handler);
        // events from the app behind a relay: tell the host which to forward (the tauri:// ones are the host's own)
        if (!args.event.startsWith("tauri://")) window.webkit.messageHandlers.host.postMessage(JSON.stringify({ id: 0, cmd: "__listen", args: { event: args.event } }));
        return Promise.resolve(args.handler);
      }
      if (cmd === "plugin:event|unlisten") return Promise.resolve();
      return new Promise((resolve, reject) => {
        const id = ++seq; pending[id] = [resolve, reject];
        window.webkit.messageHandlers.host.postMessage(JSON.stringify({ id, cmd, args: args || {} }));
      });
    },
    _reply(id, ok, value) { const p = pending[id]; delete pending[id]; if (p) (ok ? p[0] : p[1])(value); },
    _emit(event, payload) { (listeners[event] || []).forEach((h) => window["_cb" + h]?.({ event, id: 0, payload })); },
  };
})();
"""
CSS = b"window, window.background { background: transparent; }"  # GTK paints its own grey under a transparent page otherwise


ORIGIN = "tauri://localhost"  # the page's origin: what the planner's local server (tools/server.py ALLOWED_ORIGINS) accepts from its app


def serve_scheme(bundle):
    """Serve the bundle as tauri://localhost/... : a real origin (file:// pages send `Origin: null`, which the planner's
    server rightly refuses), the same one Tauri's own window had."""
    root = os.path.realpath(bundle)

    def handler(request):
        rel = request.get_path().lstrip("/") or "index.html"
        path = os.path.realpath(os.path.join(root, rel))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            path = os.path.join(root, "index.html") if "." not in os.path.basename(rel) else None  # SPA fallback, not for assets
        if not path:
            request.finish_error(GLib.Error.new_literal(Gio.io_error_quark(), "not found", Gio.IOErrorEnum.NOT_FOUND))
            return
        with open(path, "rb") as f:
            data = f.read()
        mime = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2"}.get(
            os.path.splitext(path)[1], mimetypes.guess_type(path)[0] or "application/octet-stream")
        request.finish(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data)), len(data), mime)

    ctx = WebKit.WebContext.get_default()
    ctx.register_uri_scheme("tauri", handler)
    try:  # secure + CORS-enabled, so fetch() to http://127.0.0.1 works from this origin
        sm = ctx.get_security_manager()
        sm.register_uri_scheme_as_secure("tauri")
        sm.register_uri_scheme_as_cors_enabled("tauri")
    except AttributeError:
        pass


ASSET_CHUNK = 8 * 1024 * 1024  # an open-ended Range request (a video asks "bytes=0-") is answered in pieces of this size


def allow_asset_dirs(root):
    """Video and audio: the Tauri asset GStreamer plugin opens the file itself, inside the web process's sandbox, which sees
    only what is added here (WebKit refuses $HOME as a whole). Read-only, the visible folders only (no .ssh, .config).
    Must run before the first WebView exists: the sandbox is fixed once WebKit starts a process."""
    root = os.path.realpath(root)
    try:
        for name in sorted(os.listdir(root)):
            sub = os.path.join(root, name)
            if not name.startswith(".") and os.path.isdir(sub):
                WebKit.WebContext.get_default().add_path_to_sandbox(sub, True)
    except OSError:
        pass


def serve_assets(root):
    """asset://localhost/<urlencoded absolute path>: local files for <img>, <video>, fetch (Tauri's asset protocol), under
    `root` only, with Range support so a video can seek."""
    root = os.path.realpath(root)
    MIME = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2", ".webp": "image/webp",
            ".mkv": "video/x-matroska", ".md": "text/markdown", ".json": "application/json"}

    def handler(request):
        path = os.path.realpath(urllib.parse.unquote(urllib.parse.urlsplit(request.get_uri()).path.lstrip("/")))
        if os.path.commonpath([root, path]) != root or not os.path.isfile(path):
            request.finish_error(GLib.Error.new_literal(Gio.io_error_quark(), "not found", Gio.IOErrorEnum.NOT_FOUND))
            return
        size = os.path.getsize(path)
        mime = MIME.get(os.path.splitext(path)[1].lower()) or mimetypes.guess_type(path)[0] or "application/octet-stream"
        headers = Soup.MessageHeaders.new(Soup.MessageHeadersType.RESPONSE)
        headers.append("Accept-Ranges", "bytes")
        headers.append("Access-Control-Allow-Origin", "*")
        rng = request.get_http_headers().get_one("Range") if request.get_http_headers() else None
        m = re.match(r"bytes=(\d*)-(\d*)$", rng or "")
        if m and size:
            if m.group(1) == "":  # the last N bytes
                start, end = max(size - int(m.group(2) or 0), 0), size - 1
            else:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            end = min(end, size - 1, start + ASSET_CHUNK - 1)
            if start > end:
                resp = WebKit.URISchemeResponse.new(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(b"")), 0)
                resp.set_status(416, "Range Not Satisfiable")
                headers.append("Content-Range", f"bytes */{size}")
            else:
                with open(path, "rb") as f:
                    f.seek(start)
                    data = f.read(end - start + 1)
                resp = WebKit.URISchemeResponse.new(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data)), len(data))
                resp.set_status(206, "Partial Content")
                headers.append("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            resp = WebKit.URISchemeResponse.new(Gio.File.new_for_path(path).read(None), size)
            resp.set_status(200, "OK")
        resp.set_content_type(mime)
        resp.set_http_headers(headers)
        request.finish_with_response(resp)

    ctx = WebKit.WebContext.get_default()
    ctx.register_uri_scheme("asset", handler)
    try:
        sm = ctx.get_security_manager()
        sm.register_uri_scheme_as_secure("asset")
        sm.register_uri_scheme_as_cors_enabled("asset")
    except AttributeError:
        pass


class RelayClient:
    """The app behind --relay-sock: calls, plugins and events go through its hidden Tauri window (JSON lines)."""

    def __init__(self, path, on_reply, on_event):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.connect(path)
        self.f = self.s.makefile("rw", buffering=1)
        self.lock = threading.Lock()
        self.on_reply, self.on_event = on_reply, on_event
        self.listening = set()
        threading.Thread(target=self.read, daemon=True).start()

    def _send(self, obj):
        with self.lock:
            try:
                self.f.write(json.dumps(obj) + "\n")
                self.f.flush()
            except (OSError, ValueError):
                pass

    def send(self, id_, cmd, args):
        self._send({"t": "call", "id": id_, "cmd": cmd, "args": args})

    def listen(self, event):
        if event not in self.listening:
            self.listening.add(event)
            self._send({"t": "listen", "event": event})

    def read(self):
        for line in self.f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("t") == "reply":
                self.on_reply(d["id"], bool(d.get("ok")), d.get("value"))
            elif d.get("t") == "event":
                self.on_event(d["event"], d.get("payload"))
        os._exit(0)  # the app went away: so does the window


class Bridge:
    """The long-running process the page's commands go to; one reply per line, matched by id."""

    def __init__(self, cmd, on_reply, on_stream=None):
        self.on_stream = on_stream
        self.p = subprocess.Popen(shlex.split(cmd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.lock = threading.Lock()
        self.on_reply = on_reply
        threading.Thread(target=self.read, daemon=True).start()

    def send(self, id_, cmd, args):
        with self.lock:
            try:
                self.p.stdin.write(json.dumps({"id": id_, "cmd": cmd, "args": args}) + "\n")
                self.p.stdin.flush()
            except (BrokenPipeError, ValueError):
                self.on_reply(id_, False, "the bridge process has stopped")

    def read(self):
        for line in self.p.stdout:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if "channel" in d:  # a Tauri Channel's message ({"channel", "index", "message"} or {"channel", "index", "end": true})
                if self.on_stream:
                    self.on_stream(d["channel"], d.get("index", 0), d.get("message"), bool(d.get("end")))
                continue
            self.on_reply(d.get("id"), "error" not in d, d.get("ok") if "error" not in d else d["error"])
        os._exit(0 if self.p.poll() in (None, 0) else 1)  # the bridge went away: so does the window


class Host:
    def __init__(self, app, args):
        self.app, self.args = app, args
        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        w, h = (int(x) for x in args.size.split("x"))
        self.win = Gtk.Window(application=app, title=args.title)
        self.win.set_default_size(w, h)
        ucm = WebKit.UserContentManager()
        ucm.add_script(WebKit.UserScript.new(SHIM, WebKit.UserContentInjectedFrames.TOP_FRAME, WebKit.UserScriptInjectionTime.START, None, None))
        ucm.register_script_message_handler("host", None)
        ucm.connect("script-message-received::host", self.on_message)
        if args.asset_root:
            allow_asset_dirs(args.asset_root)
        self.view = WebKit.WebView(user_content_manager=ucm)
        self.view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        st = self.view.get_settings()
        self.view.connect("context-menu", lambda *_: True)
        self.view.connect("decide-policy", self.on_policy)
        self.view.connect("web-process-terminated", lambda *_: os._exit(3))
        on_reply = lambda i, ok, v: GLib.idle_add(self.reply, i, ok, v)  # noqa: E731
        if args.relay_sock:
            self.bridge = RelayClient(args.relay_sock, on_reply, lambda e, p: GLib.idle_add(self.emit, e, p))
        else:
            self.bridge = Bridge(args.bridge, on_reply, lambda c, i, m, end: GLib.idle_add(self.stream, c, i, m, end)) if args.bridge else None
        if args.asset_root:
            serve_assets(args.asset_root)
            self.setup_drops()
        self.start_taken = False
        if args.url:
            self.origin = args.url.rstrip("/")
            self.view.load_uri(args.url)
        else:
            self.origin = ORIGIN
            serve_scheme(args.bundle)
            self.view.load_uri(ORIGIN + "/")
        self.win.set_child(self.view)
        self.win.present()

    def on_policy(self, _view, decision, kind):
        if kind in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri = decision.get_navigation_action().get_request().get_uri()
            if not uri.startswith((self.origin, "about:", "data:")):
                if self.args.url and uri.startswith(("http://", "https://")):  # another site: the owner's browser, not this window
                    subprocess.Popen(["xdg-open", uri], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                decision.ignore()
                return True
        return False

    def on_message(self, _ucm, value):
        try:
            m = json.loads(value.to_string())
        except (ValueError, AttributeError):
            return
        cmd = m.get("cmd", "")
        if cmd == self.args.start_cmd:
            v = self.args.start or None
            if self.args.start_json:
                # taken once: the page asks when it starts, and a later launch arrives as an event instead
                v = json.loads(v) if v and not self.start_taken else None
                self.start_taken = True
            self.reply(m["id"], True, v)
        elif cmd == "__listen":
            if hasattr(self.bridge, "listen"):
                self.bridge.listen(str((m.get("args") or {}).get("event", "")))
        elif cmd == "plugin:drag|start_drag" and self.args.asset_root:
            self.start_drag((m.get("args") or {}).get("item") or [])
            self.reply(m["id"], True, None)
        elif cmd == "plugin:opener|open_url":
            url = str((m.get("args") or {}).get("url", ""))
            if url.startswith(("http://", "https://", "mailto:")):
                subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.reply(m["id"], True, None)
        elif cmd == "plugin:window|is_visible":
            self.reply(m["id"], True, True)
        elif cmd == "plugin:window|is_minimized":
            self.reply(m["id"], True, False)
        elif self.bridge:
            self.bridge.send(m["id"], cmd, m.get("args") or {})
        else:
            self.reply(m["id"], False, f"no such command: {cmd}")

    def reply(self, id_, ok, value):
        self.view.evaluate_javascript(f"window.__TAURI_INTERNALS__._reply({json.dumps(id_)},{json.dumps(ok)},{json.dumps(value)})", -1, None, None, None, None, None)
        return False

    def stream(self, channel, index, message, end):
        """A message of a Tauri Channel (the page's `new Channel()` passed to a command): its callback takes {index, message}."""
        raw = {"index": index, "end": True} if end else {"index": index, "message": message}
        self.view.evaluate_javascript(f"window['_cb'+{int(channel)}]?.({json.dumps(raw)})", -1, None, None, None, None, None)
        return False

    def emit(self, event, payload):
        self.view.evaluate_javascript(f"window.__TAURI_INTERNALS__._emit({json.dumps(event)},{json.dumps(payload)})", -1, None, None, None, None, None)
        return False

    # files dropped on the window from another app: Tauri's tauri://drag-* events (paths, position in device pixels)
    def setup_drops(self):
        dt = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK)
        dt.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
        pos = lambda x, y: {"x": int(x * self.win.get_scale_factor()), "y": int(y * self.win.get_scale_factor())}  # noqa: E731

        def enter(_t, x, y):
            self.emit("tauri://drag-enter", {"paths": [], "position": pos(x, y)})
            return Gdk.DragAction.COPY

        def motion(_t, x, y):
            self.emit("tauri://drag-over", {"position": pos(x, y)})
            return Gdk.DragAction.COPY

        def drop(_t, value, x, y):
            paths = [f.get_path() for f in value.get_files() if f.get_path()]
            self.emit("tauri://drag-drop", {"paths": paths, "position": pos(x, y)})
            return True

        dt.connect("enter", enter)
        dt.connect("motion", motion)
        dt.connect("leave", lambda _t: self.emit("tauri://drag-leave", None))
        dt.connect("drop", drop)
        self.win.add_controller(dt)

    def start_drag(self, paths):
        """A native drag of these files out to another app (tauri-plugin-drag's start_drag)."""
        files = [Gio.File.new_for_path(p) for p in paths if isinstance(p, str)]
        if not files:
            return
        content = Gdk.ContentProvider.new_typed(Gdk.FileList, Gdk.FileList.new_from_list(files))
        device = Gdk.Display.get_default().get_default_seat().get_pointer()
        self.drag = Gdk.Drag.begin(self.win.get_surface(), device, content, Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK, 0, 0)

    def goto(self, value):
        """A later launch: raise the window and tell the page."""
        self.win.unminimize()
        self.win.present()
        if value:
            payload = json.loads(value) if self.args.start_json else value
            self.view.evaluate_javascript(f"window.__TAURI_INTERNALS__._emit({json.dumps(self.args.event)},{json.dumps(payload)})", -1, None, None, None, None, None)
        return False


def socket_path(name):
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), name)


def hand_over(name, value):
    """True when a running window took the launch."""
    try:
        s = socket.socket(socket.AF_UNIX)
        s.connect(socket_path(name))
        s.sendall(value.encode())
        s.close()
        return True
    except OSError:
        return False


def listen(name, host_holder):
    path = socket_path(name)
    try:
        os.unlink(path)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen(4)

    def loop():
        while True:
            conn, _ = srv.accept()
            with conn:
                value = conn.recv(1024).decode(errors="replace").strip()
            if host_holder:
                GLib.idle_add(host_holder["host"].goto, value)

    threading.Thread(target=loop, daemon=True).start()


def main():
    ap = argparse.ArgumentParser(description="a transparent window for a web front end")
    ap.add_argument("--bundle", default="")
    ap.add_argument("--url", default="")
    ap.add_argument("--bridge", default="")
    ap.add_argument("--relay-sock", default="")
    ap.add_argument("--asset-root", default="")
    ap.add_argument("--title", default="App")
    ap.add_argument("--class", dest="cls", default="")
    ap.add_argument("--size", default="980x680")
    ap.add_argument("--sock", default="")
    ap.add_argument("--start", default="")
    ap.add_argument("--start-cmd", default="start_page")
    ap.add_argument("--start-json", action="store_true")
    ap.add_argument("--event", default="goto")
    args = ap.parse_args()
    if not args.url and not os.path.exists(os.path.join(args.bundle, "index.html")):
        sys.exit(f"glasshost: no index.html in {args.bundle}")
    if args.sock and hand_over(args.sock, args.start):
        return
    GLib.set_prgname(args.cls or args.title.lower())  # with no application id, this is the Wayland app id
    holder = {}
    if args.sock:
        listen(args.sock, holder)
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda a: holder.setdefault("host", Host(a, args)))
    rc = app.run([])
    if args.sock:
        try:
            os.unlink(socket_path(args.sock))
        except OSError:
            pass
    sys.exit(rc)


if __name__ == "__main__":
    main()
