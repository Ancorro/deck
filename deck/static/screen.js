// Screen tab: the host's desktop over VNC (noVNC). Only connected while the tab is open and toggled on.
const NOVNC = "https://cdn.jsdelivr.net/npm/@novnc/novnc@1.7.0/core/rfb.js";
let RFB = null;

const $ = (s) => document.querySelector(s);
const KEY = { enter: 0xff0d, backspace: 0xff08, esc: 0xff1b, tab: 0xff09 };
let cfg = null, rfb = null, wanted = false, zoom = 1;
let via = "", screens = [];
const at = (path) => `${window.deckPage?.hostBase ? window.deckPage.hostBase(via) : (via ? `/peer/${encodeURIComponent(via)}` : "")}${path}`;
const MAX_ZOOM = 8;

async function findScreens() {
  const found = [];
  const mine = await fetch("/api/screen").then((r) => r.json()).catch(() => ({ enabled: false }));
  let hosts = [];
  try { hosts = (await (await fetch("/api/hosts")).json()).hosts; } catch { /* no other hosts */ }
  const meHost = hosts.find((h) => h.current);
  const me = meHost?.name || "";
  if (mine.enabled) found.push({ name: me, aka: meHost?.aka || "", via: "", cfg: mine });
  const others = await Promise.all(hosts.filter((h) => !h.current).map(async (h) => {
    const c = await fetch(`/peer/${encodeURIComponent(h.name)}/api/screen`).then((r) => r.json()).catch(() => null);
    return c?.enabled ? { name: h.name, aka: h.aka || "", via: h.name, cfg: c } : null;
  }));
  return found.concat(others.filter(Boolean));
}

async function init() {
  screens = await findScreens();
  let kept = null;
  try { kept = localStorage.getItem("deck.screenhost"); } catch { /* storage blocked */ }
  const pick = screens.find((x) => x.via === kept) || screens[0];
  cfg = pick ? pick.cfg : { enabled: false };
  via = pick ? pick.via : "";
  const sel = $("#screenhost");
  sel.replaceChildren(...screens.map((x) => new Option(x.aka || x.name || "this host", x.via, false, x.via === via)));
  sel.hidden = screens.length < 2 && !via;
  sel.disabled = screens.length < 2;
  const vncBtn = $("#screenmode-vnc");
  if (vncBtn) vncBtn.hidden = !cfg.enabled;
  if (!cfg.enabled) {
    $("#view-screen")?.classList.add("webmode");
    $("#screenmode-web")?.click();
    return;
  }
  try { phone = await (await fetch(at("/api/screen/phone"))).json(); } catch { phone = null; }
  $("#screenphonectl").hidden = !phone;
  try { wantPhone = localStorage.getItem("deck.screenphone") === "1"; } catch { wantPhone = !!phone?.on; }
  $("#screenphone").checked = wantPhone;
  $("#screenwins").hidden = !phone?.on;
}

