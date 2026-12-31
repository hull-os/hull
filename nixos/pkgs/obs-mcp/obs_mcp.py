"""obs-mcp: an MCP server that lets Claude drive OBS Studio through obs-websocket (protocol v5).

The backend only, no UI. OBS does the capture/encoding; this exposes a small set of tools for the
common jobs (status, scenes, sources, audio, record/stream/replay, screenshots) plus `obs_request`, which
sends any obs-websocket request, so nothing in the protocol is out of reach.

The connection, launching and recording logic live in obs_ctl.py (shared with the bar's record button).

tier: do
run-by: Claude Code (MCP server `obs`, user scope)
see: docs/obs.md
"""
import os
import time
from datetime import datetime
from typing import Any

from mcp.server.mcpserver import MCPServer

import obs_ctl as ctl
from obs_ctl import req, try_req as _try

SHOTS = os.path.join(os.path.expanduser("~"), "Pictures/Screenshots")

mcp = MCPServer(
    "obs",
    instructions=(
        "Control OBS Studio (screen recording, streaming, scenes, sources, audio). Start with obs_status; "
        "if OBS isn't running, obs_launch. Scenes contain sources (OBS calls them inputs). Screen capture is "
        "'pipewire-screen-capture-source': obs_add_source restarts OBS and it gets the whole monitor with no dialog "
        "(window capture: the user picks in the portal dialog). Never use wlrobs (crashes OBS here). Use obs_screenshot to see what OBS is producing. "
        "Anything not covered by a tool: obs_request with any obs-websocket v5 request type."
    ),
)


@mcp.tool()
def obs_launch(restart: bool = False, window: bool = False) -> dict:
    """Start OBS (with its websocket server enabled) and wait until it answers.

    restart: quit a running OBS first (needed after the websocket config changes; stops any recording).
    window: show the OBS window instead of starting it hidden (on the special workspace 'obs'; the user can bring it up
    with `obs-ctl show`).
    """
    return ctl.launch(restart=restart, window=window)


@mcp.tool()
def obs_quit() -> dict:
    """Quit OBS (stops any recording or stream)."""
    ctl.quit_obs()
    return {"running": ctl.running()}


@mcp.tool()
def obs_setup_default() -> dict:
    """Make sure there's a screen to record: builds the 'Desktop' scene (whole-monitor screen capture - OBS restarts
    once, no dialog - desktop audio and mic, canvas at the
    monitor's size, recordings in ~/Videos/Recordings. Only fills in what's missing."""
    return {"done": ctl.ensure_setup() or "nothing to do (sources already exist)"}


# ---------- status ----------

@mcp.tool()
def obs_status() -> dict:
    """Everything at a glance: running, current scene, record/stream/replay/virtualcam state, recording folder, stats."""
    if not ctl.running():
        return {"running": False}
    out: dict[str, Any] = {"running": True, **ctl.version()}
    out["scene"] = req("GetCurrentProgramScene").get("currentProgramSceneName")
    out["record"] = _try("GetRecordStatus")
    out["record_directory"] = _try("GetRecordDirectory").get("recordDirectory")
    out["stream"] = _try("GetStreamStatus")
    out["replay_buffer"] = _try("GetReplayBufferStatus")
    out["virtual_cam"] = _try("GetVirtualCamStatus")
    out["profile"] = _try("GetProfileList").get("currentProfileName")
    out["scene_collection"] = _try("GetSceneCollectionList").get("currentSceneCollectionName")
    v = _try("GetVideoSettings")
    if "baseWidth" in v:
        out["video"] = f"{v['baseWidth']}x{v['baseHeight']} -> {v['outputWidth']}x{v['outputHeight']} " \
                       f"@ {v['fpsNumerator'] / v['fpsDenominator']:g} fps"
    s = _try("GetStats")
    out["stats"] = {k: s[k] for k in ("activeFps", "cpuUsage", "renderSkippedFrames", "outputSkippedFrames")
                    if k in s}
    return out


# ---------- scenes ----------

@mcp.tool()
def obs_scenes() -> dict:
    """List scenes (current one marked) with the sources in each."""
    r = req("GetSceneList")
    scenes = []
    for sc in reversed(r.get("scenes", [])):  # OBS lists bottom-up
        items = req("GetSceneItemList", {"sceneName": sc["sceneName"]}).get("sceneItems", [])
        scenes.append({"name": sc["sceneName"],
                       "sources": [{"id": i["sceneItemId"], "name": i["sourceName"], "kind": i.get("inputKind"),
                                    "visible": i["sceneItemEnabled"]} for i in reversed(items)]})
    return {"current": r.get("currentProgramSceneName"), "scenes": scenes}


