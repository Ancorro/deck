// @ts-check
// ---- the message box and its tools: slash keys and menus, Harness, Move host, Send, dictation,
// drafts, and the shelf items attached to the next message ----
import {
  $, AGENT_NAME, AGENT_TYPES, AGENTS, api, clearSessionPatch, copyText, getDraft, h, HOME_HOST, hostBase, hostOf,
  hostRow, isDraft, patchSession, poll, readJson, realName, renderList, S, toast, uiZoom, upsertSession, wide, writeJson,
} from "./01-core.js";
import { syncToolbarVisibility } from "./02-prefs.js";
import { loadTabTrash, materializeDraft } from "./05-tabs.js";
import { VIA, say } from "./06-terminal.js";
import {
  chatShell, dismissOpenBtw, hasOpenBtw, mainPane, parseContextPct, queueChatPayload, renderDraftStatus, reopenBtw,
  sendWaitingNow, setOptimisticWorking, setSendNowNext, sidePane, statusInfo, syncChat2HasText,
} from "./07-chat.js";
import { chatMarkdown } from "./08-markdown.js";
import { fullItem, loadShelf, shelfLive } from "./10-shelf.js";
import { codeShown, codeTabs } from "./12-code.js";
import { hostLabel, hostList, loadHosts } from "./13-settings.js";

/** @typedef {import("./07-chat.js").ChatPane} ChatPane */
/** @typedef {import("./07-chat.js").StatusInfo} StatusInfo */
/** @typedef {{ key: ComposerKey; pane: ChatPane; name: string | null; view: ChatView | null; pop: HTMLElement | null;
 *   msgbar: HTMLElement | null; bar: HTMLElement | null; upfile: HTMLInputElement | null }} ComposerCtx */

// The two message boxes: main Chat and split chat. Everything that differs between them is here.
const PANES = {
  main: { pop: "#msgmenu", msgbar: "#msgbar", bar: "#agentbar", upfile: "#upfile", ring: "#statusring", upbtn: "#upbtn",
    box: "#msg", slash: "#slashmenu", form: "#say", mic: "#mic", attach: "#attach" },
  chat2: { pop: "#chat2msgmenu", msgbar: "#chat2say .msgbar", bar: "#chat2bar", upfile: "#chat2upfile", ring: "#chat2statusring",
    upbtn: "#chat2upbtn", box: "#chat2msg", slash: "#chat2slashmenu", form: "#chat2say", mic: "#chat2mic", attach: "#chat2attach" },
};
/** @type {ComposerKey[]} */
const COMPOSER_KEYS = ["main", "chat2"];
const harnessEl = /** @type {HTMLElement} */ ($("#harness"));

/** @param {unknown} err */
const errText = (err) => (err instanceof Error ? err.message : String(err));
// A Deck route's JSON answer, in the shape that route sends (deck/api); not checked field by field.
/** @template T @param {string} method @param {string} path @param {unknown} [body] @returns {Promise<T>} */
const apiAs = (method, path, body) => /** @type {Promise<T>} */ (api(method, path, body));

/** @param {ComposerKey} key @returns {ComposerCtx} */
function paneCtx(key) {
  const ids = PANES[key], pane = key === "main" ? mainPane : sidePane;
  return { key, pane, name: pane.targetName() || null, view: pane.view, pop: $(ids.pop), msgbar: $(ids.msgbar),
    bar: $(ids.bar), upfile: /** @type {HTMLInputElement | null} */ ($(ids.upfile)) };
}
/** @param {HTMLElement} btn */
const ctxFromBtn = (btn) => paneCtx(btn.closest("#chat2say") ? "chat2" : "main");

// The main chat's session when it is a draft not yet started.
const mainDraft = () => (S.chatView && S.attached && isDraft(S.attached) ? S.attached : null);
/** @param {ComposerCtx} c @param {string} text */
function sendToCtx(c, text) {
  if (c.key === "main") { const d = mainDraft(); return d ? sendDraftCommand(d, text) : say(text); }
  const target = c.name, v = c.view;
  if (!target || !v) return false;
  if (isDraft(target)) return sendDraftCommand(target, text, { view: v });
  return queueChatPayload(v, { t: "say", d: text, via: VIA });
}
/** @param {ComposerCtx} c @param {string} text */
function sendOrToast(c, text) { if (!sendToCtx(c, text)) toast("Chat not connected yet"); }

/** @param {ChatView} v @param {OutMsg} payload */
function unqueue(v, payload) {
  const i = v.outbox.indexOf(payload);
  if (i >= 0) v.outbox.splice(i, 1);
}

/** @param {string} target @param {string} text @param {{ sendNow?: boolean; onFail?: () => void; view?: ChatView | null }} [opts] */
function sendDraftCommand(target, text, { sendNow = false, onFail = () => {}, view = S.chatView } = {}) {
  if (!view || view.name !== target) return false;
  /** @type {OutMsg} */
  const payload = { t: "say", d: text, via: VIA, now: sendNow };
  if (!queueChatPayload(view, payload)) return false;
  if (getDraft(target)?.committing) return true;
  void materializeDraft(target, { text: "" }).then((real) => {
    if (real) return;
    unqueue(view, payload);
    onFail();
  });
  return true;
}

/** @param {HTMLElement} k */
function onCmdKey(k) {
  showHarness(false);
  const cmd = k.dataset.cmd || "", inChat2 = Boolean(k.closest("#chat2say"));
  if (inChat2 || (k.closest(".msgbar") && chatShell)) { toggleCmdMenu(k, paneCtx(inChat2 ? "chat2" : "main")); return; }
  const draft = mainDraft();
  if (draft) { if (!sendDraftCommand(draft, cmd)) toast("Chat not connected yet"); return; }
  if (!say(cmd)) toast("Terminal not connected yet");
}
/** @param {HTMLElement} k @param {ComposerCtx} c */
function toggleCmdMenu(k, c) {
  if (S.menuReq?.btn === k) { closeMenu(); return; }
  if (k.dataset.cmd === "/model") { void openModelPicker(k, c); return; }
  openMenu(k, c);
}
for (const k of document.querySelectorAll("#harness button[data-cmd], .msgbar button[data-cmd]")) {
  const key = /** @type {HTMLElement} */ (k);
  key.onclick = () => onCmdKey(key);
}

// ---- model catalog: /api/models per host, kept in memory and localStorage ----
/** @typedef {{ at: number; providers: Provider[] }} ProviderEntry */
/** @type {Map<string, ProviderEntry>} */
const providerCache = new Map();
/** @type {Map<string, Promise<Provider[] | null>>} */
const providerInflight = new Map();
const MODELS_CACHE_KEY = "deck-models-cache";
const MODELS_CLIENT_TTL = 30 * 60e3;
/** @returns {Record<string, Partial<ProviderEntry> | undefined>} */
const readStoredModels = () => readJson(MODELS_CACHE_KEY, {});
/** @param {string} at */
function getCachedProviders(at) {
  const hit = providerCache.get(at);
  if (hit) return hit;
  const stored = readStoredModels()[at];
  if (!Array.isArray(stored?.providers) || !stored.providers.length) return null;
  const entry = { at: Number(stored.at) || 0, providers: stored.providers };
  providerCache.set(at, entry);
  return entry;
}
/** @param {string} at @param {Provider[]} providers */
function saveCachedProviders(at, providers) {
  const entry = { at: Date.now(), providers };
  providerCache.set(at, entry);
  const all = readStoredModels();
  all[at] = entry;
  writeJson(MODELS_CACHE_KEY, all);
}
/** @param {string} at @param {{ fresh?: boolean }} [opts] */
function fetchProviders(at, { fresh = false } = {}) {
  const key = `${at}|${fresh ? "1" : "0"}`;
  const inflight = providerInflight.get(key);
  if (inflight) return inflight;
  /** @type {Promise<{ providers?: Provider[] }>} */
  const answer = apiAs("GET", `${at}/api/models${fresh ? "?fresh=1" : ""}`);
  const p = answer.then((res) => {
    const providers = Array.isArray(res.providers) ? res.providers : [];
    if (providers.length) saveCachedProviders(at, providers);
    return providers;
  }).catch(() => null).finally(() => {
    if (providerInflight.get(key) === p) providerInflight.delete(key);
  });
  providerInflight.set(key, p);
  return p;
}
function preloadModels(at = "") {
  const cached = getCachedProviders(at);
  if (cached && Date.now() - cached.at < MODELS_CLIENT_TTL) return;
  void fetchProviders(at);
}
const FAV_MODELS_KEY = "deck-fav-models";
function loadFavModels() {
  const raw = readJson(FAV_MODELS_KEY, /** @type {unknown} */ ([]));
  return new Set(Array.isArray(raw) ? raw.filter((x) => typeof x === "string") : []);
}
/** @param {Set<string>} set */
const saveFavModels = (set) => writeJson(FAV_MODELS_KEY, [...set]);
/** @param {Set<string>} set @param {string} key */
function toggleSet(set, key) { if (set.has(key)) set.delete(key); else set.add(key); }
/** @param {string} markup */
function svgEl(markup) {
  const wrap = document.createElement("span");
  wrap.className = "mpicon";
  wrap.setAttribute("aria-hidden", "true");
  wrap.innerHTML = markup;
  return wrap;
}
/** @type {Record<string, string>} */
const PROVIDER_ICONS = {
  all: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="2.2" y="2.2" width="4.6" height="4.6" rx="1.1"/><rect x="9.2" y="2.2" width="4.6" height="4.6" rx="1.1"/><rect x="2.2" y="9.2" width="4.6" height="4.6" rx="1.1"/><rect x="9.2" y="9.2" width="4.6" height="4.6" rx="1.1"/></svg>',
  claude: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M8 2v12M2.8 5l10.4 6M13.2 5L2.8 11"/></svg>',
  codex: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"><path d="M8 2.2l5 2.9v5.8L8 13.8l-5-2.9V5.1L8 2.2z"/><circle cx="8" cy="8" r="2.1"/></svg>',
  agy: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M8 2.2l1.6 4.2L13.8 8l-4.2 1.6L8 13.8l-1.6-4.2L2.2 8l4.2-1.6L8 2.2z"/></svg>',
  opencode: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><rect x="2.5" y="2.5" width="11" height="11" rx="2.4"/><rect x="5.7" y="5.7" width="4.6" height="4.6" rx="0.8"/></svg>',
  pi: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round"><path d="M3 4.5h10M5.8 4.5v7.5M10.4 4.5v5.8c0 1 .6 1.7 1.5 1.7"/></svg>',
};
/** @param {string} id */
const providerSvg = (id) => svgEl(PROVIDER_ICONS[id] || '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="5.2"/></svg>');
/** @type {Record<string, string>} */
const EFFORT_SHORT = { low: "L", medium: "M", high: "H", xhigh: "XH", max: "Max", ultra: "U" };
const EFFORT_ORDER = ["low", "medium", "high", "xhigh", "max", "ultra"];
const EFFORT_RE = /\s*\((low|medium|high|xhigh|max|ultra)\)\s*$/i;
/** @param {ModelInfo[] | undefined} models @returns {ModelGroup[]} */
function groupProviderModels(models) {
  /** @type {ModelGroup[]} */
  const grouped = [];
  /** @type {Map<string, ModelVariant[]>} */
  const byBase = new Map();
  const list = (models?.length ? models : [{}]).map((m) => ({ label: m.displayName || m.model || "Default", model: m.model || "" }));
  for (const { label, model } of list) {
    const effort = EFFORT_RE.exec(label)?.[1].toLowerCase();
    if (!effort) { grouped.push({ baseName: label, model, variants: null }); continue; }
    const baseName = label.replace(EFFORT_RE, "").trim();
    let variants = byBase.get(baseName);
    if (!variants) {
      variants = [];
      byBase.set(baseName, variants);
      grouped.push({ baseName, model, variants });
    }
    variants.push({ effort, model, displayName: label });
  }
  for (const v of byBase.values()) v.sort((a, b) => EFFORT_ORDER.indexOf(a.effort) - EFFORT_ORDER.indexOf(b.effort));
  return grouped;
}
/** @type {Record<string, string>} */
const VENDORS = { anthropic: "Anthropic", openai: "OpenAI", google: "Google", meta: "Meta", qwen: "Qwen", deepseek: "DeepSeek", xai: "xAI", opencode: "OpenCode", mistral: "Mistral", moonshot: "Moonshot", zhipu: "Zhipu", stepfun: "StepFun", minimax: "MiniMax" };
/** @param {ModelGroup} m */
function vendorOf(m) {
  if (!m.model.includes("/")) return "Models";
  const v = m.model.split("/")[0].toLowerCase();
  return VENDORS[v] || (v[0].toUpperCase() + v.slice(1));
}
/** @param {string} name */
function cleanModelTitle(name) {
  if (!name) return "Default";
  return name.includes("/") ? name.split("/").slice(1).join("/") : name;
}

// ---- the model picker: providers down the side, grouped models with effort variants, favorites, search ----
/** @typedef {{ rid: string; c: ComposerCtx; btn: HTMLElement; at: string; curType: string; curModel: string; curEffort: string;
 *   providers: Provider[]; ordered: Provider[]; favs: Set<string>; tab: string; query: string; focus: number;
 *   expanded: Set<string>; rows: { el: HTMLElement; pick: () => void }[]; hidden: number;
 *   rail: HTMLElement; list: HTMLElement; foot: HTMLElement }} Picker */
/** @param {HTMLElement | null} msgbar @param {string} cmd */
const keyRaw = (msgbar, cmd) => /** @type {HTMLElement | null} */ (msgbar?.querySelector(`button[data-cmd="${cmd}"]`))?.dataset.raw || "";
const SEARCH_SVG = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="7" cy="7" r="4.6"/><path d="M10.6 10.6L14 14"/></svg>';

