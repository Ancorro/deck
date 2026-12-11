// ---- pairing: this device must be paired before it may use the Deck ----
import { $, api, confirmTwice, h, hostRow, onEvent, renderList, since, toast } from "./01-core.js";

let pairCode = null;
function showPairGate(mode) {
  if (mode === "help" && pairCode) return;
  if (mode !== "wait") { clearInterval(approvalTimer); approvalTimer = 0; }
  const g = $("#pairgate");
  $("#pairclaim").hidden = mode !== "claim";
  $("#pairwait").hidden = mode !== "wait";
  $("#pairhelp").hidden = mode !== "help";
  if (!g.open) g.showModal();
  if (mode === "wait") waitForApproval();
}
$("#pairgate").addEventListener("cancel", (e) => e.preventDefault());
$("#pairleave").hidden = !window.Capacitor;
$("#pairleavebtn").onclick = () => { location.href = "https://localhost/#hosts"; };
let approvalTimer = 0;
function waitForApproval() {
  if (approvalTimer) return;
  approvalTimer = setInterval(async () => {
    const me = await fetch("/api/me").then((r) => r.json()).catch(() => null);
    if (me?.device && !me.pending) { clearInterval(approvalTimer); approvalTimer = 0; location.replace("/"); }
    if (me && !me.device) { clearInterval(approvalTimer); approvalTimer = 0; pairCode = null; showPairGate("help"); $("#pairerr").textContent = "Pairing was refused."; }
  }, 2000);
}
$("#pairform").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("POST", "/api/pair/claim", { code: pairCode, name: $("#pairname").value });
    pairCode = null;
    history.replaceState(null, "", "/");
    showPairGate("wait");
  } catch (err) { $("#pairerr").textContent = err.message; }
};
function pairFromHash() {
  if (!location.hash.startsWith("#pair=")) return false;
  clearInterval(approvalTimer); approvalTimer = 0;
  $("#pairerr").textContent = "";
  const q = new URLSearchParams(location.hash.slice(1));
  pairCode = q.get("pair");
  $("#pairapp").hidden = !!window.Capacitor || !/Android/i.test(navigator.userAgent);
  const rawIroh = q.get("iroh") || "", iroh = /^[0-9a-f]{64}$/i.test(rawIroh) ? rawIroh : "", enc = encodeURIComponent;
  $("#pairapplink").href = iroh
    ? `intent://pair?key=${enc(iroh)}&name=${enc(q.get("name") || location.hostname.split(".")[0])}&code=${enc(pairCode)}#Intent;scheme=deck;package=dev.deck.app;end`
    : `intent://${location.host}/?pair=${enc(pairCode)}#Intent;scheme=https;package=dev.deck.app;end`;
  $("#pairname").value = /iPhone|iPad/.test(navigator.userAgent) ? "iPhone" : /Android/.test(navigator.userAgent) ? "Android phone" : "Browser";
  for (const d of document.querySelectorAll("dialog[open]")) if (d.id !== "pairgate") d.close();
  showPairGate("claim");
  return true;
}
window.addEventListener("hashchange", pairFromHash);
(async () => {
  if (pairFromHash()) return;
  const me = await fetch("/api/me").then((r) => r.json()).catch(() => null);
  if (me?.pending) showPairGate("wait");
  else if (me?.enforced && !me.device) showPairGate("help");
})();

// Settings → General → More → Devices: list, remove, and pair a new device (QR + approve).
async function renderDevices() {
  const list = await api("GET", "/api/devices").catch(() => []);
  const ago = (t) => (t ? `${since(t)} ago` : "never");
  renderList($("#devlist"), list.map((d) => hostRow({
    title: d.name,
    sub: d.pending ? "waiting" : `used ${ago(d.last_seen)}`,
    tag: d.me ? "this one" : null,
    extra: d.me ? null : [h("button", { type: "button", class: "ghost small", onclick: async (e) => {
      if (!confirmTwice(e.currentTarget)) return;
      await api("DELETE", `/api/devices/${encodeURIComponent(d.id)}`).catch((err) => toast(err.message));
      renderDevices();
    } }, "Remove")],
  })), "No devices paired yet.");
}
let pairPoll = 0, shownCode = null;
$("#devbtn").onclick = () => { $("#pairbox").hidden = true; renderDevices(); $("#devices").showModal(); };
$("#devclose").onclick = () => $("#devices").close();
$("#pairnew").onclick = async () => {
  try {
    const { code, iroh, name, url } = await api("POST", "/api/pair/start");
    shownCode = code;
    const origin = url && /^(127\.|localhost$|\[::1\]$)/.test(location.hostname) ? url.replace(/\/$/, "") : location.origin;
    const link = `${origin}/#pair=${code}${iroh ? `&iroh=${iroh}&name=${encodeURIComponent(name)}` : ""}`;
    $("#pairqr").src = `/api/pair/qr.svg?url=${encodeURIComponent(link)}`;
    $("#pairlink").href = link; $("#pairlink").textContent = link;
    $("#pairlink").onclick = (e) => { e.preventDefault(); location.hash = link.split("#")[1]; };
    $("#pairask").textContent = "Waiting for the new device to scan…";
    $("#pairbox").hidden = false;
    clearInterval(pairPoll);
    const until = Date.now() + 5 * 60 * 1000;
    pairPoll = setInterval(async () => {
      if (shownCode !== code || Date.now() > until) {
        if (shownCode === code) $("#pairask").textContent = "Code expired.";
        clearInterval(pairPoll); pairPoll = 0; return;
      }
      const { device } = await api("GET", `/api/pair/pending?code=${encodeURIComponent(code)}`).catch(() => ({}));
      if (!device || shownCode !== code) return;
      clearInterval(pairPoll); pairPoll = 0;
      $("#pairask").textContent = `"${device.name}" is asking to join.`;
      $("#pairapprovetext").textContent = `Allow "${device.name}" to use this Deck?`;
      $("#pairapprove").showModal();
    }, 2000);
  } catch (e) { toast(e.message); }
};
function devicesPairFromHash() {
  if (location.hash !== "#devices-pair") return;
  history.replaceState(null, "", "/");
  $("#devbtn").onclick();
  $("#pairnew").onclick();
}
window.addEventListener("hashchange", devicesPairFromHash);
devicesPairFromHash();
for (const [btn, allow] of [["#pairallow", true], ["#pairdeny", false]]) $(btn).onclick = async () => {
  $("#pairapprove").close();
  const code = shownCode;
  shownCode = null;
  clearInterval(pairPoll); pairPoll = 0;
  if (!code) return;
  try {
    await api("POST", "/api/pair/decide", { code, allow });
    toast(allow ? "Device allowed" : "Device denied");
  } catch (e) { toast(e.message); }
  $("#pairbox").hidden = true;
  renderDevices();
};
$("#pairapprove").addEventListener("cancel", (e) => e.preventDefault());

onEvent("pair", (mode) => showPairGate(mode));

export { showPairGate };
