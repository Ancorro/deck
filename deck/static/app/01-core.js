// @ts-check
// Core: shared agent config, consolidated helpers, single state object S, the API, and live session stream.

// An id from index.html (dom.d.ts) gives that element, typed by its tag; any other selector may match nothing.
/** @template {string} K @typedef {K extends keyof DeckIds ? HTMLElementTagNameMap[DeckIds[K]] : HTMLElement | null} Found */
/** @template {string} K @param {K} s @returns {Found<K>} */
const $ = (s) => /** @type {Found<K>} */ (document.querySelector(s));

/** @type {Record<string, string>} */
const KEYS = { esc: "\x1b", tab: "\t", stab: "\x1b[Z", ctrlc: "\x03", up: "\x1b[A", down: "\x1b[B", left: "\x1b[D", right: "\x1b[C", enter: "\r" };

/** @type {AgentSpec[]} */
const AGENTS = [
  { id: "claude", name: "Claude", glyph: "✳", effort: ["low", "medium", "high", "xhigh", "max"] },
  { id: "codex", name: "Codex", glyph: "❖", effort: ["minimal", "low", "medium", "high", "xhigh"] },
  { id: "opencode", name: "OpenCode", glyph: "▣", modelHint: "provider/model" },
  { id: "pi", name: "Pi", glyph: "π", effort: ["off", "minimal", "low", "medium", "high", "xhigh", "max"], noYolo: true },
  { id: "agy", name: "Gemini", glyph: "◭", modelHint: "agy", effort: ["low", "medium", "high", "xhigh", "max"] },
  { id: "acp", name: "ACP", glyph: "◈", noModelList: true },
];
/** @type {Record<string, string>} */
const AGENT_NAME = Object.fromEntries(AGENTS.map((a) => [a.id, a.name]));
/** @type {Record<string, string>} */
const TEXT_LABEL = { shell: "Command", ...Object.fromEntries(AGENTS.map((a) => [a.id, "Prompt (optional)"])) };
/** @type {Record<string, string>} */
const ICON = { shell: "›_", ...Object.fromEntries(AGENTS.map((a) => [a.id, a.glyph])), terminal: "$", computer: "▭" };
/** @type {string[]} */
const AGENT_TYPES = AGENTS.map((a) => a.id);
/** @type {{ id: ModelLevelKey; label: string }[]} */
const MODEL_LEVELS = [
  { id: "weak", label: "Default weak" },
  { id: "medium", label: "Default medium" },
  { id: "big", label: "Default big" },
];

/** @param {ButtonItem | null | undefined} b */
const asksArg = (b) => b?.type === "shell" && (!!b.fields?.length || /\$(\d|\{\d\}|@)/.test(b.text || ""));
/** @param {{ agents?: unknown }} s @returns {string[]} */
const agentsOn = (s) => (Array.isArray(s.agents) ? s.agents.filter((a) => typeof a === "string") : []);

/** @param {string} type @returns {string | SVGSVGElement} */
function icon(type) {
  if (type !== "claude" && type !== "codex") return ICON[type] || "›_";
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "logo");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#logo-${type}`);
  svg.append(use);
  return svg;
}

const TINTS = ["#ff6a33", "#3d8bff", "#1fa855", "#a070ff", "#ec4f8f", "#10a5b5", "#c99400"];
/** @type {Session[] | null} */
let tintFor = null;
/** @type {Map<string, string>} */
let tintMap = new Map();

/** @param {string} name */
function hashTint(name) {
  let i = 7;
  for (let j = 0; j < name.length; j++) i = (i * 31 + name.charCodeAt(j)) >>> 0;
  return i % TINTS.length;
}

/** @param {string} name */
function tint(name) {
  if (tintFor !== S.sessions) {
    tintFor = S.sessions;
    tintMap = new Map();
    const used = new Set();
    const sorted = [...S.sessions].sort((a, b) => a.created - b.created || (a.name < b.name ? -1 : 1));
    for (const s of sorted) {
      let i = hashTint(s.name);
      for (let k = 0; k < TINTS.length && used.has(i); k++) i = (i + 1) % TINTS.length;
      used.add(i);
      tintMap.set(s.name, TINTS[i]);
    }
  }
  return tintMap.get(name) ?? TINTS[0];
}

