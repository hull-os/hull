"""obs-ctl: talk to OBS Studio over obs-websocket (v5). Shared by the MCP server (obs-mcp) and the bar's record button.

    obs-ctl state                          one line of JSON: {"running", "record": idle|starting|recording|paused, "ms"}
    obs-ctl record toggle|start|stop|pause|resume|pause-toggle
    obs-ctl launch [--restart] [--window]  start OBS (websocket on), hidden on special:obs unless --window
    obs-ctl show                           show/hide OBS's own window (toggles special:obs)
    obs-ctl quit
    obs-ctl page                           everything the Settings page shows (scenes, sources, folder, format, stream; never the key)
    obs-ctl act NAME JSON                  one change from the Settings page: scene, item, folder, format, quality, video, stream-settings, stream

tier: do
run-by: the bar (record button), obs-mcp (Claude)
see: docs/obs.md

Connection: localhost:4455; the password is read from OBS's own websocket config, so no secret lives in the repo.
Recording starts OBS if needed and, the first time, makes a "Desktop" scene (screen capture + desktop audio + mic)
so a recording is never black. Env overrides: OBS_HOST, OBS_PORT, OBS_PASSWORD.
"""
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
import time

import obsws_python as obs

logging.disable(logging.CRITICAL)  # obsws-python logs every failed request; callers get the errors

HOME = os.path.expanduser("~")
OBS_CONFIG = os.path.join(HOME, ".config/obs-studio")
WS_CONFIG = os.path.join(OBS_CONFIG, "plugin_config/obs-websocket/config.json")
RECORDINGS = os.path.join(HOME, "Videos/Recordings")  # same folder as ui-record
RUNTIME = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
STARTING = os.path.join(RUNTIME, "obs-ctl.starting")  # exists while `record start` is launching OBS
# While this exists (20 s), obs-screen-picker answers the screen-share portal with the whole monitor, no dialog
AUTOPICK = os.path.join(RUNTIME, "obs-ctl.autopick")
# Written by window_source(): the class or title of the window the picker should answer with (read by obs-screen-picker)
WINDOW = os.path.join(RUNTIME, "obs-ctl.window")
HOST = os.environ.get("OBS_HOST", "localhost")
DEFAULT_SCENE = "Desktop"


# ---------- connection ----------

def ws_config() -> dict:
    try:
        with open(WS_CONFIG) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def connect_args() -> dict:
    cfg = ws_config()
    port = int(os.environ.get("OBS_PORT") or cfg.get("server_port") or 4455)
    password = os.environ.get("OBS_PASSWORD")
    if password is None:
        password = cfg.get("server_password", "") if cfg.get("auth_required", True) else ""
    return {"host": HOST, "port": port, "password": password, "timeout": 5}


def running() -> bool:
    return any(subprocess.run(["pgrep", "-x", n], stdout=subprocess.DEVNULL).returncode == 0
               for n in (".obs-wrapped", "obs"))


_client = None


def client():
    """The live obs-websocket client, (re)connecting when needed."""
    global _client
    if _client is not None:
        try:
            _client.send("GetVersion", raw=True)
            return _client
        except Exception:
            _client = None
    try:
        _client = obs.ReqClient(**connect_args())
    except Exception as e:
        if not running():
            raise RuntimeError("OBS is not running. Start it with obs_launch.") from e
        if not ws_config().get("server_enabled"):
            raise RuntimeError("OBS is running but its websocket server is off: launch with restart "
                               "(enables it and restarts OBS), or enable Tools > WebSocket Server Settings.") from e
        raise RuntimeError(f"Can't connect to obs-websocket at {HOST}:{connect_args()['port']}: {e}") from e
    return _client


def req(request_type: str, data: dict | None = None) -> dict:
    try:
        return client().send(request_type, data, raw=True) or {}
    except obs.error.OBSSDKRequestError as e:
        raise RuntimeError(f"{request_type} failed (code {e.code}): {e}") from e


def try_req(request_type: str, data: dict | None = None) -> dict:
    try:
        return req(request_type, data)
    except Exception as e:
        return {"error": str(e)}


# ---------- lifecycle ----------

