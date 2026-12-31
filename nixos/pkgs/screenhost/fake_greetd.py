"""A stand-in greetd for tests and the nested-Hyprland check (never on the real machine): password "demo" for any
user; a wrong one is an auth_error. `python3 fake_greetd.py SOCKET` serves forever; FakeGreetd runs in a thread."""
import os
import socketserver
import sys
import threading

from greetd import recv, send


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        state = None  # None | "password" | "done"
        while True:
            try:
                msg = recv(self.request)
            except Exception:
                return
            t = msg["type"]
            if os.environ.get("FAKE_GREETD_LOG"):
                print(t, "(response)" if "response" in msg else "", file=sys.stderr, flush=True)
            if t == "create_session":
                state = "password"
                send(self.request, {"type": "auth_message", "auth_message_type": "secret", "auth_message": "Password:"})
            elif t == "post_auth_message_response":
                if state == "password" and msg.get("response") == "demo":
                    state = "done"
                    send(self.request, {"type": "success"})
                else:
                    send(self.request, {"type": "error", "error_type": "auth_error", "description": "Authentication failed"})
            elif t == "start_session":
                self.server.started.append(msg)
                send(self.request, {"type": "success"} if state == "done" else {"type": "error", "error_type": "error", "description": "not authenticated"})
            elif t == "cancel_session":
                state = None
                send(self.request, {"type": "success"})


class FakeGreetd(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path):
        if os.path.exists(path):
            os.unlink(path)
        super().__init__(path, _Handler)
        self.started = []

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self


if __name__ == "__main__":
    FakeGreetd(sys.argv[1]).serve_forever()
