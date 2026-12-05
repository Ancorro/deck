// The page's script, loaded as ES modules from deck/static/app/14-start.js:
// core, prefs, pairing, pad, tabs, terminal, chat, markdown, composer, shelf, review, code, settings, start.
//
// Core: shared agent config, consolidated helpers, shared state, the API (every host's sessions through this host), polling.
const coreHooks = {};
function registerCoreHooks(hooks) { Object.assign(coreHooks, hooks); }
const $ = (s) => document.querySelector(s);
const KEYS = { esc: "\x1b", tab: "\t", stab: "\x1b[Z", ctrlc: "\x03", up: "\x1b[A", down: "\x1b[B", left: "\x1b[D", right: "\x1b[C", enter: "\r" };
const AGENT_NAME = { claude: "Claude", codex: "Codex", opencode: "OpenCode", pi: "Pi", agy: "Gemini", acp: "ACP" };
const AGENTS = [
  { id: "claude", name: "Claude", glyph: "✳", effort: ["low", "medium", "high", "xhigh", "max"] },
  { id: "codex", name: "Codex", glyph: "❖", effort: ["minimal", "low", "medium", "high", "xhigh"] },
  { id: "opencode", name: "OpenCode", glyph: "▣", modelHint: "provider/model" },
  { id: "pi", name: "Pi", glyph: "π", effort: ["off", "minimal", "low", "medium", "high", "xhigh", "max"], noYolo: true },
  { id: "agy", name: "Gemini", glyph: "◭", modelHint: "agy", effort: ["low", "medium", "high", "xhigh", "max"] },
  { id: "acp", name: "ACP", glyph: "◈", noModelList: true },
];
const TEXT_LABEL = { shell: "Command", ...Object.fromEntries(AGENTS.map((a) => [a.id, "Prompt (optional)"])) };
const ICON = { shell: "›_", ...Object.fromEntries(AGENTS.map((a) => [a.id, a.glyph])), terminal: "$", computer: "▭" };
// A script key that takes what the user types when it runs: its command uses "$1" ("$2"...), or it names fields.
const asksArg = (b) => b?.type === "shell" && (!!b.fields?.length || /\$(\d|\{\d\}|@)/.test(b.text || ""));
// Agents set up on a host: its settings' `agents` list.
function agentsOn(s) {
  return Array.isArray(s.agents) ? s.agents : [];
}
// Claude/Codex use the brand marks from the SVG sprite in index.html; other types are text glyphs.
function icon(type) {
  if (type !== "claude" && type !== "codex") return ICON[type] || "›_";
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "logo");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#logo-${type}`);
  svg.append(use);
  return svg;
}
// Each session's logo gets its own colour (its tab and its Agents card), so tabs of the same agent tell apart.
const TINTS = ["#ff6a33", "#3d8bff", "#1fa855", "#a070ff", "#ec4f8f", "#10a5b5", "#c99400"];
let tintFor = null, tintMap = new Map();
function tint(name) {
  if (tintFor !== sessions) {
    tintFor = sessions;
    tintMap = new Map();
    const used = new Set();
    for (const s of [...sessions].sort((a, b) => a.created - b.created || (a.name < b.name ? -1 : 1))) {
      let i = 7;
      for (let j = 0; j < s.name.length; j++) i = (i * 31 + s.name.charCodeAt(j)) >>> 0;
      i %= TINTS.length;
      for (let k = 0; k < TINTS.length && used.has(i); k++) i = (i + 1) % TINTS.length;
      used.add(i);
      tintMap.set(s.name, TINTS[i]);
    }
  }
  return tintMap.get(name) ?? TINTS[0];
}
const AGENT_TYPES = Object.keys(AGENT_NAME); // sessions that are agents (not shells or terminals)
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

