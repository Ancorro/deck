// @ts-check
import {
  $, AGENT_NAME, AGENT_TYPES, AGENTS, api, clearSessionPatch, copyText, errText, getDraft, h, HOME_HOST, hostBase,
  hostOf, hostRow, isDraft, modelTitle, patchSession, poll, readJson, readKey, realName, renderList, S, toast, uiZoom,
  upsertSession, wide, writeJson,
} from "./01-core.js";
import { syncToolbarVisibility } from "./02-prefs.js";
import { loadTabTrash, materializeDraft, startAgent } from "./05-tabs.js";
import { VIA, openSession, say } from "./06-terminal.js";
import {
  ATTACHED, chatShell, dismissOpenBtw, hasOpenBtw, mainPane, parseContextPct, queueChatPayload, renderDraftStatus,
  reopenBtw, sendConnected, sendWaitingNow, setOptimisticWorking, setSendNowNext, sidePane, splitAttached, statusInfo,
  stripMentionNote, syncChat2HasText,
} from "./07-chat.js";
import { chatMarkdown } from "./08-markdown.js";
import { fullItem, loadShelf, shelfLive } from "./10-shelf.js";
import { codeShown, codeTabs } from "./12-code.js";
import { hostLabel, hostList, loadHosts, loadRecentModels, recordEffortUse, recordModelUse, tempLeft } from "./13-settings.js";
import { customSlashItems, runCustomCommand } from "./16-custom.js";

/** @typedef {import("./07-chat.js").ChatPane} ChatPane */
/** @typedef {import("./07-chat.js").StatusInfo} StatusInfo */
/** @typedef {{ key: ComposerKey; pane: ChatPane; name: string | null; view: ChatView | null; pop: HTMLElement | null; msgbar: HTMLElement | null; bar: HTMLElement | null; upfile: HTMLInputElement | null }} ComposerCtx */

const PANES = {
  main: { pop: "#msgmenu", msgbar: "#msgbar", bar: "#agentbar", upfile: "#upfile", ring: "#statusring", upbtn: "#upbtn",
    folderbtn: "#folderbtn", brainbtn: "#brainbtn", box: "#msg", slash: "#slashmenu", form: "#say", mic: "#mic", attach: "#attach" },
  chat2: { pop: "#chat2msgmenu", msgbar: "#chat2say .msgbar", bar: "#chat2bar", upfile: "#chat2upfile", ring: "#chat2statusring",
    upbtn: "#chat2upbtn", folderbtn: "#chat2folderbtn", brainbtn: "#chat2brainbtn", box: "#chat2msg", slash: "#chat2slashmenu", form: "#chat2say", mic: "#chat2mic", attach: "#chat2attach" },
};
/** @type {ComposerKey[]} */
const COMPOSER_KEYS = ["main", "chat2"];
const msgBox = /** @type {HTMLTextAreaElement} */ ($("#msg"));
const harnessEl = /** @type {HTMLElement} */ ($("#harness"));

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
/** @typedef {{ p: string; m: string }} RecentModel */
const MODEL_CMD_RE = /^\/model\s+([A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,255})\s*$/i;
const EFFORT_CMD_RE = /^\/(?:effort|thinking)\s+([a-z]+)\s*$/i;
const EFFORT_TOKEN_RE = /\b(off|minimal|low|medium|high|xhigh|max|ultra|persistent)\b/i;
const MODEL_EFFORT_RE = /-(low|medium|high|xhigh|max|ultra|persistent)$/i;
/** @param {string | undefined} type @param {string} value */
function parseEffortOption(type, value) {
  const allowed = AGENTS.find((a) => a.id === type)?.effort || [];
  if (!allowed.length) return "";
  const raw = String(value || "").trim().toLowerCase();
  if (allowed.includes(raw)) return raw;
  const tok = EFFORT_TOKEN_RE.exec(raw)?.[1]?.toLowerCase() || "";
  return allowed.includes(tok) ? tok : "";
}
/** @param {ModelGroup} entry @param {string} modelId */
function matchEntryModel(entry, modelId) {
  const lower = modelId.toLowerCase();
  if (entry.variants) return entry.variants.some((v) => v.model.toLowerCase() === lower);
  return entry.model.toLowerCase() === lower;
}
/** @param {Provider} prov @param {string} modelId */
function recordRecentModel(prov, modelId) {
  if (!prov.id || !modelId) return;
  const matched = groupProviderModels(prov.models).find((e) => matchEntryModel(e, modelId));
  const lower = modelId.toLowerCase();
  const drop = (/** @type {RecentModel} */ x) => x.p === prov.id
    && (matched ? matchEntryModel(matched, x.m) : x.m.toLowerCase() === lower);
  void recordModelUse(prov.id, modelId, drop);
}
/** @param {string} target @param {string} type @param {string} raw */
function cachedModel(target, type, raw) {
  const prov = getCachedProviders(hostBase(hostOf(target)))?.providers.find((p) => p.id === type);
  const lower = raw.toLowerCase();
  const model = prov?.models?.find((m) => (m.model || "").toLowerCase() === lower)?.model;
  return prov && model ? { prov, model } : null;
}
/** @param {string | null} target @param {string} text */
function recordTypedModel(target, text) {
  if (!target) return;
  const trimmed = text.trim();
  const sess = S.sessions.find((x) => x.name === target);
  if (!sess?.type || !AGENT_TYPES.includes(sess.type)) return;
  const em = EFFORT_CMD_RE.exec(trimmed);
  if (em) {
    const eff = parseEffortOption(sess.type, em[1]);
    if (eff) void recordEffortUse(sess.type, eff);
    return;
  }
  const match = MODEL_CMD_RE.exec(trimmed);
  if (!match) return;
  const hit = cachedModel(target, sess.type, match[1]);
  if (hit) recordRecentModel(hit.prov, hit.model);
  else void recordModelUse(sess.type, match[1]);
}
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
  recent: '<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="5.5"/><path d="M8 4.8v3.4l2.3 1.4"/></svg>',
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
const EFFORT_SHORT = { low: "L", medium: "M", high: "H", xhigh: "XH", max: "Max", ultra: "U", persistent: "P" };
const EFFORT_ORDER = ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"];
const EFFORT_RE = /\s*\((low|medium|high|xhigh|max|ultra|persistent)\)\s*$/i;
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

/** @typedef {{ rid: string; c: ComposerCtx; btn: HTMLElement; at: string; curType: string; curModel: string; curEffort: string; providers: Provider[]; ordered: Provider[]; favs: Set<string>; tab: string; query: string; focus: number; expanded: Set<string>; rows: { el: HTMLElement; pick: () => void }[]; hidden: number; choice?: ModelChoice; rail: HTMLElement; list: HTMLElement; foot: HTMLElement }} Picker */
/** @typedef {{ agent: string; model: string; reset: string; pick: (agent: string, model: string) => void }} ModelChoice */
/** @param {HTMLElement | null} msgbar @param {string} cmd */
const keyRaw = (msgbar, cmd) => /** @type {HTMLElement | null} */ (msgbar?.querySelector(`button[data-cmd="${cmd}"]`))?.dataset.raw || "";
const SEARCH_SVG = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="7" cy="7" r="4.6"/><path d="M10.6 10.6L14 14"/></svg>';

/** @param {HTMLElement} btn */
function resetPopLayers(btn) {
  if (S.menuReq?.btn === btn) { closeMenu(); return false; }
  showHarness(false);
  closeAllPalettes();
  closeMenu();
  return true;
}