def enable_websocket() -> bool:
    """Turn on obs-websocket with a password (kept only in OBS's own config, mode 600). True if anything changed."""
    cfg = ws_config()
    want = {"server_enabled": True, "server_port": cfg.get("server_port", 4455), "auth_required": True,
            "server_password": cfg.get("server_password") or secrets.token_urlsafe(24),
            "alerts_enabled": False, "first_load": False}
    if all(cfg.get(k) == v for k, v in want.items()):
        return False
    cfg.update(want)
    os.makedirs(os.path.dirname(WS_CONFIG), exist_ok=True)
    fd = os.open(WS_CONFIG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=4)
    return True


def skip_first_run():
    """A fresh OBS opens the auto-configuration wizard and waits; mark the first run as done (we set things up)."""
    for name in ("user.ini", "global.ini"):  # OBS 31+ reads user.ini; older ones global.ini
        path = os.path.join(OBS_CONFIG, name)
        text = open(path).read() if os.path.exists(path) else ""
        if "FirstRun=" in text:
            continue
        if "[General]" in text:
            text = text.replace("[General]", "[General]\nFirstRun=true", 1)
        else:
            text = "[General]\nFirstRun=true\n\n" + text
        os.makedirs(OBS_CONFIG, exist_ok=True)
        open(path, "w").write(text)


def clear_crash_sentinel():
    """OBS leaves a run_* file in .sentinel while it runs; one left over (a crash, a kill) makes the next start ask
    "run in safe mode?" in a dialog, which nobody sees while OBS is hidden. Only called when OBS isn't running."""
    d = os.path.join(OBS_CONFIG, ".sentinel")
    if os.path.isdir(d) and not running():
        for f in os.listdir(d):
            if f.startswith("run_"):
                _unlink(os.path.join(d, f))


def launch(restart: bool = False, window: bool = False) -> dict:
    """Start OBS with its websocket server on and wait until it answers. Hidden (special workspace) unless window."""
    global _client
    changed = enable_websocket()
    if running():
        if not (restart or changed):
            client()
            return {"started": False, "note": "OBS was already running", **version()}
        if not restart:
            return {"started": False, "note": "OBS is running but its websocket config just changed: launch again "
                    "with restart (this quits OBS and stops any recording)."}
        quit_obs()
    skip_first_run()
    clear_crash_sentinel()
    open(AUTOPICK, "w").close()  # OBS asks the portal for its screen sources on load: whole screen, no dialog
    cmd = ["obs", "--disable-shutdown-check", "--disable-updater"]
    if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        # through the compositor (session env); hidden = on the special workspace "obs" (there's no tray to minimize
        # to). `obs-ctl show` brings it up.
        rules = "" if window else ', { workspace = "special:obs silent" }'
        subprocess.run(["hyprctl", "dispatch", f'hl.dsp.exec_cmd("{" ".join(cmd)}"{rules})'], stdout=subprocess.DEVNULL)
    else:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    _client = None
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            client()
            return {"started": True, **version()}
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("OBS did not answer on the websocket within 30 s (stuck on a dialog?)")


def show():
    """Bring OBS's own window up (toggles the hidden special workspace it runs on)."""
    if not running():
        launch(window=True)
        return {"shown": True}
    subprocess.run(["hyprctl", "dispatch", 'hl.dsp.workspace.toggle_special("obs")'], stdout=subprocess.DEVNULL)
    return {"shown": True}


def quit_obs():
    global _client
    _client = None
    for n in (".obs-wrapped", "obs"):
        subprocess.run(["pkill", "-TERM", "-x", n], stdout=subprocess.DEVNULL)
    for _ in range(40):
        if not running():
            return
        time.sleep(0.25)
    for n in (".obs-wrapped", "obs"):  # stuck on a (hidden) dialog: it ignores TERM
        subprocess.run(["pkill", "-KILL", "-x", n], stdout=subprocess.DEVNULL)
    time.sleep(0.5)


def version() -> dict:
    v = req("GetVersion")
    return {"obs_version": v.get("obsVersion"), "websocket_version": v.get("obsWebSocketVersion")}


# ---------- a usable first setup ----------

def focused_monitor() -> dict:
    try:
        mons = json.loads(subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True, text=True).stdout)
        return next((m for m in mons if m.get("focused")), mons[0])
    except Exception:
        return {}


SCREEN_KINDS = ("pipewire-screen-capture-source", "pipewire-window-capture-source", "pipewire-desktop-capture-source")


