"""greetd IPC (man greetd-ipc): 4-byte native-endian length + JSON, over $GREETD_SOCK, plus the login conversation
the screen page drives: begin(user) → prompts → accepted → start(cmd). No GUI in here, so it is tested on its own."""
import json
import socket
import struct


class GreetdError(Exception):
    pass


def send(sock, msg):
    data = json.dumps(msg).encode()
    sock.sendall(struct.pack("=I", len(data)) + data)


def _read(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise GreetdError("greetd closed the connection")
        buf += chunk
    return buf


def recv(sock):
    (n,) = struct.unpack("=I", _read(sock, 4))
    return json.loads(_read(sock, n))


class Login:
    """One conversation with greetd. Every call returns what the page shows next:
    {"messages": [{kind, text}], "prompt": {kind, text} | None, "accepted": bool}
    A wrong password is greetd's `auth_error`: its session is cancelled and a new one started for the same user, so
    the page sees the error and a fresh password prompt (what greetd's own greeters do)."""

    def __init__(self, path):
        self.path = path
        self.sock = None
        self.user = None

    def _call(self, msg):
        if self.sock is None:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.connect(self.path)
        try:
            send(self.sock, msg)
            return recv(self.sock)
        except (OSError, GreetdError):
            self.close()
            raise

    def close(self):
        if self.sock:
            self.sock.close()
        self.sock = None

    def _step(self, reply, messages):
        t = reply.get("type")
        if t == "success":
            return {"messages": messages, "prompt": None, "accepted": True}
        if t == "auth_message":
            return {"messages": messages, "prompt": {"kind": reply["auth_message_type"], "text": reply["auth_message"]}, "accepted": False}
        if t == "error" and reply.get("error_type") == "auth_error":
            self._call({"type": "cancel_session"})
            messages = messages + [{"kind": "error", "text": "Wrong password. Try again."}]
            return self._step(self._call({"type": "create_session", "username": self.user}), messages)
        raise GreetdError(reply.get("description") or f"unexpected reply: {reply}")

    def begin(self, user):
        self.user = user
        if self.sock:  # a session from before (the user went back): drop it
            self._call({"type": "cancel_session"})
        return self._step(self._call({"type": "create_session", "username": user}), [])

    def respond(self, answer):
        """The typed text, or None for an info / error message that was read."""
        msg = {"type": "post_auth_message_response"}
        if answer is not None:
            msg["response"] = answer
        return self._step(self._call(msg), [])

    def start(self, cmd, env=()):
        reply = self._call({"type": "start_session", "cmd": list(cmd), "env": list(env)})
        if reply.get("type") != "success":
            raise GreetdError(reply.get("description") or "could not start the session")

    def cancel(self):
        if self.sock:
            self._call({"type": "cancel_session"})
