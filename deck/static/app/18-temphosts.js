// @ts-check
import { $, api, confirmTwice, copyText, errText, h, HOME_HOST, hostBase, S, toast, writeKey } from "./01-core.js";
import { getCachedHostSettings, openNew, renderChips } from "./05-tabs.js";
import { hostLabel, hostList, loadHosts, tempLeft } from "./13-settings.js";

/** @typedef {{ name: string; usd_month: number }} KeptHost */
/** @typedef {{ name: string; state: "queued" | "starting" | "resuming" | "stopping" | "deleting" | "failed"; next?: string; at: number; error?: string }} TempJob */
/** @typedef {"connected" | "connect" | "cloud"} HostsTab */
/** @typedef {{ name: string; url: string; iroh: string; aka: string; led: string }} ConnectPayload */
/** @typedef {{ ok?: boolean; code?: string; via?: string; error?: string }} TestResult */
/** @typedef {{ name?: string; iroh?: string; url?: string; connect_link?: string; has_key?: boolean; commands?: { unix?: string; windows?: string } }} JoinInfo */
/** @typedef {(text: string, run: (btn?: HTMLElement) => unknown) => HTMLButtonElement} MenuItemFn */

const HOURS = [1, 4, 12, 24];
const IROH_RE = /^[0-9a-f]{64}$/i;
/** @type {Record<string, string>} */
const DONE_MSG = { deleting: "is deleted", stopping: "is stopped (files kept)" };
/** @type {Record<string, string>} */
const QUEUE_MSG = { starting: "waiting to start…", resuming: "waiting to resume…", stopping: "waiting to stop…", deleting: "waiting to delete…" };
/** @param {TempJob} j */
const jobLabel = (j) => (j.state === "queued" ? QUEUE_MSG[j.next || ""] || "queued…" : `${j.state}…`);
const dlg = $("#temphosts");
let hours = 4;
/** @type {HostsTab} */
let activeTab = "connected";
/** @type {"unix" | "windows"} */
let joinOs = "unix";
/** @type {TempJob[]} */
let jobs = [];
/** @type {KeptHost[]} */
let kept = [];
/** @type {ReturnType<typeof setTimeout> | undefined} */
let timer;
let connectBusy = false;
let connectSeq = 0;
let autoFilledName = "";
/** @type {Set<string>} */
const removingHosts = new Set();

/** The host that can start temporary hosts (preferring an online peer when this host cannot), or "". */
function tempLauncher() {
  if (S.prefs.temphosts) return HOME_HOST;
  const peers = hostList.filter((x) => !x.temp && x.name !== HOME_HOST && getCachedHostSettings(x.name)?.temphosts);
  const online = peers.find((x) => S.hostsSeen.find((s) => s.name === x.name)?.online !== false);
  return (online || peers[0])?.name || "";
}
const launchPath = () => `${hostBase(tempLauncher())}/api/temp-launch`;
/** @param {string} name */
const tempJob = (name) => jobs.find((j) => j.name === name && j.state !== "failed") || null;
/** @param {string} name */
const openTempChats = (name) => S.sessions.filter((s) => s.host === name && s.running && !s.draft).length;
/** @param {unknown} e */
function showTempErr(e) {
  if (dlg.open && activeTab === "cloud") $("#temperr").textContent = errText(e);
  else toast(errText(e));
}

function syncHostsBadge() {
  const row = $("#settemprow");
  row.hidden = false;
  const badge = $("#hostscount");
  const activeJobs = jobs.filter((j) => j.state !== "failed").length;
  const count = activeJobs || (hostList.length > 1 ? hostList.length : 0);
  badge.hidden = !count;
  badge.textContent = String(count);
}

/** @param {string} text @param {string} [cls] */
const pill = (text, cls = "") => h("span", { class: `hostpill${cls ? ` ${cls}` : ""}` }, text);

/** @param {string} name @param {string} ask */
function stopButton(name, ask) {
  const btn = h("button", { type: "button", class: "ghost small", title: "Stop the machine and keep its files", onclick: () => {
    if (confirmTwice(btn, ask)) void stopTempHost(name);
  } }, "Stop");
  return btn;
}
/** @param {string} name @param {string} ask */
function deleteButton(name, ask) {
  const del = h("button", { type: "button", class: "ghost small", title: "Delete the machine and its files", onclick: () => {
    if (confirmTwice(del, ask)) void deleteTempHost(name);
  } }, "Delete");
  return del;
}
/** @param {string} name */
function removeLinkedButton(name) {
  const btn = h("button", { type: "button", class: "ghost small", title: "Remove this linked host from Deck", onclick: () => {
    if (confirmTwice(btn, "Confirm remove")) void removeLinkedHost(name, btn);
  } }, "Remove");
  return btn;
}