def fill_canvas(scene: str, source: str):
    """Scale a source to fill the canvas (bounds = canvas, so it fits whatever size it turns out to be)."""
    item = req("GetSceneItemId", {"sceneName": scene, "sourceName": source})["sceneItemId"]
    v = req("GetVideoSettings")
    req("SetSceneItemTransform", {"sceneName": scene, "sceneItemId": item, "sceneItemTransform": {
        "positionX": 0, "positionY": 0, "alignment": 5, "boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsAlignment": 0,
        "boundsWidth": v["baseWidth"], "boundsHeight": v["baseHeight"]}})


def outputs_active() -> bool:
    return any(try_req(r).get("outputActive") for r in ("GetRecordStatus", "GetStreamStatus"))


def restart_for_portal() -> dict:
    """OBS 32 only finishes the screen-share portal handshake (picker → stream) for a PipeWire source it creates itself,
    on its main thread. One made over obs-websocket stops after CreateSession: no picker, a black (0x0) source. So
    after creating one over the websocket, restart OBS: it saves the source and re-creates it on load, asks the portal,
    obs-screen-picker answers with the whole monitor (launch() sets AUTOPICK) and OBS keeps a restore token."""
    if outputs_active():
        return {"restarted": False, "note": "recording/streaming: restart OBS later (obs_launch restart=true) so the "
                "portal asks which screen; until then this source stays black"}
    quit_obs()
    return {"restarted": True, **launch()}


def window_source(scene: str, name: str, match: str) -> dict:
    """A PipeWire window capture of the window whose class or title contains `match`, with no dialog: the picker
    answers from the portal's own window list (obs-screen-picker, WINDOW). A hidden tab has no picture: bring it to the
    front first (bin/hypr-tab show). Restarts OBS like any portal source (see restart_for_portal)."""
    if outputs_active():
        return {"error": "recording or streaming: stop first (the source needs an OBS restart)"}
    with open(WINDOW, "w") as f:
        f.write(match)
    req("CreateInput", {"sceneName": scene, "inputName": name, "inputKind": "pipewire-window-capture-source",
                        "inputSettings": {}, "sceneItemEnabled": True})
    res = restart_for_portal()
    ok = wait_for_size(name, 30)
    _unlink(WINDOW)
    return {"name": name, "match": match, "connected": ok, **res}


def wait_for_size(source: str, wait: float) -> bool:
    """A screen capture has no picture until the portal hands it a stream (obs-screen-picker answers at once when
    obs-ctl started OBS; otherwise the user picks). True once it has one."""
    deadline = time.time() + wait
    while True:
        try:
            if req("GetSourceScreenshot", {"sourceName": source, "imageFormat": "png", "imageWidth": 8}):
                _unlink(AUTOPICK)
                return True
        except Exception:
            pass  # "Failed to render screenshot": nothing to show yet
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def ensure_setup() -> list[str]:
    """Make sure there is something to record: the Desktop scene with a screen capture (PipeWire), desktop audio and
    mic; canvas = the focused monitor's size; recordings in ~/Videos/Recordings. Only fills in what's missing (nothing
    at all if a screen capture exists). Returns what it did. May restart OBS (see restart_for_portal) - only call it
    when nothing is recording."""
    done = []
    inputs = req("GetInputList").get("inputs", [])
    screens = [i["inputName"] for i in inputs if i["inputKind"] in SCREEN_KINDS]
    if screens:
        if wait_for_size(screens[0], 3):
            return done
        # no picture: the portal request was cancelled/denied, or the source came over the websocket. Ask again:
        # restart OBS, it re-requests on load and obs-screen-picker answers with the whole monitor.
        restart_for_portal()
        ok = wait_for_size(screens[0], 30)
        done.append(f"'{screens[0]}' had no picture: restarted OBS to reconnect it - " +
                    ("connected" if ok else "STILL no picture: it records black"))
        return done
    scenes = [sc["sceneName"] for sc in req("GetSceneList").get("scenes", [])]
    if DEFAULT_SCENE not in scenes:
        req("CreateScene", {"sceneName": DEFAULT_SCENE})
    req("SetCurrentProgramScene", {"sceneName": DEFAULT_SCENE})
    if not inputs:  # a fresh OBS: canvas, audio, folder
        mon = focused_monitor()
        if mon.get("width"):
            w, h = int(mon["width"]), int(mon["height"])
            fps = 60 if mon.get("refreshRate", 60) >= 59 else 30
            req("SetVideoSettings", {"baseWidth": w, "baseHeight": h, "outputWidth": w, "outputHeight": h,
                                     "fpsNumerator": fps, "fpsDenominator": 1})
            done.append(f"canvas {w}x{h} @ {fps} fps")
        kinds = set(req("GetInputKindList").get("inputKinds", []))
        for name, kind in (("Desktop audio", "pulse_output_capture"), ("Mic", "pulse_input_capture")):
            if kind in kinds:
                req("CreateInput", {"sceneName": DEFAULT_SCENE, "inputName": name, "inputKind": kind,
                                    "inputSettings": {"device_id": "default"}, "sceneItemEnabled": True})
                done.append(name)
        os.makedirs(RECORDINGS, exist_ok=True)
        req("SetRecordDirectory", {"recordDirectory": RECORDINGS})
        done.append(f"recordings -> {RECORDINGS}")
    # (wlrobs would need no picker, but it segfaults OBS 32 here)
    req("CreateInput", {"sceneName": DEFAULT_SCENE, "inputName": "Screen", "inputKind": "pipewire-screen-capture-source",
                        "inputSettings": {"ShowCursor": True}, "sceneItemEnabled": True})
    fill_canvas(DEFAULT_SCENE, "Screen")
    restart_for_portal()
    picked = wait_for_size("Screen", 30)
    done.append("Screen (PipeWire, whole monitor) - " + ("connected" if picked else "NOT connected: it records black"))
    return done


