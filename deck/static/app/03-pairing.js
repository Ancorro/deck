// @ts-check
import { $, api, confirmTwice, errText, h, hostRow, onEvent, renderList, since, toast } from "./01-core.js";

/** @typedef {{ enforced: boolean; local: boolean; device: { id: string; name: string } | null; pending: boolean }} Me */
/** @typedef {{ id: string; name: string; created: number; last_seen: number | null; pending: boolean; me: boolean }} Device */

/** @returns {Promise<Me | null>} */
const fetchMe = () => fetch("/api/me").then((r) => /** @type {Promise<Me>} */ (r.json())).catch(() => null);

/** @type {string | null} */
let pairCode = null;
/** @type {ReturnType<typeof setInterval> | undefined} */
let approvalTimer;
function stopApproval() { clearInterval(approvalTimer); approvalTimer = undefined; }

/** @param {PairMode} mode */
function showPairGate(mode) {
  if (mode === "help" && pairCode) return;
  if (mode !== "wait") stopApproval();
  const g = $("#pairgate");
  $("#pairclaim").hidden = mode !== "claim";
  $("#pairwait").hidden = mode !== "wait";
  $("#pairhelp").hidden = mode !== "help";
  if (!g.open) g.showModal();
  if (mode === "wait") waitForApproval();
}
$("#pairgate").addEventListener("cancel", (e) => e.preventDefault());
$("#pairleave").hidden = !window.Capacitor;
$("#pairleavebtn").onclick = () => { location.href = "https://localhost/#pair"; };
function waitForApproval() {
  if (approvalTimer) return;
  approvalTimer = setInterval(() => void fetchMe().then((me) => {
    if (me?.device && !me.pending) { stopApproval(); location.replace("/"); }
    if (me && !me.device) { stopApproval(); pairCode = null; showPairGate("help"); $("#pairerr").textContent = "Pairing was refused."; }
  }), 2000);
}
$("#pairform").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("POST", "/api/pair/claim", { code: pairCode, name: $("#pairname").value });
    pairCode = null;
    history.replaceState(null, "", "/");
    showPairGate("wait");
  } catch (err) { $("#pairerr").textContent = errText(err); }
};
/** @param {string} ua */
const deviceName = (ua) => {
  if (/iPhone|iPad/.test(ua)) return "iPhone";
  return /Android/.test(ua) ? "Android phone" : "Browser";
};
/** @param {URLSearchParams} q @param {string} code */
function appLink(q, code) {
  const rawIroh = q.get("iroh") || "", enc = encodeURIComponent;
  if (!/^[0-9a-f]{64}$/i.test(rawIroh)) return `intent://${location.host}/?pair=${enc(code)}#Intent;scheme=https;package=dev.deck.app;end`;
  const name = q.get("name") || location.hostname.split(".")[0];
  return `intent://pair?key=${enc(rawIroh)}&name=${enc(name)}&code=${enc(code)}#Intent;scheme=deck;package=dev.deck.app;end`;
}
function pairFromHash() {
  if (!location.hash.startsWith("#pair=")) return false;
  stopApproval();
  $("#pairerr").textContent = "";
  const q = new URLSearchParams(location.hash.slice(1));
  const code = pairCode = q.get("pair") || "";
  $("#pairapp").hidden = !!window.Capacitor || !/Android/i.test(navigator.userAgent);
  $("#pairapplink").href = appLink(q, code);
  $("#pairname").value = deviceName(navigator.userAgent);
  for (const d of document.querySelectorAll("dialog")) if (d.open && d.id !== "pairgate") d.close();
  showPairGate("claim");
  return true;
}
window.addEventListener("hashchange", pairFromHash);
if (!pairFromHash()) {
  void fetchMe().then((me) => {
    if (me?.pending) showPairGate("wait");
    else if (me?.enforced && !me.device) showPairGate("help");
  });
}