// ---- shared state ----
let view = "deck"; // the view on screen: "term" (Terminal, with Review, Code, Web, or Screen) or "board"
let buttons = []; // the Pad's script keys (/api/buttons)
let sessions = []; // every host's sessions (/api/sessions/all), named host/name
let hostsSeen = []; // each host's last answer: online true, false (its last list kept), or null
let syncSeen = ""; // the shared state's revision (sync.rev) at the last poll
let term, fit, ws, attached = null; // the xterm.js terminal, its fit addon, the open socket; attached = open session
let reconnectTimer;
let reviewOn = false; // Review: the Chat view with a document beside the chat (PC)
let codeOn = false; // Code: the Chat view with a code editor beside the chat and a file tree for the shelf (PC)
let boardOn = false; // Board: the Chat view with the Board beside the chat (PC)
let pluginsOn = false; // Plugins: Antigravity-compatible plugins and MCP App panes beside Chat (PC) or full-screen (phone)
let chat2On = false; // Two-chat view: a second live chat pane beside Chat on PC, expanded from the right-edge thin column
let chatNames = new Set(), chatView = null; // chat sessions by name; chatView: the open chat
let menuReq = null; // the tool row's open menu (openMenu): {rid, btn}
let menuSession = null; // the session that menu was opened in (placeHarness closes it when another is opened)
let led = "#ff4f12"; // the host's LED colour from /api/hosts; also the terminal cursor
let prefs = { agent: "claude", folder: "", yolo: false, theme: "system", palette: "default", font: 13, pcfont: 13 };
try { Object.assign(prefs, JSON.parse(localStorage.getItem("deck-prefs") || "{}")); } catch { /* defaults */ }
// PC layout: wide viewport (>= 1100px) or mouse-driven screen (pointer: fine), with ?pc / ?pc=0 override (index.html).
// Keeps small PC browser windows in the PC UI instead of flipping to the phone UI; html.pc stays in sync with wide.matches.
const wideMq = window.matchMedia("(min-width: 1100px), (pointer: fine)");
function isPcLayout() {
  try {
    const q = new URLSearchParams(location.search);
    if (q.has("pc")) return q.get("pc") !== "0";
    const saved = localStorage.getItem("deck-pc");
    if (saved === "1") return true;
    if (saved === "0") return false;
  } catch { /* private mode */ }
  return !!window.__TAURI_INTERNALS__ || wideMq.matches;
}
function syncPcClass() {
  const on = isPcLayout();
  document.documentElement.classList.toggle("pc", on);
  return on;
}
syncPcClass();
const wide = {
  get matches() { return isPcLayout(); },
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
const shownTheme = () => prefs.theme === "system" ? (sysDark.matches ? "dark" : "light") : prefs.theme;
const fontKey = () => wide.matches ? "pcfont" : "font";
const font = () => prefs[fontKey()] ?? 13;
const uiKey = () => wide.matches ? "pcui" : "ui";
const uiZoom = () => (prefs[uiKey()] ?? 100) / 100;
const uiTextKey = () => wide.matches ? "pcuitext" : "uitext";
const uiText = () => (prefs[uiTextKey()] ?? 100) / 100;
const termFont = () => Math.round(font() * uiZoom());

async function listSessions() { return takeSessions(await api("GET", "/api/sessions/all")); }
function takeSessions(all) {
  hostsSeen = all.hosts;
  const v = String(all.sync?.rev ?? "");
  if (syncSeen && v !== syncSeen) coreHooks.onSyncChange?.();
  syncSeen = v;
  return all.hosts.flatMap((x) => x.sessions.filter((s) => s.deck).map((s) => ({ ...s, name: `${x.name}/${s.name}`,
    host: x.name, offline: x.online === false })));
}

// Tiny element builder; all user text goes through textContent.
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (v != null) el.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) el.append(k instanceof Node ? k : String(k));
  return el;
}

// Shared modal list & row helpers (#newlist, #movelist, #devlist, #boardbinlist).
function hostRow({ glyph, title, sub, tag, onclick, extra, cls = "" }) {
  const el = onclick ? h("button", { type: "button", class: `hostrow${cls ? ` ${cls}` : ""}`, onclick })
    : h("div", { class: `hostrow${cls ? ` ${cls}` : ""}` });
  if (glyph != null) el.append(h("span", { class: "cicon" }, glyph));
  el.append(h("b", {}, title));
  if (sub != null) el.append(h("span", {}, sub));
  if (tag != null) el.append(h("em", {}, tag));
  if (extra) el.append(...extra.filter(Boolean));
  return el;
}
function renderList(box, rows, empty) {
  box.replaceChildren(...(rows.length ? rows : [h("p", { class: "hint" }, empty)]));
}

// A trash can (outline icon, in the text colour): emoji draw differently on every device.
function trashIcon() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "ticon");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = '<path d="M4 7h16M10 11v6M14 11v6M5 7l1 12a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-12M9 7V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v3"/>';
  return svg;
}

