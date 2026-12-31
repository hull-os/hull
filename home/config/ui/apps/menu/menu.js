// The menu page. The process calls menu.open({items, x, y, anchor, placeholder}); picks/cancels go back with
// postMessage. Shapes are one SVG path, rebuilt each animation frame from the tab tokens (menu.css :root).
const $ = (s) => document.querySelector(s);
const send = (m) => window.webkit.messageHandlers.menu.postMessage(JSON.stringify(m));
const css = getComputedStyle(document.documentElement);
const num = (n) => parseFloat(css.getPropertyValue(n));
const S = num("--slant"), K = num("--radius"), H = num("--tab-h"), W = num("--width"), RH = num("--row-h");
const DX = S * K / H, PAD = 4, GROW_MS = 170;

let st = null; // the open menu

function rowsShown() { return st.items.filter((it) => !st.query || it.label.toLowerCase().includes(st.query)); }

function open(req) {
  reset();
  st = { ...req, query: "", hot: -1, t0: performance.now(), e: 0 };
  st.plus = req.anchor === "plus";
  st.sw = req.sw || innerWidth; st.sh = req.sh || innerHeight;
  st.mw = Math.max(H + S, Math.min(W, st.sw - req.x - 2));  // never narrower than the + itself
  if (!st.plus && req.x + W > st.sw) { st.x = Math.max(0, st.sw - W); st.mw = W; }
  $("#query").dataset.placeholder = req.placeholder || "";
  render();
  document.body.classList.add("open");
  $("#list").style.display = "block";
  if (st.plus) $("#head").style.display = "flex";
  requestAnimationFrame(frame);
}

function reset() {
  st = null;
  document.body.classList.remove("open");
  $("#body").setAttribute("d", ""); $("#hot").setAttribute("d", "");
  $("#head").style.display = "none"; $("#list").style.display = "none"; $("#list").innerHTML = "";
  $("#query").textContent = "";
}

function render() {
  const list = $("#list");
  const rows = rowsShown();
  list.innerHTML = "";
  rows.forEach((it, i) => {
    const r = document.createElement("div");
    r.className = "row" + (it.disabled ? " off" : "");
    const ico = document.createElement("span");
    if (it.svg) { ico.className = "ico svg"; ico.innerHTML = it.svg; }  // our animated icons (icons/menu)
    else {
      ico.className = "ico" + (it.icon ? "" : " none");
      if (it.icon) { const u = `url("${it.icon}")`; ico.style.webkitMaskImage = u; ico.style.maskImage = u; }
    }
    const label = document.createElement("span");
    label.textContent = it.label;
    r.append(ico, label);
    if (it.disabled) { const n = document.createElement("span"); n.className = "note"; n.textContent = "open"; r.append(n); }
    r.onmouseenter = () => { if (!it.disabled) setHot(i); };
    r.onclick = (e) => { e.stopPropagation(); if (!it.disabled) send({ pick: it.value }); };
    list.append(r);
  });
  if (st.hot >= rows.length || (st.hot >= 0 && rows[st.hot].disabled)) st.hot = -1;
  layout();
}

function setHot(i) { st.hot = i; layout(); }

function frame(now) {
  if (!st) return;
  const t = Math.min(1, (now - st.t0) / GROW_MS);
  st.e = 1 - Math.pow(1 - t, 3);
  layout();
  if (t < 1) requestAnimationFrame(frame);
}