// ---- phone screen: virtual portrait monitor ----
let phone = null, wantPhone = false;
function pickMode() {
  const box = $("#screen");
  const want = box.clientWidth > 0 && box.clientHeight > 0 ? box.clientHeight / box.clientWidth : 16 / 9;
  const modes = phone.modes.map((m) => m.split("x").map(Number)).sort((a, b) => a[1] / a[0] - b[1] / b[0]);
  return modes.filter(([w, h]) => h / w <= want + 0.02).pop() || modes[0];
}
function resetZoom() {
  const box = $("#screen"), inner = $("#screenvnc");
  zoom = 1;
  inner.style.width = inner.style.height = "";
  box.scrollLeft = box.scrollTop = 0;
  applyZoom();
}
async function setPhone(on) {
  const myVia = via;
  $("#screenphone").disabled = true;
  status("…");
  let nextPhone = phone;
  try {
    const [w, h] = on ? pickMode() : [0, 0];
    const r = await fetch(at("/api/screen/phone"), { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ on, w, h }) });
    const res = await r.json();
    if (!r.ok) throw new Error(res.error || r.statusText);
    nextPhone = res;
  } catch (e) {
    window.toast?.(`Phone screen: ${e.message}`);
  } finally {
    if (via === myVia) {
      phone = nextPhone;
      $("#screenphone").disabled = false;
      $("#screenphone").checked = wantPhone;
      $("#screenwins").hidden = !phone?.on;
    }
  }
  if (via !== myVia) return;
  if (!phone?.on) resetZoom();
  if (rfb) { disconnect(); connect(); } else status("OFF");
  syncToggle();
}
function fitPhone() {
  if (!phone?.on || !rfb) return;
  const fw = rfb._fbWidth, fh = rfb._fbHeight;
  if (!fw || !fh) { setTimeout(fitPhone, 200); return; }
  const box = $("#screen"), inner = $("#screenvnc");
  if (!box.clientWidth || !box.clientHeight || !phone.w || !phone.h) return;
  const s = Math.min(box.clientWidth / phone.w, box.clientHeight / phone.h);
  if (s <= 0) return;
  zoom = fw * s / box.clientWidth;
  inner.style.width = `${fw * s}px`; inner.style.height = `${fh * s}px`;
  box.scrollLeft = (phone.x - phone.ox) * s - (box.clientWidth - phone.w * s) / 2;
  box.scrollTop = (phone.y - phone.oy) * s - (box.clientHeight - phone.h * s) / 2;
  applyZoom();
}
window.addEventListener("resize", () => fitPhone());
new ResizeObserver(() => { if (phone?.on && rfb) fitPhone(); }).observe($("#screen"));

function listWins(wins) {
  const rows = wins.map((w) => {
    const b = document.createElement("button");
    b.className = "hostrow";
    b.append(Object.assign(document.createElement("b"), { textContent: w.title }),
      Object.assign(document.createElement("span"), { textContent: w.app }));
    if (w.phone) b.append(Object.assign(document.createElement("em"), { textContent: "on phone" }));
    b.onclick = () => moveWin(w);
    return b;
  });
  $("#winlist").replaceChildren(...rows);
  if (!rows.length) $("#winlist").textContent = "No windows open.";
}
async function moveWin(w) {
  for (const b of $("#winlist").children) b.disabled = true;
  try {
    const r = await fetch(at("/api/screen/windows"), { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hwnd: w.hwnd, phone: !w.phone }) });
    const res = await r.json();
    if (!r.ok) throw new Error(res.error || r.statusText);
    if (!w.phone) { $("#wins").close(); return; }
    listWins(res);
  } catch (e) {
    window.toast?.(`Move window: ${e.message}`);
    for (const b of $("#winlist").children) b.disabled = false;
  }
}
$("#screenwins").onclick = async () => {
  $("#winlist").textContent = "Loading…";
  $("#wins").showModal();
  try { listWins(await (await fetch(at("/api/screen/windows"))).json()); }
  catch (e) { $("#winlist").textContent = `Couldn't list windows: ${e.message}`; }
};
$("#winsclose").onclick = () => $("#wins").close();

$("#screenhost").onchange = async (e) => {
  const streaming = !!rfb;
  await stopStream();
  try { localStorage.setItem("deck.screenhost", e.target.value); } catch { /* fine */ }
  const pick = screens.find((x) => x.via === e.target.value);
  if (!pick) return;
  cfg = pick.cfg; via = pick.via;
  try { phone = await (await fetch(at("/api/screen/phone"))).json(); } catch { phone = null; }
  $("#screenphonectl").hidden = !phone;
  $("#screenwins").hidden = !phone?.on;
  if (streaming && wanted) startStream();
};

function status(text) { $("#screenstatus").textContent = text; }