@mcp.tool()
def obs_scene(action: str, name: str, new_name: str = "") -> dict:
    """Manage a scene. action: switch | create | remove | rename (rename uses new_name)."""
    if action == "switch":
        req("SetCurrentProgramScene", {"sceneName": name})
    elif action == "create":
        req("CreateScene", {"sceneName": name})
    elif action == "remove":
        req("RemoveScene", {"sceneName": name})
    elif action == "rename":
        req("SetSceneName", {"sceneName": name, "newSceneName": new_name})
    else:
        raise ValueError("action must be switch, create, remove or rename")
    return {"ok": True, "current": req("GetCurrentProgramScene").get("currentProgramSceneName")}


# ---------- sources (inputs) ----------

@mcp.tool()
def obs_input_kinds() -> dict:
    """The kinds of source this OBS can create (screen capture, window capture, webcam, mic, media file, image, text...)."""
    return {"kinds": req("GetInputKindList", {"unversioned": False}).get("inputKinds", [])}


@mcp.tool()
def obs_inputs(kind: str = "") -> dict:
    """List all sources (inputs), optionally of one kind, with their kind and audio state."""
    data = {"inputKind": kind} if kind else None
    inputs = []
    for i in req("GetInputList", data).get("inputs", []):
        entry = {"name": i["inputName"], "kind": i["inputKind"]}
        m = _try("GetInputMute", {"inputName": i["inputName"]})
        if "inputMuted" in m:
            entry["muted"] = m["inputMuted"]
            entry["volume_db"] = _try("GetInputVolume", {"inputName": i["inputName"]}).get("inputVolumeDb")
        inputs.append(entry)
    return {"inputs": inputs}


@mcp.tool()
def obs_add_source(scene: str, name: str, kind: str, settings: dict | None = None, fill_canvas: bool = False) -> dict:
    """Create a new source in a scene. kind from obs_input_kinds, e.g. pipewire-screen-capture-source (monitor) or
    pipewire-window-capture-source (window), v4l2_input (webcam), pulse_input_capture (mic), pulse_output_capture
    (desktop audio), ffmpeg_source (media file: {"local_file": path}), image_source ({"file": path}), text_ft2_source_v2
    ({"text": ...}). fill_canvas scales it to fill the canvas. A PipeWire screen/window source restarts OBS (only when
    nothing is recording/streaming): OBS only completes the portal handshake for one it loads itself. A screen
    capture then gets the whole monitor automatically; a window capture shows the user the portal's picker. To add an existing source to another scene use obs_request CreateSceneItem."""
    r = req("CreateInput", {"sceneName": scene, "inputName": name, "inputKind": kind,
                            "inputSettings": settings or {}, "sceneItemEnabled": True})
    out: dict[str, Any] = {"ok": True, "scene_item_id": r.get("sceneItemId")}
    if fill_canvas:
        ctl.fill_canvas(scene, name)
    if kind in ctl.SCREEN_KINDS:
        out["portal"] = ctl.restart_for_portal()
        if out["portal"].get("restarted"):
            out["picked"] = ctl.wait_for_size(name, 90)
    return out


@mcp.tool()
def obs_source_settings(name: str, settings: dict | None = None, show_defaults: bool = False) -> dict:
    """Read a source's settings, or change them when settings is given (merged into the current ones).
    show_defaults also returns the defaults for its kind, which lists every key it accepts."""
    if settings is not None:
        req("SetInputSettings", {"inputName": name, "inputSettings": settings, "overlay": True})
    r = req("GetInputSettings", {"inputName": name})
    out = {"kind": r.get("inputKind"), "settings": r.get("inputSettings")}
    if show_defaults:
        out["defaults"] = req("GetInputDefaultSettings", {"inputKind": r["inputKind"]}).get("defaultInputSettings")
    return out


@mcp.tool()
def obs_source_options(name: str, property_name: str) -> dict:
    """The choices for a list setting of a source, e.g. the monitors for a screen capture ('output' / 'screen'),
    the devices for a webcam ('device_id') or mic ('device_id')."""
    return {"items": req("GetInputPropertiesListPropertyItems",
                         {"inputName": name, "propertyName": property_name}).get("propertyItems", [])}


@mcp.tool()
def obs_remove_source(name: str) -> dict:
    """Delete a source everywhere it is used."""
    req("RemoveInput", {"inputName": name})
    return {"ok": True}