/** @param {HTMLElement} btn @param {ComposerCtx} c */
async function openModelPicker(btn, c) {
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  const target = c.name, pop = c.pop;
  if (!target || !pop) { toast("No session open"); return; }
  const rid = `mp${Date.now()}`, at = hostBase(hostOf(target));
  claimMenu(btn, c, pop, { rid });
  pop.classList.add("mmpicker");
  const cached = getCachedProviders(at);
  pop.hidden = false;
  const providers = cached ? cached.providers : await loadProviders(at, pop);
  if (S.menuReq?.rid !== rid) return;
  if (!providers?.length) { pop.classList.remove("mmpicker"); openMenu(btn); return; }
  const pk = newPicker({ rid, c, btn, at, target, providers });
  showPicker(pk, pop);
  if (cached && Date.now() - cached.at >= MODELS_CLIENT_TTL) void refreshStalePicker(pk);
}
/** @param {string} at @param {HTMLElement} pop */
function loadProviders(at, pop) {
  pop.replaceChildren(h("div", { class: "mmnote" }, "Loading models…"));
  placeMenu();
  return fetchProviders(at);
}
/** @param {{ rid: string; c: ComposerCtx; btn: HTMLElement; at: string; target: string; providers: Provider[] }} from @returns {Picker} */
function newPicker({ rid, c, btn, at, target, providers }) {
  /** @type {Picker} */
  const pk = { rid, c, btn, at, curType: S.sessions.find((x) => x.name === target)?.type || "",
    curModel: (keyRaw(c.msgbar, "/model") || c.bar?.dataset.model || "").toLowerCase(),
    curEffort: keyRaw(c.msgbar, "/effort").toLowerCase(), providers, ordered: [], favs: loadFavModels(), tab: "all",
    query: "", focus: -1, expanded: new Set(), rows: [], hidden: 0,
    rail: h("div", { class: "mprail", role: "tablist", "aria-label": "Providers" }), list: h("div", { class: "mplist" }),
    foot: h("div", { class: "mpfoot", hidden: "" }) };
  setPickerProviders(pk, providers);
  return pk;
}
/** @param {Picker} pk @param {HTMLElement} pop */
function showPicker(pk, pop) {
  const search = h("input", { class: "mpsearch", type: "search", placeholder: "Search models…", autocomplete: "off" });
  search.oninput = () => { pk.query = search.value; pk.focus = pk.query.trim() ? 0 : -1; renderPicker(pk); };
  search.onkeydown = (e) => pickerKey(pk, e);
  const refresh = h("button", { type: "button", class: "mprefresh", title: "Refresh models", "aria-label": "Refresh models",
    onclick: () => void refreshPicker(pk, refresh) }, "↻");
  pop.replaceChildren(h("div", { class: "mphead" }, svgEl(SEARCH_SVG), search, refresh),
    h("div", { class: "mpbody" }, pk.rail, h("div", { class: "mpright" }, pk.list, pk.foot)));
  renderPicker(pk);
  search.focus();
}
/** @param {Picker} pk @param {Provider[]} list */
function setPickerProviders(pk, list) {
  pk.ordered = [...list].sort((a, b) => Number(b.id === pk.curType) - Number(a.id === pk.curType));
  for (const p of pk.ordered) if (p.id === pk.curType || groupProviderModels(p.models).length <= 12) pk.expanded.add(`p:${p.id}`);
}
/** @param {Picker} pk @param {HTMLButtonElement} btn */
async function refreshPicker(pk, btn) {
  btn.disabled = true;
  const fresh = await fetchProviders(pk.at, { fresh: true });
  btn.disabled = false;
  if (S.menuReq?.rid !== pk.rid || !fresh?.length) return;
  setPickerProviders(pk, fresh);
  renderPicker(pk);
}
/** @param {Picker} pk */
async function refreshStalePicker(pk) {
  const fresh = await fetchProviders(pk.at);
  if (S.menuReq?.rid !== pk.rid || !fresh?.length || JSON.stringify(fresh) === JSON.stringify(pk.providers)) return;
  pk.providers = fresh;
  setPickerProviders(pk, fresh);
  renderPicker(pk);
}
/** @param {Picker} pk @param {KeyboardEvent} e */
function pickerKey(pk, e) {
  const n = pk.rows.length;
  if (e.key === "ArrowDown" && n) { e.preventDefault(); pk.focus = (pk.focus + 1) % n; syncPickerFocus(pk); return; }
  if (e.key === "ArrowUp" && n) { e.preventDefault(); pk.focus = pk.focus <= 0 ? n - 1 : pk.focus - 1; syncPickerFocus(pk); return; }
  const row = pk.rows[pk.focus];
  if (e.key === "Enter" && pk.focus >= 0 && row) { e.preventDefault(); row.pick(); }
}
/** @param {Picker} pk */
function syncPickerFocus(pk) {
  pk.rows.forEach((r, i) => r.el.classList.toggle("kbd", i === pk.focus));
  if (pk.focus >= 0) pk.rows[pk.focus]?.el.scrollIntoView({ block: "nearest" });
}
/** @param {Picker} pk */
function renderPicker(pk) {
  pk.rows = [];
  pk.hidden = 0;
  renderRail(pk);
  const nodes = pickerNodes(pk, pk.query.trim().toLowerCase());
  pk.list.replaceChildren(...(nodes.length ? nodes : [h("div", { class: "mmnote" }, "No matching models")]));
  if (pk.focus >= pk.rows.length) pk.focus = pk.rows.length - 1;
  syncPickerFocus(pk);
  pk.foot.hidden = pk.hidden <= 0;
  if (pk.hidden > 0) pk.foot.textContent = `${pk.hidden} more — search to find`;
  placeMenu();
}
/** @param {Picker} pk */
function renderRail(pk) {
  /** @param {string} id @param {string} cls @param {string} title @param {string} label */
  const tab = (id, cls, title, label) => h("button", { type: "button", class: `mprailbtn${cls}`, title, "aria-label": label,
    onclick: () => { pk.tab = id; pk.focus = -1; renderPicker(pk); } }, providerSvg(id));
  pk.rail.replaceChildren(tab("all", pk.tab === "all" ? " on" : "", "All providers", "All providers"), ...pk.ordered.map((p) => {
    const cur = p.id === pk.curType;
    return tab(p.id, `${pk.tab === p.id ? " on" : ""}${cur ? " cur" : ""}`, `${p.name}${cur ? " (current)" : ""}`, p.name);
  }));
}
/** @param {Picker} pk @param {string} q @returns {HTMLElement[]} */
function pickerNodes(pk, q) {
  if (q) return searchNodes(pk, q);
  if (pk.tab === "all") return [...favoriteNodes(pk), ...pk.ordered.flatMap((p) => providerGroup(pk, p))];
  const p = pk.ordered.find((x) => x.id === pk.tab);
  return p ? providerNodes(pk, p) : [];
}
/** @param {string} title @param {...(Node | string)} extra */
const staticHead = (title, ...extra) => h("div", { class: "mpgroup static" }, h("span", { class: "mpgtitle" }, title), ...extra);
/** @param {{ title: string; count: number; isOpen: boolean; extra?: Node | string; toggle: () => void }} g */
function groupHead({ title, count, isOpen, extra = "", toggle }) {
  return h("button", { type: "button", class: `mpgroup${isOpen ? " open" : ""}`, "aria-expanded": String(isOpen), onclick: toggle },
    h("span", { class: "mpgtitle" }, title), extra,
    h("span", { class: "mpgmeta" }, h("span", { class: "mpgcount" }, String(count)), h("span", { class: "mpgchev", "aria-hidden": "true" })));
}
const MAX_SEARCH = 60;
/** @param {Provider} p @param {ModelGroup} e */
const searchText = (p, e) => `${p.name} ${p.id} ${e.baseName} ${e.model} ${(e.variants || []).map((v) => v.model).join(" ")}`.toLowerCase();
/** @param {Picker} pk @param {string} q */
function searchNodes(pk, q) {
  const nodes = [];
  let shown = 0;
  for (const p of pk.ordered.filter((x) => pk.tab === "all" || pk.tab === x.id)) {
    const matched = groupProviderModels(p.models).filter((e) => searchText(p, e).includes(q));
    if (!matched.length) continue;
    nodes.push(staticHead(p.name, h("span", { class: "mpgcount" }, String(matched.length))));
    const fit = matched.slice(0, Math.max(0, MAX_SEARCH - shown));
    pk.hidden += matched.length - fit.length;
    shown += fit.length;
    nodes.push(...fit.map((e) => makeRow(pk, p, e)));
  }
  return nodes;
}
/** @param {Picker} pk */
function favoriteNodes(pk) {
  const favs = pk.ordered.flatMap((p) => groupProviderModels(p.models).filter((e) => pk.favs.has(favKey(pk, p, e))).map((e) => ({ p, e })));
  if (!favs.length) return [];
  return [staticHead("Favorites"), ...favs.map(({ p, e }) => makeRow(pk, p, e, true))];
}
/** @param {Picker} pk @param {Provider} p */
const currentBadge = (pk, p) => (p.id === pk.curType ? h("span", { class: "mmbadge" }, "current") : "");
/** @param {Picker} pk @param {Provider} p */
function providerGroup(pk, p) {
  const grouped = groupProviderModels(p.models), key = `p:${p.id}`, isOpen = pk.expanded.has(key);
  const head = groupHead({ title: p.name, count: grouped.length, isOpen, extra: currentBadge(pk, p),
    toggle: () => { toggleSet(pk.expanded, key); renderPicker(pk); } });
  if (!isOpen) { pk.hidden += grouped.length; return [head]; }
  const cap = grouped.length > 20 ? 12 : grouped.length;
  const nodes = [head, ...grouped.slice(0, cap).map((e) => makeRow(pk, p, e))];
  if (grouped.length <= cap) return nodes;
  pk.hidden += grouped.length - cap;
  nodes.push(h("button", { type: "button", class: "mpmore", onclick: () => { pk.tab = p.id; renderPicker(pk); } },
    `Browse all ${grouped.length} ${p.name} models ›`));
  return nodes;
}
/** @param {Picker} pk @param {Provider} p */
function providerNodes(pk, p) {
  const grouped = groupProviderModels(p.models);
  if (grouped.length > 20) return vendorNodes(pk, p, grouped);
  return [staticHead(p.name, currentBadge(pk, p)), ...grouped.map((e) => makeRow(pk, p, e))];
}
// A long single-provider list (OpenCode) splits by vendor; the two biggest start open until the user shuts them ("!").
/** @param {Picker} pk @param {Provider} p @param {ModelGroup[]} grouped */
function vendorNodes(pk, p, grouped) {
  /** @type {Map<string, ModelGroup[]>} */
  const byVendor = new Map();
  for (const e of grouped) {
    const list = byVendor.get(vendorOf(e));
    if (list) list.push(e); else byVendor.set(vendorOf(e), [e]);
  }
  return [...byVendor.entries()].sort((a, b) => b[1].length - a[1].length).flatMap(([name, items], idx) => {
    const key = `v:${p.id}:${name}`;
    if (idx < 2 && !pk.expanded.has(`!${key}`)) pk.expanded.add(key);
    const isOpen = pk.expanded.has(key);
    const head = groupHead({ title: name, count: items.length, isOpen, toggle: () => {
      const [on, off] = isOpen ? [`!${key}`, key] : [key, `!${key}`];
      pk.expanded.add(on);
      pk.expanded.delete(off);
      renderPicker(pk);
    } });
    if (!isOpen) { pk.hidden += items.length; return [head]; }
    return [head, ...items.map((e) => makeRow(pk, p, e))];
  });
}
/** @param {string | undefined} s */
const normModel = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
/** @param {Picker} pk @param {Provider} prov @param {ModelGroup} entry */
function isCurrentEntry(pk, prov, entry) {
  if (prov.id !== pk.curType || !pk.curModel) return false;
  const target = normModel(pk.curModel);
  if (normModel(entry.baseName) === target) return true;
  if (!entry.variants) return normModel(entry.model) === target;
  return entry.variants.some((v) => normModel(v.model).startsWith(target));
}
/** @param {Picker} pk @param {ModelGroup} entry */
function defaultVariant(pk, entry) {
  const vs = entry.variants;
  if (!vs) return entry.model;
  const byCur = pk.curEffort ? vs.find((v) => v.effort === pk.curEffort) : undefined;
  return (byCur || vs.find((v) => v.effort === "medium") || vs.find((v) => v.effort === "high") || vs[0]).model;
}
/** @param {Picker} pk @param {Provider} prov @param {ModelGroup} entry */
const favKey = (pk, prov, entry) => `${prov.id}:${defaultVariant(pk, entry) || entry.baseName}`;
/** @param {Picker} pk @param {Provider} prov @param {ModelGroup} entry @param {boolean} [showProvTag] */
function makeRow(pk, prov, entry, showProvTag = false) {
  const pickId = defaultVariant(pk, entry), key = favKey(pk, prov, entry), isFav = pk.favs.has(key);
  const active = isCurrentEntry(pk, prov, entry), favLabel = isFav ? "Remove favorite" : "Pin to favorites";
  const pick = () => pickModel(pk, prov, pickId);
  const row = h("div", { class: `mprow${active ? " active" : ""}`, "data-pick": "1" },
    h("button", { type: "button", class: "mprowmain", onclick: pick },
      providerSvg(prov.id),
      h("span", { class: "mpname" }, cleanModelTitle(entry.baseName)),
      showProvTag ? h("span", { class: "mpprovtag" }, prov.name) : "",
      active ? h("span", { class: "mpcheck", "aria-label": "Current model" }, "✓") : ""),
    entry.variants ? effortButtons(pk, prov, entry, active) : "",
    h("button", { type: "button", class: `mpstar${isFav ? " on" : ""}`, title: favLabel, "aria-label": favLabel,
      onclick: (/** @type {Event} */ e) => { e.stopPropagation(); toggleSet(pk.favs, key); saveFavModels(pk.favs); renderPicker(pk); },
    }, isFav ? "★" : "☆"));
  pk.rows.push({ el: row, pick });
  return row;
}
/** @param {Picker} pk @param {Provider} prov @param {ModelGroup} entry @param {boolean} active */
function effortButtons(pk, prov, { baseName, variants }, active) {
  return h("span", { class: "mpefforts" }, ...(variants || []).map((v) => {
    const on = active && (pk.curEffort === v.effort || pk.curModel === v.model.toLowerCase());
    return h("button", { type: "button", class: `mpeff${on ? " on" : ""}`, title: `${baseName} (${v.effort})`,
      onclick: (/** @type {Event} */ e) => { e.stopPropagation(); pickModel(pk, prov, v.model); },
    }, EFFORT_SHORT[v.effort] || v.effort[0].toUpperCase());
  }));
}
/** @param {Picker} pk @param {Provider} prov @param {string} modelId */
function pickModel(pk, prov, modelId) {
  closeMenu();
  const c = paneCtx(pk.c.key), target = c.name;
  if (target && isDraft(target)) { pickDraftModel(target, prov, modelId, pk.curType); return; }
  if (prov.id !== pk.curType) { if (target) void swapAgent(c, target, prov, modelId); return; }
  if (modelId) sendOrToast(c, `/model ${modelId}`);
  else openMenu(pk.btn);
}
/** @param {Provider} prov */
const agentLabel = (prov) => AGENT_NAME[prov.id] || prov.name;
/** @param {Session | null} d @param {Provider} prov */
function draftLabel(d, prov) {
  const base = agentLabel(prov);
  if (!d?.computer) return base;
  return prov.id === "claude" ? "Computer" : `Computer (${base})`;
}
/** @param {string} target @param {Provider} prov @param {string} modelId @param {string} curType */
function pickDraftModel(target, prov, modelId, curType) {
  const label = draftLabel(getDraft(target), prov);
  patchSession(target, { type: prov.id, model: modelId || "", label, ...(prov.id !== curType ? { effort: "" } : {}) });
  renderDraftStatus(target);
}
/** @param {ComposerCtx} c @param {string} target @param {Provider} prov @param {string} modelId */
async function swapAgent(c, target, prov, modelId) {
  const prevStatus = c.view?.lastStatus, label = agentLabel(prov);
  patchSession(target, { type: prov.id, label, state: "your_turn" });
  if (c.view?.name === target) setOptimisticWorking(c.view, false);
  showPaneStatus(c.pane, target, { t: "status", parts: [modelId || label] });
  const host = hostOf(target);
  try {
    /** @type {{ row?: Session }} */
    const res = await apiAs("POST", `${hostBase(host)}/api/sessions/${encodeURIComponent(realName(target))}/swap`, { agent: prov.id, model: modelId });
    clearSessionPatch(target);
    if (res.row) upsertSession(res.row, host);
  } catch (err) {
    clearSessionPatch(target);
    if (prevStatus) showPaneStatus(c.pane, target, prevStatus);
    toast(errText(err) || "Could not switch agent");
    void poll();
  }
}
/** @param {ChatPane} pane @param {string} target @param {EventOf<"status">} ev */
function showPaneStatus(pane, target, ev) {
  if (pane.view?.name !== target) return;
  pane.view.lastStatus = ev;
  pane.renderStatus(ev);
}