async function connect() {
  if (rfb || !cfg?.enabled || !wanted) return;
  if (!RFB) {
    status("…");
    const asked = stopped;
    try { RFB = (await import(NOVNC)).default; } catch { status("NO VNC"); return; }
    if (rfb || stopped !== asked || !wanted) return;
  }
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const me = rfb = new RFB($("#screenvnc"), `${proto}://${location.host}${at(cfg.path)}`, { credentials: { password: cfg.password } });
  rfb.viewOnly = !$("#screencontrol").checked;
  applyZoom();
  syncToggle();
  rfb.addEventListener("connect", () => { status("LIVE"); fitPhone(); syncToggle(); if (!rfb.viewOnly) rfb.focus?.(); });
  rfb.addEventListener("disconnect", (e) => { if (rfb !== me) return; rfb = null; status(e.detail.clean ? "OFF" : "LOST"); resetZoom(); syncToggle(); });
  rfb.addEventListener("credentialsrequired", () => status("AUTH?"));
  status("…");
}

let stopped = 0;
function disconnect() {
  stopped++;
  if (rfb) { rfb.disconnect(); status("OFF"); }
  rfb = null;
  resetZoom();
}

// Stream start and stop, with the phone screen attached only in between.
async function startStream() {
  const startVia = via;
  if (wantPhone && phone && !phone.on) await setPhone(true);
  if (!wanted || via !== startVia || document.visibilityState !== "visible") return;
  connect();
}
async function stopStream() {
  const streaming = !!rfb;
  disconnect();
  syncToggle();
  if (streaming && phone?.on) await setPhone(false);
}
setInterval(() => {
  if (rfb && phone?.on && document.visibilityState === "visible") fetch(at("/api/screen/phone"), { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ keep: true }) }).catch(() => {});
}, 60000);
window.addEventListener("pagehide", () => {
  if (rfb && phone?.on) fetch(at("/api/screen/phone"), { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ on: false }), keepalive: true }).catch(() => {});
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") {
    if (rfb) stopStream();
  } else if (!$("#view-screen").hidden && wanted && !rfb) {
    startStream();
  }
});

function syncToggle() {
  $("#screentoggle").textContent = rfb ? "Stop" : "Stream";
  $("#screentoggle").className = rfb ? "ghost" : "primary";
  $("#view-screen").classList.toggle("live", !!rfb);
}

function applyZoom() {
  $("#screenzoom").textContent = zoom > 1 ? "Fit" : "Zoom";
  if (rfb) Object.assign(rfb, { scaleViewport: true, clipViewport: false, dragViewport: false });
}

function setZoom(z, mx, my) {
  const box = $("#screen"), inner = $("#screenvnc");
  z = Math.min(MAX_ZOOM, Math.max(1, z));
  const fx = (box.scrollLeft + mx) / zoom, fy = (box.scrollTop + my) / zoom;
  zoom = z;
  inner.style.width = inner.style.height = z === 1 ? "" : `${z * 100}%`;
  box.scrollLeft = fx * z - mx;
  box.scrollTop = fy * z - my;
  applyZoom();
}

function realSize() {
  const box = $("#screen"), w = rfb?._fbWidth, h = rfb?._fbHeight;
  return w && h && box.clientWidth && box.clientHeight ? Math.max(w / box.clientWidth, h / box.clientHeight) : 3;
}

let gesture = null;
const pts = (t) => [...t].map((p) => ({ x: p.clientX, y: p.clientY }));
const zui = () => window.deckPage?.uiZoom?.() || 1;
function local(p) { const r = $("#screen").getBoundingClientRect(), z = zui(); return { x: (p.x - r.left) / z, y: (p.y - r.top) / z }; }
function mid(a, b) { return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }; }
function ours() { return !rfb || rfb.viewOnly; }