# ---------- recording ----------

def record_state() -> dict:
    """What the bar shows. Cheap when OBS isn't running (no connection attempt)."""
    if os.path.exists(STARTING) and time.time() - os.path.getmtime(STARTING) < 180:
        return {"running": running(), "record": "starting", "ms": 0}
    if not running():
        return {"running": False, "record": "idle", "ms": 0}
    try:
        s = req("GetRecordStatus")
    except Exception:
        return {"running": True, "record": "idle", "ms": 0, "error": "no websocket"}
    state = "paused" if s.get("outputPaused") else "recording" if s.get("outputActive") else "idle"
    return {"running": True, "record": state, "ms": s.get("outputDuration", 0)}


def record(action: str) -> dict:
    """start | stop | pause | resume | toggle (start/stop) | pause-toggle | status."""
    if action == "toggle":
        state = record_state()["record"]
        if state == "starting":  # a second click while OBS comes up / waits for the screen pick
            return {"note": "already starting"}
        action = "stop" if state in ("recording", "paused") else "start"
    if action == "pause-toggle":
        action = "resume" if record_state()["record"] == "paused" else "pause"
    out: dict = {}
    if action == "start":
        open(STARTING, "w").close()  # the bar shows "starting" until the recording really runs
        try:
            if not running() or not _connects():
                launch()
            setup = ensure_setup()
            if setup:
                out["setup"] = setup
            req("StartRecord")
        finally:
            _unlink(STARTING)
            _unlink(AUTOPICK)
    elif action == "stop":
        out["file"] = req("StopRecord").get("outputPath")
    elif action == "pause":
        req("PauseRecord")
    elif action == "resume":
        req("ResumeRecord")
    elif action != "status":
        raise ValueError("action must be start, stop, pause, resume, toggle, pause-toggle or status")
    time.sleep(0.2)
    out["status"] = req("GetRecordStatus")
    return out


def _connects() -> bool:
    try:
        client()
        return True
    except Exception:
        return False


def _unlink(p):
    try:
        os.unlink(p)
    except OSError:
        pass


# ---------- the Settings page (Recording & Streaming) ----------

def _param(category: str, name: str):
    return try_req("GetProfileParameter", {"parameterCategory": category, "parameterName": name}).get("parameterValue")