// ---- popovers under the message box: context ring, attach, split chat's ⋯ ----
/** @param {HTMLElement} btn @param {ComposerCtx} c @param {HTMLElement} pop @param {{ rid: string } & Partial<MenuReq>} fields */
function claimMenu(btn, c, pop, fields) {
  /** @type {MenuReq} */
  const req = { btn, pop, view: c.view, target: c.name, isChat2: c.key === "chat2", ...fields };
  S.menuReq = req;
  S.menuSession = c.name;
  btn.setAttribute("aria-expanded", "true");
  return req;
}
/** @param {number} pct */
function fillClass(pct) {
  if (pct >= 90) return " danger";
  return pct >= 70 ? " warn" : "";
}
/** @param {StatusInfo} info */
function contextRows(info) {
  const pct = parseContextPct(info.context);
  if (!info.context.length && pct == null) return [];
  const label = info.context.map((x) => x.replace(/^(?:ctx|context)\s*/i, "")).join(" · ") || `${String(pct)}% used`;
  const head = h("div", { class: "sthead" }, h("span", { class: "stlabel" }, "Context"), h("span", { class: "stval" }, label));
  if (pct == null) return [head];
  return [head, h("div", { class: "sttrack" },
    h("div", { class: `stfill${fillClass(pct)}`, style: `width: ${Math.min(100, Math.max(2, pct))}%` }))];
}
/** @param {StatusInfo} info @param {string} effortRaw */
function statusRows(info, effortRaw) {
  const rows = contextRows(info);
  const extra = [...info.limits, ...info.cost];
  if (extra.length) rows.push(h("div", { class: "stmeta" }, ...extra.map((t) => h("span", { class: "stchip" }, t))));
  const rest = [info.folder, info.host, ...info.other.filter((v) => v.toLowerCase() !== effortRaw)].filter(Boolean);
  if (rest.length) rows.push(h("div", { class: "stsub" }, rest.join(" · ")));
  return rows;
}
/** @param {HTMLElement} btn @param {ComposerCtx} c */
function openStatusPopover(btn, c) {
  if (S.menuReq?.btn === btn) { closeMenu(); return; }
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  const info = statusInfo(c.view), pop = c.pop;
  if (!info || !pop) return;
  claimMenu(btn, c, pop, { rid: `st${Date.now()}` });
  pop.classList.add("mmstatus");
  const compact = h("button", { type: "button", class: "stbtn", onclick: () => { closeMenu(); sendOrToast(c, "/compact"); } }, "Compact");
  pop.replaceChildren(...statusRows(info, keyRaw(c.msgbar, "/effort").toLowerCase()), h("div", { class: "stacts" }, compact));
  pop.hidden = false;
  placeMenu();
}

/** @typedef {{ c: ComposerCtx; target: string; rid: string; pop: HTMLElement; open: boolean; loading: boolean; query: string;
 *   wrap: HTMLElement; search: HTMLInputElement; list: HTMLElement; badge: HTMLElement }} ShelfPick */
/** @param {HTMLElement} btn @param {ComposerCtx} c */
function openAttachPicker(btn, c) {
  if (S.menuReq?.btn === btn) { closeMenu(); return; }
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  const target = c.name, pop = c.pop;
  if (!target || !pop) return;
  const rid = `ap${Date.now()}`;
  claimMenu(btn, c, pop, { rid });
  /** @type {ShelfPick} */
  const sp = { c, target, rid, pop, open: false, loading: false, query: "", wrap: h("div", { class: "mmlist", hidden: "" }),
    search: h("input", { class: "mmsearch", type: "search", placeholder: "Filter shelf items…", autocomplete: "off" }),
    list: h("div", { class: "mmlist" }), badge: h("span", { class: "mmbadge" }, "▸") };
  sp.search.oninput = () => { sp.query = sp.search.value; renderShelfPick(sp); };
  const upload = h("button", { type: "button", class: "mmitem mmaction", onclick: () => { closeMenu(); c.upfile?.click(); } },
    h("span", { class: "mmitemname" }, "Upload files from device…"));
  const shelf = h("button", { type: "button", class: "mmitem", onclick: () => void toggleShelfPick(sp) },
    h("span", { class: "mmitemname" }, "Attach from Shelf"), sp.badge);
  pop.replaceChildren(upload, shelf, sp.wrap);
  pop.hidden = false;
  placeMenu();
}
/** @param {ShelfPick} sp */
async function toggleShelfPick(sp) {
  sp.open = !sp.open;
  sp.badge.textContent = sp.open ? "▾" : "▸";
  sp.wrap.hidden = !sp.open;
  if (!sp.open) { sp.pop.classList.remove("mmwide"); placeMenu(); return; }
  sp.pop.classList.add("mmwide");
  if (!shelfLive.length && !sp.loading) {
    sp.loading = true;
    sp.wrap.replaceChildren(h("div", { class: "mmnote" }, "Loading Shelf…"));
    placeMenu();
    await loadShelf();
    sp.loading = false;
    if (S.menuReq?.rid !== sp.rid) return;
  }
  renderShelfPick(sp);
}
/** @type {Partial<Record<ShelfKind, string>>} */
const KIND_ICON = { doc: "📄", link: "🔗" };
/** @param {ShelfItem} it */
const shelfTitle = (it) => it.title || it.file?.name || (it.text || "").split("\n")[0].slice(0, 60) || "untitled";
/** @param {ShelfPick} sp */
function renderShelfPick(sp) {
  const items = shelfLive.filter((x) => !x.deleted && x.kind !== "folder");
  const q = sp.query.trim().toLowerCase();
  const matched = q ? items.filter((it) => `${it.title || ""} ${it.file?.name || ""} ${it.url || ""}`.toLowerCase().includes(q)) : items;
  const cur = attachItemsOf(sp.target);
  sp.list.replaceChildren(...(matched.length ? matched.slice(0, 40).map((it) => {
    const added = cur.some((a) => a.id === it.id), title = shelfTitle(it);
    return h("button", { type: "button", class: `mmitem${added ? " added" : ""}`,
      onclick: () => { attachFromShelf(it.id, sp.target); renderShelfPick(sp); toast(`Attached: ${title}`); },
    }, h("span", { class: "mmitemname" }, `${KIND_ICON[it.kind] || "💬"} ${title}`), added ? h("span", { class: "mmbadge" }, "added") : "");
  }) : [h("div", { class: "mmnote" }, items.length ? "No matching shelf items" : "Shelf is empty")]));
  sp.wrap.replaceChildren(...(items.length > 4 ? [sp.search] : []), sp.list);
  placeMenu();
  if (items.length > 4 && document.activeElement !== sp.search) sp.search.focus();
}
/** @param {Session | undefined} s */
const canMoveHost = (s) => Boolean(s?.chat && AGENT_TYPES.includes(s.type) && s.type !== "agy");
/** @param {HTMLElement} btn */
function openChat2Harness(btn) {
  if (S.menuReq?.btn === btn) { closeMenu(); return; }
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  const c = paneCtx("chat2"), target = c.name, pop = c.pop;
  if (!target || !pop) return;
  claimMenu(btn, c, pop, { rid: `h2${Date.now()}` });
  const cur = S.sessions.find((x) => x.name === target);
  /** @param {string} label @param {() => void} fn */
  const item = (label, fn) => h("button", { type: "button", onclick: () => { closeMenu(); fn(); } }, label);
  pop.replaceChildren(
    item("Compact", () => sendOrToast(c, "/compact")),
    item("Resume", () => openMenu(resumeAnchor(btn), c)),
    item("New", () => sendOrToast(c, "/new")),
    ...(cur?.type === "opencode" ? [item("Sampling", () => void openSamplingFor(target))] : []),
    item("Project", () => openProjectFor(target)),
    item("Restart", () => void restartSession(target)),
    item("Copy text", () => void copySessionText(target)),
    ...(canMoveHost(cur) ? [item("Move host", () => void openMoveHostFor(target))] : []),
  );
  pop.hidden = false;
  placeMenu();
}
// Resume's list opens under the ⋯ button, as if it came from a Resume key there.
/** @param {HTMLElement} btn */
function resumeAnchor(btn) {
  const b = h("button", { type: "button" });
  b.dataset.cmd = "/resume";
  b.getBoundingClientRect = () => btn.getBoundingClientRect();
  return b;
}
for (const key of COMPOSER_KEYS) {
  const ring = $(PANES[key].ring), up = $(PANES[key].upbtn);
  ring?.addEventListener("click", () => openStatusPopover(ring, paneCtx(key)));
  up?.addEventListener("click", () => openAttachPicker(up, paneCtx(key)));
}
const chat2Harness = $("#chat2harnessbtn");
chat2Harness?.addEventListener("click", () => openChat2Harness(chat2Harness));