function layout() {
  if (!st) return;
  const { x, y } = st, e = st.e, n = rowsShown().length;
  const full = Math.min(n * RH + 2 * PAD, st.sh - y - 4), ph = full * e;
  const P = (a, b) => `${a.toFixed(2)},${b.toFixed(2)}`;
  let d;
  if (st.plus) {
    // the + tab (its left edge is the right side of the tab before it) grows to the menu's width, then the panel
    // hangs from it: one shape, so it reads as the + opening up
    const w = (H + S) + (st.mw - (H + S)) * e, R = x + w, top = y - H;
    d = `M${P(x, y)} L${P(x - S + DX, top + K)} C${P(x - S, top)} ${P(x - S, top)} ${P(x - S - K, top)} ` +
        `L${P(R - S - K, top)} C${P(R - S, top)} ${P(R - S, top)} ${P(R - S + DX, top + K)} L${P(R, y)} ` +
        `L${P(R, y + ph)} L${P(x, y + ph)} Z`;
    const head = $("#head");
    Object.assign(head.style, { left: `${x + H / 2 - 8}px`, top: `${top}px`, height: `${H}px`, width: `${Math.max(16, R - S - (x + H / 2 - 8) - 4)}px` });
  } else {
    d = `M${P(x, y)} L${P(x + st.mw, y)} L${P(x + st.mw, y + ph)} L${P(x, y + ph)} Z`;
  }
  $("#body").setAttribute("d", d);
  const list = $("#list");
  Object.assign(list.style, { left: `${x}px`, top: `${y + PAD}px`, width: `${st.mw}px`, height: `${Math.max(0, ph - 2 * PAD)}px`,
                              maxHeight: `${st.sh - y - PAD * 2}px`, opacity: e > 0.4 ? 1 : 0 });
  // the row under the pointer / keyboard: a plain rectangle across the panel
  let hot = "";
  if (st.hot >= 0 && e >= 1) {
    const ry = y + PAD + st.hot * RH - list.scrollTop, L = x, Rr = x + st.mw;
    if (ry >= y && ry + RH <= y + ph)
      hot = `M${P(L, ry)} L${P(Rr, ry)} L${P(Rr, ry + RH)} L${P(L, ry + RH)} Z`;
  }
  $("#hot").setAttribute("d", hot);
  // the highlighted row's icon plays its animation (icons/menu/icons.css: `.hot .ico-…`)
  [...list.children].forEach((r, i) => r.classList.toggle("hot", i === st.hot && hot !== ""));
}

function move(step) {
  const rows = rowsShown();
  if (!rows.length) return;
  let i = st.hot;
  for (let k = 0; k < rows.length; k++) {
    i = (i + step + rows.length) % rows.length;
    if (!rows[i].disabled) break;
  }
  if (rows[i].disabled) return;
  st.hot = i;
  const list = $("#list"), top = i * RH;
  if (top < list.scrollTop) list.scrollTop = top;
  if (top + RH > list.scrollTop + list.clientHeight) list.scrollTop = top + RH - list.clientHeight;
  layout();
}

document.addEventListener("keydown", (e) => {
  if (!st) return;
  e.preventDefault();
  const rows = rowsShown();
  if (e.key === "Escape") return send({ cancel: true });
  if (e.key === "ArrowDown" || (e.key === "Tab" && !e.shiftKey)) return move(1);
  if (e.key === "ArrowUp" || (e.key === "Tab" && e.shiftKey)) return move(-1);
  if (e.key === "Enter") {
    const pick = st.hot >= 0 ? rows[st.hot] : rows.find((r) => !r.disabled);
    if (pick && !pick.disabled) send({ pick: pick.value });
    return;
  }
  if (e.key === "Backspace") st.query = st.query.slice(0, -1);
  else if (e.key.length === 1 && !e.ctrlKey && !e.altKey && !e.metaKey) st.query += e.key.toLowerCase();
  else return;
  $("#query").textContent = st.query;
  st.hot = -1;
  render();
  if (st.query) move(1);
});
// anything but a row (outside the menu, or the x on the header) closes it
document.addEventListener("mousedown", (e) => { if (st && !e.target.closest(".row")) send({ cancel: true }); });
$("#list").addEventListener("scroll", layout);
document.addEventListener("mouseleave", () => { if (st) { st.hot = -1; layout(); } });

window.menu = { open, reset };
send({ ready: true });
