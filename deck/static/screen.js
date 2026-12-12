// @ts-check
// Screen tab: the host's desktop over VNC (noVNC). Only connected while the tab is open and toggled on.
import { $, errText, h, HOME_HOST, hostBase, limit, readKey, toast, tryGet, uiZoom, writeKey } from "./app/01-core.js";

/** @typedef {{ enabled: false } | { enabled: true; path: string; password: string }} ScreenCfg */
/** @typedef {{ name: string; aka: string; via: string; cfg: ScreenCfg & { enabled: true } }} Screen */
// The phone screen (deck/win/phonescreen.ps1): a portrait monitor at x, y of a desktop whose corner is ox, oy.
/** @typedef {{ on: boolean; ox: number; oy: number; x: number; y: number; w: number; h: number; modes: string[] }} Phone */
/** @typedef {{ hwnd: number; title: string; app: string; phone: boolean }} Win */
/** @typedef {{ name: string; aka?: string; current?: boolean }} Host */
// noVNC's RFB: the parts used here (its framebuffer size is private, but the only way to fit the phone monitor).
/** @typedef {EventTarget & { viewOnly: boolean; scaleViewport: boolean; clipViewport: boolean; dragViewport: boolean; _fbWidth?: number; _fbHeight?: number; disconnect(): void; focus(): void; sendKey(keysym: number): void }} Rfb */
/** @typedef {new (el: HTMLElement, url: string, opts: { credentials: { password: string } }) => Rfb} RfbClass */

const NOVNC = "https://cdn.jsdelivr.net/npm/@novnc/novnc@1.7.0/core/rfb.js";
/** @type {RfbClass | null} */
let RFB = null;

/** @type {Record<string, number>} */
const KEY = { enter: 0xff0d, backspace: 0xff08, esc: 0xff1b, tab: 0xff09 };
/** @type {ScreenCfg} */
let cfg = { enabled: false };
/** @type {Rfb | null} */
let rfb = null;
let wanted = false, zoom = 1;
let via = "";
/** @type {Screen[]} */
let screens = [];
/** @param {string} path */
const at = (path) => `${hostBase(via)}${path}`;
const MAX_ZOOM = 8;
const box = $("#screen"), inner = $("#screenvnc");

/** @param {string} path @param {unknown} body @param {RequestInit} [opts] */
async function post(path, body, opts = {}) {
  const r = await fetch(at(path), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), ...opts });
  const res = /** @type {unknown} */ (await r.json());
  if (!r.ok) throw new Error((/** @type {{ error?: string }} */ (res)).error || r.statusText);
  return res;
}

// Every host with a screen, this one first; a peer that does not answer has none.
async function findScreens() {
  /** @type {ScreenCfg} */
  const mine = await tryGet("/api/screen", { enabled: false });
  /** @type {{ hosts?: Host[] }} */
  const { hosts = [] } = await tryGet("/api/hosts", {});
  const me = hosts.find((x) => x.current);
  /** @param {Host | undefined} x @param {string} hostVia @param {ScreenCfg | null} c @returns {Screen[]} */
  const entry = (x, hostVia, c) => (c?.enabled ? [{ name: x?.name || "", aka: x?.aka || "", via: hostVia, cfg: c }] : []);
  const others = await Promise.all(hosts.filter((x) => !x.current).map((x) => limit(async () => {
    /** @type {ScreenCfg | null} */
    const c = await tryGet(`/peer/${encodeURIComponent(x.name)}/api/screen`, null);
    return entry(x, x.name, c);
  })));
  return [...entry(me, "", mine), ...others.flat()];
}

/** @type {Phone | null} */
let phone = null;
let wantPhone = false;
// The phone screen of the host now shown (null: that host has none).
async function loadPhone() {
  phone = await tryGet(at("/api/screen/phone"), null);
  $("#screenphonectl").hidden = !phone;
  $("#screenwins").hidden = !phone?.on;
}

async function init() {
  screens = await findScreens();
  const kept = readKey("deck.screenhost");
  const pick = screens.find((x) => x.via === kept) || screens[0];
  cfg = pick ? pick.cfg : { enabled: false };
  via = pick ? pick.via : "";
  const sel = $("#screenhost");
  sel.replaceChildren(...screens.map((x) => h("option", { value: x.via, ...(x.via === via ? { selected: "" } : {}) }, x.aka || x.name || "this host")));
  sel.hidden = screens.length < 2 && !via;
  sel.disabled = screens.length < 2;
  $("#screentab").hidden = !cfg.enabled;
  if (!cfg.enabled) return;
  await loadPhone();
  wantPhone = readKey("deck.screenphone") === "1";
  $("#screenphone").checked = wantPhone;
}