// ---- option menus the agent answers (/model, /effort, /mode, /resume...), cached per host, agent and key ----
/** @typedef {{ title: string; options: string[]; at: number }} MenuEntry */
/** @type {Map<string, MenuEntry>} */
const menuCache = new Map();
/** @type {Map<string, { value: string; cacheKey?: string; view: ChatView | null; at: number }>} */
const pendingMenuPicks = new Map();
const MENU_CACHE_KEY = "deck-menu-cache";
/** @returns {Record<string, Partial<MenuEntry> | undefined>} */
const readStoredMenus = () => readJson(MENU_CACHE_KEY, {});
/** @param {string} cmd @param {string | null} target */
function menuCacheKey(cmd, target) {
  if (cmd === "/resume") return `resume|${target || ""}`;
  const cur = S.sessions.find((x) => x.name === target);
  return `${hostOf(target || "") || "local"}|${cur?.type || ""}|${cmd}`;
}
/** @param {string} key */
function getCachedMenu(key) {
  const hit = menuCache.get(key);
  if (hit) return hit;
  const stored = readStoredMenus()[key];
  if (!Array.isArray(stored?.options) || !stored.options.length) return null;
  const entry = { title: stored.title || "", options: stored.options, at: Number(stored.at) || 0 };
  menuCache.set(key, entry);
  return entry;
}
/** @param {Record<string, { at?: number } | undefined>} all @param {number} max */
function dropOldest(all, max) {
  const keys = Object.keys(all);
  if (keys.length <= max) return;
  keys.sort((a, b) => (all[a]?.at || 0) - (all[b]?.at || 0));
  for (const old of keys.slice(0, keys.length - max)) delete all[old];
}
/** @param {string} key @param {string} title @param {string[]} options */
function saveCachedMenu(key, title, options) {
  const entry = { title: title || "", options: [...options], at: Date.now() };
  menuCache.set(key, entry);
  const all = readStoredMenus();
  all[key] = entry;
  dropOldest(all, 48); // keeps localStorage small across many sessions
  writeJson(MENU_CACHE_KEY, all);
}
/** @param {string} key @param {EventOf<"menu">} ev @param {string[]} options */
function cacheMenu(key, ev, options) { if (options.length) saveCachedMenu(key, ev.title || "", options); }
/** @param {MenuReq} req @param {string} o */
function pickMenuOption(req, o) {
  const v = req.view || S.chatView;
  if (!req.liveId) pendingMenuPicks.set(req.rid, { value: o, cacheKey: req.cacheKey, view: v, at: Date.now() });
  else if (!queueChatPayload(v, { t: "answer", id: req.liveId, value: o })) { toast("Chat not connected yet"); return; }
  closeMenu();
}
/** @param {HTMLElement} pop @param {MenuReq} req @param {string} title @param {string[]} options */
function renderMenuOptions(pop, req, title, options) {
  const sig = `${title || ""}\0${options.join("\0")}`;
  if (pop.dataset.sig === sig && pop.querySelector("button")) return;
  pop.dataset.sig = sig;
  pop.replaceChildren(
    ...(title ? [h("div", { class: "mmtitle" }, title)] : []),
    ...options.map((o) => h("button", { type: "button", onclick: () => pickMenuOption(req, o) }, o.trim())),
  );
  placeMenu();
}
/** @param {HTMLElement} btn @param {ComposerCtx} [c] */
function openMenu(btn, c = ctxFromBtn(btn)) {
  const cmd = btn.dataset.cmd || "";
  showHarness(false);
  closeSlash();
  closeMenu();
  const pop = c.pop;
  if (!pop) return;
  const draft = Boolean(c.name && isDraft(c.name));
  if (draft && cmd === "/model") { void openModelPicker(btn, c); return; }
  if (draft && (cmd === "/effort" || cmd === "/thinking")) { openDraftEffort(btn, c, pop); return; }
  openAgentMenu(btn, c, pop, cmd);
}
// A draft has no agent yet, so its effort levels come from the agent spec.
/** @param {HTMLElement} btn @param {ComposerCtx} c @param {HTMLElement} pop */
function openDraftEffort(btn, c, pop) {
  const target = c.name || "";
  claimMenu(btn, c, pop, { rid: `dm${Date.now()}`, cacheKey: "", liveId: null, answered: true });
  pop.dataset.sig = "";
  const levels = AGENTS.find((a) => a.id === getDraft(target)?.type)?.effort || [];
  const pick = (/** @type {string} */ lvl) => { patchSession(target, { effort: lvl }); renderDraftStatus(target); closeMenu(); };
  pop.replaceChildren(...(levels.length
    ? [h("div", { class: "mmtitle" }, "Effort"), ...levels.map((lvl) => h("button", { type: "button", onclick: () => pick(lvl) }, lvl))]
    : [h("div", { class: "mmnote" }, "No effort options for this agent")]));
  pop.hidden = false;
  placeMenu();
}
/** @param {HTMLElement} btn @param {ComposerCtx} c @param {HTMLElement} pop @param {string} cmd */
function openAgentMenu(btn, c, pop, cmd) {
  const rid = `m${Date.now()}`, target = c.name, v = c.view;
  /** @type {OutMsg} */
  const payload = { t: "menu", text: cmd, rid };
  if (!queueChatPayload(v, payload)) { toast("Chat not connected yet"); return; }
  const cacheKey = menuCacheKey(cmd, target);
  const req = claimMenu(btn, c, pop, { rid, cacheKey, liveId: null, answered: false });
  pop.dataset.sig = "";
  const cached = getCachedMenu(cacheKey);
  pop.hidden = false;
  if (cached) renderMenuOptions(pop, req, cached.title, cached.options);
  else { pop.replaceChildren(h("div", { class: "mmnote" }, "…")); placeMenu(); }
  if (target && v && isDraft(target)) {
    void materializeDraft(target, { text: "" }).then((real) => {
      if (real) return;
      unqueue(v, payload);
      if (S.menuReq?.rid === rid) closeMenu();
    });
  }
  setTimeout(() => menuTimedOut(rid, pop), 30000);
}
/** @param {string} rid @param {HTMLElement} pop */
function menuTimedOut(rid, pop) {
  pendingMenuPicks.delete(rid);
  if (S.menuReq?.rid !== rid || S.menuReq.answered || pop.querySelector("button")) return;
  pop.replaceChildren(h("div", { class: "mmnote" }, "No answer: Harness → Restart gives this chat the menus"));
  placeMenu();
}
/** @param {string[]} options @param {string} want */
const matchOption = (options, want) => options.find((o) => o === want) || options.find((o) => o.trim() === want.trim());
// A pick made from the cached list before the agent's menu came: answer it now with the matching option.
/** @param {EventOf<"menu">} ev @param {string[]} options */
function answerPendingPick(ev, options) {
  const pending = pendingMenuPicks.get(ev.rid);
  if (!pending) return;
  pendingMenuPicks.delete(ev.rid);
  if (pending.cacheKey) cacheMenu(pending.cacheKey, ev, options);
  const sock = pending.view?.socket || S.ws, exact = matchOption(options, pending.value);
  if (!ev.id || !exact || sock?.readyState !== 1) return;
  /** @type {OutMsg} */
  const answer = { t: "answer", id: ev.id, value: exact };
  sock.send(JSON.stringify(answer));
}
/** @param {EventOf<"menu">} ev */
function fillMenu(ev) {
  const options = ev.options || [];
  answerPendingPick(ev, options);
  const req = S.menuReq;
  if (req?.rid !== ev.rid) return;
  req.answered = true;
  req.liveId = ev.id || null;
  if (options.length) {
    if (req.cacheKey) cacheMenu(req.cacheKey, ev, options);
    renderMenuOptions(req.pop, req, ev.title || "", options);
    return;
  }
  req.pop.dataset.sig = "";
  req.pop.replaceChildren(h("div", { class: "mmnote" }, ev.message || "Nothing to choose from"));
  placeMenu();
}
// Keys on the right of a wide key row open their menu leftwards; either way the menu stays inside the composer.
function placeMenu() {
  const req = S.menuReq, pop = req?.pop, box = pop?.parentElement;
  if (!req || !pop || !box) return;
  const b = req.btn.getBoundingClientRect(), o = box.getBoundingClientRect();
  if (req.btn.closest(".mbr") && wide.matches) alignMenuRight(pop, (o.right - b.right) / uiZoom(), o);
  else alignMenuLeft(pop, (b.left - o.left) / uiZoom(), o);
}
/** @param {HTMLElement} pop @param {number} l @param {DOMRect} o */
function alignMenuLeft(pop, l, o) {
  pop.style.left = `${Math.max(0, l)}px`;
  pop.style.right = "auto";
  const over = (pop.getBoundingClientRect().right - o.right) / uiZoom();
  if (over > 0) pop.style.left = `${Math.max(0, l - over)}px`;
}
/** @param {HTMLElement} pop @param {number} r @param {DOMRect} o */
function alignMenuRight(pop, r, o) {
  pop.style.left = "auto";
  pop.style.right = `${Math.max(0, r)}px`;
  const overL = (o.left - pop.getBoundingClientRect().left) / uiZoom();
  if (overL > 0) pop.style.right = `${Math.max(0, r - overL)}px`;
}
function closeMenu() {
  for (const pop of [S.menuReq?.pop, $("#msgmenu"), $("#chat2msgmenu")]) {
    if (!pop) continue;
    pop.hidden = true;
    pop.classList.remove("mmwide", "mmpicker", "mmstatus");
  }
  S.menuReq?.btn.setAttribute("aria-expanded", "false");
  S.menuReq = null;
}

// ---- Harness (main Chat's ⋯) and its dialogs ----
/** @param {boolean} on */
function showHarness(on) {
  if (on) { closeMenu(); closeSlash(); }
  const curType = S.sessions.find((x) => x.name === S.attached)?.type || "";
  const isOrch = curType === "agy" && Boolean(S.chatView?.orchestrator);
  syncToolbarVisibility(document.querySelectorAll("#harness .chatonly"), Boolean(S.chatView), curType, isOrch);
  const sampling = $("#sampling");
  if (sampling) sampling.hidden = curType !== "opencode";
  harnessEl.hidden = !on;
  $("#harnessbtn")?.setAttribute("aria-expanded", String(on));
}
const harnessBtn = $("#harnessbtn");
if (harnessBtn) harnessBtn.onclick = () => showHarness(harnessEl.hidden);

const sampDlg = /** @type {HTMLDialogElement} */ ($("#sampdlg"));
const sampForm = /** @type {HTMLFormElement} */ ($("#sampform"));
const sampErr = /** @type {HTMLElement} */ ($("#samperr"));
/** @param {string} name */
const sampField = (name) => /** @type {HTMLInputElement} */ (sampForm.querySelector(`[name="${name}"]`));
/** @param {string | null} target */
async function openSamplingFor(target) {
  showHarness(false);
  if (!target) return;
  const at = hostBase(hostOf(target));
  sampErr.textContent = "";
  const hostEl = $("#samphost");
  if (hostEl) hostEl.textContent = hostOf(target);
  try {
    /** @type {{ sampling?: Record<string, Record<string, unknown> | undefined> }} */
    const res = await apiAs("GET", `${at}/api/settings`);
    const sampling = res.sampling || {};
    for (const a of ["plan", "build"]) for (const k of ["temperature", "top_p", "top_k"]) sampField(`${a}-${k}`).value = String(sampling[a]?.[k] ?? "");
  } catch (err) { toast(errText(err)); return; }
  sampDlg.dataset.at = at;
  sampDlg.showModal();
}
/** @param {HTMLInputElement} input */
async function saveSampling(input) {
  const [agent, k] = input.name.split("-");
  sampErr.textContent = "";
  try {
    await api("PUT", `${sampDlg.dataset.at || ""}/api/settings`, { sampling: { [agent]: { [k]: input.value.trim() } } });
  } catch (err) { sampErr.textContent = errText(err); }
}
const samplingBtn = $("#sampling");
if (samplingBtn) samplingBtn.onclick = () => void openSamplingFor(S.attached);
sampForm.addEventListener("change", (e) => void saveSampling(/** @type {HTMLInputElement} */ (e.target)));
sampForm.onsubmit = (e) => { e.preventDefault(); /** @type {HTMLElement | null} */ (document.activeElement)?.blur(); };
$("#sampclose")?.addEventListener("click", () => sampDlg.close());

const projDlg = /** @type {HTMLDialogElement} */ ($("#projdlg"));
const projForm = /** @type {HTMLFormElement} */ ($("#projform"));
const projErr = /** @type {HTMLElement} */ ($("#projerr"));
const projInput = /** @type {HTMLInputElement} */ (projForm.querySelector('[name="project"]'));
/** @param {string | null} target */
function openProjectFor(target) {
  showHarness(false);
  if (!target) return;
  const known = new Set([...S.sessions.map((s) => s.project), ...shelfLive.filter((x) => x.main).map((x) => x.project)]
    .flatMap((p) => (p ? [p] : [])));
  $("#projlist")?.replaceChildren(...[...known].sort((a, b) => Number(a > b) - Number(a < b)).map((p) => h("option", { value: p })));
  projInput.value = S.sessions.find((x) => x.name === target)?.project || "";
  projErr.textContent = "";
  projDlg.dataset.name = target;
  projDlg.showModal();
}
/** @param {string} value */
async function saveProject(value) {
  const target = projDlg.dataset.name || "";
  const v = value.trim(), isFolder = /^([~/]|[A-Za-z]:[\\/])/.test(v);
  if (isDraft(target)) {
    patchSession(target, isFolder ? { cwd: v, folder: v } : { project: v });
    projDlg.close();
    return;
  }
  try {
    await api("PUT", `/api/sessions/${encodeURIComponent(target)}/project`, isFolder ? { folder: v } : { project: v });
  } catch (err) { projErr.textContent = errText(err); return; }
  projDlg.close();
  void poll();
}
const projectBtn = $("#projectbtn");
if (projectBtn) projectBtn.onclick = () => openProjectFor(S.attached);
projForm.onsubmit = (e) => { e.preventDefault(); void saveProject(projInput.value); };
$("#projreset")?.addEventListener("click", () => void saveProject(""));
$("#projclose")?.addEventListener("click", () => projDlg.close());

/** @param {string | null} target */
async function restartSession(target) {
  showHarness(false);
  if (!target) { toast("No session open"); return; }
  if (isDraft(target)) { toast("Send a message first to start this chat"); return; }
  try { await api("POST", `/api/sessions/${encodeURIComponent(target)}/restart`); toast("Restarting…"); }
  catch (e) { toast(errText(e)); }
}
const copyDlg = /** @type {HTMLDialogElement} */ ($("#copy"));
const copyBody = /** @type {HTMLTextAreaElement} */ ($("#copybody"));
/** @param {string | null} target */
async function copySessionText(target) {
  showHarness(false);
  if (!target) { toast("No session open"); return; }
  if (isDraft(target)) { toast("Nothing in this chat yet"); return; }
  try {
    /** @type {{ text: string }} */
    const { text } = await apiAs("GET", `/api/sessions/${encodeURIComponent(target)}/text`);
    copyBody.value = text;
    copyDlg.showModal();
    copyBody.scrollTop = copyBody.scrollHeight;
  } catch (e) { toast(errText(e)); }
}
const moveDlg = /** @type {HTMLDialogElement} */ ($("#movehost"));
const moveList = /** @type {HTMLElement} */ ($("#movelist"));
/** @param {string | null} target */
async function openMoveHostFor(target) {
  showHarness(false);
  const s = S.sessions.find((x) => x.name === target);
  if (s?.draft) { toast("Send a first message before moving hosts"); return; }
  if (!s || !canMoveHost(s)) { toast("Move host works in agent chats (except Gemini)"); return; }
  await loadHosts();
  const others = hostList.filter((x) => x.name !== s.host);
  moveDlg.dataset.name = s.name;
  renderList(moveList, others.map((x) => hostRow({ title: x.name, sub: x.aka || null, onclick: () => void moveTo(x.name, s.name) })), "No other hosts.");
  moveDlg.showModal();
}
for (const [id, run] of /** @type {const} */ ([["#restartagent", restartSession], ["#copytext", copySessionText], ["#movesess", openMoveHostFor]])) {
  const btn = $(id);
  if (btn) btn.onclick = () => void run(S.attached);
}
/** @param {string} host @param {string} name */
async function moveTo(host, name) {
  moveList.replaceChildren(h("p", { class: "hint" }, `Moving to ${host}…`));
  try {
    /** @type {{ warning?: string }} */
    const r = await apiAs("POST", `/api/sessions/${encodeURIComponent(name)}/move`, { host });
    moveDlg.close();
    toast(`Moved to ${host}: open it there${r.warning ? `. ${r.warning}` : ""}`);
    await poll(); void loadTabTrash();
  } catch (e) { moveDlg.close(); toast(errText(e)); }
}
$("#moveclose")?.addEventListener("click", () => moveDlg.close());
const copyAllBtn = $("#copyall");
document.addEventListener("selectionchange", () => {
  if (copyDlg.open && copyAllBtn) copyAllBtn.textContent = copyBody.selectionEnd > copyBody.selectionStart ? "Copy selection" : "Copy all";
});
async function copyAll() {
  const b = copyBody;
  const part = b.selectionEnd > b.selectionStart ? b.value.slice(b.selectionStart, b.selectionEnd) : b.value;
  try {
    await copyText(part);
    toast(part === b.value ? "Copied all" : "Copied selection");
  } catch { toast("Can't copy"); }
}
if (copyAllBtn) copyAllBtn.onclick = () => void copyAll();