/** @param {HTMLElement} btn @param {ComposerCtx} c */
async function openModelPicker(btn, c) {
  if (!resetPopLayers(btn)) return;
  const target = c.name, pop = c.pop;
  if (!target || !pop) { toast("No session open"); return; }
  const rid = `mp${Date.now()}`, at = hostBase(hostOf(target));
  claimMenu(btn, c, pop, { rid });
  pop.classList.add("mmpicker");
  pop.hidden = false;
  const cached = getCachedProviders(at);
  const providers = cached ? cached.providers : await loadProviders(at, pop);
  if (S.menuReq?.rid !== rid) return;
  mountPicker({ rid, c, btn, at, target, pop, providers, cachedAt: cached ? cached.at : 0 });
}
/** The efforts a model family offers, lowest first; empty until the model list has loaded. @param {string} agent @param {string} family */
function agentEfforts(agent, family) {
  const models = getCachedProviders("")?.providers.find((p) => p.id === agent)?.models || [];
  const group = groupProviderModels(models).find((g) => modelTitle(g.baseName).replace(/^Gemini /, "") === family);
  return (group?.variants || []).map((v) => v.effort);
}
/** @param {string} agent @param {string} model @param {string} at */
function catalogModel(agent, model, at) {
  const want = String(model || "").trim().toLowerCase();
  if (!want) return undefined;
  const catalog = getCachedProviders(at) || (at ? getCachedProviders("") : null);
  return catalog?.providers.find((p) => p.id === agent)?.models?.find((m) => (m.model || "").trim().toLowerCase() === want);
}
/** Effort levels listed by the cached catalog for one model. @param {string} agent @param {string} model @param {string} [at] @returns {string[]} */
function modelEfforts(agent, model, at = "") {
  const raw = catalogModel(agent, model, at)?.supportedReasoningEfforts;
  if (!Array.isArray(raw)) return [];
  return [...new Set(raw.map((x) => String(x?.reasoningEffort || "").trim().toLowerCase()).filter(Boolean))];
}
/** @param {string} agent @param {string} model */
function modelVariants(agent, model) {
  const models = getCachedProviders("")?.providers.find((p) => p.id === agent)?.models;
  return groupProviderModels(models).find((g) => g.variants?.some((v) => v.model === model))?.variants || [];
}
/** @param {string} agent @param {string} model */
function modelLabel(agent, model) {
  const known = getCachedProviders("")?.providers.find((p) => p.id === agent)?.models?.find((m) => m.model === model);
  return modelTitle(known?.displayName || model);
}
/** @param {string} agent @param {Provider[]} providers */
async function withAgentModels(agent, providers) {
  if (!agent || providers.some((p) => p.id === agent)) return providers;
  try {
    /** @type {{ data?: ModelInfo[] }} */
    const { data } = await apiAs("GET", `/api/models/${agent}`);
    return data?.length ? [...providers, { id: agent, name: AGENT_NAME[agent] || agent, models: data }] : providers;
  } catch { return providers; }
}
/** @param {HTMLElement} btn @param {ModelChoice} choice */
async function openModelChoice(btn, choice) {
  closeMenu();
  const dlg = $("#modeldlg"), pop = $("#modelpop"), rid = `mp${Date.now()}`, c = { ...paneCtx("main"), name: S.attached };
  claimMenu(btn, c, pop, { rid });
  pop.classList.add("mmpicker");
  pop.hidden = false;
  dlg.showModal();
  const cached = getCachedProviders("");
  const base = cached ? cached.providers : await loadProviders("", pop);
  const providers = await withAgentModels(choice.agent, base || []);
  if (S.menuReq?.rid !== rid) return;
  if (!providers.length) { pop.replaceChildren(h("div", { class: "mmnote" }, "Could not load models. Close this and try again.")); return; }
  const pk = newPicker({ rid, c, btn, at: "", target: "", providers, choice });
  showPicker(pk, pop);
  if (cached && Date.now() - cached.at >= MODELS_CLIENT_TTL) void refreshStalePicker(pk);
}
$("#modeldlg").addEventListener("close", () => { if (S.menuReq?.pop === $("#modelpop")) closeMenu(); });
$("#modeldlg").addEventListener("click", (e) => { if (e.target === $("#modeldlg")) closeMenu(); });
/** @param {{ rid: string; c: ComposerCtx; btn: HTMLElement; at: string; target: string; pop: HTMLElement; providers: Provider[] | null; cachedAt: number }} opt */
function mountPicker({ rid, c, btn, at, target, pop, providers, cachedAt }) {
  if (!providers?.length) { pop.classList.remove("mmpicker"); openMenu(btn); return; }
  const pk = newPicker({ rid, c, btn, at, target, providers });
  showPicker(pk, pop);
  if (cachedAt && Date.now() - cachedAt >= MODELS_CLIENT_TTL) void refreshStalePicker(pk);
}
/** @param {string} at @param {HTMLElement} pop */
function loadProviders(at, pop) {
  pop.replaceChildren(h("div", { class: "mmnote" }, "Loading models…"));
  placeMenu();
  return fetchProviders(at);
}
/** @param {{ rid: string; c: ComposerCtx; btn: HTMLElement; at: string; target: string; providers: Provider[]; choice?: ModelChoice }} from @returns {Picker} */
function newPicker({ rid, c, btn, at, target, providers, choice }) {
  /** @type {Picker} */
  const pk = { rid, c, btn, at, curType: S.sessions.find((x) => x.name === target)?.type || "",
    curModel: (keyRaw(c.msgbar, "/model") || c.bar?.dataset.model || "").toLowerCase(),
    curEffort: keyRaw(c.msgbar, "/effort").toLowerCase(), providers, ordered: [], favs: loadFavModels(), tab: "recent",
    query: "", focus: -1, expanded: new Set(), rows: [], hidden: 0,
    rail: h("div", { class: "mprail", role: "tablist", "aria-label": "Providers" }), list: h("div", { class: "mplist" }),
    foot: h("div", { class: "mpfoot", hidden: "" }) };
  if (choice) {
    pk.choice = choice;
    pk.curType = choice.agent;
    pk.curModel = choice.model.toLowerCase();
    pk.curEffort = MODEL_EFFORT_RE.exec(choice.model)?.[1].toLowerCase() || "";
    if (providers.some((p) => p.id === choice.agent)) pk.tab = choice.agent;
  }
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
  if (!pk.choice || wide.matches) search.focus();
}
/** @param {Picker} pk @param {Provider[]} list */
function setPickerProviders(pk, list) {
  const own = pk.ordered.find((p) => p.id === pk.curType);
  if (own && !list.some((p) => p.id === own.id)) list = [...list, own];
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
  if (arrowFocus(pk, e)) return;
  const row = pk.rows[pk.focus];
  if (e.key === "Enter" && row) { e.preventDefault(); row.pick(); }
}
/** @param {Picker | FolderPick} list */
function syncRowFocus(list) {
  if (list.focus >= list.rows.length) list.focus = list.rows.length - 1;
  list.rows.forEach((r, i) => r.el.classList.toggle("kbd", i === list.focus));
  if (list.focus >= 0) list.rows[list.focus]?.el.scrollIntoView({ block: "nearest" });
}
/** @param {Picker | FolderPick} list @param {KeyboardEvent} e */
function arrowFocus(list, e) {
  const n = list.rows.length;
  if (!n || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return false;
  e.preventDefault();
  list.focus = (e.key === "ArrowDown" ? list.focus + 1 : (list.focus <= 0 ? n : list.focus) - 1) % n;
  syncRowFocus(list);
  return true;
}
/** @param {Picker} pk */
function renderPicker(pk) {
  pk.rows = [];
  pk.hidden = 0;
  renderRail(pk);
  const q = pk.query.trim().toLowerCase(), nodes = pickerNodes(pk, q);
  if (!q && pk.choice?.reset && pk.tab === pk.curType) nodes.unshift(resetRow(pk, pk.choice));
  pk.list.replaceChildren(...(nodes.length ? nodes : [h("div", { class: "mmnote" }, "No matching models")]));
  syncRowFocus(pk);
  pk.foot.hidden = pk.hidden <= 0;
  if (pk.hidden > 0) pk.foot.textContent = `${pk.hidden} more — search to find`;
  placeMenu();
}
/** @param {Picker} pk @param {ModelChoice} choice */
function resetRow(pk, choice) {
  const pick = () => { closeMenu(); choice.pick(choice.agent, ""); };
  const row = h("div", { class: `mprow${choice.model ? "" : " active"}`, "data-pick": "1" },
    h("button", { type: "button", class: "mprowmain", onclick: pick }, h("span", { class: "mpname" }, choice.reset),
      choice.model ? "" : h("span", { class: "mpcheck", "aria-label": "Current model" }, "✓")));
  pk.rows.unshift({ el: row, pick });
  return row;
}
/** @param {Picker} pk */
function renderRail(pk) {
  /** @param {string} id @param {string} cls @param {string} title @param {string} label */
  const tab = (id, cls, title, label) => h("button", { type: "button", class: `mprailbtn${cls}`, title, "aria-label": label,
    onclick: () => { pk.tab = id; pk.focus = -1; renderPicker(pk); } }, providerSvg(id));
  pk.rail.replaceChildren(
    tab("recent", pk.tab === "recent" ? " on" : "", "Recently used", "Recently used"),
    tab("all", pk.tab === "all" ? " on" : "", "All providers", "All providers"),
    ...pk.ordered.map((p) => {
      const cur = p.id === pk.curType;
      return tab(p.id, `${pk.tab === p.id ? " on" : ""}${cur ? " cur" : ""}`, `${p.name}${cur ? " (current)" : ""}`, p.name);
    }),
  );
}
/** @param {Picker} pk @param {string} q @returns {HTMLElement[]} */
function pickerNodes(pk, q) {
  if (q) return searchNodes(pk, q);
  if (pk.tab === "recent") return recentNodes(pk);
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
const searchText = (p, e) => `${p.name} ${p.id} ${e.baseName} ${modelTitle(e.baseName)} ${e.model} ${(e.variants || []).map((v) => v.model).join(" ")}`.toLowerCase();
/** @param {Picker} pk @param {string} q */
function searchNodes(pk, q) {
  const nodes = [];
  let shown = 0;
  for (const p of pk.ordered.filter((x) => pk.tab === "recent" || pk.tab === "all" || pk.tab === x.id)) {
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
  return [staticHead("Favorites"), ...favs.map(({ p, e }) => makeRow(pk, p, e, { showProvTag: true }))];
}
/** @param {Picker} pk @returns {{ p: Provider; e: ModelGroup; m?: string }[]} */
function recentMatches(pk) {
  const byId = new Map(pk.ordered.map((p) => [p.id, { p, groups: groupProviderModels(p.models) }]));
  /** @type {{ p: Provider; e: ModelGroup; m?: string }[]} */
  const items = [];
  const seen = new Set();
  for (const r of loadRecentModels()) {
    const hit = byId.get(r.p);
    if (!hit) continue;
    const idx = hit.groups.findIndex((e) => matchEntryModel(e, r.m));
    if (idx < 0) continue;
    const key = `${hit.p.id}\0${idx}`;
    if (seen.has(key)) continue;
    seen.add(key);
    items.push({ p: hit.p, e: hit.groups[idx], m: r.m });
  }
  if (items.length) return items;
  const cur = byId.get(pk.curType);
  const curEntry = cur?.groups.find((e) => isCurrentEntry(pk, cur.p, e));
  return cur && curEntry ? [{ p: cur.p, e: curEntry }] : [];
}
/** @param {Picker} pk */
function recentNodes(pk) {
  const items = recentMatches(pk);
  const body = items.length
    ? items.map(({ p, e, m }) => makeRow(pk, p, e, { showProvTag: true, pickId: m }))
    : [h("div", { class: "mmnote" }, "Models you pick appear here.")];
  const more = h("button", { type: "button", class: "mpmore", onclick: () => { pk.tab = "all"; pk.focus = -1; renderPicker(pk); } },
    "Browse all models ›");
  return [staticHead("Recently used"), ...body, more];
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
  if (!target || target === normModel(prov.id) || target === normModel(prov.name)) return false;
  if (normModel(entry.baseName) === target) return true;
  if (!entry.variants) return normModel(entry.model) === target;
  return entry.variants.some((v) => {
    const m = normModel(v.model);
    return m === target || normModel(v.model.replace(MODEL_EFFORT_RE, "")) === target;
  });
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
/** @param {Picker} pk @param {ModelGroup} entry @param {string} [preferred] */
function resolvePickId(pk, entry, preferred) {
  if (!preferred || !entry.variants) return defaultVariant(pk, entry);
  const hit = entry.variants.find((v) => v.model.toLowerCase() === preferred.toLowerCase());
  return hit ? hit.model : defaultVariant(pk, entry);
}
/** @param {Picker} pk @param {Provider} prov @param {ModelGroup} entry @param {{ showProvTag?: boolean; pickId?: string }} [opts] */
function makeRow(pk, prov, entry, opts = {}) {
  const pickId = resolvePickId(pk, entry, opts.pickId), key = favKey(pk, prov, entry), isFav = pk.favs.has(key);
  const active = isCurrentEntry(pk, prov, entry), favLabel = isFav ? "Remove favorite" : "Pin to favorites";
  const pick = () => pickModel(pk, prov, pickId);
  const row = h("div", { class: `mprow${active ? " active" : ""}`, "data-pick": "1" },
    h("button", { type: "button", class: "mprowmain", title: pickId, onclick: pick },
      providerSvg(prov.id),
      h("span", { class: "mpname" }, modelTitle(entry.baseName)),
      opts.showProvTag ? h("span", { class: "mpprovtag" }, prov.name) : "",
      active ? h("span", { class: "mpcheck", "aria-label": "Current model" }, "✓") : ""),
    entry.variants ? effortButtons(pk, prov, entry, { active, pickId: opts.pickId }) : "",
    h("button", { type: "button", class: `mpstar${isFav ? " on" : ""}`, title: favLabel, "aria-label": favLabel,
      onclick: (/** @type {Event} */ e) => { e.stopPropagation(); toggleSet(pk.favs, key); saveFavModels(pk.favs); renderPicker(pk); },
    }, isFav ? "★" : "☆"));
  pk.rows.push({ el: row, pick });
  return row;
}
/** @param {Picker} pk @param {Provider} prov @param {ModelGroup} entry @param {{ active: boolean; pickId?: string }} opts */
function effortButtons(pk, prov, { baseName, variants }, { active, pickId = "" }) {
  const savedLow = pickId.toLowerCase();
  return h("span", { class: "mpefforts" }, ...(variants || []).map((v) => {
    const on = active && (pk.curEffort === v.effort || pk.curModel === v.model.toLowerCase());
    const saved = Boolean(!active && savedLow && v.model.toLowerCase() === savedLow);
    return h("button", { type: "button", class: `mpeff${on ? " on" : ""}${saved ? " saved" : ""}`,
      title: `${modelTitle(baseName)} (${v.effort})${saved ? " — recent" : ""}`,
      onclick: (/** @type {Event} */ e) => { e.stopPropagation(); pickModel(pk, prov, v.model); },
    }, EFFORT_SHORT[v.effort] || v.effort[0].toUpperCase());
  }));
}
/** @param {Picker} pk @param {Provider} prov @param {string} modelId */
function pickModel(pk, prov, modelId) {
  if (pk.choice) { closeMenu(); pk.choice.pick(prov.id, modelId); return; }
  recordRecentModel(prov, modelId);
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
  const d = getDraft(target);
  const label = draftLabel(d, prov);
  const supported = modelEfforts(prov.id, modelId, hostBase(hostOf(target)));
  const dropEffort = prov.id !== curType || MODEL_EFFORT_RE.test(modelId)
    || Boolean(d?.effort && supported.length && !supported.includes(d.effort.toLowerCase()));
  patchSession(target, {
    type: prov.id, model: modelId || "", label,
    ...(dropEffort ? { effort: "" } : {}),
  });
  renderDraftStatus(target);
}
/** @param {Provider} prov */
function recordDefaultModel(prov) {
  const model = S.prefs.model?.[prov.id] || "";
  if (model) void recordModelUse(prov.id, model);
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
    if (!modelId) recordDefaultModel(prov);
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
  if (!resetPopLayers(btn)) return;
  const info = statusInfo(c.view), pop = c.pop;
  if (!info || !pop) return;
  claimMenu(btn, c, pop, { rid: `st${Date.now()}` });
  pop.classList.add("mmstatus");
  const compact = h("button", { type: "button", class: "stbtn", onclick: () => { closeMenu(); sendOrToast(c, "/compact"); } }, "Compact");
  pop.replaceChildren(...statusRows(info, keyRaw(c.msgbar, "/effort").toLowerCase()), h("div", { class: "stacts" }, compact));
  pop.hidden = false;
  placeMenu();
}

/** @typedef {{ c: ComposerCtx; target: string; rid: string; pop: HTMLElement; open: boolean; loading: boolean; query: string; wrap: HTMLElement; search: HTMLInputElement; list: HTMLElement; badge: HTMLElement }} ShelfPick */
/** @param {HTMLElement} btn @param {ComposerCtx} c */
function openAttachPicker(btn, c) {
  if (!resetPopLayers(btn)) return;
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
  if (!resetPopLayers(btn)) return;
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
    ...(cur?.type === "codex" ? [item("Fork chat", () => void forkChat(target))] : []),
    item("Restart", () => void restartSession(target)),
    item("Copy text", () => void copySessionText(target)),
    ...(canMoveHost(cur) ? [item("Move host", () => void openMoveHostFor(target))] : []),
  );
  pop.hidden = false;
  placeMenu();
}
/** @param {HTMLElement} btn */
function resumeAnchor(btn) {
  const b = h("button", { type: "button" });
  b.dataset.cmd = "/resume";
  b.getBoundingClientRect = () => btn.getBoundingClientRect();
  return b;
}
/** @param {string | null} target */
async function toggleBrain(target) {
  const s = S.sessions.find((x) => x.name === target);
  if (!target || !s) { toast("No session open"); return; }
  const on = !s.brain, starting = s.commitPromise;
  patchSession(target, { brain: on });
  if (s.draft && !starting) return;
  const real = starting ? await starting : target;
  if (!real) return;
  if (starting) patchSession(real, { brain: on });
  try {
    await api("PUT", `/api/sessions/${encodeURIComponent(real)}/brain`, { on });
    toast(on ? "Second brain attached from your next message" : "Second brain detached from your next message");
  } catch (e) { clearSessionPatch(real); toast(errText(e)); }
}
for (const key of COMPOSER_KEYS) {
  $(PANES[key].brainbtn)?.addEventListener("click", () => void toggleBrain(paneCtx(key).name));
  const ring = $(PANES[key].ring), up = $(PANES[key].upbtn), fb = $(PANES[key].folderbtn);
  ring?.addEventListener("click", () => openStatusPopover(ring, paneCtx(key)));
  up?.addEventListener("click", () => openAttachPicker(up, paneCtx(key)));
  fb?.addEventListener("click", () => openFolderPicker(fb, paneCtx(key)));
}
const chat2Harness = $("#chat2harnessbtn");
chat2Harness?.addEventListener("click", () => openChat2Harness(chat2Harness));

/** @typedef {{ default: string; recent: string[]; projects: string[] }} HostFolders */
/** @typedef {{ rid: string; c: ComposerCtx; target: string; draft: boolean; cur: string; folders: HostFolders; query: string; focus: number; rows: { el: HTMLElement; pick: () => void }[]; list: HTMLElement }} FolderPick */
/** @type {Map<string, HostFolders>} */
const folderCache = new Map();
/** @param {string} p */
const pathLeaf = (p) => p.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p;
/** @param {string} p */
const pathDir = (p) => {
  const clean = p.replace(/[\\/]+$/, "");
  const i = Math.max(clean.lastIndexOf("/"), clean.lastIndexOf("\\"));
  return i > 0 ? clean.slice(0, i) : "";
};
/** @param {string} at @returns {Promise<HostFolders>} */
async function fetchHostFolders(at) {
  const res = /** @type {Partial<HostFolders>} */ (await api("GET", `${at}/api/folders`));
  const out = {
    default: String(res.default || "~/work"),
    recent: Array.isArray(res.recent) ? res.recent.map(String) : [],
    projects: Array.isArray(res.projects) ? res.projects.map(String) : [],
  };
  folderCache.set(at, out);
  return out;
}
/** @param {FolderPick} fp @param {string} path */
async function pickFolderPath(fp, path) {
  const v = path.trim();
  if (!v) return;
  closeMenu();
  if (fp.draft) {
    patchSession(fp.target, { cwd: v, folder: v });
    renderDraftStatus(fp.target);
    return;
  }
  try {
    await api("PUT", `/api/sessions/${encodeURIComponent(fp.target)}/project`, { folder: v });
    toast(`Folder: ${pathLeaf(v)}`);
    void poll();
  } catch (err) { toast(errText(err)); }
}
/** @param {FolderPick} fp @param {string} path */
function startInFolder(fp, path) {
  const cur = S.sessions.find((x) => x.name === fp.target);
  closeMenu();
  startAgent({
    type: cur?.type && AGENT_TYPES.includes(cur.type) ? cur.type : S.prefs.agent,
    host: hostOf(fp.target),
    cwd: path,
    pane: fp.c.key === "chat2" ? "chat2" : "",
  });
}
/** @param {FolderPick} fp @param {string} path @param {string} [label] */
function folderRowEl(fp, path, label = "") {
  const active = fp.cur.toLowerCase() === path.toLowerCase();
  const main = h("button", { type: "button", class: "mmitem", title: path, onclick: () => void pickFolderPath(fp, path) },
    h("span", { class: "mmitemname" }, label || pathLeaf(path)),
    h("span", { class: "mmitemsub" }, pathDir(path) || path));
  const row = h("div", { class: `fprow${active ? " active" : ""}` }, main,
    fp.draft ? "" : h("button", { type: "button", class: "fpnew", title: `New chat in ${path}`, onclick: () => startInFolder(fp, path) }, "+ New"));
  fp.rows.push({ el: row, pick: () => void pickFolderPath(fp, path) });
  return row;
}
/** @param {FolderPick} fp @param {string} title @param {string[]} paths @returns {HTMLElement[]} */
function folderSection(fp, title, paths) {
  if (!paths.length) return [];
  return [h("div", { class: "mmgroup" }, title), ...paths.map((p) => folderRowEl(fp, p))];
}
/** @param {FolderPick} fp @param {string} q */
function folderNodes(fp, q) {
  const f = fp.folders, match = (/** @type {string} */ p) => !q || p.toLowerCase().includes(q);
  const top = [...new Set([f.default, ...f.recent].filter(Boolean))].filter(match);
  const topSet = new Set(top.map((p) => p.toLowerCase()));
  const projs = f.projects.filter((p) => !topSet.has(p.toLowerCase()) && match(p)).slice(0, q ? 40 : 25);
  const nodes = [...folderSection(fp, "Recent & default", top), ...folderSection(fp, "Projects", projs)];
  if (q && /^([~/]|[A-Za-z]:[\\/])/.test(fp.query.trim()) && !topSet.has(q) && !projs.some((p) => p.toLowerCase() === q)) {
    nodes.unshift(folderRowEl(fp, fp.query.trim(), `Use ${fp.query.trim()}`));
  }
  return nodes.length ? nodes : [h("div", { class: "mmnote" }, "No matching folders — type a full path")];
}
/** @param {FolderPick} fp */
function renderFolderPicker(fp) {
  fp.rows = [];
  fp.list.replaceChildren(...folderNodes(fp, fp.query.trim().toLowerCase()));
  syncRowFocus(fp);
  placeMenu();
}
/** @param {FolderPick} fp @param {KeyboardEvent} e */
function folderKey(fp, e) {
  if (arrowFocus(fp, e) || e.key !== "Enter") return;
  e.preventDefault();
  const row = fp.rows[fp.focus] || fp.rows[0];
  if (row) row.pick();
  else if (fp.query.trim()) void pickFolderPath(fp, fp.query.trim());
}
/** @param {FolderPick} fp @param {HTMLElement} pop */
function showFolderPicker(fp, pop) {
  const search = h("input", { class: "mmsearch", type: "search", placeholder: "Filter projects or enter path…", autocomplete: "off" });
  search.oninput = () => { fp.query = search.value; fp.focus = fp.query.trim() ? 0 : -1; renderFolderPicker(fp); };
  search.onkeydown = (e) => folderKey(fp, e);
  const wtBox = h("input", { type: "checkbox" });
  wtBox.checked = Boolean(getDraft(fp.target)?.worktree);
  wtBox.onchange = () => { patchSession(fp.target, { worktree: wtBox.checked }); renderDraftStatus(fp.target); };
  const wtRow = fp.draft ? h("label", { class: "fpwt" }, wtBox, "Start in a new Git worktree") : "";
  const foot = h("div", { class: "fpfoot" },
    h("span", {}, fp.draft ? "Applies when chat starts" : "Updates project & Code folder"),
    h("button", { type: "button", onclick: () => { closeMenu(); openProjectFor(fp.target); } }, "Custom…"));
  pop.replaceChildren(search, wtRow, fp.list, foot);
  renderFolderPicker(fp);
  search.focus();
}
/** @param {string} rid @param {ComposerCtx} c @param {string} target @param {HostFolders | undefined} cached @returns {FolderPick} */
function newFolderPick(rid, c, target, cached) {
  const sess = S.sessions.find((x) => x.name === target);
  const folders = cached || { default: S.prefs.folder || "~/work", recent: [], projects: [] };
  const cur = sess?.folder || sess?.cwd || folders.default;
  return { rid, c, target, draft: isDraft(target), cur, folders, query: "", focus: -1, rows: [], list: h("div", { class: "mmlist" }) };
}
/** @param {FolderPick} fp @param {HTMLElement} pop @param {string} at @param {boolean} hadCache */
async function refreshFolderPicker(fp, pop, at, hadCache) {
  try {
    const fresh = await fetchHostFolders(at);
    if (S.menuReq?.rid !== fp.rid) return;
    fp.folders = fresh;
    if (!hadCache) showFolderPicker(fp, pop);
    else renderFolderPicker(fp);
  } catch (err) {
    if (S.menuReq?.rid === fp.rid && !hadCache) { pop.replaceChildren(h("div", { class: "mmnote" }, errText(err))); placeMenu(); }
  }
}
/** @param {HTMLElement} btn @param {ComposerCtx} c */
function openFolderPicker(btn, c) {
  if (!resetPopLayers(btn)) return;
  const target = c.name, pop = c.pop;
  if (!target || !pop) { toast("No session open"); return; }
  const rid = `fp${Date.now()}`, at = hostBase(hostOf(target));
  claimMenu(btn, c, pop, { rid });
  pop.classList.add("mmwide");
  pop.hidden = false;
  const cached = folderCache.get(at);
  const fp = newFolderPick(rid, c, target, cached);
  if (cached) showFolderPicker(fp, pop);
  else { pop.replaceChildren(h("div", { class: "mmnote" }, "Loading folders…")); placeMenu(); }
  void refreshFolderPicker(fp, pop, at, Boolean(cached));
}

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
/** @param {string} key @param {EventOf<"menu">} ev @param {string[]} options */
function cacheMenu(key, ev, options) {
  if (!options.length) return;
  const entry = { title: ev.title || "", options: [...options], at: Date.now() };
  menuCache.set(key, entry);
  const all = readStoredMenus();
  all[key] = entry;
  dropOldest(all, 48);
  writeJson(MENU_CACHE_KEY, all);
}
/** @param {MenuReq} req @param {string} o */
function recordMenuEffort(req, o) {
  if ((req.cmd !== "/effort" && req.cmd !== "/thinking") || !req.target) return;
  const sess = S.sessions.find((x) => x.name === req.target);
  if (!sess?.type || !AGENT_TYPES.includes(sess.type)) return;
  const eff = parseEffortOption(sess.type, o);
  if (eff) void recordEffortUse(sess.type, eff);
}
/** @param {MenuReq} req @param {string} o */
function pickMenuOption(req, o) {
  const v = req.view || S.chatView;
  if (!req.liveId) pendingMenuPicks.set(req.rid, { value: o, cacheKey: req.cacheKey, view: v, at: Date.now() });
  else if (!queueChatPayload(v, { t: "answer", id: req.liveId, value: o })) { toast("Chat not connected yet"); return; }
  recordMenuEffort(req, o);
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
/** @param {Session | null | undefined} draft @param {string} target */
function draftEffortLevels(draft, target) {
  if (!draft?.type) return [];
  const { type } = draft;
  const model = draft.model || S.prefs.model?.[type] || "";
  return effortLevels(type, model, hostBase(hostOf(target)));
}
/** @param {string} type @param {string} model @param {string} [at] */
function effortLevels(type, model, at = "") {
  const byModel = modelEfforts(type, model, at);
  return byModel.length ? byModel : AGENTS.find((a) => a.id === type)?.effort || [];
}
/** @param {HTMLElement} btn @param {ComposerCtx} c @param {HTMLElement} pop */
function openDraftEffort(btn, c, pop) {
  const target = c.name || "", rid = `dm${Date.now()}`;
  claimMenu(btn, c, pop, { rid, cacheKey: "", liveId: null, answered: true });
  pop.dataset.sig = "";
  const pick = (/** @type {string} */ lvl) => { patchSession(target, { effort: lvl }); renderDraftStatus(target); closeMenu(); };
  const render = () => {
    const levels = draftEffortLevels(getDraft(target), target);
    pop.replaceChildren(...(levels.length
      ? [h("div", { class: "mmtitle" }, "Effort"), ...levels.map((lvl) => h("button", { type: "button", onclick: () => pick(lvl) }, lvl))]
      : [h("div", { class: "mmnote" }, "No effort options for this agent")]));
    pop.hidden = false;
    placeMenu();
  };
  render();
  const at = hostBase(hostOf(target));
  if (!getCachedProviders(at)) void fetchProviders(at).then(() => { if (S.menuReq?.rid === rid) render(); });
}
/** @param {HTMLElement} btn @param {ComposerCtx} c @param {HTMLElement} pop @param {string} cmd */
function openAgentMenu(btn, c, pop, cmd) {
  const rid = `m${Date.now()}`, target = c.name, v = c.view;
  /** @type {OutMsg} */
  const payload = { t: "menu", text: cmd, rid };
  if (!queueChatPayload(v, payload)) { toast("Chat not connected yet"); return; }
  const cacheKey = menuCacheKey(cmd, target);
  const req = claimMenu(btn, c, pop, { rid, cmd, cacheKey, liveId: null, answered: false });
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
  pop.replaceChildren(h("div", { class: "mmnote" }, "No answer: Session → Restart gives this chat the menus"));
  placeMenu();
}
/** @param {string[]} options @param {string} want */
const matchOption = (options, want) => options.find((o) => o === want) || options.find((o) => o.trim() === want.trim());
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
  if ($("#modeldlg").open) $("#modeldlg").close();
}

/** @param {boolean} on */
function showHarness(on) {
  if (on) { closeMenu(); closeSlash(); }
  const curType = S.sessions.find((x) => x.name === S.attached)?.type || "";
  const isOrch = curType === "agy" && Boolean(S.chatView?.orchestrator);
  syncToolbarVisibility(document.querySelectorAll("#harness .chatonly"), Boolean(S.chatView), curType, isOrch);
  const fork = $("#forkchat");
  if (fork) fork.hidden = curType !== "codex";
  const sampling = $("#sampling");
  if (sampling) sampling.hidden = curType !== "opencode";
  harnessEl.hidden = !on;
  $("#harnessbtn")?.setAttribute("aria-expanded", String(on));
}
const harnessBtn = $("#harnessbtn");
if (harnessBtn) harnessBtn.onclick = () => showHarness(Boolean(harnessEl.hidden));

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
    /** @type {{ sampling?: Record<string, Record<string, string | number> | undefined> }} */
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
sampForm.onsubmit = (/** @type {SubmitEvent} */ e) => { e.preventDefault(); /** @type {HTMLElement | null} */ (document.activeElement)?.blur(); };
$("#sampclose")?.addEventListener("click", () => sampDlg.close());

const projDlg = /** @type {HTMLDialogElement} */ ($("#projdlg"));
const projForm = /** @type {HTMLFormElement} */ ($("#projform"));
const projErr = /** @type {HTMLElement} */ ($("#projerr"));
const projInput = /** @type {HTMLInputElement} */ (projForm.querySelector('[name="project"]'));
/** @param {string | null} target */
function openProjectFor(target) {
  showHarness(false);
  if (!target) return;
  /** @type {(string | undefined)[]} */
  const pinned = shelfLive.filter((x) => x.main).map((x) => x.project);
  const known = new Set([...S.sessions.map((s) => s.project), ...pinned].flatMap((p) => (p ? [p] : [])));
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
    renderDraftStatus(target);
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
projForm.onsubmit = (/** @type {SubmitEvent} */ e) => { e.preventDefault(); void saveProject(projInput.value); };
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
  renderList(moveList, others.map((x) => hostRow({ title: x.name, sub: [x.aka, x.temp ? `temporary, ${tempLeft(x.name)}` : ""].filter(Boolean).join(" · ") || null, onclick: () => void moveTo(x.name, s.name) })), "No other hosts.");
  moveDlg.showModal();
}
const pendingForks = new Set();
/** @param {string | null} target */
async function forkChat(target) {
  showHarness(false);
  if (!target || isDraft(target)) return toast("Send a message first");
  if (pendingForks.has(target)) return;
  pendingForks.add(target);
  toast("Forking chat…");
  try {
    /** @type {{ session: string }} */
    const { session } = await api("POST", `/api/sessions/${encodeURIComponent(target)}/fork`);
    await poll();
    openSession(target.slice(0, target.lastIndexOf("/") + 1) + session);
  } catch (e) { toast(errText(e)); }
  finally { pendingForks.delete(target); }
}
for (const [id, run] of /** @type {const} */ ([["#forkchat", forkChat], ["#restartagent", restartSession], ["#copytext", copySessionText], ["#movesess", openMoveHostFor]])) {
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

const MENU_KEEPERS = "#modeldlg, #msgmenu, #chat2msgmenu, .msgbar button[data-cmd], #upbtn, #chat2upbtn, #statusring, #chat2statusring, #chat2harnessbtn";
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
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape") return;
  if ($("#modeldlg").open) ev.preventDefault();
  closeTopLayer();
});

const SLASH_SKILLS_KEY = "deck-slash-skills";
/** @type {SlashItem[]} */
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
  { name: "plan", desc: "Step-by-step planning mode", agents: ["agy", "claude", "codex", "opencode"] },
  { name: "goal", desc: "Autonomous long-running goal mode", agents: ["agy", "claude", "codex"] },
  { name: "grill-me", desc: "Interactive design interview to align on a plan", agents: ["agy"] },
  { name: "boost", desc: "Deep thinking, multiple perspectives, and rigorous verification", agents: ["agy"] },
  { name: "learn", desc: "Persist a correction or setup behavior for future tasks", agents: ["agy"] },
  { name: "schedule", desc: "Set a one-time timer or recurring cron schedule", agents: ["agy"] },
  { name: "browser", desc: "Web browsing and interactive web app tasks", agents: ["agy"] },
  { name: "teamwork", desc: "Coordinate a team of autonomous agents", agents: ["agy"] },
  { name: "planner", desc: "Choose Orchestrator planner model", agents: ["agy"], menu: true },
  { name: "executor", desc: "Choose Orchestrator executor model", agents: ["agy"], menu: true },
];
/** @param {string} name */
const isBuiltInCommand = (name) => SLASH_COMMANDS.some((c) => c.name === name);
const SLASH_WORKFLOWS_KEY = "deck-slash-workflows";
const WORKFLOW_TTL = 60e3;
const WORKFLOW_EMPTY_TTL = 5e3;
/** @typedef {{ id: string; name: string; description?: string; category?: string; nodeCount?: number; edgeCount?: number; file?: string; host?: string; runHost?: string }} FlowSpecWorkflow */
/** @type {FlowSpecWorkflow[]} */
let slashWorkflows = readJson(SLASH_WORKFLOWS_KEY, /** @type {FlowSpecWorkflow[]} */ ([]));
if (!Array.isArray(slashWorkflows)) slashWorkflows = [];
let slashWorkflowsLoadedAt = 0;
/** @type {Promise<void> | null} */
let slashWorkflowsInflight = null;
/** @type {SlashItem[]} */
let slashSkills = readJson(SLASH_SKILLS_KEY, /** @type {SlashItem[]} */ ([]));
if (!Array.isArray(slashSkills)) slashSkills = [];
let slashLoadedAt = 0;
/** @type {Promise<void> | null} */
let slashInflight = null;
/** @typedef {{ mode: "" | "slash" | "mention"; items: PaletteItem[]; idx: number; range: MentionRange | null }} PaletteState */
/** @typedef {{ q: string; start: number; end: number }} MentionRange */
/** @returns {PaletteState} */
const emptyPalette = () => ({ mode: "", items: [], idx: 0, range: null });
/** @type {Record<ComposerKey, PaletteState>} */
const paletteState = { main: emptyPalette(), chat2: emptyPalette() };
function invalidateSlashSkills() {
  slashLoadedAt = 0;
  slashWorkflowsLoadedAt = 0;
  try { localStorage.removeItem(SLASH_SKILLS_KEY); localStorage.removeItem(SLASH_WORKFLOWS_KEY); } catch { return; }
}
/** @param {ComposerKey} key */
function paletteWanted(key) {
  const box = boxOf(key);
  if (!$(PANES[key].slash)?.hidden) return true;
  if (document.activeElement !== box || !box) return false;
  const head = box.value.slice(0, box.selectionStart ?? box.value.length);
  return /(?:^|[\s(\[])\/[a-z0-9_-]*$/i.test(head);
}
/** @param {string | null} target @returns {string[]} */
function peerWorkflowHosts(target) {
  const seen = new Set();
  /** @type {string[]} */
  const out = [];
  for (const name of [target ? hostOf(target) : "", ...S.hostsSeen.filter((h) => h.online !== false).map((h) => h.name)]) {
    if (!name || name === HOME_HOST || seen.has(name)) continue;
    seen.add(name);
    out.push(name);
  }
  return out;
}
/** @param {string} host @returns {Promise<FlowSpecWorkflow[]>} */
async function fetchHostWorkflows(host) {
  try {
    /** @type {{ workflows?: FlowSpecWorkflow[] }} */
    const res = await apiAs("GET", `${hostBase(host)}/api/flowspec/workflows?local=1`);
    if (!Array.isArray(res.workflows)) return [];
    return res.workflows.map((wf) => (wf.host ? wf : { ...wf, host }));
  } catch { return []; }
}
/** @param {string | null} target @returns {Promise<FlowSpecWorkflow[]>} */
async function fetchPeerWorkflows(target) {
  /** @type {Map<string, FlowSpecWorkflow>} */
  const found = new Map();
  for (const host of peerWorkflowHosts(target)) {
    for (const wf of await fetchHostWorkflows(host)) {
      const key = (wf.id || "").toLowerCase();
      if (key && !found.has(key)) found.set(key, wf);
    }
  }
  return [...found.values()].sort((a, b) => a.name.localeCompare(b.name));
}
/** @param {string | null} [target] */
async function loadSlashWorkflows(target = null) {
  try {
    /** @type {{ workflows?: FlowSpecWorkflow[] }} */
    const res = await apiAs("GET", "/api/flowspec/workflows");
    if (!Array.isArray(res.workflows)) return;
    const list = res.workflows.length ? res.workflows : await fetchPeerWorkflows(target);
    slashWorkflows = list;
    slashWorkflowsLoadedAt = list.length ? Date.now() : Date.now() - (WORKFLOW_TTL - WORKFLOW_EMPTY_TTL);
    writeJson(SLASH_WORKFLOWS_KEY, slashWorkflows);
    for (const key of COMPOSER_KEYS) if (paletteWanted(key)) updatePalette(key);
  } catch { return; }
}
/** @param {string | null} [target] */
function refreshSlashWorkflows(target = null) {
  if (slashWorkflowsInflight || Date.now() - slashWorkflowsLoadedAt < WORKFLOW_TTL) return;
  slashWorkflowsInflight = loadSlashWorkflows(target).finally(() => { slashWorkflowsInflight = null; });
}
async function loadSlashSkills() {
  try {
    /** @type {{ skills?: SlashItem[] }} */
    const res = await apiAs("GET", "/api/skills?all=1");
    if (!Array.isArray(res.skills)) return;
    slashSkills = res.skills;
    slashLoadedAt = Date.now();
    writeJson(SLASH_SKILLS_KEY, slashSkills);
    for (const key of COMPOSER_KEYS) if (paletteWanted(key)) updatePalette(key);
  } catch { return; }
}
function refreshSlashSkills() {
  if (slashInflight || Date.now() - slashLoadedAt < 60e3) return;
  slashInflight = loadSlashSkills().finally(() => { slashInflight = null; });
}
/** @param {ComposerKey} key */
const boxOf = (key) => /** @type {HTMLTextAreaElement | null} */ ($(PANES[key].box));
/** @param {ComposerKey} key */
const paneOf = (key) => (key === "main" ? mainPane : sidePane);
/** @param {ComposerKey} key */
function closePalette(key) {
  const pop = $(PANES[key].slash);
  if (pop) pop.hidden = true;
  paletteState[key] = emptyPalette();
}
function closeAllPalettes() { closePalette("main"); closePalette("chat2"); }
const closeSlash = () => closePalette("main");
const closeChat2Palette = () => closePalette("chat2");
/** @param {string} val @param {number} caret @returns {MentionRange | null} */
function findMentionQuery(val, caret) {
  const head = val.slice(0, caret);
  const m = /(?:^|[\s(\[])@([^\s@]*)$/.exec(head);
  if (!m) return null;
  return { q: m[1], start: caret - m[1].length - 1, end: caret };
}
/** @param {Session} s @param {string} curHost */
function mentionHandle(s, curHost) {
  const r = realName(s.name);
  return s.host && curHost && s.host !== curHost ? `${s.host}/${r}` : r;
}
/** @param {Session} s */
function liveRank(s) {
  if (s.offline) return 2;
  return s.running ? 0 : 1;
}
/** @param {Session} s */
function liveNote(s) {
  if (s.offline) return "offline";
  return s.state === "working" ? "working" : "";
}
/** @param {Session} s */
const sessionFolder = (s) => (s.project || s.cwd || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
/** @param {string | null} targetSession */
const mentionPool = (targetSession) => S.sessions.filter((s) => !s.draft && !isDraft(s.name) && s.name !== targetSession);
/** @param {string | null} targetSession @param {string} query @returns {MentionItem[]} */
function mentionCandidates(targetSession, query) {
  const q = query.toLowerCase();
  const curHost = hostOf(targetSession || "") || HOME_HOST;
  const list = mentionPool(targetSession);
  const multiHost = new Set(list.map((s) => s.host)).size > 1;
  const rows = list.map((s) => mentionRow(s, { curHost, multiHost, q })).filter((r) => r !== null);
  rows.sort((a, b) => {
    for (let i = 0; i < a.rank.length; i++) if (a.rank[i] !== b.rank[i]) return a.rank[i] - b.rank[i];
    return a.item.handle.localeCompare(b.item.handle);
  });
  return rows.slice(0, 24).map((r) => r.item);
}
/** @param {Session} s @param {string} curHost */
function mentionWords(s, curHost) {
  const handle = mentionHandle(s, curHost);
  return { handle, title: s.title || s.label || handle, folder: sessionFolder(s), agent: AGENT_NAME[s.type] || s.type,
    hostName: s.host ? String(hostLabel(s.host)) : "" };
}
/** @param {Session} s @param {{ curHost: string; multiHost: boolean; q: string }} ctx */
function mentionRow(s, { curHost, multiHost, q }) {
  const { handle, title, folder, agent, hostName } = mentionWords(s, curHost);
  const hay = [handle, realName(s.name), s.name, title, s.label, s.type, agent, s.host, hostName, folder].join(" ").toLowerCase();
  if (q && !hay.includes(q)) return null;
  const prefix = Number(!handle.toLowerCase().startsWith(q) && !title.toLowerCase().startsWith(q));
  const desc = folder && !title.toLowerCase().includes(folder.toLowerCase()) ? `${title} · ${folder}` : title;
  const source = [agent, multiHost ? hostName : "", liveNote(s)].filter(Boolean).join(" · ");
  /** @type {MentionItem} */
  const item = { kind: "session", session: s, name: handle, handle, desc, source };
  return { item, rank: [liveRank(s), Number(s.type === "terminal"), prefix, Number(s.host !== curHost), -(s.created || 0)] };
}
const NO_MENTION_CMDS = /^\/(?:btw|model|effort|thinking|mode|compact|resume|new|clear|planner|executor|goal)(?:\s|$)/i;
/** @param {Session[]} pool @param {string} token @param {string} curHost */
function findMentioned(pool, token, curHost) {
  const low = token.toLowerCase();
  /** @param {Session} s */
  const local = (s) => s.host === curHost;
  const hit = pool.find((s) => s.name === token)
    || pool.find((s) => local(s) && realName(s.name) === token)
    || pool.find((s) => s.name.toLowerCase() === low)
    || pool.find((s) => local(s) && realName(s.name).toLowerCase() === low);
  if (hit) return hit;
  const any = pool.filter((s) => realName(s.name).toLowerCase() === low);
  return any.length === 1 ? any[0] : null;
}
/** @param {Session} s */
function sessionState(s) {
  if (s.offline) return "offline";
  return s.state || (s.running ? "running" : "idle");
}
/** @param {Session} s @param {string} curHost */
function sessionApiPath(s, curHost) {
  const path = `/api/agent/sessions/${realName(s.name)}`;
  return hostOf(s.name) === curHost ? path : `/peer/${s.host}${path}`;
}
/** @param {string} token @param {Session} s @param {string} curHost */
function mentionNote(token, s, curHost) {
  const rname = realName(s.name);
  const apiPath = sessionApiPath(s, curHost);
  const title = (s.title || s.label || rname).replace(/[\r\n]+/g, " ").replace(/"/g, "'");
  const folder = s.folder || s.cwd || s.project || "";
  const project = s.project && s.project !== folder ? `, project ${s.project}` : "";
  const routes = s.type === "terminal" ? `read GET ${apiPath}` : `read GET ${apiPath}, send POST ${apiPath}/send`;
  return `@${token} -> "${title}" (${s.type}, ${sessionState(s)}, host ${s.host}${folder ? `, folder ${folder}` : ""}${project}, ${routes})`;
}
/** @param {FlowSpecWorkflow} w */
function workflowSlug(w) {
  return w.name.toLowerCase().replace(/&/g, " and ").replace(/\+/g, " plus ").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}
/** @param {FlowSpecWorkflow} w @param {FlowSpecWorkflow[]} rows */
function workflowCommand(w, rows) {
  const slug = workflowSlug(w);
  return !slug || rows.some((other) => other.id !== w.id && (other.id.toLowerCase() === slug || workflowSlug(other) === slug)) ? w.id : slug;
}
/** @param {FlowSpecWorkflow} wf @param {string} curHost */
function workflowMeta(wf, curHost) {
  const remote = Boolean(wf.host && wf.host !== curHost);
  return [
    wf.nodeCount != null ? `${wf.nodeCount} roles` : "",
    wf.edgeCount != null ? `${wf.edgeCount} edges` : "",
    wf.runHost ? `run on ${wf.runHost}` : "",
    remote ? `definition host ${wf.host}` : "",
    wf.file || "",
    remote ? "" : `API http://127.0.0.1:4173/api/workflows/${wf.id}/summary`,
  ].filter(Boolean).join(", ");
}
/** @param {string} text @param {string} curHost @returns {Map<string, string>} */
function workflowTagNotes(text, curHost) {
  /** @type {Map<string, string>} */
  const wfNotes = new Map();
  if (!slashWorkflows.length) return wfNotes;
  for (const m of text.matchAll(/(?:^|[\s(\[])\/([a-z0-9_-]+)/gi)) {
    const tok = m[1].toLowerCase();
    const wf = slashWorkflows.find((w) => w.id.toLowerCase() === tok || workflowCommand(w, slashWorkflows) === tok);
    if (!wf || wfNotes.has(wf.id)) continue;
    wfNotes.set(wf.id, `/${tok} -> "${wf.name}" (${workflowMeta(wf, curHost)})`);
  }
  return wfNotes;
}
/** @param {Map<string, string>} notes @param {Map<string, string>} wfNotes @param {string} text */
function appendMentionNotes(text, notes, wfNotes) {
  const extra = [];
  if (notes.size) {
    const gate = S.prefs.sessionagents ? "" : '; note: "Agents can see sessions" is off in Deck Settings';
    extra.push(`[Deck: mentioned sessions: ${[...notes.values()].join("; ")}${gate}]`);
  }
  if (wfNotes.size) extra.push(`[Deck: tagged workflows: ${[...wfNotes.values()].join("; ")}]`);
  return extra.length ? `${text.trim()}\n\n${extra.join("\n")}` : text;
}
// @session mentions and /workflow tags in a message get a note telling the agent what they refer to.
/** @param {string} text @param {string | null} targetSession */
function withMentions(text, targetSession) {
  if (!text.trim() || !targetSession || NO_MENTION_CMDS.test(text.trim())) return text;
  const curHost = hostOf(targetSession) || HOME_HOST;
  const pool = mentionPool(targetSession);
  /** @type {Map<string, string>} */
  const notes = new Map();
  for (const m of text.matchAll(/(?:^|[\s(\[])@([^\s@,;:!?)}\]]+)/g)) {
    const hit = findMentioned(pool, m[1], curHost);
    if (hit && !notes.has(hit.name)) notes.set(hit.name, mentionNote(m[1], hit, curHost));
  }
  return appendMentionNotes(text, notes, workflowTagNotes(text, curHost));
}
/** @param {ComposerKey} key @param {HTMLTextAreaElement} box @param {string} value @param {number} caret */
function setBoxText(key, box, value, caret) {
  box.value = value;
  box.focus();
  box.setSelectionRange(caret, caret);
  boxChanged(key, box);
}
/** @param {ComposerKey} key @param {HTMLTextAreaElement} box */
function boxChanged(key, box) {
  fitMsg(box);
  syncComposerText(key);
  resetHistoryNav(key);
  keepComposerDraft(key);
}
/** @param {ComposerKey} key @param {HTMLTextAreaElement} box @param {SlashItem} item @param {MentionRange | null} range */
function insertSlashToken(key, box, item, range) {
  if (range) {
    const before = box.value.slice(0, range.start), after = box.value.slice(range.end);
    setBoxText(key, box, `${before}/${item.name}${after.startsWith(" ") ? "" : " "}${after}`, before.length + 1 + item.name.length + 1);
    return;
  }
  const rest = box.value.replace(/^\/[^\s]*/, "");
  setBoxText(key, box, `/${item.name}${rest.startsWith(" ") ? rest : ` ${rest.trimStart()}`}`, item.name.length + 2);
}
/** @param {ComposerKey} key @param {PaletteItem | undefined} item @param {{ openPop?: boolean }} [opts] */
function applyPaletteItem(key, item, { openPop = false } = {}) {
  const box = boxOf(key), range = paletteState[key].range;
  closePalette(key);
  if (!item || !box) return;
  if (item.kind === "session") { if (range) insertMention(key, box, item, range); return; }
  if (openPop && openSlashMenu(key, box, item)) return;
  insertSlashToken(key, box, item, range);
}
/** @param {ComposerKey} key @param {HTMLTextAreaElement} box @param {MentionItem} item @param {MentionRange} range */
function insertMention(key, box, item, range) {
  const before = box.value.slice(0, range.start), after = box.value.slice(range.end);
  const sep = after.startsWith(" ") ? "" : " ";
  setBoxText(key, box, `${before}@${item.handle}${sep}${after}`, before.length + 1 + item.handle.length + 1);
}
/** @param {ComposerKey} key @param {HTMLTextAreaElement} box @param {SlashItem} item */
function openSlashMenu(key, box, item) {
  if (!item.menu || (key === "chat2" ? !sidePane.view : !chatShell)) return false;
  const btn = /** @type {HTMLElement | null} */ ($(PANES[key].msgbar)?.querySelector(`button[data-cmd="/${item.name}"]`));
  if (!btn || btn.hidden) return false;
  box.value = "";
  boxChanged(key, box);
  btn.click();
  return true;
}
/** @param {PaletteItem} item */
const itemDesc = (item) => (item.kind === "session" ? item.desc : item.desc || item.description || "");
/** @typedef {{ label: string; list: PaletteItem[]; prefix: string }} PaletteGroup */
/** @param {ComposerKey} key @param {PaletteGroup[]} groups @param {PaletteState["mode"]} mode @param {MentionRange | null} range */
function renderPalette(key, groups, mode, range) {
  const pop = $(PANES[key].slash);
  if (!pop) return;
  const items = groups.flatMap((g) => g.list);
  if (!items.length) { closePalette(key); return; }
  const st = paletteState[key];
  Object.assign(st, { mode, items, range, idx: st.idx >= items.length ? 0 : st.idx });
  let flatIdx = 0;
  pop.replaceChildren(...groups.filter((g) => g.list.length).flatMap(({ label, list, prefix }) => [
    h("div", { class: "slashsec" }, label),
    ...list.map((item) => paletteRow(key, item, prefix, flatIdx++ === st.idx)),
  ]));
  if (key === "main") showHarness(false);
  closeMenu();
  pop.hidden = false;
  pop.querySelector(".slashrow.on")?.scrollIntoView({ block: "nearest" });
}
/** @param {ComposerKey} key @param {PaletteItem} item @param {string} prefix @param {boolean} on */
function paletteRow(key, item, prefix, on) {
  return h("button", {
    type: "button", role: "option", class: `slashrow${on ? " on" : ""}`, "aria-selected": String(on),
    onmousedown: (/** @type {Event} */ e) => e.preventDefault(),
    onclick: () => applyPaletteItem(key, item, { openPop: true }),
  },
    h("span", { class: "slashcmd" }, `${prefix}${item.name}`),
    h("span", { class: "slashdesc" }, itemDesc(item)),
    item.source ? h("span", { class: "slashsrc" }, item.source) : "");
}
/** @param {ComposerKey} key */
function updatePalette(key) {
  const box = boxOf(key), pane = paneOf(key);
  if (!box || !pane.view) { closePalette(key); return; }
  const val = box.value, caret = box.selectionStart ?? val.length;
  const head = val.slice(0, caret);
  const smStart = /^\/([a-z0-9_-]*)$/i.exec(head);
  const smMid = smStart ? null : /(?:^|[\s(\[])\/([a-z0-9_-]*)$/i.exec(head);
  const mm = smStart || smMid ? null : findMentionQuery(val, caret);
  paletteState[key].idx = 0;
  if (smStart) renderPalette(key, slashGroups(pane.targetName(), smStart[1].toLowerCase(), false), "slash", null);
  else if (smMid) renderPalette(key, slashGroups(pane.targetName(), smMid[1].toLowerCase(), true), "slash", { q: smMid[1], start: caret - smMid[1].length - 1, end: caret });
  else if (mm) renderPalette(key, [{ label: "Sessions", list: mentionCandidates(pane.targetName(), mm.q), prefix: "@" }], "mention", mm);
  else closePalette(key);
}
/** @param {FlowSpecWorkflow} w */
function workflowSource(w) {
  if (w.runHost) return `Run on ${w.runHost}`;
  return w.host && w.host !== HOME_HOST ? `FlowSpec · ${w.host}` : "FlowSpec";
}
/** @param {FlowSpecWorkflow} w @returns {SlashItem} */
function workflowSlashItem(w) {
  return {
    name: workflowCommand(w, slashWorkflows),
    desc: `${w.name}${w.nodeCount != null ? ` · ${w.nodeCount} roles` : ""}`,
    description: w.description || "",
    source: workflowSource(w),
    keywords: ["workflow", "workflows", "flowspec", w.id, w.category || ""].filter(Boolean).join(" "),
  };
}
/** @param {SlashItem} it @param {string} q */
function slashMatches(it, q) {
  if (!q) return true;
  return [it.name, it.desc, it.description, it.source, it.keywords].filter(Boolean).join(" ").toLowerCase().includes(q);
}
/** @param {SlashItem} it @param {string} q */
const slashPrefix = (it, q) => it.name.toLowerCase().startsWith(q) || (it.desc || "").toLowerCase().startsWith(q);
/** @param {string | null} target @param {string} q @param {boolean} inline @returns {PaletteGroup[]} */
function slashGroups(target, q, inline = false) {
  refreshSlashSkills();
  refreshSlashWorkflows(target);
  const curType = S.sessions.find((x) => x.name === target)?.type || "";
  /** @param {SlashItem} a @param {SlashItem} b */
  const order = (a, b) => Number(!slashPrefix(a, q)) - Number(!slashPrefix(b, q)) || a.name.localeCompare(b.name);
  const customs = inline ? [] : customSlashItems().filter((c) => slashMatches(c, q)).sort(order);
  const cmds = inline ? [] : SLASH_COMMANDS.filter((c) => (!c.agents || !curType || c.agents.includes(curType)) && slashMatches(c, q)).sort(order);
  const disabled = new Set(S.prefs.disabled_skills || []);
  const skills = slashSkills
    .filter((s) => !disabled.has(s.name) && !cmds.some((c) => c.name === s.name) && slashMatches(s, q))
    .sort(order)
    .slice(0, 24);
  const workflows = slashWorkflows
    .map(workflowSlashItem)
    .filter((w) => slashMatches(w, q))
    .sort(order)
    .slice(0, 24);
  return [
    { label: "Commands", list: cmds, prefix: "/" },
    { label: "Custom", list: customs, prefix: "/" },
    { label: "Workflows", list: workflows, prefix: "/" },
    { label: "Skills", list: skills, prefix: "/" },
  ];
}
/** @param {ComposerKey} key @param {KeyboardEvent} ev */
function handlePaletteKey(key, ev) {
  const pop = $(PANES[key].slash), st = paletteState[key];
  if (!pop || pop.hidden || !st.items.length) return false;
  const act = paletteAction(ev);
  if (!act) return false;
  ev.preventDefault();
  if (act === "move") movePaletteFocus(pop, st, ev.key === "ArrowDown" ? 1 : st.items.length - 1);
  else if (act === "close") closePalette(key);
  else applyPaletteItem(key, st.items[st.idx], { openPop: ev.key === "Enter" });
  return true;
}
/** @param {KeyboardEvent} ev @returns {"move" | "pick" | "close" | null} */
function paletteAction(ev) {
  switch (ev.key) {
    case "ArrowDown": case "ArrowUp": return "move";
    case "Tab": return "pick";
    case "Enter": return ev.shiftKey || ev.ctrlKey || ev.metaKey ? null : "pick";
    case "Escape": return "close";
    default: return null;
  }
}
/** @param {HTMLElement} pop @param {PaletteState} st @param {number} step */
function movePaletteFocus(pop, st, step) {
  st.idx = (st.idx + step) % st.items.length;
  const rows = [...pop.querySelectorAll(".slashrow")];
  rows.forEach((r, i) => { r.classList.toggle("on", i === st.idx); r.setAttribute("aria-selected", String(i === st.idx)); });
  rows[st.idx]?.scrollIntoView({ block: "nearest" });
}
/** @param {string} val @param {string} token @param {HTMLTextAreaElement} box */
function skillInsert(val, token, box) {
  if (!val.trim()) return { value: `${token} `, caret: token.length + 1 };
  if (document.activeElement !== box) {
    const value = `${val}${/\s$/.test(val) ? "" : " "}${token} `;
    return { value, caret: value.length };
  }
  const start = box.selectionStart ?? val.length, end = box.selectionEnd ?? start;
  const before = val.slice(0, start), after = val.slice(end);
  const lead = before && !/\s$/.test(before) ? " " : "";
  const trail = after.startsWith(" ") ? "" : " ";
  return { value: `${before}${lead}${token}${trail}${after}`, caret: before.length + lead.length + token.length + 1 };
}
/** @param {string} skillName @param {ComposerKey} [pane] */
function insertSkillIntoChat(skillName, pane = "main") {
  const box = boxOf(pane), p = paneOf(pane);
  if (!box || !p.view || !p.targetName()) { toast("Open a chat first"); return false; }
  const token = `/${skillName}`;
  const { value, caret } = skillInsert(box.value, token, box);
  setBoxText(pane, box, value, caret);
  closePalette(pane);
  toast(`Inserted ${token}`);
  return true;
}
msgBox.addEventListener("input", () => updatePalette("main"));

let touchSentAt = 0;
const sendBtn = /** @type {HTMLButtonElement} */ ($("#say button[type=submit]"));
const sayForm = /** @type {HTMLFormElement} */ ($("#say"));
/** @param {PointerEvent} ev */
const isTouch = (ev) => ev.pointerType === "touch" || ev.pointerType === "pen";
sendBtn.addEventListener("pointerdown", (ev) => { if (isTouch(ev)) ev.preventDefault(); });
sendBtn.addEventListener("pointerup", (ev) => {
  if (!isTouch(ev)) return;
  ev.preventDefault();
  touchSentAt = Date.now();
  msgBox.blur();
  submitMsg();
});
sayForm.onsubmit = (/** @type {SubmitEvent} */ ev) => {
  ev.preventDefault();
  if (Date.now() - touchSentAt < 1000) return;
  submitMsg();
};
$("#stopbtn")?.addEventListener("click", () => { sendConnected(S.chatView, { t: "abort" }); });
/** @param {ComposerKey} key */
function syncComposerText(key) {
  if (key === "chat2") { syncChat2HasText(); return; }
  sayForm.classList.toggle("has-text", Boolean(msgBox.value.trim() || attachItemsOf(draftFor.main).length));
}
const syncHasText = () => syncComposerText("main");
msgBox.addEventListener("input", syncHasText);
function clearMainBox() {
  resetHistoryNav("main");
  msgBox.value = ""; fitMsg(msgBox);
  if (draftFor.main) sessionAttaches.delete(draftFor.main);
  renderAttached();
  keepComposerDraft("main");
  syncHasText();
}
const BTW_RE = /^\/btw(?:\s+([\s\S]*))?$/i;
/** @param {string} rawTyped @param {string} typed */
function submitTerminalMsg(rawTyped, typed) {
  if (!say(withReader(typed))) { toast("Terminal not connected yet"); return false; }
  recordSentMessage(S.attached, rawTyped);
  clearMainBox();
  return true;
}
/** @param {ChatView} v @param {string} rawTyped @param {string} typed @param {boolean} sendNow */
function submitChatMsg(v, rawTyped, typed, sendNow) {
  if (attachItemsOf(draftFor.main).some((a) => a.fixed)) { toast("Wait for files to finish uploading"); return false; }
  const trimmed = typed.trim();
  if (!trimmed) return false;
  if (BTW_RE.test(trimmed)) return submitMainBtw(v, S.attached, trimmed, rawTyped);
  const target = S.attached, text = withMentions(withReader(typed), target);
  if (target && isDraft(target)) { submitMainDraft(target, text, typed, sendNow); return true; }
  if (!say(text, { now: sendNow })) { toast("Terminal not connected yet"); return false; }
  recordSentMessage(target, rawTyped);
  if (target && sendNow && !trimmed.startsWith("/")) setSendNowNext({ at: Date.now(), name: target });
  clearMainBox();
  return true;
}
/** @param {{ forceSendNow?: boolean | null }} [opts] */
function submitMsg(opts = {}) {
  closePalette("main");
  stopDictation.main(true);
  const v = S.chatView, rawTyped = msgBox.value, typed = withAttached(rawTyped);
  if (runCustomCommand(rawTyped)) { clearMainBox(); return true; }
  if (!v) return submitTerminalMsg(rawTyped, typed);
  return submitChatMsg(v, rawTyped, typed, opts.forceSendNow ?? S.prefs.sendmode === "now");
}
/** @param {ChatView} v @param {string | null} target @param {string} line @param {string} rawTyped */
function submitMainBtw(v, target, line, rawTyped) {
  if (!line.slice(4).trim()) {
    msgBox.value = ""; fitMsg(msgBox); syncHasText();
    resetHistoryNav("main");
    if (!reopenBtw(v)) toast("Usage: /btw <question>");
    return true;
  }
  if (isDraft(target)) { toast("Send a first message before using /btw"); return false; }
  if (!say(line)) { toast("Chat not connected yet"); return false; }
  recordSentMessage(target, rawTyped);
  clearMainBox();
  return true;
}
/** @param {string} target @param {string} text @param {string} typed @param {boolean} sendNow */
function submitMainDraft(target, text, typed, sendNow) {
  const rawMsg = msgBox.value;
  recordSentMessage(target, rawMsg);
  clearMainBox();
  const restore = () => {
    if (S.attached !== target || msgBox.value) return;
    msgBox.value = rawMsg; fitMsg(msgBox); syncHasText();
  };
  if (getDraft(target)?.committing || typed.trim().startsWith("/")) sendDraftCommand(target, text, { sendNow, onFail: restore });
  else void materializeDraft(target, { text }).then((real) => { if (!real) restore(); });
}

if (window.matchMedia("(pointer: coarse)").matches) {
  msgBox.setAttribute("inputmode", "none");
  msgBox.addEventListener("pointerdown", () => msgBox.removeAttribute("inputmode"));
  msgBox.addEventListener("blur", () => msgBox.setAttribute("inputmode", "none"));
}
/** @param {string} text */
function editInBox(text) {
  resetHistoryNav("main");
  msgBox.value = text;
  msgBox.dispatchEvent(new Event("input"));
  msgBox.blur();
  msgBox.removeAttribute("inputmode");
  msgBox.focus();
  msgBox.setSelectionRange(msgBox.value.length, msgBox.value.length);
  syncHasText();
  updatePalette("main");
}

/** @typedef {(keep?: boolean) => void} Stopper */
/** @type {Record<ComposerKey, Stopper>} */
const stopDictation = { main: () => {}, chat2: () => {} };
const stopChat2Dictation = (/** @type {boolean} */ keep = false) => stopDictation.chat2(keep);
/** @param {Stopper} except */
function stopOtherDictations(except) {
  for (const key of COMPOSER_KEYS) if (stopDictation[key] !== except) stopDictation[key](true);
}
/** @param {string} s */
function sepBase(s) {
  if (!s) return "";
  return /\s$/.test(s) ? s : `${s} `;
}
/** @typedef {{ key: ComposerKey; mic: HTMLButtonElement; msg: HTMLTextAreaElement; form: HTMLFormElement | null; send: HTMLElement | null; getSession: () => string | null }} Mic */
/** @param {string} text @param {string} folder @param {string} rules */
function correctDictation(text, folder, rules) {
  /** @type {Map<string, string>} */
  const phrases = new Map();
  if (/^[a-z0-9]+(?:[-_][a-z0-9]+)+$/i.test(folder)) {
    phrases.set(folder.toLowerCase().replace(/[-_]/g, " "), folder);
  }
  for (const line of rules.split("\n")) {
    const split = line.indexOf("=>");
    if (split < 1) continue;
    const heard = line.slice(0, split).trim().toLowerCase(), wanted = line.slice(split + 2).trim();
    if (heard && wanted) phrases.set(heard, wanted);
  }
  if (!phrases.size) return text;
  const keys = [...phrases.keys()].sort((x, y) => y.length - x.length);
  const pattern = keys.map(k => k.replace(/[.*+?^{}$()|[\]\\]/g, "\\$&")).join("|");
  const match = new RegExp("(?<![\\p{L}\\p{N}_])(?:" + pattern + ")(?![\\p{L}\\p{N}_])", "giu");
  return text.replace(match, word => phrases.get(word.toLowerCase()) ?? word);
}
/** @param {Mic} m @param {string} text */
function voiceText(m, text) {
  const session = S.sessions.find(s => s.name === m.getSession());
  return correctDictation(text, session ? sessionFolder(session) : "", readKey("deck-voice-phrases") || "");
}
/** @param {Mic} m @param {string} text */
function putDictated(m, text) {
  m.msg.value = text;
  fitMsg(m.msg);
  // Keep the newest provisional words visible even after the composer stops growing.
  m.msg.scrollTop = m.msg.scrollHeight;
  onHistoryInput(m.key);
  syncComposerText(m.key);
  keepComposerDraft(m.key);
}
/** @param {Mic} m @param {(send?: boolean) => void} stop */
function bindMicControls(m, stop) {
  m.mic.hidden = false;
  m.form?.addEventListener("submit", () => stop(true));
  m.send?.addEventListener("pointerup", () => stop(true));
}
/** @param {Mic} m @returns {Stopper} */
function bindDictation(m) {
  m.mic.title ||= "Dictate";
  if (CapDictation) return bindAppDictation(m, CapDictation);
  if (Speech || "getUserMedia" in (navigator.mediaDevices || {})) return bindWebDictation(m);
  return () => {};
}
/** @typedef {{ start(o: { language: string; captureId: string; engine?: string }): Promise<unknown>; stop(): Promise<unknown>; cancel?(): Promise<unknown>; modelStatus?(): Promise<{ ready?: boolean; downloading?: boolean; bytes?: number }>; downloadModel?(o?: { baseUrl?: string }): Promise<{ ready?: boolean }>; addListener(name: string, fn: (d: { captureId?: string; text?: string; code?: number; message?: string; file?: string; pct?: number }) => void): unknown }} DictationPlugin */
const CapDictation = /** @type {DictationPlugin | undefined} */ (/** @type {unknown} */ (window.Capacitor?.Plugins.Dictation));
/** @typedef {{ m: Mic; plugin: DictationPlugin; captureId: string; w: ReturnType<typeof newWebMic>; mode: "none" | "web" | "native"; listening: boolean; awaitingFinal: boolean; base: string; done: string; errStreak: number; restartTimer: ReturnType<typeof setTimeout> | undefined; targetSession: string | null }} AppMic */
const SYSTEM_STT = new Set(["system", "android"]), SHERPA_STT = new Set(["auto", "parakeet-unified"]);
/** @type {Set<number | undefined>} */
const MIC_FATAL = new Set([9, -1]);
/** @type {Set<number | undefined>} */
const MIC_SILENCE = new Set([6, 7]);
/** @param {AppMic} d */
const nativeOn = (d) => d.listening && d.mode === "native";
/** @param {AppMic} d @param {string} partial */
function putAppText(d, partial) {
  if (d.m.getSession() === d.targetSession) putDictated(d.m, d.base + [d.done, partial].filter(Boolean).join(" "));
}
/** @param {AppMic} d */
function clearAppRestart(d) { clearTimeout(d.restartTimer); d.restartTimer = undefined; }
/** @param {AppMic} d @param {boolean} discard */
function stopAppMic(d, discard) {
  clearAppRestart(d);
  d.errStreak = 0;
  d.captureId = "";
  // A second stop can be submit after a normal stop, with a final still pending.
  if (discard && !d.listening && d.mode === "none") stopWeb(d.w, true);
  if (d.mode === "web" || d.w.listening) {
    d.mode = "none";
    d.listening = false;
    stopWeb(d.w, discard);
    return;
  }
  if (!d.listening) { if (discard) d.awaitingFinal = false; return; }
  d.mode = "none";
  d.listening = false;
  d.awaitingFinal = !discard;
  d.m.mic.classList.remove("on");
  const call = discard && d.plugin.cancel ? d.plugin.cancel() : d.plugin.stop();
  void call.catch(() => { d.awaitingFinal = false; });
}
/** @param {AppMic} d @param {number} delayMs */
function scheduleAppRestart(d, delayMs) {
  if (!nativeOn(d)) return;
  d.captureId = "";
  d.m.mic.classList.remove("on");
  clearAppRestart(d);
  d.restartTimer = setTimeout(() => {
    d.restartTimer = undefined;
    if (nativeOn(d)) startAppNative(d);
  }, delayMs);
}
/** @param {AppMic} d */
function backOffAppMic(d) {
  d.errStreak = Math.min(d.errStreak + 1, 5);
  scheduleAppRestart(d, Math.min(1500, 350 * d.errStreak));
}
let nativeCaptureSeq = 0;
/** @param {AppMic} d */
function startAppNative(d) {
  if (!nativeOn(d)) return;
  clearAppRestart(d);
  d.targetSession = d.m.getSession();
  d.base = sepBase(d.m.msg.value); d.done = ""; d.awaitingFinal = false;
  const captureId = d.captureId = String(++nativeCaptureSeq);
  void d.plugin.start({ captureId, language: navigator.language || "en-US", engine: (S.prefs.stt_model || "auto").trim() }).catch((e) => {
    if (!nativeOn(d) || d.captureId !== captureId) return;
    const msg = errText(e);
    if (/denied|permission/i.test(msg)) { toast(`Mic: ${msg}`); stopAppMic(d, true); return; }
    backOffAppMic(d);
  });
}
/** @param {DictationPlugin} plugin */
async function sherpaReady(plugin) {
  if (!plugin.modelStatus) return false;
  try { return Boolean((await plugin.modelStatus())?.ready); } catch { return false; }
}
/** @param {AppMic} d @returns {Promise<boolean>} whether nothing is left to start */
async function startAppWeb(d) {
  if (!S.prefs.transcribe || !("getUserMedia" in (navigator.mediaDevices || {}))) return false;
  d.mode = "web";
  d.w.listening = true;
  await streamRecord(d.w);
  return d.w.listening || !d.listening;
}
/** @param {AppMic} d */
async function startAppMic(d) {
  const engine = (S.prefs.stt_model || "auto").trim(), wantSystem = SYSTEM_STT.has(engine);
  const ready = SHERPA_STT.has(engine) && await sherpaReady(d.plugin);
  if (!d.listening) return;
  const useWeb = !wantSystem && !(ready && SHERPA_STT.has(engine));
  if (useWeb && await startAppWeb(d)) return;
  d.mode = "native";
  startAppNative(d);
}
/** @param {AppMic} d @param {number | undefined} code @param {string} [message] */
function onAppMicError(d, code, message) {
  if (d.mode === "web") return;
  if (d.awaitingFinal) { d.awaitingFinal = false; if (message) toast(`Mic: ${message}`); return; }
  if (!nativeOn(d)) return;
  if (MIC_FATAL.has(code)) { toast(`Mic: ${message || ""}`); stopAppMic(d, true); return; }
  if (MIC_SILENCE.has(code)) { d.errStreak = 0; scheduleAppRestart(d, 150); return; }
  backOffAppMic(d);
}
/** @param {AppMic} d */
function bindAppMicEvents(d) {
  d.plugin.addListener("ready", ({ captureId }) => {
    if (nativeOn(d) && captureId && d.captureId === captureId) d.m.mic.classList.add("on");
  });
  d.plugin.addListener("partial", ({ text }) => {
    if (!nativeOn(d)) return;
    d.errStreak = 0;
    putAppText(d, text || "");
  });
  d.plugin.addListener("segment", ({ text }) => {
    if (d.mode === "web" || (!d.listening && !d.awaitingFinal) || !text) return;
    d.errStreak = 0;
    d.done = [d.done, voiceText(d.m, text)].filter(Boolean).join(" ");
    putAppText(d, "");
  });
  d.plugin.addListener("end", () => {
    if (d.mode === "web") return;
    if (d.awaitingFinal) { d.awaitingFinal = false; return; }
    scheduleAppRestart(d, 150);
  });
  d.plugin.addListener("error", ({ code, message }) => onAppMicError(d, code, message));
}
/** @param {Mic} m @param {DictationPlugin} plugin */
function bindAppDictation(m, plugin) {
  /** @type {AppMic} */
  const d = { m, plugin, captureId: "", w: newWebMic(m), mode: "none", listening: false, awaitingFinal: false, base: "", done: "", errStreak: 0, restartTimer: undefined, targetSession: null };
  const stop = (discard = false) => stopAppMic(d, discard);
  bindAppMicEvents(d);
  m.mic.onclick = () => {
    if (d.listening || d.w.listening) { stop(false); return; }
    stopOtherDictations(stop);
    d.listening = true; d.errStreak = 0;
    void startAppMic(d);
  };
  bindMicControls(m, stop);
  return stop;
}
const MIC_AUDIO = { audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } };
function sttModelQs() {
  const model = (S.prefs.stt_model || "").trim();
  return model && model !== "auto" ? `?model=${encodeURIComponent(model)}` : "";
}
const getMic = () => navigator.mediaDevices.getUserMedia(MIC_AUDIO).catch(() => navigator.mediaDevices.getUserMedia({ audio: true }));
/** @param {number} s */
const toPcm = (s) => Math.max(-32768, Math.min(32767, Math.round(s * 32767)));
/** @param {Float32Array} input @param {number} fromRate */
function downsample16k(input, fromRate) {
  if (fromRate === 16000) return Int16Array.from(input, toPcm);
  const ratio = fromRate / 16000, len = Math.max(1, Math.floor(input.length / ratio));
  const pcm = new Int16Array(len);
  for (let i = 0; i < len; i++) {
    const pos = i * ratio, idx = Math.floor(pos), frac = pos - idx;
    const s0 = input[idx] || 0, s1 = input[Math.min(idx + 1, input.length - 1)] || 0;
    pcm[i] = toPcm(s0 + (s1 - s0) * frac);
  }
  return pcm;
}
/** @typedef {{ error?: string; status?: string; model?: string; text?: string; final?: boolean }} SttMsg */
/** @typedef {{ m: Mic; listening: boolean; keep: boolean; seq: number; errStreak: number; rec: Recognition | null; media: MediaRecorder | null; ws: WebSocket | null; ctx: AudioContext | null; proc: ScriptProcessorNode | null; gain: GainNode | null; stream: MediaStream | null; flushTimer: ReturnType<typeof setTimeout> | undefined; retryTimer: ReturnType<typeof setTimeout> | undefined }} WebMic */
const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
/** @param {Mic} m @returns {WebMic} */
const newWebMic = (m) => ({ m, listening: false, keep: true, seq: 0, errStreak: 0, rec: null, media: null, ws: null, ctx: null,
  proc: null, gain: null, stream: null, flushTimer: undefined, retryTimer: undefined });
/** @param {WebMic} w @param {boolean} busy */
function setMicBusy(w, busy) {
  w.m.mic.classList.toggle("busy", busy);
  w.m.mic.disabled = busy;
  w.m.mic.title = busy ? "Transcribing…" : "Dictate";
}
/** @param {() => unknown} fn */
function quietly(fn) {
  try { fn(); } catch { return; }
}
/** @param {WebMic} w */
function closeStreamAudio(w) {
  const { proc, gain, ctx } = w;
  quietly(() => proc?.disconnect());
  quietly(() => gain?.disconnect());
  quietly(() => void ctx?.close());
  w.proc = null; w.gain = null; w.ctx = null;
  w.stream?.getTracks().forEach((t) => t.stop());
  w.stream = null;
}
/** @param {WebMic} w @param {number} tok @param {string | null} target */
const stillMine = (w, tok, target) => tok === w.seq && w.m.getSession() === target;
/** @param {WebMic} w @param {number} tok @param {string | null} target */
const stillListening = (w, tok, target) => w.listening && stillMine(w, tok, target);
/** @param {WebMic} w */
async function openMic(w) {
  try { return await getMic(); } catch (e) { toast(`Mic: ${errText(e)}`); stopWeb(w); return null; }
}
/** @param {WebMic} w */
async function streamRecord(w) {
  const tok = ++w.seq, target = w.m.getSession();
  const committed = { text: sepBase(w.m.msg.value) };
  const stream = await openMic(w);
  if (!stream) return;
  if (!stillListening(w, tok, target)) { stream.getTracks().forEach((t) => t.stop()); return; }
  w.stream = stream;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const sock = new WebSocket(`${proto}://${location.host}/ws/transcribe${sttModelQs()}`);
  w.ws = sock;
  w.keep = true;
  // Capture during the handshake, including short takes stopped before open.
  /** @type {ArrayBuffer[]} */
  const pending = [];
  try { pipeAudio(w, sock, stream, pending); }
  catch (e) { stopWeb(w, true); toast(`Mic: ${errText(e)}`); return; }
  w.m.mic.classList.add("on");
  const deadline = setTimeout(() => {
    if (sock.readyState === 0) sock.close();
  }, 15000);
  let opened = false;
  sock.onopen = () => {
    clearTimeout(deadline);
    if (!stillMine(w, tok, target) || !w.keep) { sock.close(); return; }
    opened = true;
    w.errStreak = 0;
    for (const frame of pending) sock.send(frame);
    pending.length = 0;
    if (!w.listening) sock.send(JSON.stringify({ t: "end" }));
  };
  sock.onmessage = (ev) => { if (stillMine(w, tok, target)) sttMessage(w, String(ev.data), committed); };
  sock.onerror = () => {
    if (opened || !stillMine(w, tok, target)) return;
    if (!w.listening) { toast("Voice connection failed before transcription"); return; }
    toast("Voice connection failed. Please repeat after the mic lights up.");
    w.m.mic.classList.remove("on");
    w.ws = null;
    closeStreamAudio(w);
    void record(w);
  };
  sock.onclose = () => {
    clearTimeout(deadline);
    if (tok !== w.seq) return;
    if (w.ws === sock) w.ws = null;
    w.m.mic.classList.remove("on");
    closeStreamAudio(w);
    if (opened && stillListening(w, tok, target)) {
      w.errStreak = Math.min(w.errStreak + 1, 5);
      clearTimeout(w.retryTimer);
      w.retryTimer = setTimeout(() => {
        w.retryTimer = undefined;
        if (stillListening(w, tok, target)) void streamRecord(w);
      }, Math.min(2000, 400 * w.errStreak));
      return;
    }
    if (tok === w.seq) sttClosed(w);
  };
}
/** @param {WebMic} w */
function sttClosed(w) {
  clearTimeout(w.flushTimer);
  w.flushTimer = undefined;
  setMicBusy(w, false);
  if (w.listening) { w.listening = false; w.m.mic.classList.remove("on"); }
}
/** @param {WebMic} w @param {WebSocket} sock @param {MediaStream} stream @param {ArrayBuffer[]} pending */
function pipeAudio(w, sock, stream, pending) {
  const AC = window.AudioContext || window.webkitAudioContext || AudioContext;
  /** @type {AudioContext} */
  let ctx;
  try { ctx = new AC({ sampleRate: 16000 }); } catch { ctx = new AC(); }
  w.ctx = ctx;
  if (ctx.state === "suspended") void ctx.resume().catch(() => null);
  const src = ctx.createMediaStreamSource(stream), proc = ctx.createScriptProcessor(1024, 1, 1), gain = ctx.createGain();
  w.proc = proc; w.gain = gain;
  gain.gain.value = 0;
  proc.onaudioprocess = (ev) => {
    if (!w.listening || w.ws !== sock || sock.readyState > 1) return;
    const frame = downsample16k(ev.inputBuffer.getChannelData(0), ctx.sampleRate).buffer;
    if (sock.readyState === 0) pending.push(frame);
    else sock.send(frame);
  };
  src.connect(proc);
  proc.connect(gain);
  gain.connect(ctx.destination);
}
/** @param {string} raw @returns {SttMsg | null} */
function parseStt(raw) {
  try {
    const val = /** @type {unknown} */ (JSON.parse(raw));
    return val && typeof val === "object" ? /** @type {SttMsg} */ (val) : null;
  } catch { return null; }
}
/** @param {WebMic} w @param {string} raw @param {{ text: string }} committed */
function sttMessage(w, raw, committed) {
  const d = parseStt(raw);
  if (!d) return;
  if (d.error) { setMicBusy(w, false); toast(`STT: ${d.error}`); stopWeb(w); return; }
  if (d.status === "loading") { toast(`Loading voice model (${d.model || "STT"})…`); return; }
  const txt = (d.text || "").trim();
  if (!txt) return;
  putDictated(w.m, committed.text + (d.final ? voiceText(w.m, txt) : txt));
  if (d.final) committed.text = sepBase(w.m.msg.value);
}
/** @param {WebMic} w */
async function record(w) {
  const tok = ++w.seq, target = w.m.getSession(), base = sepBase(w.m.msg.value);
  const stream = await openMic(w);
  if (!stream) return;
  if (!stillListening(w, tok, target)) { stream.getTracks().forEach((t) => t.stop()); return; }
  /** @type {Blob[]} */
  const chunks = [];
  const media = new MediaRecorder(stream);
  w.media = media;
  media.ondataavailable = (ev) => chunks.push(ev.data);
  media.onstop = () => {
    stream.getTracks().forEach((t) => t.stop());
    w.media = null;
    if (w.keep && stillMine(w, tok, target)) void transcribe(w, { tok, target, base, chunks });
  };
  media.start();
  w.m.mic.classList.add("on");
}
/** @param {Blob[]} chunks */
async function postAudio(chunks) {
  const r = await fetch(`/api/transcribe${sttModelQs()}`, { method: "POST", headers: { "Content-Type": chunks[0]?.type || "audio/webm" }, body: new Blob(chunks) });
  /** @type {unknown} */
  let raw = {};
  try { raw = /** @type {unknown} */ (await r.json()); } catch { raw = {}; }
  const data = raw && typeof raw === "object" ? /** @type {{ error?: string; text?: string }} */ (raw) : {};
  if (!r.ok) throw new Error(data.error || r.statusText);
  return (data.text || "").trim();
}
/** @param {WebMic} w @param {{ tok: number; target: string | null; base: string; chunks: Blob[] }} take */
async function transcribe(w, { tok, target, base, chunks }) {
  setMicBusy(w, true);
  try {
    const text = await postAudio(chunks), cur = w.m.msg.value;
    if (text && stillMine(w, tok, target)) putDictated(w.m, sepBase(cur.startsWith(base) ? cur : base) + voiceText(w.m, text));
  } catch (e) { toast(`Voice: ${errText(e)}`); }
  finally { if (tok === w.seq) setMicBusy(w, false); }
}
/** @param {WebMic} w @param {boolean} [send] */
function stopWeb(w, send) {
  w.listening = false; w.errStreak = 0; w.m.mic.classList.remove("on");
  clearTimeout(w.retryTimer); w.retryTimer = undefined;
  w.rec?.stop();
  w.keep = send !== true;
  if (!w.keep) { ++w.seq; clearTimeout(w.flushTimer); setMicBusy(w, false); }
  if (w.media?.state === "recording") w.media.stop();
  const sock = w.ws;
  if (!w.keep) w.ws = null;
  closeStreamAudio(w);
  if (!sock) return;
  if (!w.keep || sock.readyState > 1) { quietly(() => sock.close()); setMicBusy(w, false); return; }
  setMicBusy(w, true);
  if (sock.readyState === 1) quietly(() => sock.send(JSON.stringify({ t: "end" })));
  clearTimeout(w.flushTimer);
  w.flushTimer = setTimeout(() => { quietly(() => sock.close()); setMicBusy(w, false); }, 45000);
}
/** @typedef {{ lang: string; continuous: boolean; interimResults: boolean; start(): void; stop(): void; onresult: ((ev: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null; onerror: ((ev: { error: string }) => void) | null; onend: (() => void) | null }} Recognition */
/** @param {WebMic} w */
function listen(w) {
  if (!Speech) return;
  const target = w.m.getSession(), base = sepBase(w.m.msg.value);
  const rec = /** @type {Recognition} */ (/** @type {unknown} */ (new Speech()));
  w.rec = rec;
  rec.lang = navigator.language || "en-US";
  rec.continuous = false;
  rec.interimResults = true;
  rec.onresult = (ev) => {
    if (!w.listening || w.m.getSession() !== target) return;
    putDictated(w.m, base + voiceText(w.m, ev.results[ev.results.length - 1][0].transcript.trim()));
  };
  rec.onerror = (ev) => {
    if (ev.error === "no-speech" || ev.error === "aborted" || ev.error === "network") return;
    toast(`Mic: ${ev.error}`); stopWeb(w);
  };
  rec.onend = () => {
    w.rec = null;
    if (!w.listening) return;
    clearTimeout(w.retryTimer);
    w.retryTimer = setTimeout(() => { w.retryTimer = undefined; if (w.listening) listen(w); }, 150);
  };
  try { rec.start(); } catch (e) { toast(errText(e)); stopWeb(w); }
}
/** @param {Mic} m @returns {Stopper} */
function bindWebDictation(m) {
  const w = newWebMic(m);
  /** @param {boolean} [send] */
  const stop = (send) => stopWeb(w, send);
  m.mic.onclick = () => {
    if (w.listening) { stop(); return; }
    if (!S.prefs.transcribe && !Speech) { toast("Mic: no speech recognition in this browser"); return; }
    stopOtherDictations(stop);
    w.listening = true;
    if (S.prefs.transcribe) void streamRecord(w); else { m.mic.classList.add("on"); listen(w); }
  };
  bindMicControls(m, stop);
  return stop;
}
for (const key of COMPOSER_KEYS) {
  const mic = /** @type {HTMLButtonElement | null} */ ($(PANES[key].mic)), msg = boxOf(key);
  if (!mic || !msg) continue;
  const form = /** @type {HTMLFormElement | null} */ ($(PANES[key].form));
  stopDictation[key] = bindDictation({ key, mic, msg, form, send: form?.querySelector("button[type=submit]") || null,
    getSession: () => draftFor[key] });
}
/** @param {KeyboardEvent} ev */
function mainEnter(ev) {
  if (S.chatView && (ev.ctrlKey || ev.metaKey)) {
    ev.preventDefault();
    if (msgBox.value.trim() || attachItemsOf(draftFor.main).length) submitMsg({ forceSendNow: S.prefs.sendmode !== "now" });
    else sendWaitingNow();
    return;
  }
  if (!window.matchMedia("(pointer: fine)").matches) return;
  ev.preventDefault();
  submitMsg();
}
msgBox.addEventListener("keydown", (ev) => {
  if (handlePaletteKey("main", ev) || handleHistoryKey("main", ev)) return;
  if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) mainEnter(ev);
});
/** @param {HTMLElement} m */
function fitMsg(m) {
  if (!m.offsetHeight) return;
  m.style.height = "auto";
  const cs = getComputedStyle(m), pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
  const max = (wide.matches ? 12 : 8) * parseFloat(cs.lineHeight) + pad;
  m.style.height = `${Math.min(m.scrollHeight, max)}px`;
  m.style.overflowY = m.scrollHeight > max ? "auto" : "hidden";
}

const MSG_HISTORY_KEY = "deck-msg-history";
const MSG_HISTORY_MAX = 50;
const MSG_HISTORY_SESSIONS = 40;
const MONTH = 30 * 86400e3;
const DECK_READER_NOTE_RE = /\n\n\[Deck: the (?:reader|code editor) beside this chat has open: [^\n]+\]$/;
/** @typedef {{ items: string[]; at: number }} HistoryEntry */
/** @type {Record<string, HistoryEntry | undefined>} */
const msgHistory = readJson(MSG_HISTORY_KEY, {});
for (const [k, d] of Object.entries(msgHistory)) {
  if (!d || !(d.at > Date.now() - MONTH) || !Array.isArray(d.items) || !d.items.length) delete msgHistory[k];
}
function saveMsgHistoryStore() {
  dropOldest(msgHistory, MSG_HISTORY_SESSIONS);
  writeJson(MSG_HISTORY_KEY, msgHistory);
}
/** @param {string | null | undefined} text */
function cleanHistoryText(text) {
  const t = splitAttached(stripMentionNote(String(text || "")).replace(DECK_READER_NOTE_RE, ""))[0].trim();
  return /^\[Request interrupted by user/.test(t) ? "" : t;
}
/** @param {string | null} name @param {string} text */
function recordSentMessage(name, text) {
  const clean = cleanHistoryText(text);
  if (!name || !clean) return;
  recordTypedModel(name, clean);
  const entry = msgHistory[name] || { items: [], at: 0 };
  msgHistory[name] = entry;
  if (entry.items[entry.items.length - 1] !== clean) entry.items = [...entry.items, clean].slice(-MSG_HISTORY_MAX);
  entry.at = Date.now();
  saveMsgHistoryStore();
}
/** @param {string[] | undefined} chatList @param {string[] | undefined} localList */
function mergeMsgHistory(chatList, localList) {
  /** @type {string[]} */
  const out = [];
  /** @param {string} t */
  const push = (t) => { if (t && out[out.length - 1] !== t) out.push(t); };
  const c = (chatList || []).map(cleanHistoryText).filter(Boolean);
  const l = (localList || []).map(cleanHistoryText).filter(Boolean);
  let li = 0;
  for (const msg of c) {
    const hit = l.indexOf(msg, li);
    if (hit >= 0) { l.slice(li, hit).forEach(push); li = hit + 1; }
    push(msg);
  }
  l.slice(li).forEach(push);
  return out;
}
/** @typedef {{ idx: number; draft: string; list: string[]; pristine: boolean }} HistoryNav */
/** @returns {HistoryNav} */
const freshNav = () => ({ idx: -1, draft: "", list: [], pristine: false });
/** @type {Record<ComposerKey, HistoryNav>} */
const historyNav = { main: freshNav(), chat2: freshNav() };
/** @param {ComposerKey} key */
function resetHistoryNav(key) { historyNav[key] = freshNav(); }
/** @param {ComposerKey} key */
function onHistoryInput(key) {
  const nav = historyNav[key];
  if (nav.idx < 0) return;
  const box = boxOf(key);
  nav.pristine = false;
  if (box) nav.list[nav.idx] = box.value;
}
/** @param {HTMLTextAreaElement} box */
function isSingleVisualLine(box) {
  const val = box.value;
  if (val.includes("\n")) return false;
  if (!val || !box.offsetHeight) return true;
  const cs = getComputedStyle(box);
  const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.4 || 20;
  const pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
  return box.scrollHeight <= lh * 1.6 + pad;
}
/** @type {HTMLDivElement | null} */
let historyMirror = null;
function getHistoryMirror() {
  if (historyMirror?.isConnected) return historyMirror;
  if (typeof document === "undefined" || !document.body) return null;
  const el = document.createElement("div");
  el.setAttribute("aria-hidden", "true");
  el.style.cssText = "position:fixed;top:-9999px;left:-9999px;visibility:hidden;pointer-events:none;white-space:pre-wrap;overflow-wrap:break-word;word-wrap:break-word;";
  document.body.appendChild(el);
  historyMirror = el;
  return el;
}
const MIRROR_STYLES = /** @type {const} */ ([
  "font", "fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "wordSpacing", "tabSize",
  "paddingTop", "paddingRight", "paddingBottom", "paddingLeft",
]);
/** @param {HTMLTextAreaElement} box @param {string} val @param {number} pos @param {boolean} up */
function measureBoundaryLine(box, val, pos, up) {
  const mirror = getHistoryMirror();
  if (!mirror) return val.includes("\n");
  const cs = getComputedStyle(box);
  mirror.style.boxSizing = "border-box";
  mirror.style.width = `${box.clientWidth}px`;
  mirror.style.border = "0";
  for (const prop of MIRROR_STYLES) mirror.style[prop] = cs[prop];
  const first = document.createElement("span");
  const caret = document.createElement("span");
  const last = document.createElement("span");
  first.textContent = caret.textContent = last.textContent = "\u200b";
  mirror.replaceChildren(first, document.createTextNode(val.slice(0, pos)), caret, document.createTextNode(val.slice(pos)), last);
  const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.4 || 20;
  return (up ? caret.offsetTop - first.offsetTop : last.offsetTop - caret.offsetTop) < lh * 0.5;
}
/** @param {ComposerKey} key @param {HTMLTextAreaElement} box @param {string} text */
function applyHistoryValue(key, box, text) {
  closePalette(key);
  box.value = text;
  fitMsg(box);
  box.setSelectionRange(text.length, text.length);
  box.scrollTop = box.scrollHeight;
  syncComposerText(key);
  keepComposerDraft(key);
}
const MODIFIERS = ["Shift", "Control", "Meta", "Alt"];
/** @param {ComposerKey} key @param {KeyboardEvent} ev */
function handleHistoryKey(key, ev) {
  const nav = historyNav[key], box = boxOf(key), target = paneOf(key).targetName();
  if (!isRecallKey(ev)) { if (!MODIFIERS.includes(ev.key)) nav.pristine = false; return false; }
  if (!box || !target) return false;
  if (box.selectionStart !== box.selectionEnd) { nav.pristine = false; return false; }
  const up = ev.key === "ArrowUp";
  if (!nav.pristine && !caretAtEdge(box, up)) return false;
  if (up) return historyUp(key, box, ev, target);
  if (nav.idx < 0) return false;
  ev.preventDefault();
  historyDown(key, box);
  return true;
}
/** @param {KeyboardEvent} ev */
const isRecallKey = (ev) => (ev.key === "ArrowUp" || ev.key === "ArrowDown") && !(ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing);
/** @param {HTMLTextAreaElement} box @param {boolean} up */
function caretAtEdge(box, up) {
  const val = box.value;
  if (!val) return true;
  const pos = box.selectionStart;
  if (pos === (up ? 0 : val.length) || isSingleVisualLine(box)) return true;
  if ((up ? val.slice(0, pos) : val.slice(pos)).includes("\n")) return false;
  if (typeof getComputedStyle === "function" && box.clientWidth) return measureBoundaryLine(box, val, pos, up);
  return val.includes("\n");
}
/** @param {ComposerKey} key @param {HTMLTextAreaElement} box @param {KeyboardEvent} ev @param {string} target */
function historyUp(key, box, ev, target) {
  const nav = historyNav[key];
  if (nav.idx < 0) {
    const list = mergeMsgHistory(paneOf(key).view?.userHistory, msgHistory[target]?.items);
    if (!list.length) return false;
    Object.assign(nav, { draft: box.value, list, idx: list.length });
  }
  ev.preventDefault();
  if (nav.idx === 0) return true;
  nav.idx--;
  nav.pristine = true;
  applyHistoryValue(key, box, nav.list[nav.idx]);
  return true;
}
/** @param {ComposerKey} key @param {HTMLTextAreaElement} box */
function historyDown(key, box) {
  const nav = historyNav[key];
  if (nav.idx < nav.list.length - 1) {
    nav.idx++;
    nav.pristine = true;
    applyHistoryValue(key, box, nav.list[nav.idx]);
    return;
  }
  const draft = nav.draft;
  resetHistoryNav(key);
  applyHistoryValue(key, box, draft);
}

const DRAFTS_KEY = "deck-drafts";
/** @type {Record<string, { text: string; at: number } | undefined>} */
const drafts = readJson(DRAFTS_KEY, {});
for (const [k, d] of Object.entries(drafts)) if (!d || !(d.at > Date.now() - MONTH)) delete drafts[k];
/** @type {Record<ComposerKey, string | null>} */
const draftFor = { main: null, chat2: null };
/** @type {Record<ComposerKey, ReturnType<typeof setTimeout> | undefined>} */
const draftTimer = { main: undefined, chat2: undefined };
/** @param {ComposerKey} key */
function keepComposerDraft(key) {
  clearTimeout(draftTimer[key]);
  const name = draftFor[key];
  if (!name) return;
  const text = boxOf(key)?.value ?? "";
  if (text.trim()) drafts[name] = { text, at: Date.now() }; else delete drafts[name];
  writeJson(DRAFTS_KEY, drafts);
}
const keepChat2Draft = () => keepComposerDraft("chat2");
function keepAllDrafts() { keepComposerDraft("main"); keepComposerDraft("chat2"); }
/** @param {string} oldName @param {string} newName */
function migrateComposerKey(oldName, newName) {
  if (!oldName || !newName || oldName === newName) return;
  const moved = drafts[oldName];
  if (moved) { drafts[newName] = moved; delete drafts[oldName]; writeJson(DRAFTS_KEY, drafts); }
  const files = sessionAttaches.get(oldName);
  if (files) { sessionAttaches.set(newName, files); sessionAttaches.delete(oldName); }
  const hist = msgHistory[oldName];
  if (hist) { msgHistory[newName] = hist; delete msgHistory[oldName]; saveMsgHistoryStore(); }
  for (const key of COMPOSER_KEYS) if (draftFor[key] === oldName) draftFor[key] = newName;
  if (S.menuSession === oldName) S.menuSession = newName;
}
/** @param {ComposerKey} key @param {string | null} name */
function switchDraft(key, name) {
  if (name === draftFor[key]) return;
  resetHistoryNav(key);
  stopDictation[key](true);
  keepComposerDraft(key);
  draftFor[key] = name;
  const box = boxOf(key);
  if (!box) return;
  box.value = (name && drafts[name]?.text) || "";
  fitMsg(box);
  if (key === "main") renderAttached();
  syncComposerText(key);
}
/** @param {string | null} name */
const useDraft = (name) => switchDraft("main", name);
/** @param {string | null} name */
const useChat2Draft = (name) => switchDraft("chat2", name || null);
for (const key of COMPOSER_KEYS) {
  const box = boxOf(key);
  box?.addEventListener("input", () => {
    onHistoryInput(key);
    if (key === "main") fitMsg(box);
    clearTimeout(draftTimer[key]);
    draftTimer[key] = setTimeout(() => keepComposerDraft(key), 250);
  });
  box?.addEventListener("pointerdown", () => { historyNav[key].pristine = false; });
  box?.addEventListener("blur", () => keepComposerDraft(key));
}
addEventListener("pagehide", keepAllDrafts);
addEventListener("beforeunload", keepAllDrafts);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") keepAllDrafts(); });

/** @type {Map<string, string>} */
const readerSent = new Map();
/** @param {Element} t */
const docTabLabel = (t) => (t.classList.contains("on") ? `${t.getAttribute("title") || ""} (showing)` : t.getAttribute("title") || "");
/** @param {{ host: string; root: string; path: string; key: string; dirty: boolean }} t @param {string} host */
function codeTabLabel(t, host) {
  const at = t.host !== host ? `${t.host}:` : "";
  return `${at}${t.root}/${t.path}${t.key === codeShown ? " (showing)" : ""}${t.dirty ? " (unsaved edits)" : ""}`;
}
function besideNote() {
  if (S.prefs.readernote === false) return "";
  if (S.pane.k === "review") {
    const tabs = [...document.querySelectorAll("#doctabs .doctab")];
    if (tabs.length) return `[Deck: the reader beside this chat has open: ${tabs.map(docTabLabel).join(", ")}]`;
  }
  if (S.pane.k !== "code" || !codeTabs.length) return "";
  const host = hostOf(S.attached || "");
  return `[Deck: the code editor beside this chat has open: ${codeTabs.map((t) => codeTabLabel(t, host)).join(", ")}]`;
}
/** @param {string} text */
function withReader(text) {
  if (!S.chatView || !text.trim() || !S.attached) return text;
  const note = besideNote();
  if ((readerSent.get(S.attached) ?? "") === note) return text;
  readerSent.set(S.attached, note);
  return note ? `${text.trim()}\n\n${note}` : text;
}

/** @type {Map<string, Attachment[]>} */
const sessionAttaches = new Map();
/** @param {string | null} name @returns {Attachment[]} */
const attachItemsOf = (name) => (name && sessionAttaches.get(name)) || [];
/** @param {string} name */
function listFor(name) {
  const list = sessionAttaches.get(name) || [];
  sessionAttaches.set(name, list);
  return list;
}
/** @param {string} name @returns {ComposerKey | null} */
function boxShowing(name) {
  if (name === draftFor.main) return "main";
  return name === sidePane.name ? "chat2" : null;
}
/** @param {string} name */
function redrawAttaches(name) {
  const key = boxShowing(name);
  if (key === "main") renderAttached(); else if (key === "chat2") renderChat2Attached();
  if (key) syncComposerText(key);
}
/** @param {string} id @param {string | null} [targetName] */
function attachFromShelf(id, targetName = draftFor.main) {
  const it = shelfLive.find((x) => x.id === id);
  if (!it || !targetName) return;
  const list = listFor(targetName);
  const add = it.kind === "folder" ? shelfLive.filter((x) => x.folder === id) : [it];
  for (const x of add.filter((y) => !list.some((a) => a.id === y.id))) {
    const a = /** @type {Attachment} */ ({ ...x, text: x.text || "", open: false });
    list.push(a);
    if (x.cut) void fullItem(x).then((f) => { a.text = f.text; delete a.cut; });
  }
  redrawAttaches(targetName);
}
/** @param {number} n */
const sizeText = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.ceil(n / 1024)} KB`);
/** @param {File[]} files @param {ComposerKey} key */
async function uploadToChat(files, key = "main") {
  if (!paneOf(key).view || !draftFor[key]) { toast("Open a chat first"); return; }
  let name = draftFor[key] || "";
  if (isDraft(name)) {
    const real = await materializeDraft(name, { text: "" });
    if (!real) return;
    name = real;
  }
  for (const f of files) await uploadOne(f, name);
}
/** @param {File} f @param {string} name */
async function uploadOne(f, name) {
  if (f.size > 30 * 1024 * 1024) { toast(`${f.name}: too big (30 MB at most)`); return; }
  /** @type {Attachment} */
  const row = { id: `up-${Date.now()}-${Math.random()}`, kind: "upload", open: false, title: `${f.name} (uploading…)`, text: "", fixed: true };
  listFor(name).push(row);
  redrawAttaches(name);
  try {
    /** @type {{ name: string; host: string; path: string; size: number }} */
    const out = await apiAs("POST", `/api/sessions/${encodeURIComponent(name)}/upload?name=${encodeURIComponent(f.name)}`, f);
    Object.assign(row, { title: out.name, fixed: false, text: `Uploaded to ${out.host}: ${out.path} (${sizeText(out.size)})` });
  } catch (e) {
    const cur = attachItemsOf(name), idx = cur.indexOf(row);
    if (idx >= 0) cur.splice(idx, 1);
    toast(`${f.name}: ${errText(e) || "upload failed"}`);
  }
  redrawAttaches(name);
}
/** @param {DataTransfer | null} dt */
function pastedFiles(dt) {
  const files = [...(dt?.files || [])];
  const stamp = new Date().toISOString().slice(0, 19).replace(/[T:]/g, "-");
  return files.map((f, i) => /^image\.\w+$/.test(f.name) || !f.name
    ? new File([f], `pasted-${stamp}${files.length > 1 ? `-${i + 1}` : ""}.${(f.type.split("/")[1] || "png").replace("jpeg", "jpg")}`, { type: f.type })
    : f);
}
/** @param {Element} t */
const pastedInChat2 = (t) => S.view === "term" && Boolean(t.closest("#chat2pane")) && Boolean(sidePane.view && sidePane.name) && !t.closest("dialog");
document.addEventListener("paste", (e) => {
  const files = pastedFiles(e.clipboardData), t = /** @type {Element} */ (e.target);
  if (!files.length) return;
  if (pastedInChat2(t)) { e.preventDefault(); void uploadToChat(files, "chat2"); return; }
  if (!S.chatView || S.view !== "term" || t.closest("dialog, #shelf, #docpane, #codepane, #webpane, #custompane, #pagepane")) return;
  e.preventDefault();
  void uploadToChat(files);
});
for (const key of COMPOSER_KEYS) {
  const input = /** @type {HTMLInputElement | null} */ ($(PANES[key].upfile));
  input?.addEventListener("change", () => { const files = [...(input.files || [])]; input.value = ""; void uploadToChat(files, key); });
}
/** @param {HTMLElement | null} zone @param {ComposerKey} key @param {() => boolean} ready */
function bindDrop(zone, key, ready) {
  if (!zone) return;
  /** @param {DragEvent} e */
  const has = (e) => Boolean(e.dataTransfer?.types.includes("Files")) && ready();
  zone.addEventListener("dragover", (e) => {
    if (!has(e)) return;
    e.preventDefault();
    zone.classList.add("dropchat");
  });
  zone.addEventListener("dragleave", (e) => { if (!zone.contains(/** @type {Node | null} */ (e.relatedTarget))) zone.classList.remove("dropchat"); });
  zone.addEventListener("drop", (e) => {
    if (!has(e)) return;
    e.preventDefault();
    zone.classList.remove("dropchat");
    void uploadToChat([...(e.dataTransfer?.files || [])], key);
  });
}
const termEl = $("#term");
bindDrop(termEl, "main", () => Boolean(termEl?.classList.contains("chat")));
bindDrop($("#chat2pane"), "chat2", () => Boolean(sidePane.view && sidePane.name));

/** @type {Record<AttachKind, string>} */
const ATTACH_TAG = { nl: "NL", doc: "Doc", quote: "Quote", link: "Link", upload: "File", turn: "Turn" };
/** @param {HTMLElement | null} box @param {Attachment[]} items @param {() => void} redraw */
function renderAttachList(box, items, redraw) {
  if (!box) return;
  box.hidden = !items.length;
  box.replaceChildren(...items.map((it, i) => {
    const body = h("div", { class: "cprose attbody" });
    if (it.open) body.innerHTML = chatMarkdown(it.text);
    return h("div", { class: `att${it.open ? " open" : ""}` },
      h("div", { class: "atthead" },
        h("button", { type: "button", class: "atttoggle", onclick: () => { it.open = !it.open; redraw(); } },
          h("span", { class: `shelfkind k-${it.kind}` }, ATTACH_TAG[it.kind]), " ",
          it.title || it.text.split("\n")[0].slice(0, 120)),
        it.fixed ? null : h("button", { type: "button", class: "attx", "aria-label": "Remove", onclick: () => { items.splice(i, 1); redraw(); } }, "×")),
      it.open ? body : null);
  }));
}
/** @param {ComposerKey} key */
function renderAttachedOf(key) {
  const name = key === "main" ? draftFor.main : sidePane.name;
  renderAttachList($(PANES[key].attach), attachItemsOf(name), () => { renderAttachedOf(key); syncComposerText(key); });
  S.hasAttachments = [...sessionAttaches.values()].some((a) => a.length > 0);
}
const renderAttached = () => renderAttachedOf("main");
const renderChat2Attached = () => renderAttachedOf("chat2");
/** @type {Record<AttachKind, (it: Attachment, n: number, target: string | null) => string>} */
const ATTACH_PART = {
  doc: docPart,
  link: (it, n) => `## ${n}. Pinned page: ${it.title || ""}\n\n${it.url || ""}${it.text ? `\n\n${it.text}` : ""}`,
  upload: (it, n) => `## ${n}. File: ${it.title || ""}\n\n${it.text}`,
  quote: (it, n) => `## ${n}. Highlighted in ${it.from || ""}\n\n${it.text.split("\n").map((l) => `> ${l}`).join("\n")}`,
  nl: (it, n) => `## ${n}. ${it.title || "Saved reply"}\n\n${it.text}`,
  turn: (it, n) => `## ${n}. ${it.title || "Saved turn"}\n\n${it.text}`,
};
/** @param {string} text @param {Attachment[]} items @param {string | null} target */
function withAttachedItems(text, items, target) {
  if (!items.length) return text;
  return `${text.trim()}${ATTACHED}${items.map((it, i) => ATTACH_PART[it.kind](it, i + 1, target)).join("\n\n")}`.trim();
}
/** @param {string} text */
const withAttached = (text) => (S.chatView ? withAttachedItems(text, attachItemsOf(draftFor.main), S.attached) : text);
/** @param {string} name @param {string} text */
const withAttachedFor = (name, text) => withAttachedItems(text, attachItemsOf(name), name);
/** @param {Attachment} it @param {number} n @param {string | null} target */
function docPart(it, n, target) {
  const head = `## ${n}. Document: ${it.title || it.file?.name || "untitled"}`;
  if (it.file && target && hostOf(target) === it.file.host) {
    return it.file.linked ? `${head}\n\nThe file: ${it.file.path}` : `${head}\n\nThe file: ${it.file.path}\nIts text: ${it.file.path}.txt`;
  }
  const cut = 100000;
  return `${head}\n\n${it.text.slice(0, cut)}${it.text.length > cut ? "\n\n(cut here: the rest is on the shelf)" : ""}`;
}
/** @param {Attachment} item */
function attachQuote(item) {
  const name = draftFor.main;
  if (!name) return;
  sessionAttaches.set(name, [...attachItemsOf(name).filter((a) => a.kind !== "quote"), item]);
  renderAttached();
  syncHasText();
}

export {
  agentEfforts, attachFromShelf, attachItemsOf, attachQuote, cleanHistoryText, closeChat2Palette, closeMenu, editInBox, fillMenu, fitMsg,
  handleHistoryKey, handlePaletteKey, insertSkillIntoChat, invalidateSlashSkills, isBuiltInCommand,
  effortLevels, keepChat2Draft, migrateComposerKey, modelEfforts, modelLabel, modelVariants, openModelChoice, preloadModels, recordSentMessage, refreshSlashWorkflows, renderAttached,
  renderChat2Attached, resetHistoryNav, sessionAttaches, stopChat2Dictation, updatePalette, useChat2Draft, useDraft, withAttachedFor, withMentions,
};