// ---- phone screen: virtual portrait monitor ----
// The tallest mode that still fits the pane's shape.
/** @param {Phone} p */
function pickMode(p) {
  const want = box.clientWidth > 0 && box.clientHeight > 0 ? box.clientHeight / box.clientWidth : 16 / 9;
  const modes = p.modes.map((m) => m.split("x").map(Number)).sort((a, b) => a[1] / a[0] - b[1] / b[0]);
  return modes.filter(([w, h]) => h / w <= want + 0.02).pop() || modes[0];
}
function resetZoom() {
  zoom = 1;
  inner.style.width = inner.style.height = "";
  box.scrollLeft = box.scrollTop = 0;
  applyZoom();
}
/** @param {boolean} on */
async function setPhone(on) {
  const myVia = via;
  $("#screenphone").disabled = true;
  status("…");
  let nextPhone = phone;
  try {
    const [w, h] = on && phone ? pickMode(phone) : [0, 0];
    nextPhone = /** @type {Phone} */ (await post("/api/screen/phone", { on, w, h }));
  } catch (e) {
    toast(`Phone screen: ${errText(e)}`);
  }
  if (via !== myVia) return;
  phone = nextPhone;
  $("#screenphone").disabled = false;
  $("#screenphone").checked = wantPhone;
  $("#screenwins").hidden = !phone?.on;
  if (!phone?.on) resetZoom();
  if (rfb) { disconnect(); void connect(); } else status("OFF");
  syncToggle();
}
// Zoom and scroll so the phone monitor fills the pane.
function fitPhone() {
  if (!phone?.on || !rfb) return;
  const fw = rfb._fbWidth, fh = rfb._fbHeight;
  if (!fw || !fh) { setTimeout(fitPhone, 200); return; }
  const s = Math.min(box.clientWidth / phone.w, box.clientHeight / phone.h);
  if (!(s > 0 && Number.isFinite(s))) return; // a hidden pane, or a monitor with no size
  zoom = fw * s / box.clientWidth;
  inner.style.width = `${fw * s}px`; inner.style.height = `${fh * s}px`;
  box.scrollLeft = (phone.x - phone.ox) * s - (box.clientWidth - phone.w * s) / 2;
  box.scrollTop = (phone.y - phone.oy) * s - (box.clientHeight - phone.h * s) / 2;
  applyZoom();
}
window.addEventListener("resize", () => fitPhone());
new ResizeObserver(() => fitPhone()).observe(box);

/** @param {Win[]} wins */
function listWins(wins) {
  const rows = wins.map((w) => {
    const b = document.createElement("button");
    b.className = "hostrow";
    b.append(Object.assign(document.createElement("b"), { textContent: w.title }),
      Object.assign(document.createElement("span"), { textContent: w.app }));
    if (w.phone) b.append(Object.assign(document.createElement("em"), { textContent: "on phone" }));
    b.onclick = () => void moveWin(w);
    return b;
  });
  $("#winlist").replaceChildren(...rows);
  if (!rows.length) $("#winlist").textContent = "No windows open.";
}
/** @param {boolean} off */
function winButtonsOff(off) {
  for (const b of $("#winlist").querySelectorAll("button")) b.disabled = off;
}
// To the phone: the list closes. Back: the list stays, as it is now.
/** @param {Win} w */
async function moveWin(w) {
  winButtonsOff(true);
  try {
    const res = /** @type {Win[]} */ (await post("/api/screen/windows", { hwnd: w.hwnd, phone: !w.phone }));
    if (!w.phone) { $("#wins").close(); return; }
    listWins(res);
  } catch (e) {
    toast(`Move window: ${errText(e)}`);
    winButtonsOff(false);
  }
}
$("#screenwins").onclick = async () => {
  $("#winlist").textContent = "Loading…";
  $("#wins").showModal();
  try {
    const r = await fetch(at("/api/screen/windows"));
    const wins = /** @type {unknown} */ (await r.json());
    listWins(/** @type {Win[]} */ (wins));
  }
  catch (e) { $("#winlist").textContent = `Couldn't list windows: ${errText(e)}`; }
};
$("#winsclose").onclick = () => $("#wins").close();