const MENU_KEEPERS = "#msgmenu, #chat2msgmenu, .msgbar button[data-cmd], #upbtn, #chat2upbtn, #statusring, #chat2statusring, #chat2harnessbtn";
document.addEventListener("pointerdown", (ev) => {
  const t = /** @type {Element} */ (ev.target);
  if (!harnessEl.hidden && !t.closest("#harness, #harnessbtn")) showHarness(false);
  if (S.menuReq && !t.closest(MENU_KEEPERS)) closeMenu();
  for (const key of COMPOSER_KEYS) {
    const { slash, box } = PANES[key];
    if (!$(slash)?.hidden && !t.closest(`${slash}, ${box}`)) closePalette(key);
  }
});
function closeTopLayer() {
  if (COMPOSER_KEYS.some((key) => !$(PANES[key].slash)?.hidden)) { closeAllPalettes(); return; }
  if (S.menuReq) { closeMenu(); return; }
  if (!harnessEl.hidden) { showHarness(false); return; }
  if (document.querySelector("dialog[open]")) return;
  if (hasOpenBtw()) { dismissOpenBtw(); }
}
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeTopLayer(); });

// ---- / slash commands, skills & @ session mentions palette ----
const SLASH_SKILLS_KEY = "deck-slash-skills";
const SLASH_COMMANDS = [
  { name: "btw", desc: "Ask a quick side question without adding to chat history" },
  { name: "model", desc: "Switch model or agent", menu: true },
  { name: "effort", desc: "Set reasoning effort", agents: ["claude", "codex", "agy", "opencode"], menu: true },
  { name: "thinking", desc: "Set thinking level", agents: ["pi"], menu: true },
  { name: "mode", desc: "Switch permission or interaction mode", agents: ["agy", "claude", "codex", "opencode", "acp"], menu: true },
  { name: "compact", desc: "Compact conversation context" },
  { name: "resume", desc: "Resume an earlier conversation", menu: true },
  { name: "new", desc: "Start a fresh conversation in this tab" },
  { name: "clear", desc: "Clear conversation and start fresh", agents: ["claude"] },
  { name: "plan", desc: "Step-by-step planning mode", agents: ["agy", "claude", "opencode"] },
  { name: "goal", desc: "Autonomous long-running goal mode", agents: ["agy", "codex"] },
  { name: "grill-me", desc: "Interactive design interview to align on a plan", agents: ["agy"] },
  { name: "boost", desc: "Deep thinking, multiple perspectives, and rigorous verification", agents: ["agy"] },
  { name: "learn", desc: "Persist a correction or setup behavior for future tasks", agents: ["agy"] },
  { name: "schedule", desc: "Set a one-time timer or recurring cron schedule", agents: ["agy"] },
  { name: "browser", desc: "Web browsing and interactive web app tasks", agents: ["agy"] },
  { name: "teamwork", desc: "Coordinate a team of autonomous agents", agents: ["agy"] },
  { name: "planner", desc: "Choose Orchestrator planner model", agents: ["agy"], menu: true },
  { name: "executor", desc: "Choose Orchestrator executor model", agents: ["agy"], menu: true },
  { name: "orchestrator", desc: "Inspect or toggle Orchestrator mode", agents: ["agy"] },
];
let slashSkills = [], slashLoadedAt = 0, slashInflight = null;
const paletteState = {
  main: { mode: "", items: [], idx: 0, range: null },
  chat2: { mode: "", items: [], idx: 0, range: null },
};
try {
  const cached = JSON.parse(localStorage.getItem(SLASH_SKILLS_KEY) || "null");
  if (Array.isArray(cached)) slashSkills = cached;
} catch { /* defaults */ }
function invalidateSlashSkills() {
  slashLoadedAt = 0;
  try { localStorage.removeItem(SLASH_SKILLS_KEY); } catch { /* private mode */ }
}
function refreshSlashSkills() {
  if (slashInflight || Date.now() - slashLoadedAt < 60e3) return slashInflight;
  slashInflight = api("GET", "/api/skills?all=1").then((res) => {
    if (Array.isArray(res?.skills)) {
      slashSkills = res.skills;
      slashLoadedAt = Date.now();
      try { localStorage.setItem(SLASH_SKILLS_KEY, JSON.stringify(slashSkills)); } catch { /* private mode */ }
      if (!$("#slashmenu")?.hidden || (document.activeElement === $("#msg") && $("#msg")?.value.startsWith("/"))) updatePalette("main");
      if (!$("#chat2slashmenu")?.hidden || (document.activeElement === $("#chat2msg") && $("#chat2msg")?.value.startsWith("/"))) updatePalette("chat2");
    }
  }).catch(() => {}).finally(() => { slashInflight = null; });
  return slashInflight;
}
function paletteCtx(key = "main") {
  return key === "chat2"
    ? { key: "chat2", box: $("#chat2msg"), pop: $("#chat2slashmenu"), msgbar: $("#chat2say .msgbar"),
      target: sidePane.name, active: Boolean(sidePane.view), sync: syncChat2HasText }
    : { key: "main", box: $("#msg"), pop: $("#slashmenu"), msgbar: $("#msgbar"),
      target: S.attached, active: Boolean(S.chatView), sync: syncHasText };
}
function closePalette(key = "main") {
  const { pop } = paletteCtx(key);
  if (pop) pop.hidden = true;
  paletteState[key] = { mode: "", items: [], idx: 0, range: null };
}
function closeAllPalettes() { closePalette("main"); closePalette("chat2"); }
function closeSlash() { closePalette("main"); }
function closeChat2Palette() { closePalette("chat2"); }
function findMentionQuery(val, caret) {
  const head = val.slice(0, caret);
  const m = /(?:^|[\s(\[])@([^\s@]*)$/.exec(head);
  if (!m) return null;
  return { q: m[1], start: caret - m[1].length - 1, end: caret };
}
function mentionHandle(s, curHost) {
  const r = realName(s.name);
  return s.host && curHost && s.host !== curHost ? `${s.host}/${r}` : r;
}
function mentionCandidates(targetSession, query) {
  const q = (query || "").toLowerCase();
  const curHost = hostOf(targetSession || "") || HOME_HOST;
  const list = S.sessions.filter((s) => s && !s.draft && !isDraft(s.name) && s.name !== targetSession);
  const multiHost = new Set(list.map((s) => s.host)).size > 1;
  const rows = [];
  for (const s of list) {
    const handle = mentionHandle(s, curHost);
    const title = s.title || s.label || handle;
    const folder = (s.project || s.cwd || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
    const agent = AGENT_NAME[s.type] || s.type || "";
    const hLabel = s.host ? hostLabel(s.host) : "";
    const hay = `${handle} ${realName(s.name)} ${s.name} ${title} ${s.label || ""} ${s.type || ""} ${agent} ${s.host || ""} ${hLabel} ${folder}`.toLowerCase();
    if (q && !hay.includes(q)) continue;
    const prefix = handle.toLowerCase().startsWith(q) || title.toLowerCase().startsWith(q) ? 0 : 1;
    const liveRank = s.offline ? 2 : s.running ? 0 : 1;
    const typeRank = s.type === "terminal" ? 1 : 0;
    const hostRank = s.host === curHost ? 0 : 1;
    const desc = folder && !title.toLowerCase().includes(folder.toLowerCase()) ? `${title} · ${folder}` : title;
    const meta = [agent, multiHost ? hLabel : "", s.offline ? "offline" : s.state === "working" ? "working" : ""].filter(Boolean).join(" · ");
    rows.push({ kind: "session", session: s, name: handle, handle, desc, source: meta, _r: [liveRank, typeRank, prefix, hostRank, -(s.created || 0)] });
  }
  rows.sort((a, b) => {
    for (let i = 0; i < a._r.length; i++) if (a._r[i] !== b._r[i]) return a._r[i] - b._r[i];
    return a.handle.localeCompare(b.handle);
  });
  return rows.slice(0, 24);
}
function withMentions(text, targetSession) {
  if (!text || !text.trim() || !targetSession) return text;
  if (/^\/(?:btw|model|effort|thinking|mode|compact|resume|new|clear|planner|executor|orchestrator|orch|goal)(?:\s|$)/i.test(text.trim())) return text;
  const curHost = hostOf(targetSession) || HOME_HOST;
  const pool = S.sessions.filter((s) => s && !s.draft && !isDraft(s.name) && s.name !== targetSession);
  if (!pool.length) return text;
  const re = /(?:^|[\s(\[])@([^\s@,;:!?)}\]]+)/g;
  const found = [];
  const seen = new Set();
  for (const m of text.matchAll(re)) {
    const token = m[1], low = token.toLowerCase();
    let hit = pool.find((s) => s.name === token)
      || pool.find((s) => s.host === curHost && realName(s.name) === token)
      || pool.find((s) => s.name.toLowerCase() === low)
      || pool.find((s) => s.host === curHost && realName(s.name).toLowerCase() === low);
    if (!hit) {
      const any = pool.filter((s) => realName(s.name).toLowerCase() === low);
      if (any.length === 1) hit = any[0];
    }
    if (hit && !seen.has(hit.name)) {
      seen.add(hit.name);
      found.push({ token, session: hit });
    }
  }
  if (!found.length) return text;
  const parts = found.map(({ token, session: s }) => {
    const rname = realName(s.name);
    const sameHost = hostOf(s.name) === curHost;
    const apiPath = sameHost ? `/api/agent/sessions/${rname}` : `/peer/${s.host}/api/agent/sessions/${rname}`;
    const title = (s.title || s.label || rname).replace(/[\r\n]+/g, " ").replace(/"/g, "'");
    const folder = s.project || s.cwd || "";
    const state = s.offline ? "offline" : (s.state || (s.running ? "running" : "idle"));
    const routes = s.type === "terminal"
      ? `read GET ${apiPath}`
      : `read GET ${apiPath}, send POST ${apiPath}/send`;
    return `@${token} -> "${title}" (${s.type}, ${state}, host ${s.host}${folder ? `, folder ${folder}` : ""}, ${routes})`;
  });
  const gate = S.prefs.sessionagents ? "" : '; note: "Agents can see sessions" is off in Deck Settings';
  return `${text.trim()}\n\n[Deck: mentioned sessions: ${parts.join("; ")}${gate}]`;
}
function applyPaletteItem(key, item, { openPop = false } = {}) {
  const { box, msgbar, sync } = paletteCtx(key);
  const st = paletteState[key];
  const range = st.range;
  closePalette(key);
  if (!item || !box) return;
  if (item.kind === "session" && range) {
    const before = box.value.slice(0, range.start);
    const after = box.value.slice(range.end);
    const sep = after.startsWith(" ") ? "" : " ";
    box.value = `${before}@${item.handle}${sep}${after}`;
    box.focus();
    const pos = before.length + 1 + item.handle.length + 1;
    box.setSelectionRange(pos, pos);
    fitMsg(box);
    sync();
    if (key === "chat2") { resetHistoryNav("chat2"); keepChat2Draft(); } else { resetHistoryNav("main"); keepDraft(); }
    return;
  }
  if (openPop && item.menu && (key === "chat2" ? sidePane.view : chatShell)) {
    const btn = msgbar?.querySelector(`button[data-cmd="/${item.name}"]`);
    if (btn && !btn.hidden) {
      box.value = "";
      fitMsg(box);
      sync();
      if (key === "chat2") { resetHistoryNav("chat2"); keepChat2Draft(); } else { resetHistoryNav("main"); keepDraft(); }
      btn.click();
      return;
    }
  }
  const rest = box.value.replace(/^\/[^\s]*/, "");
  box.value = `/${item.name}${rest.startsWith(" ") ? rest : ` ${rest.trimStart()}`}`;
  box.focus();
  const pos = item.name.length + 2;
  box.setSelectionRange(pos, pos);
  fitMsg(box);
  sync();
  if (key === "chat2") { resetHistoryNav("chat2"); keepChat2Draft(); } else { resetHistoryNav("main"); keepDraft(); }
}
function applySlashItem(item, opts = {}) { return applyPaletteItem("main", item, opts); }
function renderPalette(key, groups, { mode, range = null }) {
  const { pop } = paletteCtx(key);
  if (!pop) return;
  const items = groups.flatMap((g) => g.list);
  if (!items.length) { closePalette(key); return; }
  const st = paletteState[key];
  st.mode = mode;
  st.items = items;
  st.range = range;
  if (st.idx >= items.length) st.idx = 0;
  const nodes = [];
  let flatIdx = 0;
  for (const { label, list, prefix } of groups) {
    if (!list.length) continue;
    nodes.push(h("div", { class: "slashsec" }, label));
    for (const item of list) {
      const idx = flatIdx++;
      nodes.push(h("button", {
        type: "button",
        role: "option",
        class: `slashrow${idx === st.idx ? " on" : ""}`,
        "aria-selected": String(idx === st.idx),
        onmousedown: (e) => e.preventDefault(),
        onclick: () => applyPaletteItem(key, item, { openPop: true }),
      },
        h("span", { class: "slashcmd" }, `${prefix}${item.name}`),
        h("span", { class: "slashdesc" }, item.desc || item.description || ""),
        item.source ? h("span", { class: "slashsrc" }, item.source) : ""));
    }
  }
  pop.replaceChildren(...nodes);
  if (key === "main") showHarness(false);
  closeMenu();
  pop.hidden = false;
  pop.querySelector(".slashrow.on")?.scrollIntoView({ block: "nearest" });
}
function updatePalette(key = "main") {
  const { box, target, active } = paletteCtx(key);
  if (!box || !active) { closePalette(key); return; }
  const val = box.value;
  const caret = box.selectionStart ?? val.length;
  const head = val.slice(0, caret);
  const sm = /^\/([a-z0-9_-]*)$/i.exec(head);
  if (sm) {
    refreshSlashSkills();
    const q = sm[1].toLowerCase();
    const curType = S.sessions.find((x) => x.name === target)?.type || "";
    const match = (it) => !q || it.name.toLowerCase().includes(q) || (it.desc || it.description || "").toLowerCase().includes(q);
    const rank = (it) => (it.name.toLowerCase().startsWith(q) ? 0 : 1);
    const cmds = SLASH_COMMANDS
      .filter((c) => (!c.agents || !curType || c.agents.includes(curType)) && match(c))
      .sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
    const disabled = new Set(S.prefs.disabled_skills || []);
    const skills = slashSkills
      .filter((s) => !disabled.has(s.name) && !cmds.some((c) => c.name === s.name) && match(s))
      .sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name))
      .slice(0, 24);
    paletteState[key].idx = 0;
    renderPalette(key, [
      { label: "Commands", list: cmds, prefix: "/" },
      { label: "Skills", list: skills, prefix: "/" },
    ], { mode: "slash" });
    return;
  }
  const mm = findMentionQuery(val, caret);
  if (mm) {
    const list = mentionCandidates(target, mm.q);
    paletteState[key].idx = 0;
    renderPalette(key, [{ label: "Sessions", list, prefix: "@" }], { mode: "mention", range: mm });
    return;
  }
  closePalette(key);
}
function handlePaletteKey(key, ev) {
  const { pop } = paletteCtx(key);
  const st = paletteState[key];
  if (!pop || pop.hidden || !st.items.length) return false;
  if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
    ev.preventDefault();
    st.idx = (st.idx + (ev.key === "ArrowDown" ? 1 : st.items.length - 1)) % st.items.length;
    const rows = [...pop.querySelectorAll(".slashrow")];
    rows.forEach((r, i) => { r.classList.toggle("on", i === st.idx); r.setAttribute("aria-selected", String(i === st.idx)); });
    rows[st.idx]?.scrollIntoView({ block: "nearest" });
    return true;
  }
  if (ev.key === "Tab" || (ev.key === "Enter" && !ev.shiftKey && !ev.ctrlKey && !ev.metaKey)) {
    ev.preventDefault();
    applyPaletteItem(key, st.items[st.idx], { openPop: ev.key === "Enter" });
    return true;
  }
  if (ev.key === "Escape") {
    ev.preventDefault();
    closePalette(key);
    return true;
  }
  return false;
}
function updateSlash() { return updatePalette("main"); }
function updateChat2Palette() { return updatePalette("chat2"); }
function handleChat2PaletteKey(ev) { return handlePaletteKey("chat2", ev); }
function insertSkillIntoChat(skillName, pane = "main") {
  const isChat2 = pane === "chat2";
  const box = isChat2 ? $("#chat2msg") : $("#msg");
  const active = isChat2 ? Boolean(sidePane.view && sidePane.name) : Boolean(S.chatView && S.attached);
  if (!box || !active) { toast("Open a chat first"); return false; }
  const token = `/${skillName}`;
  const val = box.value;
  const focused = document.activeElement === box;
  if (!val.trim()) {
    box.value = `${token} `;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  } else if (focused) {
    const start = box.selectionStart ?? val.length;
    const end = box.selectionEnd ?? start;
    const before = val.slice(0, start), after = val.slice(end);
    const lead = before && !/\s$/.test(before) ? " " : "";
    const trail = after.startsWith(" ") ? "" : " ";
    box.value = `${before}${lead}${token}${trail}${after}`;
    const pos = before.length + lead.length + token.length + 1;
    box.focus();
    box.setSelectionRange(pos, pos);
  } else {
    const lead = /\s$/.test(val) ? "" : " ";
    box.value = `${val}${lead}${token} `;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  }
  fitMsg(box);
  if (isChat2) { closeChat2Palette(); resetHistoryNav("chat2"); syncChat2HasText(); keepChat2Draft(); }
  else { closeSlash(); resetHistoryNav("main"); syncHasText(); keepDraft(); }
  toast(`Inserted ${token}`);
  return true;
}
$("#msg")?.addEventListener("input", updateSlash);