function touchStart(ev) {
  if (!ours()) return;
  ev.stopPropagation(); ev.preventDefault();
  const p = pts(ev.touches);
  gesture = p.length >= 2
    ? { pinch: true, d: Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y), z: zoom, at: mid(p[0], p[1]) }
    : { pinch: false, at: p[0] };
}
function touchMove(ev) {
  if (!gesture) return;
  ev.stopPropagation(); ev.preventDefault();
  const p = pts(ev.touches), box = $("#screen"), z = zui();
  if (gesture.pinch && p.length >= 2) {
    const m = mid(p[0], p[1]), d = Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y);
    box.scrollLeft -= (m.x - gesture.at.x) / z; box.scrollTop -= (m.y - gesture.at.y) / z;
    if (gesture.d > 0 && d > 0) {
      const l = local(m);
      setZoom(gesture.z * d / gesture.d, l.x, l.y);
    }
    gesture.at = m;
  } else if (!gesture.pinch) {
    box.scrollLeft -= (p[0].x - gesture.at.x) / z; box.scrollTop -= (p[0].y - gesture.at.y) / z;
    gesture.at = p[0];
  }
}
function touchEnd(ev) {
  if (!gesture) return;
  ev.stopPropagation(); ev.preventDefault();
  if (ev.touches.length === 0) gesture = null;
  else if (gesture.pinch && ev.touches.length === 1) gesture = { pinch: false, at: pts(ev.touches)[0] };
}
const screenBox = $("#screen");
screenBox.addEventListener("touchstart", touchStart, { capture: true, passive: false });
screenBox.addEventListener("touchmove", touchMove, { capture: true, passive: false });
screenBox.addEventListener("touchend", touchEnd, { capture: true, passive: false });
screenBox.addEventListener("touchcancel", touchEnd, { capture: true, passive: false });

window.deckScreen = {
  hasVnc() { return !!cfg?.enabled; },
  async follow(host, start) {
    await ready;
    const pick = screens.find((x) => (x.via || window.deckPage?.home) === host);
    if (!pick) return;
    if (pick.via !== via) {
      const streaming = !!rfb;
      await stopStream();
      cfg = pick.cfg; via = pick.via;
      $("#screenhost").value = via;
      try { phone = await (await fetch(at("/api/screen/phone"))).json(); } catch { phone = null; }
      $("#screenphonectl").hidden = !phone;
      $("#screenwins").hidden = !phone?.on;
      if (streaming) start = true;
    }
    if (start && !rfb) { wanted = true; startStream(); }
    syncToggle();
  },
  onShow(view) {
    if (view === "screen" && wanted && !rfb) startStream();
    if (view !== "screen") stopStream();
    syncToggle();
  },
};

$("#screentoggle").onclick = () => {
  wanted = !rfb;
  wanted ? startStream() : stopStream();
  syncToggle();
};
$("#screenphone").onchange = (e) => {
  wantPhone = e.target.checked;
  try { localStorage.setItem("deck.screenphone", wantPhone ? "1" : "0"); } catch { /* fine */ }
  if (rfb) setPhone(wantPhone);
};
function setSolo(solo) {
  $("#app").classList.toggle("scrsolo", solo);
  $("#screenchat").setAttribute("aria-pressed", String(!solo));
  $("#screenchat").className = solo ? "ghost" : "primary";
  try { localStorage.setItem("deck.screensolo", solo ? "1" : "0"); } catch { /* fine */ }
}
try { setSolo(localStorage.getItem("deck.screensolo") === "1"); } catch { setSolo(false); }
$("#screenchat").onclick = () => setSolo(!$("#app").classList.contains("scrsolo"));
$("#screencontrol").onchange = (e) => {
  if (rfb) { rfb.viewOnly = !e.target.checked; applyZoom(); if (!rfb.viewOnly) rfb.focus?.(); }
};
$("#screenzoom").onclick = () => {
  const box = $("#screen");
  setZoom(zoom > 1 ? 1 : realSize(), box.clientWidth / 2, box.clientHeight / 2);
};

for (const b of document.querySelectorAll("#screenkeys button[data-sk]")) {
  b.onclick = () => rfb && rfb.sendKey(KEY[b.dataset.sk]);
}

const ready = init();