// Show another host's screen: what streamed before streams again.
/** @param {Screen} pick @param {boolean} restart */
async function switchTo(pick, restart) {
  await stopStream();
  cfg = pick.cfg; via = pick.via;
  $("#screenhost").value = via;
  await loadPhone();
  if (restart && wanted) void startStream();
}
$("#screenhost").onchange = () => {
  const streaming = !!rfb, v = $("#screenhost").value;
  writeKey("deck.screenhost", v);
  const pick = screens.find((x) => x.via === v);
  if (pick) void switchTo(pick, streaming);
  else void stopStream();
};

/** @param {string} text */
function status(text) { $("#screenstatus").textContent = text; }

let stopped = 0;
async function loadRfb() {
  status("…");
  const mod = /** @type {unknown} */ (await import(NOVNC));
  RFB = (/** @type {{ default: RfbClass }} */ (mod)).default;
}
async function connect() {
  if (rfb || !cfg.enabled || !wanted) return;
  if (!RFB) {
    const asked = stopped;
    try { await loadRfb(); } catch { status("NO VNC"); return; }
    if (rfb || stopped !== asked || !wanted) return;
  }
  openRfb(/** @type {RfbClass} */ (RFB), cfg);
}
/** @param {RfbClass} Rfb @param {ScreenCfg & { enabled: true }} c */
function openRfb(Rfb, c) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const me = new Rfb(inner, `${proto}://${location.host}${at(c.path)}`, { credentials: { password: c.password } });
  rfb = me;
  me.viewOnly = !$("#screencontrol").checked;
  applyZoom();
  syncToggle();
  me.addEventListener("connect", () => { status("LIVE"); fitPhone(); syncToggle(); if (!me.viewOnly) me.focus(); });
  me.addEventListener("disconnect", (e) => {
    if (rfb !== me) return;
    rfb = null;
    status((/** @type {CustomEvent<{ clean: boolean }>} */ (e)).detail.clean ? "OFF" : "LOST");
    resetZoom();
    syncToggle();
  });
  me.addEventListener("credentialsrequired", () => status("AUTH?"));
  status("…");
}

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
  await connect();
}
async function stopStream() {
  const streaming = !!rfb;
  disconnect();
  syncToggle();
  if (streaming && phone?.on) await setPhone(false);
}
// The host turns an unwatched phone screen off; a stream that is watched says so.
setInterval(() => {
  if (rfb && phone?.on && document.visibilityState === "visible") post("/api/screen/phone", { keep: true }).catch(() => undefined);
}, 60000);
window.addEventListener("pagehide", () => {
  if (rfb && phone?.on) post("/api/screen/phone", { on: false }, { keepalive: true }).catch(() => undefined);
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") {
    if (rfb) void stopStream();
  } else if (!$("#view-screen").hidden && wanted && !rfb) {
    void startStream();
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

/** @param {number} z @param {number} mx @param {number} my */
function setZoom(z, mx, my) {
  z = Math.min(MAX_ZOOM, Math.max(1, z));
  const fx = (box.scrollLeft + mx) / zoom, fy = (box.scrollTop + my) / zoom;
  zoom = z;
  inner.style.width = inner.style.height = z === 1 ? "" : `${z * 100}%`;
  box.scrollLeft = fx * z - mx;
  box.scrollTop = fy * z - my;
  applyZoom();
}

// The zoom that shows the desktop pixel for pixel (3 before the first frame).
function realSize() {
  const w = rfb?._fbWidth, h = rfb?._fbHeight;
  return w && h && box.clientWidth && box.clientHeight ? Math.max(w / box.clientWidth, h / box.clientHeight) : 3;
}

// ---- touch: one finger scrolls, two pinch-zoom, while the desktop is not being controlled ----
/** @typedef {{ x: number; y: number }} Pt */
/** @type {{ pinch: true; d: number; z: number; at: Pt } | { pinch: false; at: Pt } | null} */
let gesture = null;
/** @param {TouchList} t @returns {Pt[]} */
const pts = (t) => [...t].map((p) => ({ x: p.clientX, y: p.clientY }));
/** @param {Pt} p */
function local(p) { const r = box.getBoundingClientRect(), z = uiZoom(); return { x: (p.x - r.left) / z, y: (p.y - r.top) / z }; }
/** @param {Pt} a @param {Pt} b */
function mid(a, b) { return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }; }
/** @param {Pt} a @param {Pt} b */
const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
function ours() { return !rfb || rfb.viewOnly; }
/** @param {Pt} from @param {Pt} to */
function pan(from, to) {
  const z = uiZoom();
  box.scrollLeft -= (to.x - from.x) / z; box.scrollTop -= (to.y - from.y) / z;
}

/** @param {TouchEvent} ev */
function touchStart(ev) {
  if (!ours()) return;
  ev.stopPropagation(); ev.preventDefault();
  const p = pts(ev.touches);
  gesture = p.length >= 2 ? { pinch: true, d: dist(p[0], p[1]), z: zoom, at: mid(p[0], p[1]) } : { pinch: false, at: p[0] };
}
/** @param {TouchEvent} ev */
function touchMove(ev) {
  if (!gesture) return;
  ev.stopPropagation(); ev.preventDefault();
  const p = pts(ev.touches);
  if (gesture.pinch && p.length >= 2) {
    const m = mid(p[0], p[1]), d = dist(p[0], p[1]);
    pan(gesture.at, m);
    if (gesture.d > 0 && d > 0) {
      const l = local(m);
      setZoom(gesture.z * d / gesture.d, l.x, l.y);
    }
    gesture.at = m;
  } else if (!gesture.pinch) {
    pan(gesture.at, p[0]);
    gesture.at = p[0];
  }
}
/** @param {TouchEvent} ev */
function touchEnd(ev) {
  if (!gesture) return;
  ev.stopPropagation(); ev.preventDefault();
  if (ev.touches.length === 0) gesture = null;
  else if (gesture.pinch && ev.touches.length === 1) gesture = { pinch: false, at: pts(ev.touches)[0] };
}
for (const [type, fn] of /** @type {const} */ ([["touchstart", touchStart], ["touchmove", touchMove], ["touchend", touchEnd], ["touchcancel", touchEnd]]))
  box.addEventListener(type, fn, { capture: true, passive: false });

const ready = init();
window.deckScreen = {
  // A chat's computer session streams its own host's screen.
  async follow(host, start) {
    await ready;
    const pick = screens.find((x) => (x.via || HOME_HOST) === host);
    if (!pick) return;
    if (pick.via !== via) {
      if (rfb) start = true;
      await switchTo(pick, false);
    }
    if (start && !rfb) { wanted = true; void startStream(); }
    syncToggle();
  },
  onShow(view) {
    if (view === "screen" && wanted && !rfb) void startStream();
    if (view !== "screen") void stopStream();
    syncToggle();
  },
};

$("#screentoggle").onclick = () => {
  wanted = !rfb;
  void (wanted ? startStream() : stopStream());
  syncToggle();
};
$("#screenphone").onchange = () => {
  wantPhone = $("#screenphone").checked;
  writeKey("deck.screenphone", wantPhone ? "1" : "0");
  if (rfb) void setPhone(wantPhone);
};
// Solo: the stream takes the chat's place.
/** @param {boolean} solo */
function setSolo(solo) {
  $("#app").classList.toggle("scrsolo", solo);
  $("#screenchat").setAttribute("aria-pressed", String(!solo));
  $("#screenchat").className = solo ? "ghost" : "primary";
  writeKey("deck.screensolo", solo ? "1" : "0");
}
setSolo(readKey("deck.screensolo") === "1");
$("#screenchat").onclick = () => setSolo(!$("#app").classList.contains("scrsolo"));
$("#screencontrol").onchange = () => {
  if (!rfb) return;
  rfb.viewOnly = !$("#screencontrol").checked;
  applyZoom();
  if (!rfb.viewOnly) rfb.focus();
};
$("#screenzoom").onclick = () => setZoom(zoom > 1 ? 1 : realSize(), box.clientWidth / 2, box.clientHeight / 2);

for (const b of $("#screenkeys").querySelectorAll("button[data-sk]")) {
  b.addEventListener("click", () => rfb?.sendKey(KEY[b.getAttribute("data-sk") || ""]));
}
