// @ts-check
import {
  $, AGENT_NAME, agentsOn, api, copyText, errText, field, font, fontKey, h, HOME_HOST, hostBase,
  isRecord, readJson, readKey, S, toast, tryCapture, tryGet, uiKey, uiText, uiTextKey, uiZoom, wide, writeJson,
  writeKey,
} from "./01-core.js";
import { applyLayout, applyPrefs, holdPrefs, saveState, serializeSettings } from "./02-prefs.js";
import { renderPad, setPadOrder } from "./04-pad.js";
import { loadTabTrash, renderChips, warmHostSettings } from "./05-tabs.js";
import { termTheme } from "./06-terminal.js";
import { refreshStatusBar, thinkBlock } from "./07-chat.js";
import { effortLevels, modelEfforts, modelLabel, modelVariants, openModelChoice } from "./09-composer.js";
import { loadPlugins } from "./13-plugins.js";
import { renderCustoms } from "./16-custom.js";
import { openTempHosts, syncHostsDialog } from "./18-temphosts.js";

/** @typedef {{ writer?: string | null }} SiteInfo */
/** @typedef {{ id: string; label: string; account?: string; saved_at?: number; active?: boolean }} LoginProfile */
/** @typedef {{ host: string; signedin: boolean; account?: string }} LoginHostState */
/** @typedef {{ tool: string; name: string; what: string; optional?: boolean; signedin: boolean; account?: string; source?: string; token_hint?: string; token_providers?: string[]; hosts?: string[]; missing?: string[]; per_host?: LoginHostState[]; mismatch?: boolean; profiles?: LoginProfile[] }} Login */
/** @typedef {{ id: string; tool: string; name: string; status: string; url?: string; code?: string; needs_input?: boolean; output?: string; error?: string; account?: string; synced_hosts?: string[]; failed_hosts?: string[] }} LoginFlow */
/** @typedef {{ installed: boolean; account?: string | null }} ChromeState */
/** @typedef {{ id: string; label: string; size: string; mode: string }} SttOption */

const form = $("#setform");
const wideChat = $("#widechat");
wideChat.checked = readKey("deck-wide-chat") !== "off";
$("#app").classList.toggle("widechat", wideChat.checked);
wideChat.addEventListener("change", () => {
  $("#app").classList.toggle("widechat", wideChat.checked);
  writeKey("deck-wide-chat", wideChat.checked ? "on" : "off");
});
/** @param {string} name */
const f = (name) => field(form, name);
/** @param {string} name */
const optField = (name) => {
  const el = form.elements.namedItem(name);
  return el instanceof HTMLInputElement || el instanceof HTMLSelectElement ? el : undefined;
};
/** @param {string} name @param {string} v */
function setValue(name, v) {
  const el = optField(name);
  if (el && el.type !== "radio") el.value = v;
  else for (const r of form.querySelectorAll("input")) if (r.type === "radio" && r.name === name && r.value === v) r.checked = true;
}

/** @param {string} c */
function setPower(c) {
  const root = document.documentElement.style, m = /^#([0-9a-f]{6})$/i.exec(c || "");
  root.setProperty("--power", c);
  if (!m) { root.removeProperty("--on-accent"); return; }
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255).map((v) => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  root.setProperty("--on-accent", 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? "#121311" : "#fff6f0");
}
/** @type {HostInfo[]} */
let hostList = [];
let hostCurrent = "", deckName = "";
/** The last host known to serve the site: a brief gap in the answer keeps it, so the name and colour stay put. */
let siteWriter = "", headerWriter = "", missingSince = 0;
/** @param {SiteInfo | null} site */
function observeWriter(site) {
  if (site?.writer === undefined) return;
  siteWriter = site.writer || "";
  if (siteWriter) { headerWriter = siteWriter; missingSince = 0; return; }
  // Clear the Settings claim immediately. Give the header one failover window.
  missingSince ||= Date.now();
  if (Date.now() - missingSince >= 10000) headerWriter = "";
}

function headerHost() {
  const active = hostList.find((x) => x.name === headerWriter) || hostList.find((x) => x.current);
  const names = hostList.length > 1
    ? [active?.aka, active?.name, deckName, siteWriter, hostCurrent]
    : [active?.aka, deckName, active?.name, hostCurrent];
  return { shown: names.find(Boolean) || "", led: active?.led || S.led };
}
function applyHeaderHost() {
  const { shown, led } = headerHost();
  if (!shown) return;
  if (led) {
    S.led = led;
    setPower(led);
    if (S.term) S.term.options.theme = termTheme();
  }
  if ($("#hostname").textContent !== shown) $("#hostname").textContent = shown;
  if (document.title !== `${shown} deck`) document.title = `${shown} deck`;
  writeJson("deck-name", { name: shown, led });
}
/** @param {HostInfo[]} list */
function rebuildPeerMirrors(list) {
  /** @type {Map<string, { name: string; key: string }>} */
  const map = new Map();
  for (const x of list) {
    if (x.current || x.via !== "iroh" || !x.url) continue;
    const m = /^http:\/\/127\.0\.0\.1:(\d+)$/.exec(x.url.replace(/\/$/, ""));
    if (m) map.set(m[1], { name: x.name, key: x.iroh || "" });
  }
  S.peerMirrors = map;
}
async function loadHosts() {
  /** @type {Promise<SiteInfo | null>} */
  const siteAnswer = tryGet("/api/site", null);
  /** @type {HostsInfo} */
  let info;
  try { info = await api("GET", "/api/hosts"); } catch { return; }
  const site = await siteAnswer;
  const before = hostList.map((x) => x.name).join();
  hostList = info.hosts; hostCurrent = info.current; deckName = info.alias || "";
  S.remoteHost = hostList.find((x) => !x.current && x.url)?.name || "";
  rebuildPeerMirrors(hostList);
  observeWriter(site);
  if (hostList.map((x) => x.name).join() !== before) { void loadTabTrash(); void loadPlugins(hostList.map((x) => x.name)); warmHostSettings(hostList); }
  setPadOrder(info.pad || []); renderPad();
  if (info.led) S.led = info.led;
  applyHeaderHost();
  renderOrder();
  renderChips();
  syncHostsDialog();
  refreshStatusBar();
}
{
  const seen = readJson("deck-name", /** @type {{ name: string; led: string } | null} */ (null));
  if (seen) { $("#hostname").textContent = seen.name; setPower(seen.led); }
}
$("#hostbtn").onclick = () => openSettings();