/** @param {HostInfo} x */
function hostOnlineState(x) {
  if (x.current) return true;
  const seen = S.hostsSeen.find((s) => s.name === x.name);
  return seen?.online ?? null;
}

/** @type {Record<string, string | undefined>} */
const VIA_LABEL = { iroh: "iroh", tailscale: "Tailscale" };
/** @param {HostInfo} x @param {boolean | null} online */
function onlinePill(x, online) {
  if (x.current) return pill("This PC", "ok");
  if (online === null) return null;
  return online ? pill("Online", "ok") : pill("Offline", "off");
}
/** @param {string} name */
function tempPill(name) {
  const job = tempJob(name);
  return pill(job ? jobLabel(job) : `Temp · ${tempLeft(name)}`, "temp");
}
/** @param {HostInfo} x @param {boolean | null} online @param {number} chats */
function hostPills(x, online, chats) {
  const via = VIA_LABEL[x.via || ""];
  return [
    onlinePill(x, online),
    via ? pill(via) : null,
    x.linked ? pill("Linked") : null,
    x.temp ? tempPill(x.name) : null,
    chats ? pill(`${chats} chat${chats === 1 ? "" : "s"}`) : null,
  ].filter((p) => p !== null);
}

/** @param {string} name @param {string} more */
function tempActions(name, more) {
  if (tempJob(name)) return [];
  const chats = openTempChats(name);
  const extend = h("button", { type: "button", class: "ghost small", title: "Keep it for an hour longer", onclick: () => void addHour(name) }, more);
  if (!tempLauncher()) return [extend];
  return [
    extend,
    stopButton(name, chats ? `Stop with ${chats} open?` : "Tap again"),
    deleteButton(name, chats ? `Delete with ${chats} open?` : "Tap again"),
  ];
}
/** @param {HostInfo} x */
function hostCardActions(x) {
  const canStart = hostOnlineState(x) !== false && !(x.name === HOME_HOST && S.prefs.hosting === false);
  /** @type {HTMLElement[]} */
  const acts = [];
  if (canStart) {
    acts.push(h("button", { type: "button", class: "ghost small", onclick: () => { dlg.close(); void openNew(x.name, true); } }, "+ Chat"));
  }
  if (x.temp) acts.push(...tempActions(x.name, "+1h"));
  else if (x.linked) acts.push(removeLinkedButton(x.name));
  return acts;
}

/** @param {HostInfo} x */
function connectedCard(x) {
  const online = hostOnlineState(x);
  const chats = openTempChats(x.name);
  const ledCls = `hostcard-led${x.temp ? " temp" : ""}${online === false ? " off" : ""}`;
  const label = hostLabel(x.name);
  return h("div", { class: "hostcard", style: `--hostled: ${x.led || "var(--frame-text-3)"}` },
    h("span", { class: ledCls, "aria-hidden": "true" }),
    h("div", { class: "hostcard-main" },
      h("div", { class: "hostcard-head" },
        h("b", {}, label),
        label !== x.name ? h("span", { class: "hostcard-id" }, x.name) : null),
      h("div", { class: "hostcard-pills" }, ...hostPills(x, online, chats))),
    h("div", { class: "hostcard-acts" }, ...hostCardActions(x)));
}