// The page's own asset version; reloads once nothing active is in progress.
const ASSETS = document.querySelector('meta[name="deck-assets"]')?.content;
let reloadTimer = 0;
function reloadWhenIdle() {
  if (reloadTimer) return;
  reloadTimer = setInterval(() => {
    if (document.visibilityState === "visible" && !$("#msg")?.value && !$("#chat2msg")?.value
      && !document.querySelector("dialog[open]")
      && !coreHooks.hasAnyAttachments?.()
      && !$("#mic")?.classList.contains("on")
      && !$("#mic")?.classList.contains("busy")
      && !$("#chat2mic")?.classList.contains("on")
      && !$("#chat2mic")?.classList.contains("busy")
      && !coreHooks.isRenaming?.()
      && !document.querySelector("#chips input, #layouts input")
      && !coreHooks.docDirty?.()
      && !coreHooks.codeDirty?.()) location.reload();
  }, 2000);
}

// One Deck on every host: requests to another host go through /peer/<host>.
const HOME_HOST = document.querySelector('meta[name="deck-host"]')?.content || "";
const fullName = (n) => !n || n.includes("/") ? n : `${HOME_HOST}/${n}`;
const hostOf = (n) => n.includes("/") ? n.slice(0, n.indexOf("/")) : HOME_HOST;
const realName = (n) => n.includes("/") ? n.slice(n.indexOf("/") + 1) : n;
const hostBase = (host) => !host || host === HOME_HOST ? "" : `/peer/${encodeURIComponent(host)}`;
const viaHost = (n) => hostBase(hostOf(n));
function route(path) {
  const m = path.match(/^\/api\/sessions\/([^/?]+)(.*)$/);
  const n = m && decodeURIComponent(m[1]);
  return n && n.includes("/") ? `${viaHost(n)}/api/sessions/${encodeURIComponent(realName(n))}${m[2]}` : path;
}
const wsPath = (n) => `${viaHost(n)}/ws/${encodeURIComponent(realName(n))}`;
const STARTS = /^\/api\/(agent|shell|bug|build|run\/[^/?]+)$/;
async function api(method, path, body, headers = {}) {
  const at = method === "POST" && STARTS.test(path) && prefs.hosting === false
    ? coreHooks.remoteHost?.() || "" : "";
  const raw = body instanceof Blob || body instanceof ArrayBuffer || ArrayBuffer.isView(body) || body instanceof FormData;
  const hds = raw || body == null ? { ...headers } : { "Content-Type": "application/json", ...headers };
  const payload = raw || body == null ? body : JSON.stringify(body);
  const r = await fetch(at ? `${hostBase(at)}${path}` : route(path), { method, headers: hds, body: payload });
  const v = r.headers.get("X-Deck-Assets");
  if (ASSETS && v && v !== ASSETS) reloadWhenIdle();
  const data = await r.json().catch(() => ({}));
  if (data.unpaired || data.pending) coreHooks.showPairGate?.(data.pending ? "wait" : "help");
  if (!r.ok) {
    const err = new Error(data.error || r.statusText);
    err.status = r.status;
    if (data.retry) err.retry = true;
    throw err;
  }
  if (at && typeof data.session === "string" && !data.session.includes("/")) data.session = `${at}/${data.session}`;
  return data;
}

function clock(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  const p = (n) => String(n).padStart(2, "0");
  return s < 3600 ? `${p(Math.floor(s / 60))}:${p(s % 60)}` : `${Math.floor(s / 3600)}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
}
function since(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h${Math.floor((s % 3600) / 60)}m`;
  return `${Math.floor(s / 86400)}d`;
}

// Inline two-tap confirm (no browser dialogs).
function confirmTwice(btn, label = "Tap again") {
  if (btn.dataset.armed) { delete btn.dataset.armed; btn.textContent = btn.dataset.label; return true; }
  btn.dataset.label = btn.textContent; btn.dataset.armed = "1"; btn.textContent = label;
  setTimeout(() => { if (btn.dataset.armed) { delete btn.dataset.armed; btn.textContent = btn.dataset.label; } }, 3000);
  return false;
}

// Toasts render in a top-layer popover above modal dialogs, with z-index 70 fallback.
function toast(text) {
  let stack = $("#toasts");
  if (!stack) {
    stack = h("div", { id: "toasts", popover: "manual", role: "status", "aria-live": "polite" });
    document.body.append(stack);
  }
  const el = h("div", { class: "toast" }, text);
  stack.append(el);
  try { if (stack.matches(":popover-open")) stack.hidePopover(); stack.showPopover(); } catch { /* z-index fallback */ }
  setTimeout(() => {
    el.remove();
    if (!stack.childElementCount) try { stack.hidePopover(); } catch { /* ok */ }
  }, 4000);
}
window.toast = toast; // for screen.js
window.deckPage = { sessions: () => sessions, attached: () => attached, home: HOME_HOST, api, fullName,
  poll: () => poll(), hostOf, hostBase, uiZoom };