@mcp.tool()
def obs_scene_item(scene: str, source: str, visible: bool | None = None, transform: dict | None = None,
                   remove: bool = False) -> dict:
    """Show/hide, move/resize or remove a source within one scene. transform keys (pixels on the canvas):
    positionX, positionY, scaleX, scaleY, rotation, cropLeft/Right/Top/Bottom, boundsType ('OBS_BOUNDS_SCALE_INNER'
    to fit a box), boundsWidth, boundsHeight, alignment. Returns the item's current transform."""
    item_id = req("GetSceneItemId", {"sceneName": scene, "sourceName": source})["sceneItemId"]
    ref = {"sceneName": scene, "sceneItemId": item_id}
    if remove:
        req("RemoveSceneItem", ref)
        return {"ok": True, "removed": True}
    if visible is not None:
        req("SetSceneItemEnabled", {**ref, "sceneItemEnabled": visible})
    if transform:
        req("SetSceneItemTransform", {**ref, "sceneItemTransform": transform})
    return {"visible": req("GetSceneItemEnabled", ref)["sceneItemEnabled"],
            "transform": req("GetSceneItemTransform", ref)["sceneItemTransform"]}


# ---------- audio ----------

@mcp.tool()
def obs_audio(name: str, muted: bool | None = None, volume_db: float | None = None) -> dict:
    """Mute/unmute or set the volume (dB, 0 = full, -100 = silent) of an audio source; returns its state."""
    if muted is not None:
        req("SetInputMute", {"inputName": name, "inputMuted": muted})
    if volume_db is not None:
        req("SetInputVolume", {"inputName": name, "inputVolumeDb": volume_db})
    return {"muted": req("GetInputMute", {"inputName": name})["inputMuted"],
            "volume_db": req("GetInputVolume", {"inputName": name})["inputVolumeDb"]}


# ---------- outputs ----------

@mcp.tool()
def obs_add_window_source(scene: str, name: str, match: str) -> dict:
    """Add a capture of one window (its class or title contains `match`, e.g. "studio-harness") with no dialog: the
    portal's picker is answered from its window list. The window must be showing (a hidden tab has no picture:
    bin/hypr-tab show first). Restarts OBS like obs_add_source; not while recording."""
    return ctl.window_source(scene, name, match)


@mcp.tool()
def obs_record(action: str) -> dict:
    """Recording. action: start | stop | pause | resume | status. start launches OBS and builds a default Desktop
    scene if needed (the bar's record button does the same); stop returns the file path."""
    return ctl.record(action)


@mcp.tool()
def obs_record_directory(path: str = "") -> dict:
    """Get, or set when path is given, the folder recordings are saved in."""
    if path:
        path = os.path.expanduser(path)
        os.makedirs(path, exist_ok=True)
        req("SetRecordDirectory", {"recordDirectory": path})
    return {"record_directory": req("GetRecordDirectory").get("recordDirectory")}


@mcp.tool()
def obs_stream(action: str) -> dict:
    """Streaming. action: start | stop | status. Set the service/key first with obs_request SetStreamServiceSettings
    (never type a stream key you weren't given by the user)."""
    if action == "start":
        req("StartStream")
        time.sleep(0.5)
    elif action == "stop":
        req("StopStream")
    elif action != "status":
        raise ValueError("action must be start, stop or status")
    return {"status": req("GetStreamStatus")}


@mcp.tool()
def obs_replay_buffer(action: str) -> dict:
    """Replay buffer (keeps the last N seconds; save writes it to a file). action: start | stop | save | status."""
    calls = {"start": "StartReplayBuffer", "stop": "StopReplayBuffer", "save": "SaveReplayBuffer"}
    out: dict[str, Any] = {}
    if action in calls:
        req(calls[action])
        if action == "save":
            time.sleep(1)
            out["file"] = _try("GetLastReplayBufferReplay").get("savedReplayPath")
    elif action != "status":
        raise ValueError("action must be start, stop, save or status")
    out["status"] = _try("GetReplayBufferStatus")
    return out


@mcp.tool()
def obs_screenshot(source: str = "", width: int = 1280) -> dict:
    """Save a PNG of what a source or scene looks like right now (default: the current program scene) and return
    its path - Read it to see what OBS is capturing."""
    source = source or req("GetCurrentProgramScene")["currentProgramSceneName"]
    os.makedirs(SHOTS, exist_ok=True)
    path = os.path.join(SHOTS, f"obs-{datetime.now():%Y%m%d-%H%M%S}.png")
    req("SaveSourceScreenshot", {"sourceName": source, "imageFormat": "png", "imageFilePath": path,
                                 "imageWidth": width})
    return {"file": path}


# ---------- escape hatch ----------

@mcp.tool()
def obs_request(request_type: str, data: dict | None = None) -> dict:
    """Send any obs-websocket v5 request (https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md),
    e.g. GetSceneItemList, CreateSceneItem, SetVideoSettings, SetStreamServiceSettings, SetProfileParameter,
    GetSourceFilterList, CreateSourceFilter, SetCurrentSceneTransition, StartVirtualCam, TriggerHotkeyByName."""
    return {"response": req(request_type, data)}


def main():
    mcp.run("stdio")


if __name__ == "__main__":
    main()