/** @param {AgentSpec[] | undefined} specs */
function applyAgentSpecs(specs) {
  if (!Array.isArray(specs) || !specs.length) return;
  const oldIds = AGENTS.map((a) => a.id);
  AGENTS.splice(0, AGENTS.length, ...specs);
  for (const id of oldIds) { delete AGENT_NAME[id]; delete TEXT_LABEL[id]; delete ICON[id]; }
  for (const a of specs) {
    AGENT_NAME[a.id] = a.name;
    TEXT_LABEL[a.id] = "Prompt (optional)";
    ICON[a.id] = a.glyph;
  }
  AGENT_TYPES.splice(0, AGENT_TYPES.length, ...specs.map((a) => a.id));
}

// ---- safe storage & utility helpers ----
/** @param {string} raw @returns {unknown} */
function safeParse(raw) {
  try {
    return /** @type {unknown} */ (JSON.parse(raw));
  } catch {
    return undefined;
  }
}

// localStorage, which a private window or a blocked site may refuse: reads give "", writes last this visit only.
/** @param {string} key */
function readKey(key) {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}
/** @param {string} key @param {string} val */
function writeKey(key, val) {
  try {
    localStorage.setItem(key, val);
  } catch {
    return; // kept for this visit only
  }
}
// The stored JSON is the page's own, so it is trusted to have the fallback's shape.
/** @template T @param {string} key @param {T} fallback @returns {T} */
function readJson(key, fallback) {
  const raw = readKey(key);
  const val = raw ? /** @type {T | undefined} */ (safeParse(raw)) : undefined;
  return val ?? fallback;
}
/** @param {string} key @param {unknown} val */
const writeJson = (key, val) => writeKey(key, JSON.stringify(val));

/** @param {WebSocket | null | undefined} sock @returns {null} */
function closeSocket(sock) {
  if (sock) {
    sock.onclose = null;
    sock.close();
  }
  return null;
}

/** @param {number | undefined} n @returns {string} */
function fmtSize(n) {
  if (typeof n !== "number" || n < 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

// ---- single page state object & typed event bus ----
/** @type {Prefs} */
const defaultPrefs = { agent: "claude", folder: "", yolo: false, theme: "system", palette: "default", font: 13, pcfont: 13 };

/** @type {State} */
const S = {
  view: "deck",
  pane: { k: "none" },
  buttons: [],
  sessions: [],
  hostsSeen: [],
  syncSeen: "",
  term: null,
  fit: null,
  ws: null,
  attached: null,
  reconnectTimer: 0,
  chatNames: new Set(),
  chatView: null,
  menuReq: null,
  menuSession: null,
  led: "#ff4f12",
  prefs: Object.assign(defaultPrefs, readJson("deck-prefs", {})),
  chat2Wanted: false,
  docDirty: false,
  codeDirty: false,
  renaming: false,
  hasAttachments: false,
  remoteHost: "",
};

// Page events, so 01-core can reach later modules without importing them: name -> what the listener gets.
/** @typedef {{ sync: undefined; sessions: { sessions: Session[]; rev: string }; render: undefined; pair: PairMode }} PageEvents */
/** @type {{ [E in keyof PageEvents]: ((detail: PageEvents[E]) => void)[] }} */
const bus = { sync: [], sessions: [], render: [], pair: [] };
/** @template {keyof PageEvents} E @param {E} name @param {(detail: PageEvents[E]) => void} fn */
function onEvent(name, fn) {
  bus[name].push(fn);
}
/** @template {keyof PageEvents} E @param {E} name @param {PageEvents[E]} detail */
function emitEvent(name, detail) {
  for (const fn of bus[name]) fn(detail);
}

/** @param {unknown} v @returns {v is Record<string, unknown>} */
const isRecord = (v) => typeof v === "object" && v !== null;

// The nearest element at or above an event's target that matches sel.
/** @param {EventTarget | null} t @param {string} sel */
const closestEl = (t, sel) => {
  const el = t instanceof Element ? t.closest(sel) : null;
  return el instanceof HTMLElement ? el : null;
};

/** @param {unknown} err */
const errText = (err) => (err instanceof Error ? err.message : String(err));

// ---- layout & theme media queries ----
const wideMq = window.matchMedia("(min-width: 1100px), (pointer: fine)");
function isPcLayout() {
  const q = new URLSearchParams(location.search);
  if (q.has("pc")) return q.get("pc") !== "0";
  const saved = readKey("deck-pc");
  return saved === "1" || saved === "0" ? saved === "1" : wideMq.matches;
}
function syncPcClass() {
  const on = isPcLayout();
  document.documentElement.classList.toggle("pc", on);
  return on;
}
syncPcClass();

const wide = {
  get matches() { return isPcLayout(); },
  /** @param {string} type @param {(ev: MediaQueryListEvent) => void} fn @param {boolean | AddEventListenerOptions} [opts] */
  addEventListener(type, fn, opts) {
    if (type !== "change") return;
    let prev = isPcLayout();
    wideMq.addEventListener("change", (ev) => {
      const next = syncPcClass();
      if (next !== prev) { prev = next; fn(ev); }
    }, opts);
  },
};
const sysDark = window.matchMedia("(prefers-color-scheme: dark)");
function shownTheme() {
  if (S.prefs.theme !== "system") return S.prefs.theme;
  return sysDark.matches ? "dark" : "light";
}
const fontKey = () => (wide.matches ? "pcfont" : "font");
const font = () => Number(S.prefs[fontKey()] ?? 13);
const uiKey = () => (wide.matches ? "pcui" : "ui");
const uiZoom = () => Number(S.prefs[uiKey()] ?? 100) / 100;
const uiTextKey = () => (wide.matches ? "pcuitext" : "uitext");
const uiText = () => Number(S.prefs[uiTextKey()] ?? 100) / 100;
const termFont = () => Math.round(font() * uiZoom());

/** @typedef {{ hosts: HostSeen[]; sync?: { rev?: string | number } }} SessionsAll */

/** @returns {Promise<Session[]>} */
async function listSessions() {
  const data = /** @type {SessionsAll} */ (await api("GET", "/api/sessions/all"));
  return takeSessions(data);
}

/** @param {SessionsAll} all @returns {Session[]} */
function takeSessions(all) {
  S.hostsSeen = all.hosts;
  const rev = all.sync?.rev;
  const v = rev == null ? "" : String(rev);
  if (S.syncSeen && v !== S.syncSeen) emitEvent("sync", undefined);
  S.syncSeen = v;
  return all.hosts.flatMap((x) => x.sessions.filter((s) => s.deck).map((s) => ({
    ...s, name: `${x.name}/${s.name}`, host: x.name, offline: x.online === false,
  })));
}

/** @param {HTMLElement} el @param {string} k @param {unknown} v */
function setAttr(el, k, v) {
  if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), /** @type {EventListener} */ (v));
  else if (k === "class" && typeof v === "string") el.className = v;
  else if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") el.setAttribute(k, String(v));
}