// ---- Send ----
let touchSentAt = 0;
const sendBtn = $("#say button[type=submit]");
const isTouch = (ev) => ev.pointerType === "touch" || ev.pointerType === "pen";
sendBtn.addEventListener("pointerdown", (ev) => { if (isTouch(ev)) ev.preventDefault(); });
sendBtn.addEventListener("pointerup", (ev) => {
  if (!isTouch(ev)) return;
  ev.preventDefault();
  touchSentAt = Date.now();
  $("#msg").blur();
  submitMsg();
});
$("#say").onsubmit = (ev) => {
  ev.preventDefault();
  if (ev.submitter && Date.now() - touchSentAt < 800) return;
  submitMsg();
};
$("#stopbtn")?.addEventListener("click", () => {
  if (!S.chatView || S.chatView.socket?.readyState !== 1) return toast("Chat not connected yet");
  S.chatView.socket.send(JSON.stringify({ t: "abort" }));
});
const syncHasText = () => $("#say")?.classList.toggle("has-text", Boolean($("#msg")?.value.trim() || attachedItems.length));
$("#msg")?.addEventListener("input", syncHasText);
let stopDictation = () => {};
function submitMsg({ forceSendNow = null } = {}) {
  closeSlash();
  stopDictation(true);
  if (S.chatView && attachedItems.some((a) => a.fixed)) { toast("Wait for files to finish uploading"); return false; }
  const msg = $("#msg"), rawTyped = msg.value, typed = withAttached(rawTyped);
  if (S.chatView && !typed.trim()) return false;
  const target = S.attached;
  const btwMatch = S.chatView && /^\/btw(?:\s+([\s\S]*))?$/i.exec(typed.trim());
  if (btwMatch) {
    const q = (btwMatch[1] || "").trim();
    if (!q) {
      msg.value = ""; fitMsg(msg); syncHasText();
      resetHistoryNav("main");
      if (!reopenBtw(S.chatView)) toast("Usage: /btw <question>");
      return true;
    }
    if (isDraft(target)) { toast("Send a first message before using /btw"); return false; }
    if (!say(typed.trim())) { toast("Chat not connected yet"); return false; }
    recordSentMessage(target, rawTyped);
    resetHistoryNav("main");
    msg.value = ""; fitMsg(msg);
    attachedItems = [];
    if (draftFor) sessionAttaches.delete(draftFor);
    keepDraft();
    renderAttached();
    syncHasText();
    return true;
  }
  const text = S.chatView ? withMentions(withReader(typed), target) : withReader(typed);
  const sendNow = forceSendNow !== null ? forceSendNow : S.prefs.sendmode === "now";
  if (S.chatView && isDraft(target)) {
    const rawMsg = msg.value;
    recordSentMessage(target, rawMsg);
    resetHistoryNav("main");
    msg.value = ""; fitMsg(msg);
    attachedItems = [];
    if (draftFor) sessionAttaches.delete(draftFor);
    keepDraft();
    renderAttached();
    syncHasText();
    const restore = () => {
      if (S.attached === target && !msg.value) {
        msg.value = rawMsg; fitMsg(msg); syncHasText();
      }
    };
    const d = getDraft(target);
    if (d?.committing || typed.trim().startsWith("/")) {
      sendDraftCommand(target, text, { sendNow, onFail: restore });
    } else {
      materializeDraft(target, { text }).then((real) => { if (!real) restore(); });
    }
    return true;
  }
  if (!say(text, S.chatView ? { now: sendNow } : null)) { toast("Terminal not connected yet"); return false; }
  recordSentMessage(target, rawTyped);
  resetHistoryNav("main");
  if (S.chatView && sendNow && !typed.trim().startsWith("/")) setSendNowNext({ at: Date.now(), name: target });
  msg.value = ""; fitMsg(msg);
  attachedItems = [];
  if (draftFor) sessionAttaches.delete(draftFor);
  keepDraft();
  renderAttached();
  syncHasText();
  return true;
}

