// The bar page. Python pushes state with bar.update({...}); clicks go back with postMessage.
const $ = (s) => document.querySelector(s);
const icon = (n) => document.querySelector(`.ico-${n}`);
const send = (msg) => window.webkit.messageHandlers.bar.postMessage(JSON.stringify(msg));

function setState(name, state, extra = {}) {
  const el = icon(name);
  if (!el) return;
  if (el.dataset.state !== state) el.dataset.state = state;
  for (const [cls, on] of Object.entries(extra)) el.classList.toggle(cls, !!on);
}

for (const b of document.querySelectorAll("[data-click]")) {
  b.addEventListener("click", (e) => {
    const r = b.getBoundingClientRect();
    send({ click: b.dataset.click, x: Math.round(r.left), y: Math.round(r.bottom) });
  });
  b.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    if (b.dataset.right) send({ click: b.dataset.right });
  });
}
$('[data-click="volume"]').addEventListener("wheel", (e) => {
  e.preventDefault();
  send({ click: e.deltaY < 0 ? "volume-up" : "volume-down" });
}, { passive: false });
$('[data-click="start"]').addEventListener("click", () => {
  setState("start", "open");
  setTimeout(() => setState("start", "closed"), 1200);
});

// screen recording (OBS via obs-ctl): the record button turns into stop + elapsed time, a pause/resume button appears
let rec = { state: "idle", ms: 0, at: 0 };
function recTick() {
  const el = $("#rectime");
  if (rec.state !== "recording" && rec.state !== "paused") { el.textContent = rec.state === "starting" ? "…" : ""; return; }
  const s = Math.floor((rec.ms + (rec.state === "recording" ? Date.now() - rec.at : 0)) / 1000);
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = String(s % 60).padStart(2, "0");
  const text = h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
  if (el.textContent !== text) el.textContent = text;
}
setInterval(recTick, 250);
function setRec(r) {
  rec = { state: r.state, ms: r.ms || 0, at: Date.now() };
  const live = r.state === "recording" || r.state === "paused";
  setState("record", r.state);
  setState("pause", r.state === "paused" ? "paused" : "recording");
  const b = $("#recbtn"), p = $("#recpause");
  b.classList.toggle("on", r.state === "recording");
  b.classList.toggle("paused", r.state === "paused");
  b.classList.toggle("starting", r.state === "starting");
  p.classList.toggle("show", live);
  b.title = live ? "Stop recording" : r.state === "starting" ? "Starting OBS…" : "Record the screen (OBS)";
  p.title = r.state === "paused" ? "Resume recording" : "Pause recording (cut this part out)";
  recTick();
}
$("#recbtn").addEventListener("click", () => { if (rec.state === "idle") setRec({ state: "starting" }); });
$("#recpause").addEventListener("click", () => {
  if (rec.state === "recording") setRec({ state: "paused", ms: rec.ms + Date.now() - rec.at });
  else if (rec.state === "paused") setRec({ state: "recording", ms: rec.ms });
});

function clock() {
  const d = new Date();
  const day = d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "2-digit" }).replace(",", "");
  const time = d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  $("#clock").innerHTML = `<span>${day}</span><span>${time}</span>`;
}
clock();
setInterval(clock, 1000);

window.bar = {
  update(s) {
    if (s.workspaces) {
      const ws = $("#ws");
      const html = s.workspaces.map((w) => `<button class="w${w.active ? " active" : ""}${w.windows ? "" : " empty"}" data-ws="${w.id}">${w.id}</button>`).join("");
      if (ws.innerHTML !== html) {
        ws.innerHTML = html;
        for (const b of ws.querySelectorAll("button")) b.onclick = () => send({ click: "workspace", id: +b.dataset.ws });
      }
    }
    if (s.record) setRec(s.record);
    if (s.claude) setState("claude", s.claude);
    if (s.mic) setState("mic", s.mic);
    if (s.sidebar) setState("sidebar", s.sidebar);
    if (s.volume) {
      // the fan shows the level (no number); --lvl 0…1 drives it, "max" at 100 %
      const v = s.volume;
      icon("volume").style.setProperty("--lvl", Math.max(0, Math.min(1, v.percent / 100)).toFixed(3));
      setState("volume", v.state, { playing: v.playing });
      $("#volbtn").title = v.state === "muted" ? `Muted (${v.percent}%)` : `Volume ${v.percent}%`;
    }
    if (s.sysbuild) {
      // the system service (sysbuild): progress while building, "System updated" to click, or a failure to read
      const b = s.sysbuild, el = $("#sysbuild");
      el.dataset.mode = b.mode;
      el.classList.toggle("moving", !!b.moving);
      el.classList.toggle("fleeting", !!b.fleeting);
      el.title = b.title || "";
      $("#sbtext").textContent = b.text || "";
      $("#sbqueue").textContent = b.queued ? `+${b.queued}` : "";
      el.style.setProperty("--p", b.mode === "running" ? (b.progress || 0).toFixed(3) : "1");
    }
    if (s.bluetooth) setState("bluetooth", s.bluetooth.state);
    if (s.network) {
      const n = s.network;
      icon("wifi").style.display = n.kind === "wired" ? "none" : "";
      icon("wired").style.display = n.kind === "wired" ? "" : "none";
      if (n.kind === "wired") setState("wired", n.state); else setState("wifi", n.state);
      $("#net").textContent = n.label || "";
    }
  },
};
send({ ready: true });