/** @template {keyof HTMLElementTagNameMap} K @param {K} tag @param {Record<string, unknown>} [attrs] @param {...unknown} kids @returns {HTMLElementTagNameMap[K]} */
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) setAttr(el, k, v);
  for (const k of kids.flat()) {
    if (k instanceof Node) el.append(k);
    else if (typeof k === "string" || typeof k === "number") el.append(String(k));
  }
  return el;
}

/** @param {{ glyph?: unknown; title: string; sub?: string | null; tag?: string | null; onclick?: EventListener; extra?: unknown[] | null; cls?: string }} cfg */
function hostRow({ glyph, title, sub, tag, onclick, extra, cls = "" }) {
  const cn = `hostrow${cls ? ` ${cls}` : ""}`;
  const el = onclick ? h("button", { type: "button", class: cn, onclick }) : h("div", { class: cn });
  if (glyph != null) el.append(h("span", { class: "cicon" }, glyph));
  el.append(h("b", {}, title));
  if (sub != null) el.append(h("span", {}, sub));
  if (tag != null) el.append(h("em", {}, tag));
  if (extra) el.append(.../** @type {(Node | string)[]} */ (extra.filter(Boolean)));
  return el;
}

// A form's named control from index.html; a missing one is a bug in the page, not a state to handle.
/** @param {HTMLFormElement} form @param {string} name */
function field(form, name) {
  const el = form.elements.namedItem(name);
  if (el instanceof HTMLInputElement || el instanceof HTMLSelectElement || el instanceof HTMLTextAreaElement) return el;
  throw new Error(`no field ${name} in #${form.id}`);
}

/** @param {HTMLElement} box @param {Node[]} rows @param {string} empty */
function renderList(box, rows, empty) {
  box.replaceChildren(...(rows.length ? rows : [h("p", { class: "hint" }, empty)]));
}

function trashIcon() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "ticon");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = '<path d="M4 7h16M10 11v6M14 11v6M5 7l1 12a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-12M9 7V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v3"/>';
  return svg;
}

function archiveIcon() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "ticon");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8M10 12h4"/>';
  return svg;
}

const ASSETS = /** @type {HTMLMetaElement | null} */ (document.querySelector('meta[name="deck-assets"]'))?.content;
/** @type {ReturnType<typeof setInterval> | number} */
let reloadTimer = 0;

/** @param {string} id */
function hasInputVal(id) {
  const el = /** @type {HTMLTextAreaElement | null} */ ($(id));
  return Boolean(el?.value);
}