async function renderDevices() {
  const list = /** @type {Device[]} */ (await api("GET", "/api/devices").catch(() => []));
  /** @param {number | null} t */
  const ago = (t) => (t ? `${since(t)} ago` : "never");
  renderList($("#devlist"), list.map((d) => hostRow({
    title: d.name,
    sub: d.pending ? "waiting" : `used ${ago(d.last_seen)}`,
    tag: d.me ? "this one" : null,
    extra: d.me ? null : [h("button", { type: "button", class: "ghost small", onclick: async (/** @type {MouseEvent} */ e) => {
      if (!confirmTwice(/** @type {HTMLElement} */ (e.currentTarget))) return;
      await api("DELETE", `/api/devices/${encodeURIComponent(d.id)}`).catch((err) => toast(errText(err)));
      await renderDevices();
    } }, "Remove")],
  })), "No devices paired yet.");
}
/** @type {ReturnType<typeof setInterval> | undefined} */
let pairPoll;
/** @type {string | null} */
let shownCode = null;
function stopPairPoll() { clearInterval(pairPoll); pairPoll = undefined; }
function openDevices() { $("#pairbox").hidden = true; void renderDevices(); $("#devices").showModal(); }
$("#devbtn").onclick = openDevices;
$("#devclose").onclick = () => $("#devices").close();
/** @param {string} code */
async function askPending(code) {
  /** @type {{ device?: { id: string; name: string } | null }} */
  const { device } = await api("GET", `/api/pair/pending?code=${encodeURIComponent(code)}`).catch(() => ({}));
  if (!device || shownCode !== code) return;
  stopPairPoll();
  $("#pairask").textContent = `"${device.name}" is asking to join.`;
  $("#pairapprovetext").textContent = `Allow "${device.name}" to use this Deck?`;
  $("#pairapprove").showModal();
}
async function startPairing() {
  try {
    /** @type {{ code: string; iroh: string | null; name: string; url: string | null }} */
    const { code, iroh, name, url } = await api("POST", "/api/pair/start");
    shownCode = code;
    const hasPublicUrl = Boolean(url && /^https:\/\//i.test(url));
    const onLocal = /^(127\.|localhost$|\[::1\]$)/.test(location.hostname);
    const origin = (hasPublicUrl && onLocal ? /** @type {string} */ (url) : location.origin).replace(/\/$/, "");
    const link = (!hasPublicUrl && onLocal && iroh)
      ? `deck://pair?key=${iroh}&name=${encodeURIComponent(name)}&code=${code}`
      : `${origin}/#pair=${code}${iroh ? `&iroh=${iroh}&name=${encodeURIComponent(name)}` : ""}`;
    $("#pairqr").src = `/api/pair/qr.svg?url=${encodeURIComponent(link)}`;
    $("#pairlink").href = link; $("#pairlink").textContent = link;
    $("#pairlink").onclick = (e) => {
      if (link.startsWith("deck://")) return;
      e.preventDefault();
      location.hash = link.split("#")[1];
    };
    $("#pairask").textContent = "Waiting for the new device to scan…";
    $("#pairbox").hidden = false;
    clearInterval(pairPoll);
    const until = Date.now() + 5 * 60 * 1000;
    pairPoll = setInterval(() => {
      if (shownCode === code && Date.now() <= until) { void askPending(code); return; }
      if (shownCode === code) $("#pairask").textContent = "Code expired.";
      stopPairPoll();
    }, 2000);
  } catch (e) { toast(errText(e)); }
}
$("#pairnew").onclick = startPairing;
function pairDevice() {
  openDevices();
  void startPairing();
}
$("#setpair").onclick = pairDevice;
function devicesPairFromHash() {
  if (location.hash !== "#devices-pair") return;
  history.replaceState(null, "", "/");
  pairDevice();
}
window.addEventListener("hashchange", devicesPairFromHash);
devicesPairFromHash();
/** @param {boolean} allow */
async function decide(allow) {
  $("#pairapprove").close();
  const code = shownCode;
  shownCode = null;
  stopPairPoll();
  if (!code) return;
  try {
    await api("POST", "/api/pair/decide", { code, allow });
    toast(allow ? "Device allowed" : "Device denied");
  } catch (e) { toast(errText(e)); }
  $("#pairbox").hidden = true;
  await renderDevices();
}
$("#pairallow").onclick = () => decide(true);
$("#pairdeny").onclick = () => decide(false);
$("#pairapprove").addEventListener("cancel", (e) => e.preventDefault());

onEvent("pair", (mode) => showPairGate(mode));