// Clipboard fallback on HTTP origins (e.g., iroh 127.0.0.1 tunnels).
async function copyText(text) {
  if (window.isSecureContext && navigator.clipboard) return navigator.clipboard.writeText(text);
  const t = h("textarea", { style: "position:fixed;opacity:0" }); t.value = text;
  document.body.append(t); t.select();
  const ok = document.execCommand("copy"); t.remove();
  if (!ok) throw new Error("copy refused");
}

// Shared popup menu with listener cleanup, viewport >=8 clamping, and owner toggle.
let popClose = null, popOwnerClosed = null;
function popMenu(x, y, items, owner = null) {
  popClose?.();
  if (owner && popOwnerClosed?.owner === owner && Date.now() - popOwnerClosed.at < 350) {
    popOwnerClosed = null;
    return null;
  }
  popOwnerClosed = null;
  const item = (text, run) => h("button", { type: "button", onclick: async (e) => {
    const btn = e.currentTarget;
    if (run.length && await run(btn) === false) return;
    close();
    if (!run.length) run();
  } }, text);
  const menu = h("div", { id: "tabmenu", class: "hpop tabmenu", role: "menu" }, ...items(item));
  const openDlgs = document.querySelectorAll("dialog[open]");
  (openDlgs[openDlgs.length - 1] || document.body).append(menu);
  const r = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(x, innerWidth - r.width - 8)) / uiZoom()}px`;
  menu.style.top = `${Math.max(8, Math.min(y, innerHeight - r.height - 8)) / uiZoom()}px`;
  const away = (e) => {
    if (e.type === "keydown" ? e.key !== "Escape" : menu.contains(e.target)) return;
    if (e.type === "pointerdown" && owner && owner.contains(e.target)) popOwnerClosed = { owner, at: Date.now() };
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

// Shared pointer-drag / hold-to-drag helper used by Pad, Tabs, Shelf, and Board.
function startPointerDrag(box, opts) {
  let st = null, eat = false, eatTimer = 0;
  const clearEat = () => { eat = false; clearTimeout(eatTimer); eatTimer = 0; };
  const armEat = () => { clearEat(); eat = true; eatTimer = setTimeout(clearEat, 0); };
  const touchStop = (e) => { if (st?.live) e.preventDefault(); };
  const clean = () => {
    if (!st) return;
    clearTimeout(st.timer);
    removeEventListener("pointermove", move);
    removeEventListener("pointerup", end);
    removeEventListener("pointercancel", end);
    removeEventListener("touchmove", touchStop);
  };
  const move = (e) => {
    if (!st || e.pointerId !== st.pid) return;
    if (!st.target.isConnected) { clean(); opts.onCancel?.(st); st = null; return; }
    const far = Math.hypot(e.clientX - st.x, e.clientY - st.y) > (opts.dist ?? 6);
    if (!st.live) {
      if (far) { clean(); opts.onAbort?.(st); st = null; }
      return;
    }
    if (!st.moved) {
      if (!far && opts.waitMove) return;
      st.moved = true;
      opts.onStart?.(st, e);
    }
    opts.onMove?.(st, e);
  };
  const end = (e) => {
    if (!st || (e && e.pointerId !== undefined && e.pointerId !== st.pid)) return;
    const cur = st;
    clean();
    st = null;
    if (cur.moved || (cur.held && e?.type === "pointerup")) armEat();
    if (e?.type === "pointercancel") { opts.onCancel?.(cur); return; }
    opts.onEnd?.(cur, e);
  };
  box.addEventListener("pointerdown", (e) => {
    clearEat();
    if (e.button > 0) return;
    const ctx = opts.onDown?.(e);
    if (!ctx) return;
    st = { ...ctx, pid: e.pointerId, x: e.clientX, y: e.clientY, pointerType: e.pointerType, timer: 0, held: false, moved: false, live: false };
    const startHold = () => {
      if (!st || !st.target.isConnected) { clean(); st = null; return; }
      st.held = true;
      st.live = true;
      try { st.target.setPointerCapture?.(st.pid); } catch { /* fine */ }
      opts.onHold?.(st, e);
    };
    const imm = opts.immediate?.(st, e);
    if (imm) {
      st.live = true;
      if (!opts.waitMove) { st.moved = true; opts.onStart?.(st, e); }
    } else if (opts.holdMs) {
      st.timer = setTimeout(startHold, opts.holdMs);
    }
    addEventListener("pointermove", move);
    addEventListener("pointerup", end);
    addEventListener("pointercancel", end);
    addEventListener("touchmove", touchStop, { passive: false });
  });
  box.addEventListener("click", (e) => {
    if (!eat) return;
    if (opts.allowClick?.(e.target)) return;
    clearEat();
    e.stopPropagation();
    e.preventDefault();
  }, true);
}

// ---- the column: pushed over one socket (deck/api/sessions.py), polled as a fallback ----
const draftSessions = new Map();
const pendingDeletes = new Map();
const pendingPatches = new Map();
const pendingUpserts = new Map();
let serverSessions = [], draftSeq = 0;
function isDraft(name) { return Boolean(name && draftSessions.has(fullName(name))); }
function getDraft(name) { return name ? (draftSessions.get(fullName(name)) || null) : null; }
function composeSessions(list) {
  const now = Date.now();
  for (const [k, exp] of pendingDeletes) if (exp <= now) pendingDeletes.delete(k);
  for (const [k, entry] of pendingPatches) if (entry.until <= now) pendingPatches.delete(k);
  for (const [k, entry] of pendingUpserts) if (entry.until <= now) pendingUpserts.delete(k);
  const out = [], seen = new Set();
  for (const s of list) {
    seen.add(s.name);
    if (pendingDeletes.has(s.name)) continue;
    const p = pendingPatches.get(s.name);
    out.push(p ? { ...s, ...p.patch } : s);
  }
  for (const [k, entry] of pendingUpserts) {
    if (seen.has(k) || pendingDeletes.has(k)) continue;
    const p = pendingPatches.get(k);
    out.push(p ? { ...entry.item, ...p.patch } : entry.item);
  }
  for (const d of draftSessions.values()) out.push(d);
  return out;
}
function syncLocalSessions() {
  sessions = composeSessions(serverSessions);
  coreHooks.onSessions?.(sessions, syncSeen);
  render();
}
function createDraft({ host = "", type = "claude", computer = false, worktree = false, cwd = "" } = {}) {
  const targetHost = host || (prefs.hosting === false ? coreHooks.remoteHost?.() : HOME_HOST) || HOME_HOST;
  const name = `${targetHost}/draft-${Date.now().toString(36)}-${++draftSeq}`;
  const baseLabel = AGENT_NAME[type] || type;
  const label = computer ? (type === "claude" ? "Computer" : `Computer (${baseLabel})`) : baseLabel;
  const draft = {
    name, host: targetHost, label, title: "New chat", type, model: "", effort: "",
    computer: !!computer, worktree: !!worktree, cwd: cwd || "",
    chat: true, deck: true, running: true, created: Math.floor(Date.now() / 1000),
    activity: Math.floor(Date.now() / 1000), state: "your_turn", preview: "", snippet: "",
    status: [], options: [], draft: true, customTitle: false, committing: false,
  };
  draftSessions.set(name, draft);
  syncLocalSessions();
  return draft;
}
function dropDraft(name, sync = true) {
  const key = fullName(name);
  if (!draftSessions.delete(key)) return false;
  if (sync) syncLocalSessions();
  return true;
}
function markPendingDelete(name, ttlMs = 8000) {
  const key = fullName(name);
  pendingDeletes.set(key, Date.now() + ttlMs);
  pendingUpserts.delete(key);
  serverSessions = serverSessions.filter((s) => s.name !== key);
  syncLocalSessions();
}
function clearPendingDelete(name) {
  pendingDeletes.delete(fullName(name));
}
function patchSession(name, patch, ttlMs = 8000) {
  const key = fullName(name);
  const draft = draftSessions.get(key);
  if (draft) {
    Object.assign(draft, patch);
    syncLocalSessions();
    return;
  }
  const prev = pendingPatches.get(key)?.patch || {};
  pendingPatches.set(key, { patch: { ...prev, ...patch }, until: Date.now() + ttlMs });
  syncLocalSessions();
}
function clearSessionPatch(name) {
  const key = fullName(name);
  if (pendingPatches.delete(key)) syncLocalSessions();
}
function upsertSession(row, host = HOME_HOST, ttlMs = 8000) {
  if (!row || !row.name) return;
  const targetHost = row.host || host || HOME_HOST;
  const name = row.name.includes("/") ? row.name : `${targetHost}/${row.name}`;
  const item = { ...row, name, host: targetHost, deck: row.deck !== false, offline: false };
  pendingDeletes.delete(name);
  pendingUpserts.set(name, { item, until: Date.now() + ttlMs });
  const idx = serverSessions.findIndex((s) => s.name === name);
  if (idx >= 0) serverSessions = [...serverSessions.slice(0, idx), item, ...serverSessions.slice(idx + 1)];
  else serverSessions = [...serverSessions, item];
  syncLocalSessions();
}
function shown(list) {
  for (const s of list) pendingUpserts.delete(s.name);
  serverSessions = list;
  sessions = composeSessions(list);
  coreHooks.onSessions?.(sessions, syncSeen);
  render();
}
async function poll() {
  try {
    shown(await listSessions());
  } catch {
    setPulse("NO LINK", "offline");
  }
}
let liveSock = null, liveWait = 1000, liveLast = "", liveTimer = 0;
function connectLive() {
  clearTimeout(liveTimer); liveTimer = 0;
  if (liveSock || document.visibilityState !== "visible") return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const sock = liveSock = new WebSocket(`${proto}://${location.host}/api/sessions/stream`);
  sock.onopen = () => { liveWait = 1000; };
  sock.onmessage = (e) => {
    if (e.data === liveLast) return;
    liveLast = e.data;
    try { shown(takeSessions(JSON.parse(e.data))); } catch (err) { console.error(err); }
  };
  sock.onclose = () => {
    if (liveSock === sock) liveSock = null;
    if (document.visibilityState !== "visible") return;
    clearTimeout(liveTimer);
    liveTimer = setTimeout(connectLive, liveWait);
    liveWait = Math.min(liveWait * 2, 30000);
  };
}
function liveOn() { return liveSock?.readyState === WebSocket.OPEN; }
function dropLive() { clearTimeout(liveTimer); liveTimer = 0; if (liveSock) { const s = liveSock; liveSock = null; s.onclose = null; s.close(); } liveLast = ""; }