/** @param {string} id */
function isMicBusy(id) {
  const el = $(id);
  return Boolean(el?.classList.contains("on") || el?.classList.contains("busy"));
}

function isPageBusy() {
  if (hasInputVal("#msg") || hasInputVal("#chat2msg") || document.querySelector("dialog[open]")) return true;
  if (S.hasAttachments || isMicBusy("#mic") || isMicBusy("#chat2mic")) return true;
  return Boolean(S.renaming || document.querySelector("#chips input, #layouts input") || S.docDirty || S.codeDirty);
}

function reloadWhenIdle() {
  if (reloadTimer) return;
  reloadTimer = setInterval(() => {
    if (document.visibilityState === "visible" && !isPageBusy()) location.reload();
  }, 2000);
}

// ---- host routing & HTTP API ----
const HOME_HOST = /** @type {HTMLMetaElement | null} */ (document.querySelector('meta[name="deck-host"]'))?.content || "";
/** @param {string | null | undefined} n */
const fullName = (n) => (!n || n.includes("/") ? (n || "") : `${HOME_HOST}/${n}`);
/** @param {string} n */
const hostOf = (n) => (n.includes("/") ? n.slice(0, n.indexOf("/")) : HOME_HOST);
/** @param {string} n */
const realName = (n) => (n.includes("/") ? n.slice(n.indexOf("/") + 1) : n);
/** @param {string | null | undefined} host */
const hostBase = (host) => (!host || host === HOME_HOST ? "" : `/peer/${encodeURIComponent(host)}`);
/** @param {string} n */
const viaHost = (n) => hostBase(hostOf(n));

/** @param {string} path */
function route(path) {
  const m = path.match(/^\/api\/sessions\/([^/?]+)(.*)$/);
  const n = m && decodeURIComponent(m[1]);
  return n && n.includes("/") ? `${viaHost(n)}/api/sessions/${encodeURIComponent(realName(n))}${m[2]}` : path;
}
/** @param {string} n */
const wsPath = (n) => `${viaHost(n)}/ws/${encodeURIComponent(realName(n))}`;
const STARTS = /^\/api\/(agent|shell|bug|build|run\/[^/?]+)$/;

/** @param {unknown} body */
const isRawBody = (body) => body instanceof Blob || body instanceof ArrayBuffer || ArrayBuffer.isView(body) || body instanceof FormData;

/** @param {Response} r @returns {Promise<Record<string, unknown>>} */
async function readApiJson(r) {
  try {
    const val = /** @type {unknown} */ (await r.json());
    return val && typeof val === "object" ? /** @type {Record<string, unknown>} */ (val) : {};
  } catch {
    return {};
  }
}

/** @param {Response} r @param {Record<string, unknown>} data */
function makeApiError(r, data) {
  const err = /** @type {Error & { status?: number; retry?: boolean }} */ (
    new Error(typeof data.error === "string" ? data.error : r.statusText));
  err.status = r.status;
  if (data.retry) err.retry = true;
  return err;
}

/** @param {string} method @param {string} path @param {unknown} body @param {Record<string, string>} headers */
function buildApiReq(method, path, body, headers) {
  const at = method === "POST" && STARTS.test(path) && S.prefs.hosting === false ? S.remoteHost : "";
  const isJson = body != null && !isRawBody(body);
  const hds = isJson ? { "Content-Type": "application/json", ...headers } : { ...headers };
  const payload = /** @type {BodyInit | null | undefined} */ (isJson ? JSON.stringify(body) : body);
  return { at, url: at ? `${hostBase(at)}${path}` : route(path), init: { method, headers: hds, body: payload } };
}

/** @param {string} at @param {Record<string, unknown>} data */
function qualifySession(at, data) {
  if (at && typeof data.session === "string" && !data.session.includes("/")) data.session = `${at}/${data.session}`;
  return data;
}

// T is the route's JSON shape, named by the caller (`/** @type {Foo} */ const x = await api(...)`); unchecked.
/** @template [T=Record<string, unknown>] @param {string} method @param {string} path @param {unknown} [body] @param {Record<string, string>} [headers] @returns {Promise<T>} */
async function api(method, path, body, headers = {}) {
  const { at, url, init } = buildApiReq(method, path, body, headers);
  const r = await fetch(url, init);
  const v = r.headers.get("X-Deck-Assets");
  if (ASSETS && v && v !== ASSETS) reloadWhenIdle();
  const data = await readApiJson(r);
  if (data.unpaired || data.pending) emitEvent("pair", data.pending ? "wait" : "help");
  if (!r.ok) throw makeApiError(r, data);
  return /** @type {T} */ (qualifySession(at, data));
}