if (window.matchMedia("(pointer: coarse)").matches) {
  const msg = $("#msg");
  msg.setAttribute("inputmode", "none");
  msg.addEventListener("pointerdown", () => msg.removeAttribute("inputmode"));
  msg.addEventListener("blur", () => msg.setAttribute("inputmode", "none"));
}
function editInBox(text) {
  resetHistoryNav("main");
  const msg = $("#msg");
  msg.value = text;
  msg.oninput?.({ target: msg });
  msg.blur();
  msg.removeAttribute("inputmode");
  msg.focus();
  msg.setSelectionRange(msg.value.length, msg.value.length);
  syncHasText();
  updateSlash();
}
const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
$("#mic").title ||= "Dictate";
const Dictation = window.Capacitor?.Plugins?.Dictation;
const sepBase = (s) => s ? (/\s$/.test(s) ? s : `${s} `) : "";
let stopChat2Dictation = (_keep = false) => {};
const allDictationStoppers = [];
function stopOtherDictations(except) {
  for (const fn of allDictationStoppers) if (fn !== except) fn(true);
}
function bindDictation({ mic, msg, form, sendBtn: sBtn, getSession, onText }) {
  if (!mic || !msg) return () => {};
  mic.title ||= "Dictate";
  let stopper = () => {};
  if (Dictation) {
    let listening = false, base = "", done = "", targetSession = null;
    const put = (partial) => {
      if (getSession() !== targetSession) return;
      msg.value = base + [done, partial].filter(Boolean).join(" ");
      fitMsg(msg);
      onText();
    };
    const start = () => {
      targetSession = getSession();
      base = sepBase(msg.value); done = "";
      Dictation.start({ language: navigator.language || "en-US" }).catch((e) => { toast(`Mic: ${e.message}`); stop(); });
    };
    const stop = () => {
      if (!listening) return;
      listening = false; mic.classList.remove("on");
      Dictation.stop().catch(() => {});
    };
    stopper = stop;
    Dictation.addListener("partial", ({ text }) => { if (listening) put(text); });
    Dictation.addListener("segment", ({ text }) => {
      if (!listening || !text) return;
      done = [done, text].filter(Boolean).join(" ");
      put("");
    });
    Dictation.addListener("end", () => { if (listening) start(); });
    Dictation.addListener("error", ({ code, message }) => {
      if (!listening) return;
      if (code === 6 || code === 7) { start(); return; }
      toast(`Mic: ${message}`); stop();
    });
    mic.hidden = false;
    mic.onclick = () => {
      if (listening) { stop(); return; }
      stopOtherDictations(stopper);
      listening = true; mic.classList.add("on"); start();
    };
    form?.addEventListener("submit", () => stop());
    sBtn?.addEventListener("pointerup", () => stop());
  } else if (Speech || navigator.mediaDevices?.getUserMedia) {
    let rec = null, listening = false, media = null, keep = true, whisperSeq = 0;
    let sttWs = null, sttCtx = null, sttProc = null, sttGain = null, sttStream = null, sttFlushTimer = 0;
    const MIC_AUDIO = { audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } };
    const sttModelQs = () => {
      const m = (S.prefs.stt_model || "").trim();
      return m && m !== "auto" ? `?model=${encodeURIComponent(m)}` : "";
    };
    const setMicBusy = (busy) => {
      mic.classList.toggle("busy", busy);
      mic.disabled = busy;
      mic.title = busy ? "Transcribing…" : "Dictate";
    };
    const closeStreamAudio = () => {
      try { sttProc?.disconnect(); } catch { /* ok */ }
      sttProc = null;
      try { sttGain?.disconnect(); } catch { /* ok */ }
      sttGain = null;
      try { sttCtx?.close(); } catch { /* ok */ }
      sttCtx = null;
      if (sttStream) { sttStream.getTracks().forEach((t) => t.stop()); sttStream = null; }
    };
    const downsample16k = (input, fromRate) => {
      const outRate = 16000;
      if (fromRate === outRate) {
        const pcm = new Int16Array(input.length);
        for (let i = 0; i < input.length; i++) pcm[i] = Math.max(-32768, Math.min(32767, Math.round(input[i] * 32767)));
        return pcm;
      }
      const ratio = fromRate / outRate, len = Math.max(1, Math.floor(input.length / ratio));
      const pcm = new Int16Array(len);
      for (let i = 0; i < len; i++) {
        const pos = i * ratio;
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const s0 = input[idx] || 0;
        const s1 = input[Math.min(idx + 1, input.length - 1)] || 0;
        const s = s0 + (s1 - s0) * frac;
        pcm[i] = Math.max(-32768, Math.min(32767, Math.round(s * 32767)));
      }
      return pcm;
    };
    const streamRecord = async () => {
      const tok = ++whisperSeq, targetSession = getSession();
      let committed = sepBase(msg.value);
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia(MIC_AUDIO).catch(() => navigator.mediaDevices.getUserMedia({ audio: true }));
      } catch (e) { toast(`Mic: ${e.message}`); stop(); return; }
      if (!listening || tok !== whisperSeq || getSession() !== targetSession) { stream.getTracks().forEach((t) => t.stop()); return; }
      sttStream = stream;
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const sock = new WebSocket(`${proto}://${location.host}/ws/transcribe${sttModelQs()}`);
      sttWs = sock;
      let opened = false;
      sock.onopen = () => {
        if (!listening || tok !== whisperSeq || getSession() !== targetSession) { sock.close(); closeStreamAudio(); return; }
        opened = true;
        const AC = window.AudioContext || window.webkitAudioContext;
        try { sttCtx = new AC({ sampleRate: 16000 }); } catch { sttCtx = new AC(); }
        if (sttCtx.state === "suspended") sttCtx.resume().catch(() => {});
        const src = sttCtx.createMediaStreamSource(stream);
        sttProc = sttCtx.createScriptProcessor(4096, 1, 1);
        sttGain = sttCtx.createGain();
        sttGain.gain.value = 0;
        sttProc.onaudioprocess = (ev) => {
          if (!listening || sock.readyState !== 1) return;
          const pcm = downsample16k(ev.inputBuffer.getChannelData(0), sttCtx.sampleRate);
          sock.send(pcm.buffer);
        };
        src.connect(sttProc);
        sttProc.connect(sttGain);
        sttGain.connect(sttCtx.destination);
      };
      sock.onmessage = (ev) => {
        if (tok !== whisperSeq || getSession() !== targetSession) return;
        let d;
        try { d = JSON.parse(ev.data); } catch { return; }
        if (d.error) { setMicBusy(false); toast(`STT: ${d.error}`); stop(); return; }
        if (d.status === "loading") { toast(`Loading voice model (${d.model || "STT"})…`); return; }
        const txt = (d.text || "").trim();
        if (!txt) return;
        msg.value = committed + txt;
        fitMsg(msg);
        onText();
        if (d.final) committed = sepBase(msg.value);
      };
      sock.onerror = () => {
        if (!opened && listening && tok === whisperSeq && getSession() === targetSession) {
          // Upstream doesn't support live WebSocket streaming (e.g. POST-only WhisperWriter): fall back cleanly.
          sttWs = null;
          closeStreamAudio();
          record();
        }
      };
      sock.onclose = () => {
        if (sttWs === sock) sttWs = null;
        if (tok === whisperSeq) {
          clearTimeout(sttFlushTimer);
          sttFlushTimer = 0;
          setMicBusy(false);
          if (listening) { listening = false; mic.classList.remove("on"); }
        }
        closeStreamAudio();
      };
    };
    const record = async () => {
      const tok = ++whisperSeq, targetSession = getSession();
      const base = sepBase(msg.value);
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia(MIC_AUDIO).catch(() => navigator.mediaDevices.getUserMedia({ audio: true }));
      } catch (e) { toast(`Mic: ${e.message}`); stop(); return; }
      if (!listening || tok !== whisperSeq || getSession() !== targetSession) { stream.getTracks().forEach((t) => t.stop()); return; }
      const chunks = [];
      media = new MediaRecorder(stream);
      media.ondataavailable = (ev) => chunks.push(ev.data);
      media.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        media = null;
        if (!keep || tok !== whisperSeq || getSession() !== targetSession) return;
        setMicBusy(true);
        try {
          const r = await fetch(`/api/transcribe${sttModelQs()}`, { method: "POST", headers: { "Content-Type": chunks[0]?.type || "audio/webm" }, body: new Blob(chunks) });
          const data = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(data.error || r.statusText);
          const text = (data.text || "").trim();
          if (text && tok === whisperSeq && getSession() === targetSession) {
            msg.value = sepBase(msg.value.startsWith(base) ? msg.value : base) + text;
            fitMsg(msg);
            onText();
          }
        } catch (e) { toast(`Voice: ${e.message}`); }
        finally { if (tok === whisperSeq) setMicBusy(false); }
      };
      media.start();
    };
    const stop = (send) => {
      listening = false; mic.classList.remove("on"); rec?.stop();
      keep = send !== true;
      if (!keep) { ++whisperSeq; setMicBusy(false); }
      if (media?.state === "recording") media.stop();
      if (sttWs) {
        const sock = sttWs;
        sttWs = null;
        closeStreamAudio();
        if (keep && sock.readyState === 1) {
          setMicBusy(true);
          try { sock.send(JSON.stringify({ t: "end" })); } catch { /* ok */ }
          clearTimeout(sttFlushTimer);
          sttFlushTimer = setTimeout(() => {
            try { sock.close(); } catch { /* ok */ }
            setMicBusy(false);
          }, 45000);
        } else {
          try { sock.close(); } catch { /* ok */ }
          setMicBusy(false);
        }
      } else {
        closeStreamAudio();
      }
    };
    stopper = stop;
    const listen = () => {
      const targetSession = getSession(), base = sepBase(msg.value);
      rec = new Speech();
      rec.lang = navigator.language || "en-US";
      rec.continuous = false;
      rec.interimResults = true;
      rec.onresult = (ev) => {
        if (!listening || getSession() !== targetSession) return;
        msg.value = base + ev.results[ev.results.length - 1][0].transcript.trim();
        fitMsg(msg);
        onText();
      };
      rec.onerror = (ev) => {
        if (ev.error === "no-speech" || ev.error === "aborted") return;
        toast(`Mic: ${ev.error}`); stop();
      };
      rec.onend = () => { rec = null; if (listening) listen(); };
      try { rec.start(); } catch (e) { toast(e.message); stop(); }
    };
    mic.hidden = false;
    mic.onclick = () => {
      if (listening) { stop(); return; }
      if (!S.prefs.transcribe && !Speech) { toast("Mic: no speech recognition in this browser"); return; }
      stopOtherDictations(stopper);
      listening = true; mic.classList.add("on");
      if (S.prefs.transcribe) streamRecord(); else listen();
    };
    form?.addEventListener("submit", () => stop(true));
    sBtn?.addEventListener("pointerup", () => stop(true));
  }
  allDictationStoppers.push(stopper);
  return stopper;
}
stopDictation = bindDictation({
  mic: $("#mic"), msg: $("#msg"), form: $("#say"), sendBtn,
  getSession: () => draftFor, onText: () => { resetHistoryNav("main"); syncHasText(); keepDraft(); },
});
stopChat2Dictation = bindDictation({
  mic: $("#chat2mic"), msg: $("#chat2msg"), form: $("#chat2say"), sendBtn: $("#chat2say button[type=submit]"),
  getSession: () => sidePane.name, onText: () => { resetHistoryNav("chat2"); syncChat2HasText(); keepChat2Draft(); },
});
$("#msg").addEventListener("keydown", (ev) => {
  if (handlePaletteKey("main", ev)) return;
  if (handleHistoryKey("main", ev)) return;
  if (ev.key !== "Enter" || ev.shiftKey || ev.isComposing) return;
  if (S.chatView && (ev.ctrlKey || ev.metaKey)) {
    ev.preventDefault();
    if ($("#msg").value.trim() || attachedItems.length) {
      submitMsg({ forceSendNow: S.prefs.sendmode !== "now" });
    } else sendWaitingNow();
  } else if (window.matchMedia("(pointer: fine)").matches) {
    ev.preventDefault();
    submitMsg();
  }
});
function fitMsg(m) {
  if (!m.offsetHeight) return;
  m.style.height = "auto";
  const cs = getComputedStyle(m), pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
  const max = (wide.matches ? 12 : 8) * parseFloat(cs.lineHeight) + pad;
  m.style.height = `${Math.min(m.scrollHeight, max)}px`;
  m.style.overflowY = m.scrollHeight > max ? "auto" : "hidden";
}
// ---- Up/Down arrow message history ----
const MSG_HISTORY_KEY = "deck-msg-history";
const MSG_HISTORY_MAX = 50;
const MSG_HISTORY_SESSIONS = 40;
const DECK_MENTION_NOTE_RE = /\n\n\[Deck: mentioned sessions: [^\n]+\]$/;
const DECK_READER_NOTE_RE = /\n\n\[Deck: the (?:reader|code editor) beside this chat has open: [^\n]+\]$/;
const ATTACHED_SPLIT = "\n\n---\nAttached:\n\n";
const ATTACHED_PREFIX = "---\nAttached:\n\n";
let msgHistory = {};
try { msgHistory = JSON.parse(localStorage.getItem(MSG_HISTORY_KEY) || "{}") || {}; } catch { /* none */ }
for (const [k, d] of Object.entries(msgHistory)) {
  if (!(d?.at > Date.now() - 30 * 86400e3) || !Array.isArray(d.items) || !d.items.length) delete msgHistory[k];
}
function saveMsgHistoryStore() {
  try {
    const keys = Object.keys(msgHistory);
    if (keys.length > MSG_HISTORY_SESSIONS) {
      keys.sort((a, b) => (msgHistory[a]?.at || 0) - (msgHistory[b]?.at || 0));
      for (const old of keys.slice(0, keys.length - MSG_HISTORY_SESSIONS)) delete msgHistory[old];
    }
    localStorage.setItem(MSG_HISTORY_KEY, JSON.stringify(msgHistory));
  } catch { /* private mode / quota */ }
}
function cleanHistoryText(text) {
  let s = String(text || "");
  s = s.replace(DECK_MENTION_NOTE_RE, "").replace(DECK_READER_NOTE_RE, "");
  if (s.startsWith(ATTACHED_PREFIX)) s = "";
  else {
    const cut = s.indexOf(ATTACHED_SPLIT);
    if (cut >= 0) s = s.slice(0, cut);
  }
  s = s.trim();
  if (!s || /^\[Request interrupted by user/.test(s)) return "";
  return s;
}
function recordSentMessage(name, text) {
  const clean = cleanHistoryText(text);
  if (!name || !clean) return;
  const entry = msgHistory[name] && Array.isArray(msgHistory[name].items)
    ? msgHistory[name]
    : (msgHistory[name] = { items: [], at: 0 });
  if (entry.items[entry.items.length - 1] !== clean) {
    entry.items.push(clean);
    if (entry.items.length > MSG_HISTORY_MAX) entry.items = entry.items.slice(-MSG_HISTORY_MAX);
  }
  entry.at = Date.now();
  saveMsgHistoryStore();
}
function mergeMsgHistory(chatList, localList) {
  const out = [];
  const push = (s) => {
    const t = cleanHistoryText(s);
    if (t && out[out.length - 1] !== t) out.push(t);
  };
  const c = (chatList || []).map(cleanHistoryText).filter(Boolean);
  const l = (localList || []).map(cleanHistoryText).filter(Boolean);
  let li = 0;
  for (let ci = 0; ci < c.length; ci++) {
    const msg = c[ci];
    const hit = l.indexOf(msg, li);
    if (hit >= 0) {
      for (let j = li; j < hit; j++) push(l[j]);
      push(msg);
      li = hit + 1;
    } else {
      push(msg);
    }
  }
  for (let j = li; j < l.length; j++) push(l[j]);
  return out;
}
function sessionMsgHistory(name, targetView) {
  return mergeMsgHistory(targetView?.userHistory, name ? msgHistory[name]?.items : null);
}
const historyNav = {
  main: { idx: -1, draft: "", list: [], pristine: false },
  chat2: { idx: -1, draft: "", list: [], pristine: false },
};
function resetHistoryNav(key = "main") {
  historyNav[key] = { idx: -1, draft: "", list: [], pristine: false };
}
function clearHistoryPristine(key = "main") {
  if (historyNav[key]) historyNav[key].pristine = false;
}
function isSingleVisualLine(box) {
  const val = box.value || "";
  if (val.includes("\n")) return false;
  if (!val) return true;
  if (typeof getComputedStyle === "function" && box.offsetHeight) {
    const cs = getComputedStyle(box);
    const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.4 || 20;
    const pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
    if (box.scrollHeight > lh * 1.6 + pad) return false;
  }
  return true;
}
function applyHistoryValue(key, text) {
  const isChat2 = key === "chat2";
  const box = isChat2 ? $("#chat2msg") : $("#msg");
  if (!box) return;
  closePalette(key);
  box.value = text;
  fitMsg(box);
  const pos = box.value.length;
  box.setSelectionRange?.(pos, pos);
  box.scrollTop = box.scrollHeight;
  if (isChat2) { syncChat2HasText(); keepChat2Draft(); }
  else { syncHasText(); keepDraft(); }
}
function handleHistoryKey(key, ev) {
  const nav = historyNav[key];
  if (!nav) return false;
  if (ev.key !== "ArrowUp" && ev.key !== "ArrowDown") {
    if (!["Shift", "Control", "Meta", "Alt"].includes(ev.key)) nav.pristine = false;
    return false;
  }
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) {
    nav.pristine = false;
    return false;
  }
  const isChat2 = key === "chat2";
  const box = isChat2 ? $("#chat2msg") : $("#msg");
  const target = isChat2 ? sidePane.name : S.attached;
  const targetView = isChat2 ? sidePane.view : S.chatView;
  if (!box || !target) return false;
  const val = box.value || "";
  const start = box.selectionStart ?? val.length;
  const end = box.selectionEnd ?? start;
  if (start !== end) { nav.pristine = false; return false; }
  if (ev.key === "ArrowUp") {
    if (!(nav.pristine || val === "" || start === 0 || isSingleVisualLine(box))) return false;
    if (nav.idx < 0) {
      const list = sessionMsgHistory(target, targetView);
      if (!list.length) return false;
      nav.draft = val;
      nav.list = list;
      nav.idx = list.length - 1;
    } else if (nav.idx > 0) {
      nav.idx--;
    } else {
      ev.preventDefault();
      return true;
    }
    ev.preventDefault();
    nav.pristine = true;
    applyHistoryValue(key, nav.list[nav.idx]);
    return true;
  }
  if (nav.idx < 0) return false;
  if (!(nav.pristine || val === "" || start === val.length || isSingleVisualLine(box))) return false;
  ev.preventDefault();
  if (nav.idx < nav.list.length - 1) {
    nav.idx++;
    nav.pristine = true;
    applyHistoryValue(key, nav.list[nav.idx]);
  } else {
    const draft = nav.draft;
    resetHistoryNav(key);
    applyHistoryValue(key, draft);
  }
  return true;
}
function handleChat2HistoryKey(ev) { return handleHistoryKey("chat2", ev); }