function setPulse(text, cls) {
  $("#pulse").hidden = cls !== "offline";
  $("#pulse").className = `lcd ${cls}`;
  $("#pulsetext").textContent = text;
}

function render() {
  setPulse("", "");

  coreHooks.onRender?.();
}

const setView = (v) => { view = v; };
const setButtons = (v) => { buttons = v; };
const setPrefs = (v) => { prefs = v; };
const setTerm = (v) => { term = v; };
const setFit = (v) => { fit = v; };
const setWs = (v) => { ws = v; };
const setAttached = (v) => { attached = v; };
const setReconnectTimer = (v) => { reconnectTimer = v; };
const setReviewOn = (v) => { reviewOn = v; };
const setCodeOn = (v) => { codeOn = v; };
const setBoardOn = (v) => { boardOn = v; };
const setPluginsOn = (v) => { pluginsOn = v; };
const setChat2On = (v) => { chat2On = v; };
const setChatNames = (v) => { chatNames = v; };
const setChatView = (v) => { chatView = v; };
const setMenuReq = (v) => { menuReq = v; };
const setMenuSession = (v) => { menuSession = v; };
const setLed = (v) => { led = v; };

export {
  $, KEYS, AGENT_NAME, AGENTS, TEXT_LABEL, ICON, asksArg, agentsOn, icon, tint, AGENT_TYPES, applyAgentSpecs,
  view, setView, buttons, setButtons, sessions, hostsSeen, syncSeen,
  term, setTerm, fit, setFit, ws, setWs, attached, setAttached, reconnectTimer, setReconnectTimer,
  reviewOn, setReviewOn, codeOn, setCodeOn, boardOn, setBoardOn, pluginsOn, setPluginsOn, chat2On, setChat2On, chatNames, setChatNames, chatView, setChatView,
  menuReq, setMenuReq, menuSession, setMenuSession, led, setLed, prefs, setPrefs,
  wide, sysDark, shownTheme, fontKey, font, uiKey, uiZoom, uiTextKey, uiText, termFont,
  listSessions, takeSessions, h, hostRow, renderList, trashIcon, reloadWhenIdle,
  HOME_HOST, fullName, hostOf, realName, hostBase, route, wsPath, api,
  toast, confirmTwice, copyText, popMenu, since, clock, startPointerDrag,
  shown, poll, connectLive, liveOn, dropLive, setPulse, render, coreHooks, registerCoreHooks,
  isDraft, getDraft, createDraft, dropDraft, markPendingDelete, clearPendingDelete,
  patchSession, clearSessionPatch, upsertSession,
};