/** @param {string | undefined} c @param {string} [fallback] */
const hexColor = (c, fallback = "#ff4f12") => (c && /^#[0-9a-f]{6}$/i.test(c) ? c : fallback);
/** @param {string} name */
const hostLabel = (name) => hostList.find((x) => x.name === name)?.aka || name;
/** How long a temporary host has left ("42m left"), or "" for a permanent one. @param {string} name */
function tempLeft(name) {
  const end = hostList.find((x) => x.name === name)?.expires;
  if (!end) return "";
  const min = Math.max(0, Math.ceil((end - Date.now() / 1000) / 60));
  return min < 60 ? `${min}m left` : `${Math.floor(min / 60)}h ${min % 60}m left`;
}
/** @param {string} name */
const tempTag = (name) => (tempLeft(name) ? " (temporary)" : "");
function renderSwatches() {
  const list = $("#sethosts");
  const active = document.activeElement;
  if (active && list.contains(active)) return;
  /** @param {string} name @param {string} alias @param {string} colour */
  const save = (name, alias, colour) => saveSetting({ hostnames: { [name]: { alias, led: hexColor(colour) } } });
  list.replaceChildren(...hostList.map((x) => {
    const c = hexColor(x.led);
    const alias = h("input", { value: x.aka || "", placeholder: x.name, maxlength: "24", autocomplete: "off", "aria-label": `${x.name}'s name` });
    const pick = h("input", { type: "color", value: c, "aria-label": `${x.name}'s colour` });
    const wheel = h("label", { class: "wheel", title: "Colour", style: `--c: ${c}` }, pick);
    alias.onchange = () => void save(x.name, alias.value, pick.value);
    pick.onchange = () => void save(x.name, alias.value, pick.value);
    const where = x.current ? " · this PC" : (x.via && ` · ${x.via}`) || "";
    const ends = x.expires ? ` · temporary, ${tempLeft(x.name)}` : "";
    return h("div", { class: "sethost" }, wheel, h("div", { class: "sethostname" }, alias, h("small", { class: "sethint" }, x.name + where + ends)));
  }));
}
/** @param {string[]} order @param {number} i */
async function moveHostUp(order, i) {
  const next = [...order];
  [next[i - 1], next[i]] = [next[i], next[i - 1]];
  if (!await saveSetting({ order: next })) return;
  renderOrder();
  void loadSite();
  setTimeout(() => void loadSite(), 2500);
}
function renderOrder() {
  const order = [...(S.prefs.order || [])].filter((n) => hostList.some((x) => x.name === n));
  for (const x of hostList) if (!order.includes(x.name)) order.push(x.name);
  const box = $("#setorder");
  const key = JSON.stringify([siteWriter, hostCurrent, order.map((n) => [n, hostLabel(n), tempTag(n)])]);
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren(...order.map((name, i) =>
    h("div", { class: "sethost" },
      h("button", { type: "button", class: "ghost small", title: "Move up", disabled: i === 0 ? "" : null, onclick: () => void moveHostUp(order, i) }, "▲"),
      h("div", { class: "sethostname" }, h("b", {}, `${i + 1}. ${hostLabel(name)}${tempTag(name)}`),
        h("small", { class: "sethint" }, name + (name === siteWriter ? " · serves the site now" : "") + (name === hostCurrent ? " · this PC" : ""))))));
}
async function loadSite() {
  /** @type {SiteInfo} */
  const s = await tryGet("/api/site", {});
  observeWriter(s);
  applyHeaderHost();
  renderOrder();
}

/** @param {HTMLElement} row @param {[string, string][]} chips @param {(id: string) => boolean} isOn @param {(on: Set<string>) => Record<string, unknown>} fields */
function renderChipRow(row, chips, isOn, fields) {
  const on = new Set(chips.map(([id]) => id).filter(isOn));
  row.replaceChildren(...chips.map(([id, label]) =>
    h("button", { type: "button", class: `fchip${on.has(id) ? " on" : ""}`, onclick: () => {
      if (on.has(id)) on.delete(id); else on.add(id);
      void saveSetting(fields(on)).then((ok) => { if (ok) renderChipRow(row, chips, isOn, fields); });
    } }, label)));
}
/** @type {[string, string][]} */
const STATUS_CHIPS = [
  ["model", "Model"], ["context", "Context"], ["limits", "Limits"], ["cost", "Cost"],
  ["mode", "Mode"], ["folder", "Folder"], ["host", "Host"], ["other", "Other"],
];
const STATUS_DEFAULTS = ["model", "context", "limits", "cost", "mode", "other"];
function renderStatusChips() {
  const shown = () => (Array.isArray(S.prefs.statusitems) ? S.prefs.statusitems : STATUS_DEFAULTS);
  renderChipRow($("#setstatusitems"), STATUS_CHIPS, (id) => shown().includes(id),
    (on) => ({ statusitems: STATUS_CHIPS.map(([k]) => k).filter((k) => on.has(k)) }));
}
function renderKeyChips() {
  /** @type {[string, string][]} */
  const keys = [...document.querySelectorAll("#view-term .keys [data-q]")]
    .flatMap((k) => (k instanceof HTMLElement && k.dataset.q ? [/** @type {[string, string]} */ ([k.dataset.q, k.textContent || ""])] : []));
  renderChipRow($("#setkeys"), keys, (id) => !(S.prefs.hidekeys || []).includes(id),
    (on) => ({ hidekeys: [...new Set([...(S.prefs.hidekeys || []), ...keys.map(([k]) => k)])].filter((k) => !on.has(k)) }));
}
function renderMobileTabChips() {
  /** @type {[string, string][]} */
  const tabs = [...document.querySelectorAll(".tabbar > button")].flatMap((b) => {
    if (!(b instanceof HTMLElement)) return [];
    const id = b.dataset.view || b.id || "";
    const label = (b.querySelector(".tl")?.textContent || b.textContent || "").trim();
    return id && label ? [/** @type {[string, string]} */ ([id, label])] : [];
  });
  renderChipRow($("#setmobiletabs"), tabs, (id) => !(S.prefs.hidemobiletabs || []).includes(id),
    (on) => ({ hidemobiletabs: [...new Set([...(S.prefs.hidemobiletabs || []), ...tabs.map(([k]) => k)])].filter((k) => !on.has(k)) }));
}
function renderMobileBarChips() {
  /** @type {[string, string][]} */
  const items = [...document.querySelectorAll("#msgbar [data-mb]")].flatMap((b) => {
    if (!(b instanceof HTMLElement) || !b.dataset.mb) return [];
    const label = (b.dataset.mblabel || b.textContent || "").trim();
    return label ? [/** @type {[string, string]} */ ([b.dataset.mb, label])] : [];
  });
  renderChipRow($("#setmobilebar"), items, (id) => !(S.prefs.hidemobilebar || []).includes(id),
    (on) => ({ hidemobilebar: [...new Set([...(S.prefs.hidemobilebar || []), ...items.map(([k]) => k)])].filter((k) => !on.has(k)) }));
}
/** @type {ReturnType<typeof setInterval> | number} */
let loginWatch = 0;
/** @type {string} */
let activeFlowId = "";
/** @type {string} */
let activeFlowHost = "";
/** @param {number} ms @param {() => Promise<boolean>} check */
function watchLogin(ms, check) {
  clearInterval(loginWatch);
  let n = 0;
  const watch = setInterval(() => void check().then((done) => { if (done || ++n > 180) clearInterval(watch); }), ms);
  loginWatch = watch;
}
/** @typedef {{ box: HTMLElement; only: string }} LoginList */
/** @param {Login} t @param {string} only */
function loginPlan(t, only) {
  if (only) return { target: only, what: loginWhat(t, []) };
  const missing = t.missing ?? (t.signedin ? [] : [HOME_HOST]);
  const target = missing.includes(HOME_HOST) ? HOME_HOST : missing[0] || HOME_HOST;
  const some = missing.length > 0 && missing.length < (t.hosts ?? [HOME_HOST]).length;
  return { target, what: loginWhat(t, some ? missing : []) };
}
/** @param {Login} t @param {string[]} missingOn */
function loginWhat(t, missingOn) {
  if (t.signedin) {
    const acc = t.account ? `${t.account}` : t.what;
    return t.mismatch ? `${acc} · accounts differ (tap a host to sync)` : acc;
  }
  const hasAny = (t.per_host ?? []).some((ph) => ph.signedin);
  if (hasAny && missingOn.length) {
    const acc = t.account ? `${t.account} · ` : "";
    return `${acc}missing on ${missingOn.map(hostLabel).join(", ")}`;
  }
  const where = missingOn.length ? ` · missing on ${missingOn.map(hostLabel).join(", ")}` : "";
  return `${t.what}${where}${t.optional ? " (optional)" : ""}`;
}
/** @param {string} account */
function shortAccount(account) {
  if (!account || account === "Signed in") return "";
  const m = /\(([^)]+)\)/.exec(account);
  if (m) return m[1];
  const at = account.indexOf("@");
  return at > 0 ? account.slice(0, at) : account.slice(0, 18);
}
/** @param {string[] | undefined} synced @param {string[] | undefined} failed */
function syncSummary(synced, failed) {
  const ok = (synced ?? []).map(hostLabel);
  const bad = (failed ?? []).map(hostLabel);
  if (!ok.length && !bad.length) return "";
  const parts = [];
  if (ok.length) parts.push(`synced: ${ok.join(", ")}`);
  if (bad.length) parts.push(`offline: ${bad.join(", ")}`);
  return ` (${parts.join(" · ")})`;
}
function cancelActiveFlow() {
  if (!activeFlowId) return;
  void api("POST", `${hostBase(activeFlowHost)}/api/logins/flow/${encodeURIComponent(activeFlowId)}/cancel`).catch((err) => { void err; });
  activeFlowId = "";
  clearInterval(loginWatch);
}
/** @param {LoginFlow} f */
function flowStatusMessage(f) {
  if (f.status === "starting") return "Starting sign-in…";
  if (f.needs_input) return "Open the sign-in page, then paste the code below if prompted.";
  if (f.code) return "Copy the code above, then open the sign-in page to approve.";
  return "Finish signing in in the browser…";
}
/** @param {Login} t @param {LoginList} list @param {string} target */
function buildTokenForm(t, list, target) {
  const provSel = t.token_providers?.length
    ? h("select", { class: "loginflow-prov" }, ...t.token_providers.map((p) => h("option", { value: p }, p)))
    : null;
  const tokIn = h("input", { type: "password", class: "loginflow-tok", placeholder: t.token_hint || "", autocomplete: "off" });
  const lblIn = h("input", { type: "text", class: "loginflow-lbl", placeholder: "Label (optional)" });
  const saveTok = h("button", { type: "button", class: "primary small" }, "Save & sync");
  saveTok.onclick = async () => {
    if (!tokIn.value.trim()) { toast("Paste a token first"); return; }
    saveTok.disabled = true;
    try {
      /** @type {{ profile?: LoginProfile; synced_hosts?: string[]; failed_hosts?: string[] }} */
      const res = await api("POST", `${hostBase(target)}/api/logins/${t.tool}/token`, {
        token: tokIn.value.trim(), label: lblIn.value.trim(), provider: provSel ? provSel.value : "",
      });
      toast(`${t.name} saved${syncSummary(res.synced_hosts, res.failed_hosts)}`);
      void renderLogins(list.box, { fresh: true, only: list.only });
    } catch (e) { toast(errText(e)); }
    finally { if (saveTok.isConnected) saveTok.disabled = false; }
  };
  return h("div", { class: "loginflow-token", hidden: true }, ...(provSel ? [provSel] : []), tokIn, lblIn, saveTok);
}
/** @typedef {{ statusEl: HTMLElement; codeRow: HTMLElement; linkRow: HTMLElement; replyRow: HTMLElement; outWrap: HTMLElement; outPre: HTMLElement; browserBtn: HTMLButtonElement; cancelBtn: HTMLButtonElement }} FlowDom */
/** @typedef {{ t: Login; list: LoginList; dom: FlowDom; url: string }} FlowCtx */
/** @param {FlowDom} dom @param {LoginFlow} f @param {FlowCtx} ctx */
function renderFlowParts(dom, f, ctx) {
  if (f.output?.trim()) { dom.outWrap.hidden = false; dom.outPre.textContent = f.output.trim().slice(-600); }
  if (f.code) {
    dom.codeRow.hidden = false;
    const cp = h("button", { type: "button", class: "ghost small", onclick: () => void copyText(f.code || "").then(() => toast("Code copied")) }, "Copy code");
    dom.codeRow.replaceChildren(h("span", { class: "loginflow-codetext" }, f.code), cp);
  }
  if (f.url && f.url !== ctx.url) {
    ctx.url = f.url;
    const a = h("a", { class: "primary small loginflow-link", href: f.url, target: "_blank", rel: "noopener" }, "Open sign-in page");
    dom.linkRow.replaceChildren(a, dom.cancelBtn);
  }
  if (f.needs_input) dom.replyRow.hidden = false;
}
/** @param {FlowCtx} ctx @param {LoginFlow} f */
function applyFlowUpdate(ctx, f) {
  const { t, list, dom } = ctx;
  renderFlowParts(dom, f, ctx);
  if (f.status === "done") {
    activeFlowId = ""; dom.replyRow.hidden = true;
    const suffix = f.account ? ` as ${f.account}` : "";
    const msg = `${t.name} signed in${suffix}${syncSummary(f.synced_hosts, f.failed_hosts)}`;
    dom.statusEl.textContent = `✓ ${msg}`; toast(msg);
    void renderLogins(list.box, { fresh: true, only: list.only });
    return true;
  }
  if (f.status === "error" || f.status === "cancelled") {
    activeFlowId = ""; dom.replyRow.hidden = true;
    dom.statusEl.textContent = f.error ? `Error: ${f.error}` : "Sign-in cancelled.";
    dom.browserBtn.disabled = false;
    return true;
  }
  dom.statusEl.textContent = flowStatusMessage(f);
  return false;
}
/** @param {FlowCtx} ctx @param {HTMLElement} panel @param {{ switching: boolean; target: string }} opts */
async function runBrowserFlow(ctx, panel, { switching, target }) {
  const { t, dom } = ctx;
  dom.browserBtn.disabled = true;
  dom.statusEl.textContent = `Starting ${t.name} sign-in on ${hostLabel(target)}…`;
  dom.codeRow.replaceChildren(); dom.codeRow.hidden = true;
  dom.replyRow.hidden = true; dom.outWrap.hidden = true; dom.outPre.textContent = "";
  try {
    /** @type {LoginFlow} */
    const flow = await api("POST", `${hostBase(target)}/api/logins/${t.tool}/flow`, { switch: switching });
    activeFlowId = flow.id; activeFlowHost = target;
    ctx.url = "";
    if (applyFlowUpdate(ctx, flow)) return;
    watchLogin(1000, async () => {
      if (!panel.isConnected || activeFlowId !== flow.id) return true;
      try {
        /** @type {LoginFlow} */
        const cur = await api("GET", `${hostBase(target)}/api/logins/flow/${encodeURIComponent(flow.id)}`);
        return applyFlowUpdate(ctx, cur);
      } catch { return false; }
    });
  } catch (e) { dom.statusEl.textContent = `Error: ${errText(e)}`; dom.browserBtn.disabled = false; }
}
/** @param {Login} t @param {LoginList} list @param {HTMLElement} panel @param {{ switching?: boolean; target: string }} opts */
function openAuthPanel(t, list, panel, { switching = false, target }) {
  if (panel.childElementCount) {
    cancelActiveFlow();
    panel.replaceChildren(); panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const statusEl = h("div", { class: "loginflow-status" },
    switching ? `Switch ${t.name} account on ${hostLabel(target)} (syncs to all hosts):` : `Sign into ${t.name} on ${hostLabel(target)} (syncs to all hosts):`);
  const codeRow = h("div", { class: "loginflow-code", hidden: true });
  const linkRow = h("div", { class: "loginflow-actions" });
  const replyIn = h("input", { type: "text", class: "loginflow-reply", placeholder: "Paste code from browser here", autocomplete: "off" });
  const replyBtn = h("button", { type: "button", class: "primary small" }, "Submit code");
  const replyRow = h("div", { class: "loginflow-input", hidden: true }, replyIn, replyBtn);
  const outPre = h("pre", { class: "loginflow-out" });
  const outWrap = h("details", { class: "loginflow-details", hidden: true }, h("summary", {}, "Sign-in log"), outPre);
  replyBtn.onclick = async () => {
    const val = replyIn.value.trim();
    if (!val || !activeFlowId) return;
    replyBtn.disabled = true;
    try {
      await api("POST", `${hostBase(activeFlowHost)}/api/logins/flow/${encodeURIComponent(activeFlowId)}/input`, { text: val });
      replyIn.value = ""; statusEl.textContent = "Code submitted, finishing sign-in…";
    } catch (e) { toast(errText(e)); }
    finally { if (replyBtn.isConnected) replyBtn.disabled = false; }
  };
  replyIn.onkeydown = (ev) => {
    if (ev.key !== "Enter") return;
    ev.preventDefault();
    replyBtn.click();
  };
  const browserBtn = h("button", { type: "button", class: "primary small" }, "Sign in with browser");
  const tokenForm = t.token_hint ? buildTokenForm(t, list, target) : null;
  const tokToggle = tokenForm ? h("button", {
    type: "button", class: "ghost small",
    onclick: () => { tokenForm.hidden = !tokenForm.hidden; },
  }, "Paste token") : null;
  const saveCur = saveCurrentProfileBtn(t, list);
  const cancelBtn = h("button", { type: "button", class: "ghost small", onclick: () => { cancelActiveFlow(); panel.replaceChildren(); panel.hidden = true; } }, "Close");
  const dom = { statusEl, codeRow, linkRow, replyRow, outWrap, outPre, browserBtn, cancelBtn };
  const ctx = { t, list, dom, url: "" };
  browserBtn.onclick = () => void runBrowserFlow(ctx, panel, { switching, target });
  linkRow.append(browserBtn, ...(tokToggle ? [tokToggle] : []), ...(saveCur ? [saveCur] : []), cancelBtn);
  panel.replaceChildren(statusEl, codeRow, linkRow, replyRow, ...(tokenForm ? [tokenForm] : []), outWrap);
}
/** @param {Login} t @param {LoginList} list @param {LoginProfile} p */
function profileChip(t, list, p) {
  const useBtn = h("button", {
    type: "button", class: `loginprof${p.active ? " active" : ""}`,
    title: p.active ? `Active: ${p.account || p.label}` : `Switch all hosts to ${p.account || p.label}`,
  }, p.active ? `● ${p.label}` : p.label);
  useBtn.onclick = async () => {
    if (p.active) return;
    useBtn.disabled = true;
    try {
      /** @type {{ synced_hosts?: string[]; failed_hosts?: string[] }} */
      const res = await api("POST", `/api/logins/${t.tool}/profiles/${encodeURIComponent(p.id)}/use`, {});
      toast(`Switched ${t.name} to ${p.label}${syncSummary(res.synced_hosts, res.failed_hosts)}`);
      void renderLogins(list.box, { fresh: true, only: list.only });
    } catch (e) { toast(errText(e)); }
    finally { if (useBtn.isConnected) useBtn.disabled = false; }
  };
  const delBtn = h("button", { type: "button", class: "loginprof-del", title: `Remove saved profile ${p.label}`, onclick: () => {
    void api("DELETE", `/api/logins/${t.tool}/profiles/${encodeURIComponent(p.id)}`)
      .then(() => renderLogins(list.box, { fresh: true, only: list.only }))
      .catch((e) => toast(errText(e)));
  } }, "×");
  return h("span", { class: "loginprof-wrap" }, useBtn, delBtn);
}
/** @param {Login} t @param {LoginList} list */
function saveCurrentProfileBtn(t, list) {
  const profiles = t.profiles ?? [];
  if (!t.signedin || profiles.some((p) => p.active || Boolean(t.account && p.account === t.account))) return null;
  const btn = h("button", { type: "button", class: "ghost small", title: "Save current account as a quick-swap profile" }, "Save profile");
  btn.onclick = async () => {
    btn.disabled = true;
    try {
      await api("POST", `${hostBase(list.only || HOME_HOST)}/api/logins/${t.tool}/profiles/save`, {});
      toast(`Saved ${t.name} profile`);
      void renderLogins(list.box, { fresh: true, only: list.only });
    } catch (e) { toast(errText(e)); }
    finally { if (btn.isConnected) btn.disabled = false; }
  };
  return btn;
}
/** @param {Login} t @param {LoginList} list @param {string} sourceHost @param {HTMLButtonElement} btn */
async function syncToolFromHost(t, list, sourceHost, btn) {
  btn.disabled = true;
  try {
    /** @type {{ results?: Record<string, { synced: string[]; failed: string[] }> }} */
    const res = await api("POST", "/api/logins/sync", { tool: t.tool, source_host: sourceHost });
    const r = res.results?.[t.tool];
    if (r) toast(`${t.name}: pushed from ${hostLabel(sourceHost)}${syncSummary(r.synced, r.failed)}`);
    else toast(`${t.name}: could not export from ${hostLabel(sourceHost)}`);
    void renderLogins(list.box, { fresh: true, only: list.only });
  } catch (e) { toast(errText(e)); }
  finally { if (btn.isConnected) btn.disabled = false; }
}
/** @param {Login} t @param {boolean} partial */
function loginDotCls(t, partial) {
  if (t.signedin) return t.mismatch ? "warn" : "ok";
  return partial ? "warn" : "off";
}
/** @typedef {NonNullable<Login["per_host"]>[number]} LoginHost */
/** @param {Login} t @param {LoginList} list @param {LoginHost[]} signedHosts @param {boolean} partial */
function loginSyncBtn(t, list, signedHosts, partial) {
  if (!(partial || t.mismatch) || !signedHosts.length || list.only) return [];
  const from = signedHosts[0].host;
  const btn = h("button", { type: "button", class: "primary small", title: `Push ${hostLabel(from)}'s ${t.name} login to all hosts` }, "Sync");
  btn.onclick = () => void syncToolFromHost(t, list, from, btn);
  return [btn];
}
/** @param {Login} t @param {LoginList} list @param {HTMLElement} panel @param {LoginHost} ph */
function loginPill(t, list, panel, ph) {
  const hint = t.mismatch && ph.signedin ? shortAccount(ph.account || "") : "";
  const label = `${ph.signedin ? "✓" : "✕"} ${hostLabel(ph.host)}${hint ? ` · ${hint}` : ""}`;
  const pill = h("button", {
    type: "button",
    class: `loginpill ${ph.signedin ? "ok" : "miss"}`,
    title: ph.signedin
      ? `${ph.account || "Signed in"} — tap to sync this account to all hosts`
      : `Signed out on ${hostLabel(ph.host)} — tap to sign in`,
  }, label);
  pill.onclick = () => {
    if (ph.signedin) void syncToolFromHost(t, list, ph.host, pill);
    else openAuthPanel(t, list, panel, { switching: false, target: ph.host });
  };
  return pill;
}
/** @param {Login} t @param {LoginList} list */
function loginRow(t, list) {
  const { target, what } = loginPlan(t, list.only);
  const panel = h("div", { class: "loginflow", hidden: true });
  const hosts = t.per_host ?? [], profiles = t.profiles ?? [];
  const signedHosts = hosts.filter((ph) => ph.signedin);
  const partial = !t.signedin && signedHosts.length > 0;
  const sw = h("button", { type: "button", class: "ghost small", title: `Add or switch ${t.name} account across all hosts` }, "Switch account");
  sw.onclick = () => openAuthPanel(t, list, panel, { switching: true, target: list.only || HOME_HOST });
  const btn = h("button", { type: "button", class: "ghost small" }, "Log in");
  btn.onclick = () => openAuthPanel(t, list, panel, { switching: false, target });
  const pills = hosts.length > 1 ? [h("div", { class: "loginpills" }, ...hosts.map((ph) => loginPill(t, list, panel, ph)))] : [];
  const profBar = profiles.length ? [h("div", { class: "loginprofs" }, ...profiles.map((p) => profileChip(t, list, p)))] : [];
  const acts = h("span", { class: "loginacts" }, ...loginSyncBtn(t, list, signedHosts, partial), t.signedin ? sw : btn);
  const head = h("div", { class: "setlogin-head" },
    h("span", { class: "loginname" }, h("span", { class: `logindot ${loginDotCls(t, partial)}`, "aria-hidden": "true" }), t.name),
    acts);
  const sub = h("div", { class: `loginwhat${t.mismatch || partial ? " warn" : ""}`, title: what }, what);
  return h("div", { class: "setlogin" }, head, sub, ...pills, ...profBar, panel);
}
/** @param {HTMLElement} box @param {string} only @param {Login[]} list */
function buildLoginsToolbar(box, only, list) {
  const ready = list.filter((t) => t.signedin && !t.mismatch).length;
  const needsSync = list.filter((t) => t.mismatch || (!t.signedin && (t.per_host ?? []).some((p) => p.signedin))).length;
  const summary = needsSync ? `${needsSync} need sync` : `${ready}/${list.length} synced`;
  const syncBtn = h("button", {
    type: "button", class: needsSync ? "primary small" : "ghost small",
    title: "Push active credentials to every online host now",
  }, "Sync all hosts");
  syncBtn.onclick = async () => {
    syncBtn.disabled = true;
    try {
      /** @type {{ results?: Record<string, { synced: string[]; failed: string[] }> }} */
      const res = await api("POST", "/api/logins/sync", {});
      const entries = Object.entries(res.results || {});
      const offline = [...new Set(entries.flatMap(([, r]) => r.failed || []))].map(hostLabel);
      const offMsg = offline.length ? ` (offline: ${offline.join(", ")})` : "";
      toast(entries.length ? `Synced ${entries.length} login${entries.length === 1 ? "" : "s"}${offMsg}` : "No active logins to sync");
      void renderLogins(box, { fresh: true, only });
    } catch (e) { toast(errText(e)); }
    finally { if (syncBtn.isConnected) syncBtn.disabled = false; }
  };
  const refBtn = h("button", { type: "button", class: "ghost small", onclick: () => void renderLogins(box, { fresh: true, only }) }, "Refresh");
  return h("div", { class: "logintoolbar" }, h("span", { class: "loginsummary" }, summary), h("span", { class: "logintoolbar-acts" }, syncBtn, refBtn));
}
/** @param {string} only @param {boolean | undefined} fresh */
function loginsUrl(only, fresh) {
  const q = [only && "here=1", fresh && "fresh=1"].filter(Boolean).join("&");
  return `${hostBase(only)}/api/logins${q ? `?${q}` : ""}`;
}
/** @param {HTMLElement} box @param {{ fresh?: boolean; only?: string }} [opts] */
async function renderLogins(box, opts = {}) {
  const only = opts.only ?? "";
  if (!box.childElementCount) box.replaceChildren(h("small", { class: "sethint" }, "Checking…"));
  /** @type {Login[]} */
  const list = await tryGet(loginsUrl(only, opts.fresh), []);
  const rows = list.map((t) => loginRow(t, { box, only }));
  if (!only) {
    const chrome = await chromeRow(box);
    if (chrome) rows.push(chrome);
    if (rows.length) rows.unshift(buildLoginsToolbar(box, only, list));
  }
  const empty = [h("small", { class: "sethint" }, "no agents or tools found on the hosts that answered")];
  box.replaceChildren(...(rows.length ? rows : empty));
}
/** @param {HTMLElement} box */
async function chromeRow(box) {
  /** @type {ChromeState | null} */
  const c = await tryGet("/api/chrome", null);
  if (!c?.installed) return null;
  const what = c.account ? `Deck's Chrome window · ${c.account}` : "Deck's Chrome window: extensions, passwords, sync";
  const btn = h("button", { type: "button", class: "ghost small" }, "Sign in");
  btn.onclick = () => void chromeSignin(box, btn);
  return h("div", { class: "setlogin" },
    h("div", { class: "setlogin-head" },
      h("span", { class: "loginname" }, h("span", { class: `logindot ${c.account ? "ok" : "off"}`, "aria-hidden": "true" }), "Chrome"),
      c.account ? h("span", { class: "loginok" }, "Signed in") : btn),
    h("div", { class: "loginwhat", title: what }, what));
}
/** @param {HTMLElement} box @param {HTMLButtonElement} btn */
async function chromeSignin(box, btn) {
  btn.disabled = true;
  try {
    await api("POST", "/api/chrome/signin");
    toast("Chrome: sign in in the Deck Chrome window, then turn on sync");
    watchLogin(5000, async () => {
      /** @type {ChromeState | null} */
      const c = await tryGet("/api/chrome", null);
      if (!c?.account) return false;
      toast(`Chrome is signed in as ${c.account}`);
      void renderLogins(box);
      return true;
    });
  } catch (e) { toast(errText(e)); }
  finally { if (btn.isConnected) btn.disabled = false; }
}

let settingsOpenSeq = 0;
const CHECKS_ON = ["chatjump", "chattools", "composer", "statusbar", "hosting"];
const CHECKS_OFF = ["yolo", "thinkopen", "notesopen", "sessionagents", "padfullshut", "mobileui", "debug", "scripts", "git_checkpoints"];
/** @type {[string, string][]} */
const TEXTS = [["theme", "system"], ["palette", "default"], ["shelfnew", "bottom"], ["sendmode", "queue"], ["folder", ""], ["statusfmt", ""], ["acp_command", ""]];
function fillControls() {
  for (const k of CHECKS_ON) syncValue(k, S.prefs[k] !== false);
  for (const k of CHECKS_OFF) syncValue(k, !!S.prefs[k]);
  for (const [k, dflt] of TEXTS) { const v = S.prefs[k]; setValue(k, typeof v === "string" && v ? v : dflt); }
  f("font").value = String(font());
  f("ui").value = String(Math.round(uiZoom() * 100));
  f("uitext").value = String(Math.round(uiText() * 100));
  $("#setfontval").textContent = `${font()}px`;
}
const RECENT_MODELS_KEY = "deck-recent-models";
const MAX_RECENT_STORED = 30;
const EFFORT_SUFFIX_RE = /-(low|medium|high|xhigh|max)$/i;
/** @param {string} p @param {string} m */
const recentKey = (p, m) => `${p}\0${p === "agy" ? m.toLowerCase().replace(EFFORT_SUFFIX_RE, "") : m.toLowerCase()}`;
/** @param {unknown} raw @returns {{ p: string; m: string }[]} */
function cleanRecentModels(raw) {
  const items = Array.isArray(raw) ? /** @type {unknown[]} */ (raw) : [];
  /** @type {{ p: string; m: string }[]} */
  const out = [];
  const seen = new Set();
  for (const x of items) {
    if (!isRecord(x) || typeof x.p !== "string" || typeof x.m !== "string") continue;
    const p = x.p.trim(), m = x.m.trim();
    if (!p || !m) continue;
    const k = recentKey(p, m);
    if (seen.has(k)) continue;
    seen.add(k);
    out.push({ p, m });
    if (out.length >= MAX_RECENT_STORED) break;
  }
  return out;
}
/** @returns {{ p: string; m: string }[]} */
function loadRecentModels() {
  if (Array.isArray(S.prefs.recent_models)) return cleanRecentModels(S.prefs.recent_models);
  return cleanRecentModels(readJson(RECENT_MODELS_KEY, /** @type {unknown} */ ([])));
}
/** @param {{ p: string; m: string }[]} list */
function writeRecentLocal(list) {
  S.prefs.recent_models = list;
  writeJson(RECENT_MODELS_KEY, list);
  writeJson("deck-prefs", S.prefs);
}
function syncRecentMirror() {
  if (!Array.isArray(S.prefs.recent_models)) return;
  writeJson(RECENT_MODELS_KEY, cleanRecentModels(S.prefs.recent_models));
}
/** @param {string} p @param {string} m @param {((x: { p: string; m: string }) => boolean) | null} [drop] */
function prependRecentLocal(p, m, drop = null) {
  const k = recentKey(p, m);
  const next = loadRecentModels().filter((x) => (drop ? !drop(x) : recentKey(x.p, x.m) !== k));
  next.unshift({ p, m });
  writeRecentLocal(next.slice(0, MAX_RECENT_STORED));
  return next.slice(0, MAX_RECENT_STORED);
}
/** @param {string} agent @param {string} model @param {string} effort */
function applyLastUsed(agent, model, effort) {
  /** @type {Record<string, unknown>} */
  const changed = { agent };
  S.prefs.agent = agent;
  if (model) {
    S.prefs.model = { ...(S.prefs.model || {}), [agent]: model };
    changed.model = S.prefs.model;
  }
  const effMatch = !effort && agent === "agy" ? EFFORT_SUFFIX_RE.exec(model) : null;
  const nextEffort = effort || (effMatch ? effMatch[1].toLowerCase() : "");
  if (nextEffort) {
    S.prefs.effort = { ...(S.prefs.effort || {}), [agent]: nextEffort };
    changed.effort = S.prefs.effort;
  }
  return changed;
}
/** @typedef {{ agent?: string; model?: Record<string, string>; effort?: Record<string, string>; recent_models?: { p: string; m: string }[] }} RecentUse */
/** @param {RecentUse | null | undefined} res */
function adoptRecentUse(res) {
  if (Array.isArray(res?.recent_models)) writeRecentLocal(cleanRecentModels(res.recent_models));
  if (typeof res?.agent === "string" && res.agent) S.prefs.agent = res.agent;
  if (isRecord(res?.model)) S.prefs.model = /** @type {Record<string, string>} */ ({ ...res.model });
  if (isRecord(res?.effort)) S.prefs.effort = /** @type {Record<string, string>} */ ({ ...res.effort });
  writeJson("deck-prefs", S.prefs);
  syncSettingControls({ agent: S.prefs.agent, model: S.prefs.model, effort: S.prefs.effort, recent_models: S.prefs.recent_models });
}
/** @param {string} [v] */
const trimmed = (v) => (v || "").trim();
/** @param {string} agent @param {string} [model] @param {((x: { p: string; m: string }) => boolean) | null} [drop] @param {string} [effort] */
async function recordModelUse(agent, model = "", drop = null, effort = "") {
  const cleanAgent = trimmed(agent), cleanModel = trimmed(model), cleanEffort = trimmed(effort).toLowerCase();
  if (!cleanAgent || ![cleanModel, cleanEffort, S.prefs.modellast].some(Boolean)) return;
  /** @type {Record<string, unknown>} */
  const optimistic = {};
  if (cleanModel) optimistic.recent_models = prependRecentLocal(cleanAgent, cleanModel, drop);
  if (S.prefs.modellast) {
    Object.assign(optimistic, applyLastUsed(cleanAgent, cleanModel, cleanEffort));
    writeJson("deck-prefs", S.prefs);
    syncSettingControls(optimistic);
  }
  const done = holdPrefs(optimistic);
  const payload = Object.fromEntries(Object.entries({ agent: cleanAgent, model: cleanModel, effort: cleanEffort }).filter(([, v]) => v));
  try {
    /** @type {RecentUse} */
    const res = await api("POST", "/api/models/recent", payload);
    done(true);
    adoptRecentUse(res);
  } catch {
    done(false);
  }
}
/** @param {string} agent @param {string} effort */
function recordEffortUse(agent, effort) {
  if (!S.prefs.modellast) return Promise.resolve();
  return recordModelUse(agent, "", null, effort);
}
/** @param {string[]} here @param {string[]} agents */
function defaultAgentValue(here, agents) {
  if (S.prefs.modellast) return "last";
  return agents.includes(S.prefs.agent) ? S.prefs.agent : here[0] || "claude";
}
function lastAgentLabel() {
  const name = AGENT_NAME[S.prefs.agent];
  return name ? `Last used (now ${name})` : "Last used";
}
function fillAgentControls() {
  const here = agentsOn(S.prefs), agents = Object.keys(AGENT_NAME);
  $("#setagent").replaceChildren(
    h("option", { value: "last" }, lastAgentLabel()),
    ...agents.map((a) => h("option", { value: a },
      here.includes(a) ? AGENT_NAME[a] : `${AGENT_NAME[a]} (not on this host)`)),
  );
  f("agent").value = defaultAgentValue(here, agents);
  fillWorkflowAgentControl(here, agents);
}
function workflowInheritLabel() {
  const base = S.prefs.agent || "claude";
  return `Same as Default agent (${AGENT_NAME[base] || base})`;
}
/** @param {string[]} [here] @param {string[]} [agents] */
function fillWorkflowAgentControl(here = agentsOn(S.prefs), agents = Object.keys(AGENT_NAME)) {
  const sel = optField("workflow_agent");
  if (!(sel instanceof HTMLSelectElement)) return;
  sel.replaceChildren(
    h("option", { value: "" }, workflowInheritLabel()),
    ...agents.map((a) => h("option", { value: a },
      here.includes(a) ? AGENT_NAME[a] : `${AGENT_NAME[a]} (not on this host)`)),
  );
  const saved = typeof S.prefs.workflow_agent === "string" ? S.prefs.workflow_agent : "";
  sel.value = agents.includes(saved) ? saved : "";
}
/** The model an agent starts with; Gemini's saved effort replaces the one in its model ID, as at launch. @param {string} agent */
function savedModel(agent) {
  const model = S.prefs.model?.[agent] || "", effort = S.prefs.effort?.[agent] || "";
  return agent === "agy" && effort ? model.replace(EFFORT_SUFFIX_RE, `-${effort}`) : model;
}
/** @param {string} agent */
const savedModelLabel = (agent) => { const m = savedModel(agent); return m ? modelLabel(agent, m) : "agent default"; };
const workflowAgent = () => S.prefs.workflow_agent || "";
function defaultModelText() {
  const agent = S.prefs.agent || "claude";
  if (S.prefs.modellast) return `Last used (now ${savedModelLabel(agent)})`;
  return savedModel(agent) ? savedModelLabel(agent) : "Agent default";
}
function workflowModelText() {
  const agent = workflowAgent();
  if (!agent) return `Same (${savedModelLabel(S.prefs.agent || "claude")})`;
  return S.prefs.workflow_model ? modelLabel(agent, S.prefs.workflow_model) : `Same (${savedModelLabel(agent)})`;
}
const effortSelect = $("#seteffort");
/** @param {string} agent @param {string} model */
function savedEffort(agent, model) {
  const saved = S.prefs.effort?.[agent] || "";
  return agent === "agy" ? EFFORT_SUFFIX_RE.exec(model)?.[1].toLowerCase() || saved : saved;
}
function syncDefaultEffort() {
  const agent = S.prefs.agent || "claude", model = savedModel(agent);
  const variants = agent === "agy" ? modelVariants(agent, model) : [];
  const levels = variants.length ? variants.map((v) => v.effort) : effortLevels(agent, model);
  const current = savedEffort(agent, model);
  $("#seteffortwrap").hidden = !levels.length;
  effortSelect.replaceChildren(
    ...(variants.length ? [] : [h("option", { value: "" }, "Agent default")]),
    ...levels.map((value) => h("option", { value }, value === "xhigh" ? "Extra high" : value[0].toUpperCase() + value.slice(1))));
  effortSelect.value = levels.includes(current) ? current : "";
}
effortSelect.addEventListener("change", () => {
  const agent = S.prefs.agent || "claude", effort = effortSelect.value;
  const variant = agent === "agy" && modelVariants(agent, savedModel(agent)).find((v) => v.effort === effort);
  if (variant) return saveDefaultModel(agent, variant.model);
  void saveSetting({ effort: { [agent]: effort }, ...(S.prefs.modellast ? { modellast: false } : {}) });
});
function syncModelButtons() {
  syncDefaultEffort();
  for (const [btn, label, name] of /** @type {const} */ ([
    [$("#setmodel"), defaultModelText(), "Default model"], [$("#setworkflowmodel"), workflowModelText(), "Default workflow model"]])) {
    btn.replaceChildren(h("span", {}, label));
    btn.title = label;
    btn.setAttribute("aria-label", `${name}: ${label}`);
  }
}
/** @param {string} agent @param {string} model */
function effortForSelection(agent, model) {
  const previous = S.prefs.effort?.[agent];
  if (agent === "agy") {
    const level = EFFORT_SUFFIX_RE.exec(model)?.[1].toLowerCase();
    return level || (previous ? "" : undefined);
  }
  const supported = modelEfforts(agent, model);
  return previous && supported.length && !supported.includes(previous) ? "" : undefined;
}
/** @param {string} agent @param {string} model */
function saveDefaultModel(agent, model) {
  const effort = effortForSelection(agent, model);
  if (model) prependRecentLocal(agent, model);
  void saveSetting({ agent, modellast: false, model: { [agent]: model }, ...(effort !== undefined ? { effort: { [agent]: effort } } : {}) });
}
$("#setmodel").onclick = () => {
  const agent = S.prefs.agent || "claude";
  void openModelChoice($("#setmodel"), { agent, model: savedModel(agent), reset: S.prefs.modellast ? "" : "Agent default", pick: saveDefaultModel });
};
$("#setworkflowmodel").onclick = () => {
  const agent = workflowAgent();
  void openModelChoice($("#setworkflowmodel"), { agent, model: (agent && S.prefs.workflow_model) || "",
    reset: agent ? `Same as new chats (${savedModelLabel(agent)})` : "",
    pick: (a, m) => void saveSetting({ workflow_agent: a, workflow_model: m }) });
};
const MOBILE_STT_OPTIONS = [
  { id: "parakeet-unified", label: "Parakeet Unified [0.6B · Not streaming] — On-device SOTA (661 MB)", size: "0.6B", mode: "Not streaming" },
  { id: "system", label: "Android SpeechRecognizer — System built-in", size: "System", mode: "Streaming" },
];
let mobileSttReady = false;
let mobileSttBound = false;
/** @typedef {{ modelStatus?: () => Promise<{ ready?: boolean; downloading?: boolean }>; downloadModel?: (o?: { baseUrl?: string }) => Promise<{ ready?: boolean }>; addListener?: (ev: string, fn: (d: { file?: string; pct?: number }) => void) => void }} DictationPlugin */
/** @returns {DictationPlugin | undefined} */
function dictationPlugin() {
  return /** @type {DictationPlugin | undefined} */ (/** @type {unknown} */ (window.Capacitor?.Plugins?.Dictation));
}
function selectedSttModel() {
  return $("#sttmodels")?.value || S.prefs.stt_model || "auto";
}
/** @param {HTMLButtonElement} dl @param {DictationPlugin} plug @param {{ ready?: boolean; downloading?: boolean } | undefined} st */
function wireMobileDownloadBtn(dl, plug, st) {
  dl.hidden = selectedSttModel() === "system" || mobileSttReady;
  dl.disabled = Boolean(st?.downloading);
  dl.textContent = st?.downloading ? "Downloading on-device model…" : "Download on-device model (661 MB)";
  dl.onclick = async () => {
    if (!plug.downloadModel) return;
    dl.disabled = true; dl.textContent = "Downloading on-device model…";
    try {
      await plug.downloadModel({ baseUrl: `${location.origin}/api/transcribe/model-file/` });
      mobileSttReady = true; dl.hidden = true;
      toast("Parakeet Unified model ready on device");
      updateSttHint();
    } catch (e) {
      dl.disabled = false; dl.textContent = "Retry download (661 MB)";
      toast(errText(e));
    }
  };
}
/** @param {number} seq */
async function loadMobileStt(seq) {
  const plug = dictationPlugin();
  if (!plug) return;
  const initial = S.prefs.transcribe
    ? [...MOBILE_STT_OPTIONS, { id: "hex", label: "Hex [Streaming] — Deck server", mode: "Streaming" }]
    : MOBILE_STT_OPTIONS;
  applySttModelOptions($("#sttmodels"), initial);
  const dl = /** @type {HTMLButtonElement | null} */ (document.getElementById("sttdlbtn"));
  if (!mobileSttBound && plug.addListener) {
    mobileSttBound = true;
    plug.addListener("modelProgress", ({ file, pct }) => {
      if (dl) dl.textContent = `Downloading ${file || "model"}… ${pct ?? 0}%`;
    });
  }
  if (!plug.modelStatus) return;
  try {
    const st = await plug.modelStatus();
    if (seq !== settingsOpenSeq) return;
    mobileSttReady = Boolean(st?.ready);
    if (dl) wireMobileDownloadBtn(dl, plug, st);
    updateSttHint();
  } catch (err) { void err; }
}
/** @param {number} seq */
function fillStt(seq) {
  const sel = $("#sttmodels"), cur = S.prefs.stt_model || "auto";
  if (![...sel.options].some((o) => o.value === cur)) sel.append(h("option", { value: cur }, cur));
  sel.value = cur;
  updateSttHint();
  if (window.Capacitor?.Plugins?.Dictation) void loadMobileStt(seq);
  void loadSttModels(seq);
}
/** @param {number} seq */
async function loadSttModels(seq) {
  /** @type {{ models?: unknown[]; configured?: boolean; reachable?: boolean; gpu?: boolean } | null} */
  const res = await tryGet("/api/transcribe/models", null);
  if (!res || seq !== settingsOpenSeq) return;
  if (typeof res.configured === "boolean") S.prefs.transcribe = res.configured;
  sttServer = res.configured === false ? null : { reachable: res.reachable, gpu: !!res.gpu };
  if (res.configured === false && dictationPlugin()) {
    applySttModelOptions($("#sttmodels"), MOBILE_STT_OPTIONS);
  } else if (Array.isArray(res.models) && res.models.length) {
    const items = dictationPlugin() ? [...MOBILE_STT_OPTIONS, ...res.models] : res.models;
    applySttModelOptions($("#sttmodels"), items);
  }
  updateSttHint();
}
function openSettings() {
  const seq = ++settingsOpenSeq;
  pendingSttOptions = null;
  $("#setform").querySelector("details.setsec")?.toggleAttribute("open", wide.matches);
  const saved = readKey("deck-settab");
  setTab(["general", "plugins", "hosts"].includes(saved) ? saved : "look");
  $("#setalias").value = deckName;
  $("#setalias").placeholder = hostCurrent;
  renderSwatches();
  $("#seterr").textContent = "";
  fillControls();
  fillAgentControls();
  syncModelButtons();
  fillStt(seq);
  renderCustoms();
  renderStatusChips();
  renderKeyChips();
  renderMobileTabChips();
  renderMobileBarChips();
  void loadPlugins();
  void renderLogins($("#setlogins"));
  renderAccent();
  $("#settings").showModal();
}

/** @type {unknown[] | null} */
let pendingSttOptions = null;
/** @type {{ reachable?: boolean; gpu: boolean } | null} */
let sttServer = null;
function mobileSttNote() {
  if (selectedSttModel() === "system") return "Android system speech";
  return mobileSttReady ? "Ready on device" : "Not downloaded (falls back to system)";
}
function sttServerNote() {
  if (dictationPlugin() && ["auto", "system", "parakeet-unified"].includes(selectedSttModel())) return mobileSttNote();
  if (sttServer?.reachable === false) return "STT server offline on this host";
  if (!sttServer?.reachable) return "";
  if (selectedSttModel() === "hex") return "Hex on Deck server";
  return sttServer.gpu ? "GPU active" : "CPU";
}
function updateSttHint() {
  const list = $("#sttmodels"), cur = selectedSttModel();
  const opt = [...list.options].find((o) => o.value === cur);
  const { size, mode } = opt?.dataset ?? {};
  const parts = [size && `Size: ${size}`, mode && `Type: ${mode}`, sttServerNote()].filter(Boolean);
  $("#stthint").textContent = parts.length ? parts.join(" · ") : "speech-to-text backend (model size & streaming type)";
  const dl = document.getElementById("sttdlbtn");
  if (dl && dictationPlugin()) dl.hidden = !["auto", "parakeet-unified"].includes(cur) || mobileSttReady;
}
/** @param {unknown} v */
const text = (v) => (typeof v === "string" || typeof v === "number" ? String(v) : "");
/** @param {unknown} m @returns {SttOption | null} */
function sttOption(m) {
  if (typeof m === "string") return m ? { id: m, label: m, size: "", mode: "" } : null;
  if (!isRecord(m) || typeof m.id !== "string" || !m.id) return null;
  const streaming = { true: "Streaming", false: "Not streaming" }[String(m.streaming)] ?? "";
  return { id: m.id, label: text(m.label) || m.id, size: text(m.size), mode: text(m.mode) || streaming };
}
/** @param {unknown[]} items @param {string} cur */
function sttEntries(items, cur) {
  /** @type {Map<string, SttOption>} */
  const byId = new Map();
  for (const e of [...items, { id: "auto", label: "Auto" }].map(sttOption)) if (e && !byId.has(e.id)) byId.set(e.id, e);
  if (!byId.has(cur)) byId.set(cur, { id: cur, label: cur, size: "", mode: "" });
  return [...byId.values()];
}
/** @param {HTMLSelectElement} list @param {unknown[]} items */
function applySttModelOptions(list, items) {
  const cur = S.prefs.stt_model || "auto";
  const entries = sttEntries(items, cur);
  const same = list.options.length === entries.length
    && entries.every((e, i) => list.options[i]?.value === e.id && list.options[i]?.textContent === e.label);
  if (same) {
    entries.forEach((e, i) => {
      const opt = list.options[i];
      if (e.size) opt.dataset.size = e.size;
      if (e.mode) opt.dataset.mode = e.mode;
    });
  } else if (document.activeElement === list) {
    pendingSttOptions = items;
    return;
  } else {
    pendingSttOptions = null;
    list.replaceChildren(...entries.map((e) => h("option", {
      value: e.id,
      ...(e.size ? { "data-size": e.size } : {}),
      ...(e.mode ? { "data-mode": e.mode } : {}),
    }, e.label)));
  }
  if (list.value !== cur) list.value = cur;
  updateSttHint();
}
$("#sttmodels").addEventListener("blur", () => {
  if (pendingSttOptions) applySttModelOptions($("#sttmodels"), pendingSttOptions);
});
const voicePhrases = $("#voicephrases");
voicePhrases.value = readKey("deck-voice-phrases") || "";
voicePhrases.addEventListener("input", () => {
  writeKey("deck-voice-phrases", voicePhrases.value);
  if (readKey("deck-voice-phrases") !== voicePhrases.value) toast("Could not save dictation corrections");
});
$("#sttmodels").addEventListener("change", updateSttHint);

/** @type {ReturnType<typeof setTimeout> | undefined} */
let savedTimer;
const showFont = () => { f("font").value = String(font()); $("#setfontval").textContent = `${font()}px`; };
const showUi = () => { f("ui").value = String(Math.round(uiZoom() * 100)); };
const showUiText = () => { f("uitext").value = String(Math.round(uiText() * 100)); };
/** @type {Map<string, (v: unknown) => void>} */
const SHOW = new Map([
  ["font", showFont], ["pcfont", showFont], ["ui", showUi], ["pcui", showUi], ["uitext", showUiText], ["pcuitext", showUiText],
  ["statusitems", renderStatusChips], ["agent", () => {}], ["workflow_agent", () => {}],
  ["stt_model", /** @param {unknown} v */ (v) => { f("stt_model").value = text(v) || "auto"; updateSttHint(); }],
]);
/** @param {string} k @param {unknown} v */
function syncControl(k, v) {
  const show = SHOW.get(k);
  if (show) show(v);
  else if (typeof v !== "object") syncValue(k, v);
}
/** @param {string} name @param {unknown} v */
function syncValue(name, v) {
  const el = optField(name);
  if (el instanceof HTMLInputElement && el.type === "checkbox") el.checked = !!v;
  else setValue(name, text(v));
}
function refreshThinkBlocks() {
  for (const d of document.querySelectorAll(".cthink:not(.live)"))
    d.replaceWith(thinkBlock(d.lastChild?.textContent || ""));
}
function syncAgentSelect() {
  const sel = optField("agent");
  if (!(sel instanceof HTMLSelectElement)) return;
  const last = [...sel.options].find((o) => o.value === "last");
  if (last) last.textContent = lastAgentLabel();
  sel.value = S.prefs.modellast ? "last" : S.prefs.agent || "claude";
}
function syncWorkflowAgentSelect() {
  const sel = optField("workflow_agent");
  if (!(sel instanceof HTMLSelectElement)) return;
  const inherit = [...sel.options].find((o) => o.value === "");
  if (inherit) inherit.textContent = workflowInheritLabel();
  sel.value = typeof S.prefs.workflow_agent === "string" ? S.prefs.workflow_agent : "";
}
/** @param {Record<string, unknown>} fields */
function syncSettingControls(fields) {
  for (const [k, v] of Object.entries(fields)) syncControl(k, v);
  if ("agent" in fields || "modellast" in fields) syncAgentSelect();
  if ("workflow_agent" in fields || "agent" in fields) syncWorkflowAgentSelect();
  syncModelButtons();
  if ("thinkopen" in fields) refreshThinkBlocks();
  if ("notesopen" in fields) for (const d of document.querySelectorAll(".ctool.cnotes")) d.toggleAttribute("open", !!S.prefs.notesopen);
}
const MERGED = new Set(["hostnames", "model", "effort"]);
/** @param {unknown} cur @param {Record<string, unknown>} v */
function mergedPref(cur, v) {
  const next = { ...(isRecord(cur) ? cur : {}), ...v };
  for (const [mk, mv] of Object.entries(v)) if (mv === null || mv === undefined || mv === "") delete next[mk];
  return next;
}
/** @param {Record<string, unknown>} fields */
function applyLocally(fields) {
  const before = Object.fromEntries(Object.keys(fields).map((k) => [k, /** @type {unknown} */ (structuredClone(S.prefs[k]))]));
  for (const [k, v] of Object.entries(fields)) {
    S.prefs[k] = MERGED.has(k) && isRecord(v) && !Array.isArray(v) ? mergedPref(S.prefs[k], v) : v;
  }
  writeJson("deck-prefs", S.prefs);
  return before;
}
/** @param {Record<string, unknown>} before @param {unknown} err */
function rollBack(before, err) {
  for (const [k, v] of Object.entries(before)) { if (v === undefined) delete S.prefs[k]; else S.prefs[k] = v; }
  writeJson("deck-prefs", S.prefs);
  applyPrefs();
  if ("layout" in before) applyLayout();
  syncSettingControls(before);
  renderSwatches();
  renderKeyChips();
  renderMobileTabChips();
  renderMobileBarChips();
  $("#seterr").textContent = errText(err); toast(errText(err));
}
/** @param {Record<string, unknown>} fields */
async function putSettings(fields) {
  try {
    await api("PUT", "/api/settings", fields);
    return fields;
  } catch (err) {
    const e = /** @type {{ retry?: boolean; status?: number }} */ (err);
    if (!e.retry && e.status !== 503) throw err;
    await new Promise((r) => setTimeout(r, 700));
    const retry = Object.fromEntries(Object.entries(fields).filter(([k]) => MERGED.has(k) || latest.get(k) === fields));
    if (Object.keys(retry).length) await api("PUT", "/api/settings", retry);
    return retry;
  }
}
/** @type {Map<string, Record<string, unknown>>} */
const latest = new Map();
/** @type {Map<string, unknown>} */
const confirmed = new Map();
/** @param {Record<string, unknown>} fields @param {Record<string, unknown>} held */
async function persistSetting(fields, held) {
  const saved = await putSettings(fields);
  for (const k of Object.keys(saved)) confirmed.set(k, held[k]);
  return true;
}
/** @param {Record<string, unknown>} fields */
function releaseSetting(fields) {
  /** @type {Record<string, unknown>} */
  const current = {};
  for (const k of Object.keys(fields)) {
    if (latest.get(k) !== fields) continue;
    current[k] = confirmed.get(k);
    latest.delete(k);
    confirmed.delete(k);
  }
  return current;
}
/** @param {Record<string, unknown>} fields */
async function saveSetting(fields) {
  $("#seterr").textContent = "";
  const before = applyLocally(fields);
  const held = Object.fromEntries(Object.keys(fields).map((k) => [k, /** @type {unknown} */ (structuredClone(S.prefs[k]))]));
  const keys = Object.keys(fields);
  for (const k of keys) {
    if (!latest.has(k)) confirmed.set(k, before[k]);
    latest.set(k, fields);
  }
  const done = holdPrefs(held);
  applyPrefs();
  syncSettingControls(fields);
  try {
    await serializeSettings(keys, () => persistSetting(fields, held));
  } catch (err) {
    done(false);
    const rollback = releaseSetting(fields);
    if (Object.keys(rollback).length) rollBack(rollback, err);
    return false;
  }
  done(true);
  if (!Object.keys(releaseSetting(fields)).length) return true;
  if ("alias" in fields || "led" in fields || "hostnames" in fields) { await loadHosts(); renderSwatches(); renderChips(); }
  clearTimeout(savedTimer);
  $("#setsaved").textContent = "Saved";
  $("#setsaved").classList.add("on");
  savedTimer = setTimeout(() => $("#setsaved").classList.remove("on"), 1200);
  return true;
}
/** @param {HTMLInputElement | HTMLSelectElement} el */
function controlValue(el) {
  if (el instanceof HTMLInputElement && el.type === "checkbox") return el.checked;
  if (el.type === "range" || el.name === "ui" || el.name === "uitext") return +el.value;
  return el instanceof HTMLInputElement && el.type === "radio" ? el.value : el.value.trim();
}
/** @param {string} name */
function prefKey(name) {
  switch (name) {
    case "font": return fontKey();
    case "ui": return uiKey();
    case "uitext": return uiTextKey();
    default: return name;
  }
}
/** @param {HTMLInputElement | HTMLSelectElement} el */
function saveControl(el) {
  if (el.name === "agent") return saveSetting(el.value === "last" ? { modellast: true } : { agent: el.value, modellast: false });
  if (el.name === "workflow_agent" && S.prefs.workflow_model) return saveSetting({ workflow_agent: el.value, workflow_model: "" });
  return saveSetting({ [prefKey(el.name)]: controlValue(el) });
}
form.addEventListener("change", (e) => {
  const el = e.target;
  if ((el instanceof HTMLInputElement || el instanceof HTMLSelectElement) && el.name && el.name !== "appfailover" && el.name !== "appbgtunnel") void saveControl(el);
});
form.addEventListener("submit", (e) => { e.preventDefault(); if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });

const range = /** @type {HTMLInputElement} */ (f("font"));
range.oninput = () => { $("#setfontval").textContent = `${range.value}px`; };
{
  const row = range.closest("label");
  /** @type {{ x: number; y: number; pid: number; sliding: boolean } | null} */
  let touch = null;
  /** @param {number} x */
  const to = (x) => {
    const r = range.getBoundingClientRect(), lo = +range.min, hi = +range.max;
    range.value = String(Math.round(lo + Math.min(1, Math.max(0, (x - r.left) / r.width)) * (hi - lo)));
    range.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const unlisten = () => { removeEventListener("pointerup", end); removeEventListener("pointercancel", end); };
  /** @param {PointerEvent} ev */
  function end(ev) {
    if (touch && ev.pointerId !== touch.pid) return;
    unlisten();
    if (ev.type === "pointerup" && touch?.sliding) range.dispatchEvent(new Event("change", { bubbles: true }));
    touch = null;
  }
  row?.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse") return;
    touch = { x: e.clientX, y: e.clientY, pid: e.pointerId, sliding: false };
    addEventListener("pointerup", end);
    addEventListener("pointercancel", end);
  });
  row?.addEventListener("pointermove", (e) => {
    if (!touch || e.pointerId !== touch.pid) return;
    const dx = Math.abs(e.clientX - touch.x), dy = Math.abs(e.clientY - touch.y);
    if (!touch.sliding && dx > 8 && dx > dy) { touch.sliding = true; tryCapture(row, e.pointerId); }
    else if (!touch.sliding && dy > 8) { touch = null; unlisten(); return; }
    if (touch.sliding) to(e.clientX);
  });
}
$("#setclose").onclick = () => $("#settings").close();

