"""The logic of hull-hwcheck (bin/hull-hwcheck): read the machine, pick the best local model it runs well."""
import json
import os
import re
import shutil
import subprocess

GB = 1024 ** 3

# Ollama's qwen3 line (tool-calling models; the agent's default family). size_gb: the download (Q4); a model needs about
# size*1.25 GB of memory for itself and context on top of ~3 GB for the desktop, when it runs on the CPU.
LADDER = [
    {"model": "qwen3:0.6b", "size_gb": 0.5},
    {"model": "qwen3:1.7b", "size_gb": 1.4},
    {"model": "qwen3:4b", "size_gb": 2.5},
    {"model": "qwen3:8b", "size_gb": 5.2},
    {"model": "qwen3:14b", "size_gb": 9.3},
    {"model": "qwen3:32b", "size_gb": 20.0},
]
DESKTOP_GB = 3.0     # what the desktop itself keeps
CPU_CAP = {"fast": "qwen3:8b", "slow": "qwen3:4b"}   # on a CPU, bigger models answer too slowly to use (>= 8 cores: "fast")


def _need(m) -> float:
    return m["size_gb"] * 1.25


def read_hardware(model_dir="/var/lib/ollama") -> dict:
    """What this machine has: RAM, CPU cores, GPU (name, memory when known), free disk where models go, in a VM or not."""
    ram = 0.0
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"):
                ram = int(line.split()[1]) * 1024 / GB
                break
    except OSError:
        pass
    cores = os.cpu_count() or 1
    gpu, vram = "", 0.0
    try:
        out = subprocess.run(["lspci"], capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines():
            if re.search(r"VGA|3D controller|Display controller", line):
                gpu = line.split(": ", 1)[-1].strip()
                break
    except (OSError, subprocess.SubprocessError):
        pass
    for p in sorted(os.listdir("/sys/class/drm")) if os.path.isdir("/sys/class/drm") else []:   # AMD: dedicated memory
        f = f"/sys/class/drm/{p}/device/mem_info_vram_total"
        if os.path.exists(f):
            try:
                vram = max(vram, int(open(f).read()) / GB)
            except (OSError, ValueError):
                pass
    if not vram and shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout
            vram = max([int(x) for x in out.split() if x.isdigit()] or [0]) / 1024
        except (OSError, subprocess.SubprocessError):
            pass
    virt = ""
    try:
        virt = subprocess.run(["systemd-detect-virt"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    d = model_dir
    while d and not os.path.exists(d):
        d = os.path.dirname(d)
    free = shutil.disk_usage(d or "/").free / GB
    virtual = virt not in ("", "none")
    return {"ram_gb": round(ram, 1), "cores": cores, "gpu": gpu, "vram_gb": round(vram, 1), "virtual": virtual,
            "virt": virt if virtual else "", "disk_free_gb": round(free, 1)}


def recommend(hw: dict) -> dict:
    """The best model that runs well here, why, and what the next one up needs. No model when the machine is too small.

    A usable GPU (>= 2 GB of its own memory, not in a VM) lets a model live in video memory: the biggest that fits there.
    Otherwise it runs on the CPU: the biggest that fits in RAM beside the desktop, capped where CPUs get too slow.
    Models must also fit on disk (size + 2 GB)."""
    ram, vram, free = hw["ram_gb"], hw["vram_gb"], hw["disk_free_gb"]
    gpu_ok = vram >= 2 and not hw["virtual"]
    fits = []
    cap = next(x["size_gb"] for x in LADDER if x["model"] == (CPU_CAP["fast"] if hw["cores"] >= 8 else CPU_CAP["slow"]))
    for m in LADDER:
        if m["size_gb"] + 2 > free:
            continue
        if gpu_ok:      # lives in video memory; a bigger one would be split with the CPU and answer slowly
            if _need(m) <= vram:
                fits.append((m, f"fits in the {vram:.0f} GB of video memory"))
        elif _need(m) + DESKTOP_GB <= ram and m["size_gb"] <= cap:
            fits.append((m, f"fits in {ram:.0f} GB of memory and runs on {hw['cores']} CPU cores, but with no graphics card it is slow: "
                                f"a question that uses a tool can take minutes, so use Claude Code or Codex for real work"))
    if not fits:
        why = "this machine is too small to run a useful local model" if ram < 3.5 else "there isn't enough free disk for a model"
        return {"model": None, "size_gb": 0, "why": why, "advice": "connect Claude or Codex in the next step instead, or give this machine more memory", "upgrade": None, "verdict": "cloud"}
    best, how = fits[-1]
    nxt = next((m for m in LADDER if LADDER.index(m) > LADDER.index(best)), None)
    upgrade = None
    if nxt:
        if gpu_ok:
            need = _need(nxt)
            needs = f"{nxt['model']} is the next step up: it needs about {need:.0f} GB of video memory"
        else:
            need = _need(nxt) + DESKTOP_GB
            needs = (f"{nxt['model']} is the next step up: it needs about {need:.0f} GB of memory"
                     + ("" if hw["cores"] >= 8 else " and 8 or more CPU cores to answer quickly")
                     + (" (more memory for the VM if this is one)" if hw["virtual"] else ""))
        upgrade = {"model": nxt["model"], "ram_gb": round(need + 0.49), "cores": 8, "needs": needs}
    return {"model": best["model"], "size_gb": best["size_gb"], "why": how, "advice": "", "upgrade": upgrade,
            "verdict": "ok"}


def voice_fits(hw: dict) -> bool:
    """Speech-to-text and text-to-speech models are small; they fit anywhere with memory to spare."""
    return hw["ram_gb"] >= 4 and hw["disk_free_gb"] >= 3


def check(model_dir="/var/lib/ollama") -> dict:
    hw = read_hardware(model_dir)
    return {"hardware": hw, "recommendation": recommend(hw), "voice": voice_fits(hw)}