// A GET whose failure (no answer, an error status) gives the fallback instead.
/** @template T @param {string} path @param {NoInfer<T>} fallback @returns {Promise<T>} */
async function tryGet(path, fallback) {
  try {
    return await api("GET", path);
  } catch {
    return fallback;
  }
}

// At most 6 requests to other hosts at once (a browser's per-origin limit), the rest wait their turn.
let limitRunning = 0;
/** @type {(() => void)[]} */
const limitQueue = [];
/** @template T @param {() => Promise<T>} fn @returns {Promise<T>} */
async function limit(fn) {
  if (limitRunning >= 6) await new Promise((/** @type {(v?: unknown) => void} */ go) => limitQueue.push(go));
  limitRunning++;
  try {
    return await fn();
  } finally {
    limitRunning--;
    limitQueue.shift()?.();
  }
}

/** @param {number} t */
function clock(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  /** @param {number} n */
  const p = (n) => String(n).padStart(2, "0");
  return s < 3600 ? `${p(Math.floor(s / 60))}:${p(s % 60)}` : `${Math.floor(s / 3600)}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
}

/** @param {number} t */
function since(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h${Math.floor((s % 3600) / 60)}m`;
  return `${Math.floor(s / 86400)}d`;
}

/** @param {HTMLElement} btn @param {string} [label] */
function confirmTwice(btn, label = "Tap again") {
  if (btn.dataset.armed) { delete btn.dataset.armed; btn.textContent = btn.dataset.label || ""; return true; }
  btn.dataset.label = btn.textContent || "";
  btn.dataset.armed = "1";
  btn.textContent = label;
  setTimeout(() => {
    if (!btn.dataset.armed) return;
    delete btn.dataset.armed;
    btn.textContent = btn.dataset.label || "";
  }, 3000);
  return false;
}

/** @param {HTMLElement} stack @param {boolean} show */
function syncToastPopover(stack, show) {
  try {
    if (show) {
      if (stack.matches(":popover-open")) stack.hidePopover();
      stack.showPopover();
    } else if (!stack.childElementCount) {
      stack.hidePopover();
    }
  } catch {
    return;
  }
}

/** @param {string} text */
function toast(text) {
  let stack = $("#toasts");
  if (!stack) {
    stack = h("div", { id: "toasts", popover: "manual", role: "status", "aria-live": "polite" });
    document.body.append(stack);
  }
  const el = h("div", { class: "toast" }, text);
  stack.append(el);
  syncToastPopover(stack, true);
  setTimeout(() => { el.remove(); syncToastPopover(stack, false); }, 4000);
}

/** @param {string} text */
async function copyText(text) {
  if (window.isSecureContext && navigator.clipboard) return navigator.clipboard.writeText(text);
  const t = h("textarea", { style: "position:fixed;opacity:0" });
  t.value = text;
  document.body.append(t);
  t.select();
  const ok = document.execCommand("copy");
  t.remove();
  if (!ok) throw new Error("copy refused");
}

/** @type {(() => void) | null} */
let popClose = null;
/** @type {{ owner: HTMLElement; at: number } | null} */
let popOwnerClosed = null;