const oneHost = () => hostList.length < 2;
/** @param {string} tab */
function setTab(tab) {
  const one = oneHost();
  const hostsTab = $("#settabs").querySelector('[data-tab="hosts"]');
  hostsTab?.classList.remove("off");
  hostsTab?.setAttribute("title", "");
  $("#sethostsone").hidden = !one; $("#sethostsmany").hidden = one;
  form.dataset.tab = tab;
  for (const b of $("#settabs").querySelectorAll("[data-tab]")) b.setAttribute("aria-selected", String(b.getAttribute("data-tab") === tab));
  writeKey("deck-settab", tab);
}
for (const b of $("#settabs").querySelectorAll("[data-tab]")) b.addEventListener("click", () => {
  const tab = b.getAttribute("data-tab") || "look";
  setTab(tab); $("#settings").scrollTop = 0;
});
$("#sethostsmanage").onclick = () => {
  $("#settings").close();
  openTempHosts(oneHost() ? "connect" : "connected");
};
function renderAccent() {
  const me = hostList.find((x) => x.current) || { name: hostCurrent, aka: "", led: S.led };
  const cur = hexColor(me.led, "#f1690e");
  $("#setaccent").value = cur;
  $("#setaccentwheel").style.setProperty("--c", cur);
  $("#setaccent").onchange = () => {
    const c = hexColor($("#setaccent").value, cur);
    $("#setaccentwheel").style.setProperty("--c", c);
    void saveSetting({ led: c, hostnames: { [me.name]: { alias: me.aka || "", led: c } } });
  };
}
$("#guidebtn").onclick = () => { $("#guide").showModal(); $("#guide").scrollTop = 0; };
$("#apkbtn").hidden = !!window.Capacitor || !/Android/i.test(navigator.userAgent);
$("#appbtn").hidden = !window.Capacitor;
$("#appbtn").onclick = async () => {
  $("#applinkurl").value = ""; $("#applinkerr").textContent = "";
  $("#applink").showModal();
  try {
    /** @type {{ url: string }} */
    const { url } = await api("POST", "/api/app/link");
    $("#applinkurl").value = url;
    $("#applinkopen").href = url;
  } catch (err) { $("#applinkerr").textContent = errText(err); }
};
$("#applinkcopy").onclick = () => copyText($("#applinkurl").value).then(
  () => { $("#applinkcopy").textContent = "Copied ✓"; }, () => { $("#applinkerr").textContent = "Can't copy: select the link and copy it"; });
$("#applinkurl").onclick = () => $("#applinkurl").select();
$("#hostsbtn").hidden = !window.Capacitor;
$("#hostsbtn").onclick = () => { location.href = "https://localhost/#pair"; };
$("#guideclose").onclick = () => $("#guide").close();

$("#docsendon").onchange = () => saveState({ readernote: $("#docsendon").checked });
$("#codesendon").onchange = () => saveState({ readernote: $("#codesendon").checked });

export { hostLabel, hostList, loadHosts, loadRecentModels, recordEffortUse, recordModelUse, renderLogins, saveSetting, syncRecentMirror, tempLeft, tempTag };