def page() -> dict:
    """Everything the Settings page shows, in one call. The stream key is never returned, only whether one is saved."""
    st = record_state()
    out: dict = {"running": st["running"], "record": st["record"], "ms": st["ms"]}
    if not st["running"] or st.get("error"):
        return out
    scenes = req("GetSceneList")
    cur = scenes.get("currentProgramSceneName")
    out["scenes"] = [x["sceneName"] for x in sorted(scenes.get("scenes", []), key=lambda x: x["sceneIndex"])]
    out["scene"] = cur
    items = req("GetSceneItemList", {"sceneName": cur}).get("sceneItems", []) if cur else []
    out["items"] = [{"id": i["sceneItemId"], "name": i["sourceName"], "kind": i.get("inputKind") or "scene", "on": i["sceneItemEnabled"]} for i in reversed(items)]
    v = req("GetVideoSettings")
    out["video"] = {"width": v["outputWidth"], "height": v["outputHeight"], "fps": round(v["fpsNumerator"] / max(v["fpsDenominator"], 1)),
                    "base_width": v["baseWidth"], "base_height": v["baseHeight"]}
    out["folder"] = req("GetRecordDirectory").get("recordDirectory")
    out["format"] = _param("SimpleOutput", "RecFormat2")
    out["quality"] = _param("SimpleOutput", "RecQuality")
    svc = try_req("GetStreamServiceSettings")
    ss = svc.get("streamServiceSettings") or {}
    out["stream"] = {"type": svc.get("streamServiceType"), "service": ss.get("service", ""), "server": ss.get("server", ""), "has_key": bool(ss.get("key"))}
    ss_status = try_req("GetStreamStatus")
    out["streaming"] = bool(ss_status.get("outputActive"))
    out["stream_ms"] = ss_status.get("outputDuration", 0)
    out["reconnecting"] = bool(ss_status.get("outputReconnecting"))
    return out


def act(name: str, a: dict) -> dict:
    """One change from the page. Names: scene, item, folder, format, quality, video, stream-settings, stream."""
    if name == "scene":
        req("SetCurrentProgramScene", {"sceneName": a["name"]})
    elif name == "item":
        req("SetSceneItemEnabled", {"sceneName": a["scene"], "sceneItemId": int(a["id"]), "sceneItemEnabled": bool(a["on"])})
    elif name == "folder":
        d = os.path.expanduser(str(a["path"]))
        os.makedirs(d, exist_ok=True)
        req("SetRecordDirectory", {"recordDirectory": d})
    elif name in ("format", "quality"):
        key = "RecFormat2" if name == "format" else "RecQuality"
        allowed = {"format": ("hybrid_mp4", "mkv", "mov"), "quality": ("Stream", "Small", "HQ")}[name]
        if a["value"] not in allowed:
            raise ValueError(f"{name} must be one of {allowed}")
        req("SetProfileParameter", {"parameterCategory": "SimpleOutput", "parameterName": key, "parameterValue": a["value"]})
    elif name == "video":
        if outputs_active():
            raise RuntimeError("Stop recording and streaming first: the video size and frame rate can't change while they run.")
        w, h, fps = int(a["width"]), int(a["height"]), int(a["fps"])
        req("SetVideoSettings", {"outputWidth": w, "outputHeight": h, "fpsNumerator": fps, "fpsDenominator": 1})
    elif name == "stream-settings":
        cur = try_req("GetStreamServiceSettings")
        ss = dict(cur.get("streamServiceSettings") or {})
        for k in ("service", "server", "key"):
            if a.get(k) not in (None, ""):
                ss[k] = a[k]
        req("SetStreamServiceSettings", {"streamServiceType": cur.get("streamServiceType") or "rtmp_common", "streamServiceSettings": ss})
    elif name == "stream":
        if a["on"]:
            if not _connects():
                launch()
            req("StartStream")
        else:
            req("StopStream")
    else:
        raise ValueError(f"unknown action {name}")
    return {"ok": True}


# ---------- CLI ----------

def main(argv=None):
    a = (argv if argv is not None else sys.argv[1:]) or ["state"]
    try:
        if a[0] == "state":
            out = record_state()
        elif a[0] == "record":
            out = record(a[1] if len(a) > 1 else "toggle")
            if out.get("file"):
                notify("Recording saved", out["file"])
        elif a[0] == "launch":
            out = launch(restart="--restart" in a, window="--window" in a)
        elif a[0] == "page":
            out = page()
        elif a[0] == "act":
            out = act(a[1], json.loads(a[2]) if len(a) > 2 else {})
        elif a[0] == "show":
            out = show()
        elif a[0] == "quit":
            quit_obs()
            out = {"running": running()}
        else:
            print(__doc__.split("\n\n")[1])
            return 2
    except Exception as e:
        print(json.dumps({"error": str(e)}))
        if a[0] == "record":
            notify("Recording failed", str(e))
        return 1
    print(json.dumps(out))
    return 0


def notify(title, body):
    tool = shutil.which("ui-notify") or os.path.join(HOME, ".local/bin/ui-notify")
    if os.path.exists(tool):
        args = [tool, "--title", title, "--body", body, "--app", "obs", "--replace", "obs-record"]
        if title == "Recording saved":
            args += ["--open", f"xdg-open {json.dumps(os.path.dirname(body))}"]
        subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    sys.exit(main())