let drafts = {}, draftFor = null, draftTimer, chat2DraftFor = null, chat2DraftTimer;
try { drafts = JSON.parse(localStorage.getItem("deck-drafts") || "{}") || {}; } catch { /* none */ }
for (const [k, d] of Object.entries(drafts)) if (!(d?.at > Date.now() - 30 * 86400e3)) delete drafts[k];
function saveDraftsStore() {
  try { localStorage.setItem("deck-drafts", JSON.stringify(drafts)); } catch { /* this visit only */ }
}
function keepDraft() {
  clearTimeout(draftTimer);
  if (!draftFor) return;
  const v = $("#msg")?.value ?? "";
  if (v.trim()) drafts[draftFor] = { text: v, at: Date.now() }; else delete drafts[draftFor];
  saveDraftsStore();
}
function keepChat2Draft() {
  clearTimeout(chat2DraftTimer);
  if (!chat2DraftFor) return;
  const v = $("#chat2msg")?.value ?? "";
  if (v.trim()) drafts[chat2DraftFor] = { text: v, at: Date.now() }; else delete drafts[chat2DraftFor];
  saveDraftsStore();
}
function keepAllDrafts() { keepDraft(); keepChat2Draft(); }
const sessionAttaches = new Map();
let attachedItems = [];
const hasAnyAttachments = () => attachedItems.length > 0 || [...sessionAttaches.values()].some((a) => a.length > 0);
function migrateComposerKey(oldName, newName) {
  if (!oldName || !newName || oldName === newName) return;
  if (drafts[oldName]) {
    drafts[newName] = drafts[oldName];
    delete drafts[oldName];
    try { localStorage.setItem("deck-drafts", JSON.stringify(drafts)); } catch { /* this visit only */ }
  }
  if (sessionAttaches.has(oldName)) {
    sessionAttaches.set(newName, sessionAttaches.get(oldName));
    sessionAttaches.delete(oldName);
  }
  if (typeof msgHistory !== "undefined" && msgHistory[oldName]) {
    msgHistory[newName] = msgHistory[oldName];
    delete msgHistory[oldName];
    saveMsgHistoryStore();
  }
  if (draftFor === oldName) draftFor = newName;
  if (typeof chat2DraftFor !== "undefined" && chat2DraftFor === oldName) chat2DraftFor = newName;
  if (S.menuSession === oldName) S.menuSession = newName;
}
function useDraft(name) {
  if (name === draftFor) return;
  resetHistoryNav("main");
  stopDictation(true);
  keepDraft();
  if (draftFor) {
    if (attachedItems.length) sessionAttaches.set(draftFor, attachedItems);
    else sessionAttaches.delete(draftFor);
  }
  draftFor = name;
  attachedItems = (name && sessionAttaches.get(name)) || [];
  const msg = $("#msg");
  msg.value = (name && drafts[name]?.text) || "";
  fitMsg(msg);
  renderAttached();
  syncHasText();
}
function useChat2Draft(name) {
  if (name === chat2DraftFor) return;
  resetHistoryNav("chat2");
  stopChat2Dictation(true);
  keepChat2Draft();
  chat2DraftFor = name || null;
  const msg = $("#chat2msg");
  if (!msg) return;
  msg.value = (name && drafts[name]?.text) || "";
  fitMsg(msg);
  syncChat2HasText();
}
$("#msg").oninput = (ev) => { resetHistoryNav("main"); fitMsg(ev.target); clearTimeout(draftTimer); draftTimer = setTimeout(keepDraft, 250); };
$("#msg").addEventListener("pointerdown", () => clearHistoryPristine("main"));
$("#msg").addEventListener("blur", keepDraft);
$("#chat2msg")?.addEventListener("input", () => { resetHistoryNav("chat2"); clearTimeout(chat2DraftTimer); chat2DraftTimer = setTimeout(keepChat2Draft, 250); });
$("#chat2msg")?.addEventListener("pointerdown", () => clearHistoryPristine("chat2"));
$("#chat2msg")?.addEventListener("blur", keepChat2Draft);
addEventListener("pagehide", keepAllDrafts);
addEventListener("beforeunload", keepAllDrafts);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") keepAllDrafts(); });

const readerSent = new Map();
function withReader(text) {
  if (!S.chatView || !text.trim() || !S.attached) return text;
  const tabs = (S.pane.k === "review") && S.prefs.readernote !== false ? [...document.querySelectorAll("#doctabs .doctab")] : [];
  const code = (S.pane.k === "code") && S.prefs.readernote !== false ? codeTabs.map((t) => `${t.host !== hostOf(S.attached || "") ? `${t.host}:` : ""}${t.root}/${t.path}${t.key === codeShown ? " (showing)" : ""}${t.dirty ? " (unsaved edits)" : ""}`) : [];
  const note = tabs.length ? `[Deck: the reader beside this chat has open: ${tabs.map((t) =>
    t.classList.contains("on") ? `${t.title} (showing)` : t.title).join(", ")}]`
    : code.length ? `[Deck: the code editor beside this chat has open: ${code.join(", ")}]` : "";
  if ((readerSent.get(S.attached) ?? "") === note) return text;
  readerSent.set(S.attached, note);
  return note ? `${text.trim()}\n\n${note}` : text;
}

const attachBox = $("#attach");
function attachFromShelf(id, targetName = S.attached) {
  const it = shelfLive.find((x) => x.id === id);
  if (!it) return;
  const isMain = !targetName || targetName === S.attached;
  const list = isMain ? attachedItems : (sessionAttaches.get(targetName) || []);
  if (!isMain && !sessionAttaches.has(targetName)) sessionAttaches.set(targetName, list);
  const add = it.kind === "folder" ? shelfLive.filter((x) => x.folder === id) : [it];
  for (const x of add) if (!list.some((a) => a.id === x.id)) {
    const a = { ...x, open: false };
    list.push(a);
    if (x.cut) fullItem(x).then((f) => { a.text = f.text; delete a.cut; });
  }
  if (isMain) { renderAttached(); syncHasText(); }
  else if (targetName === sidePane.name) { renderChat2Attached(); syncChat2HasText(); }
}
async function uploadToChat(files, targetName = S.attached) {
  const isMain = !targetName || targetName === S.attached;
  let name = targetName;
  if (!name || (isMain ? !S.chatView : !sidePane.view)) return toast("Open a chat first");
  if (isDraft(name)) {
    const real = await materializeDraft(name, { text: "" });
    if (!real) return;
    name = real;
  }
  for (const f of files) {
    if (f.size > 30 * 1024 * 1024) { toast(`${f.name}: too big (30 MB at most)`); continue; }
    const row = { id: `up-${Date.now()}-${Math.random()}`, kind: "upload", open: false, title: `${f.name} (uploading…)`, text: "", fixed: true };
    const list = name === S.attached ? attachedItems : (sessionAttaches.get(name) || []);
    if (name !== S.attached) sessionAttaches.set(name, list);
    list.push(row);
    if (name === S.attached) { renderAttached(); syncHasText(); }
    else if (name === sidePane.name) { renderChat2Attached(); syncChat2HasText(); }
    try {
      const out = await api("POST", `/api/sessions/${encodeURIComponent(name)}/upload?name=${encodeURIComponent(f.name)}`, f);
      Object.assign(row, { title: out.name, fixed: false,
        text: `Uploaded to ${out.host}: ${out.path} (${out.size >= 1048576 ? (out.size / 1048576).toFixed(1) + " MB" : Math.ceil(out.size / 1024) + " KB"})` });
    } catch (e) {
      const cur = name === S.attached ? attachedItems : (sessionAttaches.get(name) || []);
      const idx = cur.indexOf(row);
      if (idx >= 0) cur.splice(idx, 1);
      toast(`${f.name}: ${e.message || "upload failed"}`);
    }
    if (name === S.attached) { renderAttached(); syncHasText(); }
    else if (name === sidePane.name) { renderChat2Attached(); syncChat2HasText(); }
  }
}
function pastedFiles(dt) {
  const files = [...(dt?.files || [])];
  const stamp = new Date().toISOString().slice(0, 19).replace(/[T:]/g, "-");
  return files.map((f, i) => /^image\.\w+$/.test(f.name) || !f.name
    ? new File([f], `pasted-${stamp}${files.length > 1 ? `-${i + 1}` : ""}.${(f.type.split("/")[1] || "png").replace("jpeg", "jpg")}`, { type: f.type })
    : f);
}
document.addEventListener("paste", (e) => {
  const files = pastedFiles(e.clipboardData);
  if (files.length && S.view === "term" && e.target.closest?.("#chat2pane") && sidePane.view && sidePane.name && !e.target.closest?.("dialog")) {
    e.preventDefault();
    uploadToChat(files, sidePane.name);
    return;
  }
  if (!files.length || !S.chatView || S.view !== "term" || e.target.closest?.("dialog, #shelf, #docpane, #codepane, #webpane")) return;
  e.preventDefault();
  uploadToChat(files);
});
$("#upbtn").onclick = (e) => openAttachPicker(e.currentTarget, paneCtx(false));
$("#upfile").onchange = (e) => { const files = [...e.target.files]; e.target.value = ""; uploadToChat(files); };
$("#chat2upbtn")?.addEventListener("click", (e) => openAttachPicker(e.currentTarget, paneCtx(true)));
$("#chat2upfile")?.addEventListener("change", (e) => { const files = [...e.target.files]; e.target.value = ""; uploadToChat(files, sidePane.name); });
const hasFiles = (e) => e.dataTransfer?.types.includes("Files") && $("#term").classList.contains("chat");
$("#term").addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); $("#term").classList.add("dropchat"); } });
$("#term").addEventListener("dragleave", (e) => { if (!e.currentTarget.contains(e.relatedTarget)) $("#term").classList.remove("dropchat"); });
$("#term").addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  $("#term").classList.remove("dropchat");
  uploadToChat([...e.dataTransfer.files]);
});
const hasChat2Files = (e) => e.dataTransfer?.types.includes("Files") && Boolean(sidePane.view && sidePane.name);
$("#chat2pane")?.addEventListener("dragover", (e) => { if (hasChat2Files(e)) { e.preventDefault(); $("#chat2pane").classList.add("dropchat"); } });
$("#chat2pane")?.addEventListener("dragleave", (e) => { if (!e.currentTarget.contains(e.relatedTarget)) $("#chat2pane").classList.remove("dropchat"); });
$("#chat2pane")?.addEventListener("drop", (e) => {
  if (!hasChat2Files(e)) return;
  e.preventDefault();
  $("#chat2pane").classList.remove("dropchat");
  uploadToChat([...e.dataTransfer.files], sidePane.name);
});

function renderAttachList(box, items, redraw) {
  if (!box) return;
  box.hidden = !items.length;
  box.replaceChildren(...items.map((it, i) => {
    const body = h("div", { class: "cprose attbody" });
    if (it.open) body.innerHTML = chatMarkdown(it.text);
    return h("div", { class: `att${it.open ? " open" : ""}` },
      h("div", { class: "atthead" },
        h("button", { type: "button", class: "atttoggle", onclick: () => { it.open = !it.open; redraw(); } },
          h("span", { class: `shelfkind k-${it.kind}` }, { nl: "NL", doc: "Doc", quote: "Quote", link: "Link", upload: "File" }[it.kind] || "Turn"), " ",
          it.title || it.text.split("\n")[0].slice(0, 120)),
        it.fixed ? null : h("button", { type: "button", class: "attx", "aria-label": "Remove", onclick: () => { items.splice(i, 1); redraw(); } }, "×")),
      it.open ? body : null);
  }));
}
const syncHasAttachments = () => { S.hasAttachments = hasAnyAttachments(); };
function renderAttached() { renderAttachList(attachBox, attachedItems, () => { renderAttached(); syncHasText(); }); syncHasAttachments(); }
function renderChat2Attached() {
  const items = sidePane.name ? (sessionAttaches.get(sidePane.name) || []) : [];
  renderAttachList($("#chat2attach"), items, () => { renderChat2Attached(); syncChat2HasText(); });
  syncHasAttachments();
}
function withAttachedItems(text, items, target) {
  if (!items.length) return text;
  const parts = items.map((it, i) => it.kind === "doc" ? docPart(it, i, target)
    : it.kind === "link" ? `## ${i + 1}. Pinned page: ${it.title}\n\n${it.url}${it.text ? `\n\n${it.text}` : ""}`
    : it.kind === "upload" ? `## ${i + 1}. File: ${it.title}\n\n${it.text}`
    : it.kind === "quote" ? `## ${i + 1}. Highlighted in ${it.from}\n\n${it.text.split("\n").map((l) => `> ${l}`).join("\n")}`
    : `## ${i + 1}. ${it.title || "Saved " + (it.kind === "nl" ? "reply" : "turn")}\n\n${it.text}`);
  return `${text.trim()}\n\n---\nAttached:\n\n${parts.join("\n\n")}`.trim();
}
function withAttached(text) {
  if (!S.chatView) return text;
  return withAttachedItems(text, attachedItems, S.attached);
}
/** @param {string | null} name */
const attachItemsOf = (name) => (!name || name === S.attached ? attachedItems : (sessionAttaches.get(name) || []));
function withAttachedFor(name, text) {
  const items = attachItemsOf(name);
  return withAttachedItems(text, items, name);
}
function docPart(it, i, target = S.attached) {
  const head = `## ${i + 1}. Document: ${it.title || it.file?.name || "untitled"}`;
  if (it.file && target && hostOf(target) === it.file.host) {
    return it.file.linked
      ? `${head}\n\nThe file: ${it.file.path}`
      : `${head}\n\nThe file: ${it.file.path}\nIts text: ${it.file.path}.txt`;
  }
  const cut = 100000;
  return `${head}\n\n${it.text.slice(0, cut)}${it.text.length > cut ? "\n\n(cut here: the rest is on the shelf)" : ""}`;
}
function attachQuote(item) {
  attachedItems = attachedItems.filter((a) => a.kind !== "quote");
  attachedItems.push(item);
  renderAttached();
  syncHasText();
}

export {
  attachFromShelf, attachQuote, cleanHistoryText, closeChat2Palette, closeMenu, editInBox, fillMenu, fitMsg,
  handleChat2HistoryKey, handleChat2PaletteKey, hasAnyAttachments, insertSkillIntoChat, invalidateSlashSkills,
  keepChat2Draft, migrateComposerKey, preloadModels, recordSentMessage, renderAttached, renderChat2Attached,
  resetHistoryNav, sessionAttaches, stopChat2Dictation, updateChat2Palette, useChat2Draft, useDraft, withAttachedFor,
  withMentions,
};