/** @param {KeptHost} k */
function keptRow(k) {
  const canCloud = Boolean(tempLauncher());
  const on = h("button", { type: "button", class: "ghost small", title: `Run it again for ${hours} hour${hours === 1 ? "" : "s"}`,
    onclick: () => void change("POST", `/${encodeURIComponent(k.name)}/resume`, { hours }) }, "Resume");
  return h("div", { class: "hostcard", style: "--hostled: var(--frame-text-3)" },
    h("span", { class: "hostcard-led temp off", "aria-hidden": "true" }),
    h("div", { class: "hostcard-main" },
      h("div", { class: "hostcard-head" }, h("b", {}, k.name)),
      h("div", { class: "hostcard-sub" }, `stopped · files kept, $${k.usd_month.toFixed(2)} a month`)),
    h("div", { class: "hostcard-acts" }, ...(canCloud ? [on, deleteButton(k.name, "Delete its files?")] : [])));
}
/** @param {HostInfo} x */
function liveRow(x) {
  const job = tempJob(x.name);
  const chats = openTempChats(x.name);
  const open = chats ? ` · ${chats} open chat${chats === 1 ? "" : "s"}` : "";
  const kind = x.spot ? "" : " · won't be stopped early";
  return h("div", { class: "hostcard", style: `--hostled: ${x.led || "var(--warn)"}` },
    h("span", { class: "hostcard-led temp", "aria-hidden": "true" }),
    h("div", { class: "hostcard-main" },
      h("div", { class: "hostcard-head" }, h("b", {}, hostLabel(x.name))),
      h("div", { class: "hostcard-sub" }, job ? jobLabel(job) : tempLeft(x.name) + kind + open)),
    h("div", { class: "hostcard-acts" }, ...tempActions(x.name, "+1 hour")));
}
/** @param {TempJob} j */
function jobRow(j) {
  if (j.state === "failed") {
    return h("div", { class: "hostcard tempfail" },
      h("span", { class: "hostcard-led off", "aria-hidden": "true" }),
      h("div", { class: "hostcard-main" },
        h("div", { class: "hostcard-head" }, h("b", {}, j.name)),
        h("div", { class: "hostcard-sub" }, `failed: ${j.error || "unknown error"}`)));
  }
  const sub = j.state === "queued"
    ? jobLabel(j)
    : `${j.state}… ${Math.max(0, Math.round(Date.now() / 1000 - j.at))}s${j.state === "starting" || j.state === "resuming" ? ", usually about 2 minutes" : ""}`;
  return h("div", { class: "hostcard", style: "--hostled: var(--warn)" },
    h("span", { class: "hostcard-led temp", "aria-hidden": "true" }),
    h("div", { class: "hostcard-main" },
      h("div", { class: "hostcard-head" }, h("b", {}, j.name)),
      h("div", { class: "hostcard-sub" }, sub)));
}

function syncHostsTabs() {
  const canCloud = Boolean(tempLauncher());
  const cloudBtn = /** @type {HTMLButtonElement | null} */ ($("#hoststabs").querySelector('[data-htab="cloud"]'));
  if (cloudBtn) cloudBtn.hidden = !canCloud;
  $("#hostscloudgo").hidden = !canCloud;
  if (!canCloud && activeTab === "cloud") activeTab = "connected";
  const activeCount = jobs.filter((j) => j.state !== "failed").length + hostList.filter((x) => x.temp).length;
  const badge = $("#tempjobbadge");
  badge.hidden = !activeCount;
  badge.textContent = String(activeCount);
  for (const b of $("#hoststabs").querySelectorAll("[data-htab]")) {
    b.setAttribute("aria-selected", String(b.getAttribute("data-htab") === activeTab));
  }
  $("#hostspanel-connected").hidden = activeTab !== "connected";
  $("#hostspanel-connect").hidden = activeTab !== "connect";
  $("#hostspanel-cloud").hidden = activeTab !== "cloud";
}

function renderSelfMeta() {
  const me = hostList.find((x) => x.current);
  if (!me) { $("#hostselfmeta").textContent = "Share this host's link or join command."; return; }
  const shortKey = me.iroh ? ` · iroh ${me.iroh.slice(0, 10)}…` : "";
  $("#hostselfmeta").textContent = `This host: ${me.name}${shortKey}`;
}

function renderTemp() {
  syncHostsBadge();
  syncHostsTabs();
  const onlineCount = hostList.filter((x) => hostOnlineState(x) !== false).length;
  $("#hostssummary").textContent = `${onlineCount} online`;
  const sorted = [...hostList].sort((a, b) => Number(Boolean(b.current)) - Number(Boolean(a.current)));
  $("#hostsconnectedlist").replaceChildren(...sorted.map(connectedCard));
  renderSelfMeta();
  const live = hostList.filter((x) => x.temp);
  const rest = jobs.filter((j) => j.state === "failed" || !live.some((x) => x.name === j.name));
  const idle = kept.filter((k) => !live.some((x) => x.name === k.name) && !rest.some((j) => j.name === k.name && j.state !== "failed"));
  $("#templist").replaceChildren(...live.map(liveRow), ...rest.map(jobRow), ...idle.map(keptRow));
  $("#temphours").replaceChildren(...HOURS.map((n) => h("button", {
    type: "button", class: `fchip${n === hours ? " on" : ""}`, "aria-pressed": String(n === hours),
    onclick: () => { hours = n; renderTemp(); },
  }, `${n} hour${n === 1 ? "" : "s"}`)));
}