// items: the menu's buttons (null for one left out). A run that takes the button decides itself whether the menu
// closes (false keeps it open, as for a second-tap confirm); one that takes nothing runs after the menu closes.
/** @param {number} x @param {number} y @param {(item: (text: string, run: (btn?: HTMLElement) => unknown) => HTMLButtonElement) => (Node | null)[]} items @param {HTMLElement | null} [owner] */
function popMenu(x, y, items, owner = null) {
  popClose?.();
  if (owner && popOwnerClosed?.owner === owner && Date.now() - popOwnerClosed.at < 350) {
    popOwnerClosed = null;
    return null;
  }
  popOwnerClosed = null;
  /** @param {string} text @param {(btn?: HTMLElement) => unknown} run */
  const item = (text, run) => h("button", {
    type: "button",
    onclick: async (/** @type {MouseEvent} */ e) => {
      const btn = /** @type {HTMLElement} */ (e.currentTarget);
      if (run.length && await run(btn) === false) return;
      close();
      if (!run.length) run();
    },
  }, text);
  const menu = h("div", { id: "tabmenu", class: "hpop tabmenu", role: "menu" }, ...items(item));
  const openDlgs = document.querySelectorAll("dialog[open]");
  (openDlgs[openDlgs.length - 1] || document.body).append(menu);
  const r = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(x, innerWidth - r.width - 8)) / uiZoom()}px`;
  menu.style.top = `${Math.max(8, Math.min(y, innerHeight - r.height - 8)) / uiZoom()}px`;
  /** @param {Event} e */
  const away = (e) => {
    const inside = e.type === "keydown"
      ? /** @type {KeyboardEvent} */ (e).key !== "Escape"
      : menu.contains(/** @type {Node} */ (e.target));
    if (inside) return;
    if (e.type === "pointerdown" && owner && owner.contains(/** @type {Node} */ (e.target))) popOwnerClosed = { owner, at: Date.now() };
    close();
  };
  const close = () => {
    menu.remove();
    for (const ev of ["pointerdown", "keydown"]) removeEventListener(ev, away, true);
    if (popClose === close) popClose = null;
  };
  popClose = close;
  for (const ev of ["pointerdown", "keydown"]) addEventListener(ev, away, true);
  return menu;
}

// A drag's state: the caller's own fields (C, from onDown) plus the pointer's.
/** @template {{ target: HTMLElement }} C @typedef {C & { pid: number; x: number; y: number; pointerType: string; timer: ReturnType<typeof setTimeout> | number; held: boolean; moved: boolean; live: boolean }} DragState */
/** @template {{ target: HTMLElement }} C @typedef {{ dist?: number; holdMs?: number; waitMove?: boolean; onDown: (e: PointerEvent) => C | null; immediate?: (st: DragState<C>, e: PointerEvent) => boolean; onHold?: (st: DragState<C>, e: PointerEvent) => void; onStart?: (st: DragState<C>, e: PointerEvent) => void; onMove?: (st: DragState<C>, e: PointerEvent) => void; onEnd?: (st: DragState<C>, e: PointerEvent) => void; onCancel?: (st: DragState<C>) => void; onAbort?: (st: DragState<C>) => void; allowClick?: (t: EventTarget | null) => boolean }} DragOpts */

/** @param {HTMLElement} el @param {number} pid */
function tryCapture(el, pid) {
  try { el.setPointerCapture?.(pid); } catch { return; }
}

/** @template {{ target: HTMLElement }} C @param {DragState<C>} st @param {PointerEvent} e @param {DragOpts<C>} opts @returns {"cancel" | "abort" | "wait" | "move"} */
function stepDragMove(st, e, opts) {
  if (!st.target.isConnected) return "cancel";
  const far = Math.hypot(e.clientX - st.x, e.clientY - st.y) > (opts.dist ?? 6);
  if (!st.live) return far ? "abort" : "wait";
  if (!st.moved) {
    if (!far && opts.waitMove) return "wait";
    st.moved = true;
    opts.onStart?.(st, e);
  }
  opts.onMove?.(st, e);
  return "move";
}

/** @template {{ target: HTMLElement }} C @param {HTMLElement} box @param {DragOpts<C>} opts */
function startPointerDrag(box, opts) {
  /** @type {DragState<C> | null} */
  let st = null;
  let eat = false;
  /** @type {ReturnType<typeof setTimeout> | number} */
  let eatTimer = 0;
  const clearEat = () => { eat = false; clearTimeout(eatTimer); eatTimer = 0; };
  const armEat = () => { clearEat(); eat = true; eatTimer = setTimeout(clearEat, 0); };
  /** @param {Event} e */
  const touchStop = (e) => { if (st?.live) e.preventDefault(); };
  const clean = () => {
    if (!st) return;
    clearTimeout(st.timer);
    removeEventListener("pointermove", move);
    removeEventListener("pointerup", end);
    removeEventListener("pointercancel", end);
    removeEventListener("touchmove", touchStop);
  };
  /** @param {PointerEvent} e */
  const move = (e) => {
    if (!st || e.pointerId !== st.pid) return;
    const res = stepDragMove(st, e, opts);
    if (res === "cancel") { clean(); opts.onCancel?.(st); st = null; }
    else if (res === "abort") { clean(); opts.onAbort?.(st); st = null; }
  };
  /** @param {PointerEvent} e */
  const end = (e) => {
    if (!st || e.pointerId !== st.pid) return;
    const cur = st;
    clean();
    st = null;
    if (cur.moved || (cur.held && e.type === "pointerup")) armEat();
    if (e.type === "pointercancel") { opts.onCancel?.(cur); return; }
    opts.onEnd?.(cur, e);
  };
  box.addEventListener("pointerdown", (e) => {
    clearEat();
    if (e.button > 0) return;
    const ctx = opts.onDown(e);
    if (!ctx) return;
    st = { ...ctx, pid: e.pointerId, x: e.clientX, y: e.clientY, pointerType: e.pointerType, timer: 0, held: false, moved: false, live: false };
    const startHold = () => {
      if (!st || !st.target.isConnected) { clean(); st = null; return; }
      st.held = st.live = true;
      tryCapture(st.target, st.pid);
      opts.onHold?.(st, e);
    };
    if (opts.immediate?.(st, e)) { st.live = true; if (!opts.waitMove) { st.moved = true; opts.onStart?.(st, e); } }
    else if (opts.holdMs) st.timer = setTimeout(startHold, opts.holdMs);
    addEventListener("pointermove", move);
    addEventListener("pointerup", end);
    addEventListener("pointercancel", end);
    addEventListener("touchmove", touchStop, { passive: false });
  });
  box.addEventListener("click", (e) => {
    if (!eat || opts.allowClick?.(e.target)) return;
    clearEat(); e.stopPropagation(); e.preventDefault();
  }, true);
}

// ---- optimistic session overlay & live stream ----
/** @type {Map<string, Session>} */
const draftSessions = new Map();
/** @type {Map<string, number>} */
const pendingDeletes = new Map();
/** @type {Map<string, { patch: Partial<Session>; until: number }>} */
const pendingPatches = new Map();
/** @type {Map<string, { item: Session; until: number }>} */
const pendingUpserts = new Map();
/** @type {Session[]} */
let serverSessions = [];
let draftSeq = 0;

/** @param {string | null | undefined} name */
const isDraft = (name) => Boolean(name && draftSessions.has(fullName(name)));
/** @param {string | null | undefined} name */
const getDraft = (name) => (name ? (draftSessions.get(fullName(name)) || null) : null);

/** @param {number} now */
function prunePending(now) {
  for (const [k, exp] of pendingDeletes) if (exp <= now) pendingDeletes.delete(k);
  for (const [k, e] of pendingPatches) if (e.until <= now) pendingPatches.delete(k);
  for (const [k, e] of pendingUpserts) if (e.until <= now) pendingUpserts.delete(k);
}

/** @param {Session[]} list @returns {Session[]} */
function composeSessions(list) {
  prunePending(Date.now());
  /** @type {Session[]} */
  const out = [];
  const seen = new Set();
  for (const s of list) {
    seen.add(s.name);
    if (pendingDeletes.has(s.name)) continue;
    const p = pendingPatches.get(s.name);
    out.push(p ? { ...s, ...p.patch } : s);
  }
  for (const [k, e] of pendingUpserts) {
    if (seen.has(k) || pendingDeletes.has(k)) continue;
    const p = pendingPatches.get(k);
    out.push(p ? { ...e.item, ...p.patch } : e.item);
  }
  for (const d of draftSessions.values()) out.push(d);
  return out;
}

function syncLocalSessions() {
  S.sessions = composeSessions(serverSessions);
  emitEvent("sessions", { sessions: S.sessions, rev: S.syncSeen });
  render();
}

/** @param {string} type @param {boolean} computer */
function draftLabel(type, computer) {
  const base = AGENT_NAME[type] || type;
  if (!computer) return base;
  return type === "claude" ? "Computer" : `Computer (${base})`;
}

/** @param {{ host?: string; type?: string; computer?: boolean; worktree?: boolean; cwd?: string }} [opts] */
function createDraft(opts = {}) {
  const type = opts.type || "claude";
  const targetHost = opts.host || (S.prefs.hosting === false ? S.remoteHost : HOME_HOST) || HOME_HOST;
  const name = `${targetHost}/draft-${Date.now().toString(36)}-${++draftSeq}`;
  const nowSec = Math.floor(Date.now() / 1000);
  /** @type {Session} */
  const draft = {
    name, host: targetHost, label: draftLabel(type, Boolean(opts.computer)), title: "New chat", type, model: "", effort: "",
    computer: Boolean(opts.computer), worktree: Boolean(opts.worktree), cwd: opts.cwd || "",
    chat: true, deck: true, running: true, created: nowSec, activity: nowSec,
    state: "your_turn", preview: "", snippet: "", status: [], options: [],
    draft: true, customTitle: false, committing: false,
  };
  draftSessions.set(name, draft);
  syncLocalSessions();
  return draft;
}

/** @param {string} name @param {boolean} [sync] */
function dropDraft(name, sync = true) {
  if (!draftSessions.delete(fullName(name))) return false;
  if (sync) syncLocalSessions();
  return true;
}

/** @param {string} name @param {number} [ttlMs] */
function markPendingDelete(name, ttlMs = 8000) {
  const key = fullName(name);
  pendingDeletes.set(key, Date.now() + ttlMs);
  pendingUpserts.delete(key);
  serverSessions = serverSessions.filter((s) => s.name !== key);
  syncLocalSessions();
}

/** @param {string} name */
function clearPendingDelete(name) { pendingDeletes.delete(fullName(name)); }

/** @param {string} name @param {Partial<Session>} patch @param {number} [ttlMs] */
function patchSession(name, patch, ttlMs = 8000) {
  const key = fullName(name);
  const draft = draftSessions.get(key);
  if (draft) { Object.assign(draft, patch); syncLocalSessions(); return; }
  const prev = pendingPatches.get(key)?.patch || {};
  pendingPatches.set(key, { patch: { ...prev, ...patch }, until: Date.now() + ttlMs });
  syncLocalSessions();
}

/** @param {string} name */
function clearSessionPatch(name) {
  if (pendingPatches.delete(fullName(name))) syncLocalSessions();
}

/** @param {Session | null | undefined} row @param {string} [host] @param {number} [ttlMs] */
function upsertSession(row, host = HOME_HOST, ttlMs = 8000) {
  if (!row?.name) return;
  const targetHost = row.host || host || HOME_HOST;
  const name = row.name.includes("/") ? row.name : `${targetHost}/${row.name}`;
  const item = { ...row, name, host: targetHost, deck: row.deck !== false, offline: false };
  pendingDeletes.delete(name);
  pendingUpserts.set(name, { item, until: Date.now() + ttlMs });
  const idx = serverSessions.findIndex((s) => s.name === name);
  serverSessions = idx >= 0
    ? [...serverSessions.slice(0, idx), item, ...serverSessions.slice(idx + 1)]
    : [...serverSessions, item];
  syncLocalSessions();
}

/** @param {Session[]} list */
function shown(list) {
  for (const s of list) pendingUpserts.delete(s.name);
  serverSessions = list;
  syncLocalSessions();
}

async function poll() {
  try {
    shown(await listSessions());
  } catch {
    setPulse("NO LINK", "offline");
  }
}

/** @type {WebSocket | null} */
let liveSock = null;
let liveWait = 1000;
let liveLast = "";
/** @type {ReturnType<typeof setTimeout> | number} */
let liveTimer = 0;

function connectLive() {
  clearTimeout(liveTimer);
  liveTimer = 0;
  if (liveSock || document.visibilityState !== "visible") return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const sock = liveSock = new WebSocket(`${proto}://${location.host}/api/sessions/stream`);
  sock.onopen = () => { liveWait = 1000; };
  sock.onmessage = (e) => {
    const raw = String(e.data);
    if (raw === liveLast) return;
    liveLast = raw;
    const parsed = /** @type {SessionsAll | undefined} */ (safeParse(raw));
    if (parsed?.hosts) shown(takeSessions(parsed));
  };
  sock.onclose = () => {
    if (liveSock === sock) liveSock = null;
    if (document.visibilityState !== "visible") return;
    clearTimeout(liveTimer);
    liveTimer = setTimeout(connectLive, liveWait);
    liveWait = Math.min(liveWait * 2, 30000);
  };
}

