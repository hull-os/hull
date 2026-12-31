"""The local-model step of first-run onboarding (in the user's session): the hardware check, and downloading the model it
picks through the local Ollama. The page names a model; only one the check recommends is ever downloaded, and the choice
is written for the agent (~/.config/hull/local-model) once it is on disk."""
import json
import os
import subprocess
import threading
import urllib.request

from greetd import GreetdError

OLLAMA = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434")
CHOICE = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "hull", "local-model")

_lock = threading.Lock()
_state = {"state": "idle", "model": "", "percent": 0, "error": ""}


def check() -> dict:
    """`hull-hwcheck --json`: hardware, the recommendation (with why and what a bigger model needs), whether voice fits."""
    try:
        p = subprocess.run(["hull-hwcheck", "--json"], capture_output=True, text=True, timeout=30)
        return json.loads(p.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise GreetdError("the hardware check could not run")


def installed() -> list:
    """Names of the models on disk in the local Ollama (empty when none, or when Ollama is not running)."""
    try:
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=5) as r:
            return [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
    except (OSError, ValueError):
        return []


def status() -> dict:
    with _lock:
        return dict(_state)


def _set(**kw):
    with _lock:
        _state.update(kw)


def _words(e: Exception) -> str:
    """Why the download failed, for the person: no internet gets its own sentence (the desktop works without it)."""
    text = str(e).lower()
    if any(w in text for w in ("lookup", "dial tcp", "no such host", "network is unreachable", "timed out", "connection refused", "temporary failure")):
        return "No internet connection, so the download could not start. Skip this step: the desktop works without it, and you can download a model later when you are online."
    return f"the download did not finish ({type(e).__name__}); you can try again or skip"


def _pull(model: str) -> None:
    try:
        req = urllib.request.Request(OLLAMA + "/api/pull", data=json.dumps({"model": model, "stream": True}).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            for line in r:
                try:
                    j = json.loads(line)
                except ValueError:
                    continue
                if j.get("error"):
                    raise RuntimeError(j["error"])
                if j.get("total"):
                    _set(percent=int(100 * j.get("completed", 0) / j["total"]))
        os.makedirs(os.path.dirname(CHOICE), exist_ok=True)
        with open(CHOICE, "w") as f:
            f.write(model + "\n")
        subprocess.run(["systemctl", "--user", "restart", "agent"], capture_output=True, timeout=30)   # it reads the choice at start
        _set(state="done", percent=100)
    except Exception as e:   # noqa: BLE001 - whatever went wrong is shown, in words, to the person
        _set(state="error", error=_words(e))


def pull(model) -> None:
    """Start downloading the model the hardware check recommends (nothing else), in the background."""
    rec = check().get("recommendation", {})
    if not rec.get("model") or model != rec["model"]:
        raise GreetdError(f"not the recommended model: {model!r}")
    with _lock:
        if _state["state"] == "pulling":
            return
        _state.update(state="pulling", model=model, percent=0, error="")
    threading.Thread(target=_pull, args=(model,), daemon=True).start()


# ---- voice: speech in and out, downloaded by hull-voice-setup (only offered when the hardware check says it fits) ----
_voice = {"state": "idle", "percent": 0, "error": ""}


def voice_status() -> dict:
    """{state: idle|pulling|done|error, percent, error, installed}: installed says the files are already there."""
    with _lock:
        out = dict(_voice)
    try:
        p = subprocess.run(["hull-voice-setup", "status", "--json"], capture_output=True, text=True, timeout=10)
        out["installed"] = bool(json.loads(p.stdout).get("installed"))
    except (OSError, ValueError, subprocess.SubprocessError):
        out["installed"] = False
    return out


def _voice_set(**kw):
    with _lock:
        _voice.update(kw)


def _voice_run() -> None:
    try:
        p = subprocess.Popen(["hull-voice-setup", "install"], stdout=subprocess.PIPE, text=True)
        files, seen = 4, {}
        for line in p.stdout:
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if j.get("error"):
                _voice_set(state="error", error=j["error"].rstrip(".") + ("." if "try again" in j["error"] else ". You can try again or skip."))
                return
            if j.get("step"):
                seen[j["step"]] = j.get("percent", 0)
                _voice_set(percent=int(sum(seen.values()) / files))   # 3 files and the venv, equal shares
            if j.get("done"):
                _voice_set(state="done", percent=100)
                return
        p.wait()
        if p.returncode:
            _voice_set(state="error", error="the voice download did not finish. You can try again or skip.")
    except Exception as e:   # noqa: BLE001
        _voice_set(state="error", error=f"the voice download did not finish ({type(e).__name__}). You can try again or skip.")


def voice_pull() -> None:
    """Start the voice download, but only where the hardware check says voice fits."""
    if not check().get("voice"):
        raise GreetdError("voice does not fit on this computer")
    with _lock:
        if _voice["state"] == "pulling":
            return
        _voice.update(state="pulling", percent=0, error="")
    threading.Thread(target=_voice_run, daemon=True).start()