/** @param {TempJob[]} before */
function announce(before) {
  for (const j of before) {
    const now = jobs.find((x) => x.name === j.name);
    if (j.state === "failed" || now?.state === j.state) continue;
    if (now?.state === "failed") toast(`${j.name} failed: open Hosts to see why`);
    else if (!now) toast(`${j.name} ${DONE_MSG[j.next || j.state] || "is ready"}`);
  }
}
/** @param {boolean} fresh */
async function loadJobs(fresh) {
  /** @type {{ jobs?: TempJob[]; kept?: KeptHost[] }} */
  const got = await api("GET", launchPath() + (fresh ? "?fresh=1" : ""));
  if (!got || !Array.isArray(got.jobs)) return;
  const before = jobs;
  jobs = got.jobs;
  kept = Array.isArray(got.kept) ? got.kept : [];
  if (before.some((j) => !jobs.some((x) => x.name === j.name && x.state === j.state))) await loadHosts();
  else renderChips();
  announce(before);
  $("#temperr").textContent = "";
}
/** Follows running jobs until they end, even with the dialog closed. */
async function refresh(fresh = false) {
  clearTimeout(timer);
  if (!tempLauncher()) {
    jobs = [];
    kept = [];
    syncHostsBadge();
    if (dlg.open) renderTemp();
    return;
  }
  try {
    await loadJobs(fresh);
  } catch (e) { showTempErr(e); }
  clearTimeout(timer);
  if (jobs.some((j) => j.state !== "failed")) timer = setTimeout(() => void refresh(), 3000);
  if (dlg.open && !dlg.querySelector("[data-armed]")) renderTemp();
}
/** @param {string} name */
async function addHour(name) {
  try {
    await api("POST", `/api/temp-hosts/${encodeURIComponent(name)}/extend`, { hours: 1 });
    await loadHosts();
    if (dlg.open) renderTemp();
    else toast(`${hostLabel(name)}: +1 hour`);
  } catch (e) { showTempErr(e); }
}
/** @param {"POST" | "DELETE"} method @param {string} [tail] @param {{ hours: number; keep?: boolean }} [body] @returns {Promise<boolean>} */
async function change(method, tail = "", body = undefined) {
  if (!tempLauncher()) {
    showTempErr("Cloud VM launcher is not available.");
    return false;
  }
  const go = $("#tempgo");
  go.disabled = true;
  try {
    await api(method, launchPath() + tail, body);
    await refresh();
    return true;
  } catch (e) {
    showTempErr(e);
    return false;
  } finally { go.disabled = false; }
}
/** @param {string} name */
async function stopTempHost(name) {
  const ok = await change("POST", `/${encodeURIComponent(name)}/stop`);
  if (ok && !dlg.open) toast(`Stopping ${hostLabel(name)}…`);
  if (ok && !tempJob(name)) await loadHosts();
}
/** @param {string} name */
async function deleteTempHost(name) {
  const ok = await change("DELETE", `/${encodeURIComponent(name)}`);
  if (ok && !dlg.open) toast(`Deleting ${hostLabel(name)}…`);
  if (ok && !tempJob(name)) await loadHosts();
}
/** @param {string} name @param {HTMLButtonElement} [btn] */
async function removeLinkedHost(name, btn) {
  if (removingHosts.has(name)) return;
  removingHosts.add(name);
  if (btn) btn.disabled = true;
  try {
    await api("DELETE", `/api/linked-hosts/${encodeURIComponent(name)}`);
    await loadHosts();
    if (dlg.open) renderTemp();
    toast(`Removed ${name}`);
  } catch (e) {
    toast(errText(e));
  } finally {
    removingHosts.delete(name);
    if (btn) btn.disabled = false;
  }
}

/** @param {string} text @param {"ok" | "err" | ""} [kind] */
function showConnectMsg(text, kind = "") {
  const el = $("#hostconnectmsg");
  el.textContent = text;
  el.className = `hostmsg${kind ? ` ${kind}` : ""}`;
  el.hidden = !text;
}

/** @param {boolean} busy */
function setConnectBusy(busy) {
  connectBusy = busy;
  $("#hosttestbtn").disabled = busy;
  $("#hostconnectbtn").disabled = busy;
}