const liveOn = () => liveSock?.readyState === WebSocket.OPEN;
function dropLive() {
  clearTimeout(liveTimer);
  liveTimer = 0;
  liveSock = closeSocket(liveSock);
  liveLast = "";
}

/** @param {string} text @param {string} cls */
function setPulse(text, cls) {
  const pulse = $("#pulse"), txt = $("#pulsetext");
  if (pulse) { pulse.hidden = cls !== "offline"; pulse.className = `lcd ${cls}`; }
  if (txt) txt.textContent = text;
}

function render() {
  setPulse("", "");
  emitEvent("render", undefined);
}

export {
  $, KEYS, AGENT_NAME, AGENTS, MODEL_LEVELS, TEXT_LABEL, ICON, asksArg, agentsOn, icon, tint, AGENT_TYPES, applyAgentSpecs,
  S, onEvent, emitEvent, closestEl, errText, isRecord, readJson, writeJson, readKey, writeKey, closeSocket, fmtSize,
  wide, sysDark, shownTheme, fontKey, font, uiKey, uiZoom, uiTextKey, uiText, termFont,
  listSessions, takeSessions, h, field, hostRow, renderList, trashIcon, archiveIcon, reloadWhenIdle,
  HOME_HOST, fullName, hostOf, realName, hostBase, route, wsPath, api, tryGet, limit,
  toast, confirmTwice, copyText, popMenu, since, clock, startPointerDrag, tryCapture,
  shown, poll, connectLive, liveOn, dropLive, setPulse, render,
  isDraft, getDraft, createDraft, dropDraft, markPendingDelete, clearPendingDelete,
  patchSession, clearSessionPatch, upsertSession,
};