/** @param {string} raw */
function parseConnectAddr(raw) {
  const trimmed = raw.trim();
  if (!trimmed) return { name: "", url: "", iroh: "" };
  if (/^deck-host:\/\//i.test(trimmed)) {
    try {
      const q = new URL(trimmed.replace(/^deck-host:\/\//i, "https://host/")).searchParams;
      return { name: (q.get("name") || "").toLowerCase(), url: q.get("url") || "", iroh: (q.get("iroh") || "").toLowerCase() };
    } catch { return { name: "", url: "", iroh: "" }; }
  }
  if (IROH_RE.test(trimmed)) return { name: "", url: "", iroh: trimmed.toLowerCase() };
  try {
    const u = new URL(/^[a-z]+:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`);
    return { name: u.hostname.split(".")[0].toLowerCase(), url: u.origin, iroh: "" };
  } catch { return { name: "", url: trimmed, iroh: "" }; }
}

/** @returns {ConnectPayload} */
function buildConnectPayload() {
  const parsed = parseConnectAddr($("#hostconnectaddr").value);
  const url = $("#hostconnecturl").value.trim() || parsed.url;
  const iroh = ($("#hostconnectiroh").value.trim() || parsed.iroh).toLowerCase();
  const name = ($("#hostconnectname").value.trim() || parsed.name).toLowerCase();
  return { name, url, iroh, aka: $("#hostconnectaka").value.trim(), led: $("#hostconnectled").value.trim() };
}

function resetConnectForm() {
  connectSeq += 1;
  autoFilledName = "";
  $("#hostconnectaddr").value = "";
  $("#hostconnectname").value = "";
  $("#hostconnectaka").value = "";
  $("#hostconnecturl").value = "";
  $("#hostconnectiroh").value = "";
  showConnectMsg("");
  setConnectBusy(false);
}

/** @param {number} seq */
async function probeHost(seq) {
  const payload = buildConnectPayload();
  if (!payload.url && !payload.iroh) {
    showConnectMsg("Enter an https:// host URL, iroh key, or deck-host:// link.", "err");
    return false;
  }
  showConnectMsg("Testing connection…");
  /** @type {TestResult} */
  const res = await api("POST", "/api/hosts/test", { name: payload.name, url: payload.url, iroh: payload.iroh });
  if (seq !== connectSeq) return false;
  if (res.ok) {
    showConnectMsg(`Connected over ${res.via || "network"}.`, "ok");
    return true;
  }
  showConnectMsg(res.error || "Could not verify that host.", "err");
  return false;
}

async function runHostTest() {
  if (connectBusy) return false;
  const seq = ++connectSeq;
  setConnectBusy(true);
  try {
    return await probeHost(seq);
  } catch (e) {
    if (seq === connectSeq) showConnectMsg(errText(e), "err");
    return false;
  } finally {
    if (seq === connectSeq) setConnectBusy(false);
  }
}

/** @param {{ name: string; url: string; iroh: string }} payload */
function connectProblem({ name, url, iroh }) {
  if (!name) return "Enter a short lowercase host name.";
  return url || iroh ? "" : "Enter an https:// host URL or 64-character iroh key.";
}
async function submitConnectHost() {
  if (connectBusy) return;
  const payload = buildConnectPayload();
  const problem = connectProblem(payload);
  if (problem) { showConnectMsg(problem, "err"); return; }
  const seq = ++connectSeq;
  setConnectBusy(true);
  try {
    const ok = await probeHost(seq);
    if (seq !== connectSeq || !ok) return;
    await api("POST", "/api/linked-hosts", payload);
    if (seq !== connectSeq) return;
    resetConnectForm();
    await loadHosts();
    activeTab = "connected";
    if (dlg.open) renderTemp();
    toast(`Connected ${payload.name}`);
  } catch (e) {
    if (seq === connectSeq) showConnectMsg(errText(e), "err");
  } finally {
    if (seq === connectSeq) setConnectBusy(false);
  }
}

/** @param {"link" | "command"} what */
async function copyJoin(what) {
  try {
    /** @type {JoinInfo} */
    const info = await api("POST", "/api/hosts/join-info", what === "command" ? { include_key: true } : {});
    if (what === "link") {
      if (!info.connect_link) { toast("No connect link available"); return; }
      await copyText(info.connect_link);
      toast("Connect link copied");
      return;
    }
    const cmd = info.commands?.[joinOs];
    if (!cmd) { toast("No shared host key configured on this host"); return; }
    await copyText(cmd);
    toast(`Copied ${joinOs === "windows" ? "Windows" : "Linux / macOS"} join command`);
  } catch (e) { toast(errText(e)); }
}

/** @param {MenuItemFn} item @param {string} name */
function tempMenuItems(item, name) {
  const job = tempJob(name);
  if (job) return [item(jobLabel(job), () => openTempHosts("cloud"))];
  const chats = openTempChats(name);
  const stopAsk = chats ? `Stop with ${chats} open?` : "Confirm stop";
  const delAsk = chats ? `Delete with ${chats} open?` : "Confirm delete";
  /** @type {(Node | null)[]} */
  const out = [item("+1 hour", () => void addHour(name))];
  if (!tempLauncher()) return out;
  out.push(
    item("Stop VM (keep files)", (btn) => {
      if (btn && !confirmTwice(btn, stopAsk)) return false;
      void stopTempHost(name);
      return true;
    }),
    item("Delete VM", (btn) => {
      if (btn && !confirmTwice(btn, delAsk)) return false;
      void deleteTempHost(name);
      return true;
    }),
  );
  return out;
}

function syncHostsDialog() {
  if (dlg.open && !dlg.querySelector("[data-armed]")) renderTemp();
  else syncHostsBadge();
}

/** @param {HostsTab} [tab] */
function openTempHosts(tab) {
  connectSeq += 1;
  setConnectBusy(false);
  if (tab) activeTab = tab;
  else if (activeTab === "cloud" && !tempLauncher()) activeTab = "connected";
  $("#temperr").textContent = "";
  showConnectMsg("");
  renderTemp();
  if (!dlg.open) dlg.showModal();
  if (tempLauncher()) void refresh().then(() => refresh(true));
}

dlg.addEventListener("close", () => {
  connectSeq += 1;
  setConnectBusy(false);
  showConnectMsg("");
});
$("#hoststabs").addEventListener("click", (e) => {
  const btn = e.target instanceof Element ? e.target.closest("[data-htab]") : null;
  const tab = /** @type {HostsTab | null} */ (btn?.getAttribute("data-htab") ?? null);
  if (!tab) return;
  activeTab = tab;
  syncHostsTabs();
});
$("#hostsconnectgo").onclick = () => { activeTab = "connect"; syncHostsTabs(); $("#hostconnectaddr").focus(); };
$("#hostscloudgo").onclick = () => { activeTab = "cloud"; syncHostsTabs(); };
$("#hostssettingsgo").onclick = () => { dlg.close(); writeKey("deck-settab", "hosts"); $("#hostbtn").click(); };
$("#hostaddform").addEventListener("input", () => {
  connectSeq += 1;
  setConnectBusy(false);
  showConnectMsg("");
});
$("#hostconnectaddr").addEventListener("input", () => {
  const parsed = parseConnectAddr($("#hostconnectaddr").value);
  $("#hostconnecturl").value = parsed.url;
  $("#hostconnectiroh").value = parsed.iroh;
  const nameEl = $("#hostconnectname");
  if (!nameEl.value.trim() || nameEl.value.trim() === autoFilledName) {
    nameEl.value = parsed.name;
    autoFilledName = parsed.name;
  }
});
$("#hostconnectled").addEventListener("input", () => {
  $("#hostconnectledwheel").style.setProperty("--c", $("#hostconnectled").value);
});
$("#hosttestbtn").onclick = () => void runHostTest();
$("#hostaddform").addEventListener("submit", (e) => { e.preventDefault(); void submitConnectHost(); });
$("#hostcopylink").onclick = () => void copyJoin("link");
$("#hostcopyjoin").onclick = () => void copyJoin("command");
$("#hostjoinos").addEventListener("click", (e) => {
  const btn = e.target instanceof Element ? e.target.closest("[data-os]") : null;
  const os = btn?.getAttribute("data-os");
  if (os !== "unix" && os !== "windows") return;
  joinOs = os;
  for (const b of $("#hostjoinos").querySelectorAll("[data-os]")) b.classList.toggle("on", b.getAttribute("data-os") === os);
});
$("#tempgo").onclick = () => void change("POST", "", { hours, keep: $("#tempkeep").checked });
$("#tempclose").onclick = () => dlg.close();
$("#settemp").onclick = () => openTempHosts();

export { openTempHosts, syncHostsBadge, syncHostsDialog, tempJob, tempMenuItems };
