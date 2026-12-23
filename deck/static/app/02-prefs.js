// @ts-check
import {
  $, AGENT_NAME, agentsOn, api, applyAgentSpecs, confirmTwice, emitEvent, font, fontKey, h, popMenu, readJson, render, S,
  shownTheme, sysDark, termFont, tryCapture, uiKey, uiText, uiTextKey, uiZoom, wide, writeJson,
} from "./01-core.js";
import { applyScriptShut } from "./04-pad.js";
import { renderChips, setTabOrder, tabDrag } from "./05-tabs.js";
import { attach, attachNewest, detach, restoreTerminal, setTermTyping, termTheme } from "./06-terminal.js";
import { enterChat2, leaveChat2, refreshBars, refreshStatusBar } from "./07-chat.js";
import { rethemeMermaid } from "./08-markdown.js";
import { closeMenu, fitMsg } from "./09-composer.js";
import { loadBoard } from "./10-shelf.js";
import { enterReview, enterWeb, leaveReview, leaveWeb } from "./11-review.js";
import { codeRetheme, enterCode, leaveCode } from "./12-code.js";
import { enterPlugin, leavePlugin, rethemePlugins, syncPluginTabs } from "./13-plugins.js";
import { saveSetting, syncRecentMirror } from "./13-settings.js";

const PANE_KEY = "deck-pane";
const UI_SIZES = [75, 80, 90, 100, 110, 125, 150];
const SAVE_SETTLE_MS = 8000;

let chatShape = "";
let bootRestore = true;
let screenFor = "";
let screenDismissed = "";

/** @type {Map<string, { value: unknown; until: number }>} */
const savingPrefs = new Map();

function applyThemeAndZoom() {
  document.documentElement.dataset.theme = shownTheme();
  if (S.prefs.palette && S.prefs.palette !== "default") document.documentElement.dataset.palette = S.prefs.palette;
  else delete document.documentElement.dataset.palette;
  themeColor();
  if (S.term) S.term.options.theme = termTheme();
  codeRetheme();
  rethemePlugins();
  rethemeMermaid();
  document.documentElement.style.setProperty("--uizoom", String(uiZoom()));
  document.documentElement.style.setProperty("--uitext", String(uiText()));
  document.documentElement.style.setProperty("--chatfont", `${font()}px`);
  if (S.term && S.term.options.fontSize !== termFont()) {
    S.term.options.fontSize = termFont();
    S.fit?.fit();
  }
}

function applyAgentVisibility() {
  const setUp = agentsOn(S.prefs);
  for (const a of Object.keys(AGENT_NAME)) {
    for (const el of document.querySelectorAll(`input[value=${a}]`)) {
      const lbl = /** @type {HTMLElement | null} */ (el.closest("label"));
      if (lbl) lbl.style.display = setUp.includes(a) ? "" : "none";
    }
  }
}

function applyPrefsClasses() {
  const readerOn = S.prefs.readernote !== false;
  for (const id of ["#docsendon", "#codesendon"]) {
    const chk = /** @type {HTMLInputElement | null} */ ($(id));
    if (chk) chk.checked = readerOn;
  }
  $("#term")?.classList.toggle("notools", S.prefs.chattools === false);
  $("#chat2pane")?.classList.toggle("notools", S.prefs.chattools === false);
  $("#app")?.classList.toggle("debug", Boolean(S.prefs.debug));
  $("#app")?.classList.toggle("padfullshut", Boolean(S.prefs.padfullshut));
}

function applyPrefs() {
  applyAgentVisibility();
  applyPrefsClasses();
  applyThemeAndZoom();
  const shape = `${font()}|${uiZoom()}|${uiText()}|${String(S.prefs.chattools)}|${String(S.prefs.debug)}|${String(S.prefs.thinkopen)}|${String(S.prefs.notesopen)}`;
  if (S.chatView && shape !== chatShape) refreshBars();
  chatShape = shape;
  const sayEl = $("#say");
  if (sayEl) sayEl.hidden = S.prefs.composer === false && !S.chatView;
  placeHarness();
  refreshStatusBar();
  if (S.term) setTermTyping();
  for (const el of document.querySelectorAll("#view-term .keys [data-q]")) {
    const k = /** @type {HTMLElement} */ (el);
    k.hidden = (S.prefs.hidekeys || []).includes(k.dataset.q || "");
  }
  applyMobileTabs();
  applyMobileBar();
  applyLayout();
  applyScriptShut();
  emitEvent("prefs", undefined);
}

function applyMobileTabs() {
  const hidden = S.prefs.hidemobiletabs || [];
  for (const el of document.querySelectorAll(".tabbar > button")) {
    const b = /** @type {HTMLElement} */ (el);
    const id = b.dataset.view || b.id || "";
    b.classList.toggle("mobhide", Boolean(id) && hidden.includes(id));
  }
}

function applyMobileBar() {
  const hidden = S.prefs.hidemobilebar || [];
  for (const el of document.querySelectorAll("#msgbar [data-mb]")) {
    const b = /** @type {HTMLElement} */ (el);
    const id = b.dataset.mb || "";
    b.classList.toggle("mobhide", Boolean(id) && hidden.includes(id));
  }
}

function themeColor() {
  requestAnimationFrame(() => {
    const m = /** @type {HTMLMetaElement | null} */ (document.querySelector('meta[name="theme-color"]'));
    if (m) m.content = getComputedStyle(document.body).backgroundColor;
  });
}

/** @param {Record<string, unknown>} fields */
function holdPrefs(fields) {
  /** @type {Record<string, { value: unknown; until: number }>} */
  const marks = {};
  for (const k of Object.keys(fields)) {
    marks[k] = { value: fields[k], until: Infinity };
    savingPrefs.set(k, marks[k]);
  }
  return (/** @type {boolean} */ ok) => {
    for (const [k, m] of Object.entries(marks)) {
      if (savingPrefs.get(k) !== m) continue;
      if (ok) m.until = Date.now() + SAVE_SETTLE_MS;
      else savingPrefs.delete(k);
    }
  };
}

/** @param {Prefs} fresh @returns {Prefs} */
function withSaving(fresh) {
  const now = Date.now();
  for (const [k, m] of savingPrefs) {
    if (m.until < now) savingPrefs.delete(k);
    else fresh[k] = m.value;
  }
  return fresh;
}

async function loadPrefs() {
  try {
    S.prefs = withSaving(/** @type {Prefs} */ (await api("GET", "/api/settings")));
    applyAgentSpecs(S.prefs.agent_specs);
    syncRecentMirror();
    writeJson("deck-prefs", S.prefs);
    if (!tabDrag) setTabOrder(S.prefs.tabs || []);
    applyPrefs();
    renderChips();
  } catch {
    return;
  }
}

/** @param {Record<string, unknown>} fields */
function saveState(fields) {
  Object.assign(S.prefs, fields);
  writeJson("deck-prefs", S.prefs);
  const done = holdPrefs(fields);
  void api("PUT", "/api/settings", fields).then(() => done(true), () => done(false));
}

function applyLayout() {
  const l = S.prefs.layout || {};
  $("#app")?.classList.toggle("nobottom", Boolean(l.nobottom));
  $("#togglebottom")?.setAttribute("aria-pressed", String(!l.nobottom));
  renderLayouts();
}

/** @param {string} k @param {boolean} v */
function saveLayout(k, v) {
  saveState({ layout: { ...(S.prefs.layout || {}), [k]: v || undefined } });
}

sysDark.addEventListener("change", applyPrefs);
wide.addEventListener("change", applyPrefs);

const sessionKey = () => (wide.matches ? "pcsession" : "session");

/** @param {Pane} p */
function savePane(p = S.pane) {
  const saved = p.k === "screen" && p.auto ? { k: "none" } : p;
  writeJson(PANE_KEY, { view: S.view === "board" ? "board" : "term", pane: saved, chat2Wanted: S.chat2Wanted });
}

const SIMPLE_PANES = new Set(["web", "code", "board", "chat2"]);
/** @param {unknown} raw @returns {Pane} */
function parseSavedPane(raw) {
  if (!raw || typeof raw !== "object") return { k: "none" };
  const p = /** @type {Record<string, unknown>} */ (raw);
  const k = typeof p.k === "string" ? p.k : "";
  if (k === "review") return { k: "review", shelf: p.shelf !== false };
  if (k === "plugin" && typeof p.id === "string" && p.id) return { k: "plugin", id: p.id };
  if (k === "screen") return { k: "screen", auto: false };
  if (SIMPLE_PANES.has(k)) return { k: /** @type {"web" | "code" | "board" | "chat2"} */ (k) };
  return { k: "none" };
}

/** @returns {{ view: ViewMode; pane: Pane; chat2Wanted: boolean }} */
function loadSavedPane() {
  const saved = readJson(PANE_KEY, /** @type {{ view?: unknown; pane?: unknown; chat2Wanted?: unknown } | null} */ (null));
  const view = saved?.view === "board" ? "board" : "term";
  return { view, pane: parseSavedPane(saved?.pane), chat2Wanted: Boolean(saved?.chat2Wanted) };
}

/** @param {string} id @param {boolean} hidden */
function setHidden(id, hidden) {
  const el = $(id);
  if (el) el.hidden = hidden;
}

/** @type {Record<PaneKind, { tab: (p: Pane) => string; paneId: string; enter: (p: Pane, opts: { pickName?: string }) => void; leave: () => void }>} */
const PANES = {
  none: { tab: () => "term", paneId: "#docpane", enter: () => {}, leave: () => {} },
  review: {
    tab: (p) => (p.k === "review" && p.shelf ? "plugin:shelf" : "term"),
    paneId: "#docpane",
    enter: (p) => { enterReview(p.k === "review" ? p.shelf : true); },
    leave: () => { leaveReview(); },
  },
  web: {
    tab: () => "web",
    paneId: "#webpane",
    enter: () => { enterWeb(); },
    leave: () => { leaveWeb(); },
  },
  code: {
    tab: () => "code",
    paneId: "#codepane",
    enter: () => { enterCode(); },
    leave: () => { leaveCode(); },
  },
  board: {
    tab: () => "board",
    paneId: "#view-board",
    enter: () => { if (wide.matches) setHidden("#view-board", false); void loadBoard(true); },
    leave: () => { if (wide.matches) setHidden("#view-board", true); },
  },
  screen: {
    tab: () => "screen",
    paneId: "#view-screen",
    enter: () => {
      setHidden("#view-screen", false);
      setHidden("#screengrip", wide.matches);
      $("#app")?.classList.add("screening");
    },
    leave: () => {
      setHidden("#view-screen", true);
      setHidden("#screengrip", true);
      $("#app")?.classList.remove("screening");
      window.deckScreen?.onShow("term");
    },
  },
  plugin: {
    tab: (p) => (p.k === "plugin" ? `plugin:${p.id}` : "term"),
    paneId: "#pluginpane",
    enter: (p) => { if (p.k === "plugin") enterPlugin(p.id); },
    leave: () => { leavePlugin(); },
  },
  chat2: {
    tab: () => "term",
    paneId: "#chat2pane",
    enter: (_p, opts) => { enterChat2(opts.pickName || ""); },
    leave: () => { leaveChat2(); },
  },
};

function syncTabBar() {
  const on = S.view === "term" ? PANES[S.pane.k].tab(S.pane) : S.view;
  for (const el of document.querySelectorAll(".tabbar button")) {
    const t = /** @type {HTMLElement} */ (el);
    t.classList.toggle("on", t.dataset.view === on);
  }
  syncPluginTabs();
}

/** @param {Pane} p */
const isSplitPane = (p) => p.k !== "none" && (wide.matches || (p.k !== "screen" && p.k !== "board"));
/** @param {Pane} p */
const isMobilePlugging = (p) => !wide.matches && (p.k === "web" || p.k === "plugin" || (p.k === "review" && p.shelf));
/** @param {Pane} p */
const keepsSkillShelf = (p) => p.k === "none" || (wide.matches && (p.k === "chat2" || (p.k === "review" && !p.shelf)));

function syncSplit() {
  const p = S.pane;
  $("#app")?.classList.toggle("review", isSplitPane(p));
  $("#app")?.classList.toggle("plugging", isMobilePlugging(p));
  const sk = $("#skillshelf");
  if (sk) sk.hidden = !keepsSkillShelf(p);
}

/** @param {Pane} a @param {Pane} b */
function samePane(a, b) {
  if (a.k !== b.k) return false;
  if (a.k === "review" && b.k === "review") return a.shelf === b.shelf;
  if (a.k === "plugin" && b.k === "plugin") return a.id === b.id;
  return true;
}

/** @param {Pane} next @param {{ pickName?: string }} opts */
function refreshSamePane(next, opts) {
  if (next.k === "chat2" && opts.pickName) enterChat2(opts.pickName);
  else if (next.k === "web") enterWeb();
  else if (next.k === "screen") S.pane = next;
}

/** @param {Pane} next @param {{ pickName?: string }} [opts] */
function setPane(next, opts = {}) {
  if (next.k === "chat2" && !wide.matches) return;
  if (next.k === "chat2") S.chat2Wanted = true;
  if (!samePane(S.pane, next)) {
    PANES[S.pane.k].leave();
    S.pane = next;
    PANES[next.k].enter(next, opts);
  } else {
    refreshSamePane(next, opts);
  }
  syncSplit();
  syncTabBar();
  savePane();
  S.fit?.fit();
}

function restorePane() {
  setPane(S.chat2Wanted && wide.matches ? { k: "chat2" } : { k: "none" });
}

/** @param {string} id @param {ViewMode} v */
function isVisible(id, v) {
  if (id === "view-board" && wide.matches) return v === "term" && S.pane.k === "board";
  return id === `view-${wide.matches && v !== "board" ? "term" : v}`;
}

/** @param {ViewMode} v */
function connectView(v) {
  if (v !== "term") { detach(); return; }
  if (bootRestore) {
    bootRestore = false;
    void (S.attached ? restoreTerminal() : attachNewest());
    return;
  }
  if (S.attached) attach(S.attached);
  else void attachNewest();
}

/** @param {ViewMode} v */
function afterShow(v) {
  window.deckScreen?.onShow(v === "term" && S.pane.k === "screen" ? "screen" : v);
  if (v === "board" || (v === "term" && S.pane.k === "board" && wide.matches)) void loadBoard(true);
  if (v !== "term") return;
  requestAnimationFrame(() => {
    const msg = $("#msg"), sayEl = $("#say");
    if (msg && sayEl && !sayEl.hidden) fitMsg(msg);
  });
}

/** @param {ViewMode} v @param {boolean} [connect] */
function show(v, connect = true) {
  S.view = v;
  savePane();
  setHidden("#chips", v !== "term");
  for (const el of document.querySelectorAll(".view")) {
    /** @type {HTMLElement} */ (el).hidden = !isVisible(el.id, v);
  }
  syncTabBar();
  if (connect) connectView(v);
  afterShow(v);
  render();
}

function activeComputerSession() {
  if (S.view !== "term" || !S.attached) return null;
  const s = S.sessions.find((x) => x.name === S.attached);
  return s?.computer && screenDismissed !== s.name ? s : null;
}

function computerScreen() {
  const s = activeComputerSession();
  if (s) {
    if (S.pane.k !== "screen") setPane({ k: "screen", auto: true });
    if (screenFor !== s.name) { screenFor = s.name; void window.deckScreen?.follow(s.host, true); }
  } else {
    screenFor = "";
    if (S.pane.k === "screen" && S.pane.auto) restorePane();
  }
  if (S.view === "term") syncTabBar();
}

/** @param {string} v @returns {Pane | null} */
function tabPaneFor(v) {
  if (v.startsWith("plugin:")) {
    const id = v.slice(7);
    return id === "shelf" ? { k: "review", shelf: true } : { k: "plugin", id };
  }
  if (v === "term") return S.chat2Wanted && wide.matches ? { k: "chat2" } : { k: "none" };
  if (v === "web" || v === "code" || v === "board") return { k: v };
  if (v === "screen") return { k: "screen", auto: false };
  return null;
}

/** @param {string} v */
function handleTabClick(v) {
  const cur = S.attached ? S.sessions.find((x) => x.name === S.attached) : null;
  screenDismissed = cur?.computer && v !== "screen" ? cur.name : "";
  if (v === "board" && !wide.matches) { setPane({ k: "none" }); show("board"); return; }
  const next = tabPaneFor(v);
  if (next) setPane(next);
  show("term");
}

$(".tabbar")?.addEventListener("click", (e) => {
  const t = /** @type {HTMLElement | null} */ (/** @type {Element | null} */ (e.target)?.closest("button[data-view]"));
  if (t?.dataset.view) handleTabClick(t.dataset.view);
});

/** @typedef {{ init?: () => void; measure: (e: PointerEvent) => (ev: PointerEvent) => number; apply: (f: number) => void; onDone?: (f: number) => void; onReset?: () => void }} SplitterOpts */

/** @param {HTMLElement | null} grip @param {SplitterOpts} opts */
function makeSplitter(grip, opts) {
  if (!grip) return;
  opts.init?.();
  grip.addEventListener("pointerdown", (e) => {
    if (e.button > 0) return;
    e.preventDefault();
    tryCapture(grip, e.pointerId);
    grip.classList.add("drag");
    $("#app")?.classList.add("resizing");
    const calc = opts.measure(e);
    /** @type {number | null} */
    let f = null;
    let frame = 0;
    /** @param {PointerEvent} ev */
    const move = (ev) => {
      if (ev.pointerId !== e.pointerId) return;
      f = calc(ev);
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; if (f !== null) opts.apply(f); });
    };
    /** @param {PointerEvent} ev */
    const up = (ev) => {
      if (ev.pointerId !== e.pointerId) return;
      grip.removeEventListener("pointermove", move);
      grip.removeEventListener("pointerup", up);
      grip.removeEventListener("pointercancel", up);
      cancelAnimationFrame(frame);
      grip.classList.remove("drag");
      $("#app")?.classList.remove("resizing");
      if (f === null) return;
      opts.apply(f);
      S.fit?.fit();
      if (ev.type === "pointerup") opts.onDone?.(f);
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", up);
    grip.addEventListener("pointercancel", up);
  });
  grip.addEventListener("dblclick", () => { opts.onReset?.(); S.fit?.fit(); });
}

/** @param {string} key @param {number} min @param {number} max */
function readSplit(key, min, max) {
  const f = Number(readJson(key, 0));
  return f > min && f < max ? f : null;
}

{
  const split = (/** @type {number} */ f) => $("#app")?.style.setProperty("--scrfr", String(f));
  makeSplitter($("#screengrip"), {
    init() { const f = readSplit("deck-screen-split", 0.1, 0.9); if (f) split(f); },
    measure() {
      const top = $("#view-screen")?.getBoundingClientRect().top ?? 0;
      const bottom = $("#term")?.getBoundingClientRect().bottom ?? 1;
      return (ev) => Math.min(0.9, Math.max(0.1, (ev.clientY - top) / Math.max(1, bottom - top)));
    },
    apply: split,
    onDone(f) { writeJson("deck-screen-split", Number(f.toFixed(3))); },
    onReset() { $("#app")?.style.removeProperty("--scrfr"); writeJson("deck-screen-split", 0); },
  });
}

/** @param {HTMLElement | null} el @param {number} zoom @param {number} fallback */
function cssWidth(el, zoom, fallback) {
  const w = el?.getBoundingClientRect().width ?? 0;
  return w > 0 ? w / zoom : fallback;
}

/** @typedef {{ grip: HTMLElement | null; el: HTMLElement | null; cssVar: string; key: string; side: "left" | "right"; min: number; max: number; def: number }} ColSplitter */
/** @param {ColSplitter} c */
function makeColSplitter(c) {
  const apply = (/** @type {number} */ w) => $("#app")?.style.setProperty(c.cssVar, `${Math.round(w)}px`);
  makeSplitter(c.grip, {
    init() { const w = readSplit(c.key, c.min - 1, c.max + 1); if (w) apply(w); },
    measure(e) {
      const zoom = uiZoom() || 1;
      const startW = cssWidth(c.el, zoom, c.def);
      const wrapW = cssWidth($(".termwrap"), zoom, window.innerWidth / zoom);
      const hi = Math.max(c.min, Math.min(c.max, Math.round(wrapW * 0.45)));
      const sign = c.side === "left" ? 1 : -1;
      return (ev) => Math.min(hi, Math.max(c.min, startW + sign * (ev.clientX - e.clientX) / zoom));
    },
    apply,
    onDone(w) { writeJson(c.key, Math.round(w)); },
    onReset() { $("#app")?.style.removeProperty(c.cssVar); writeJson(c.key, 0); },
  });
}

for (const col of /** @type {ColSplitter[]} */ ([
  { grip: $("#padgrip"), el: $("#padcol"), cssVar: "--padcolw", key: "deck-padcol-w", side: "left", min: 120, max: 480, def: 200 },
  { grip: $("#shelfgrip"), el: $("#shelf"), cssVar: "--shelfw", key: "deck-shelf-w", side: "right", min: 160, max: 520, def: 268 },
  { grip: $("#codetreegrip"), el: $("#codetree"), cssVar: "--codetreew", key: "deck-codetree-w", side: "right", min: 160, max: 520, def: 268 },
  { grip: $("#skillgrip"), el: $("#skillshelf"), cssVar: "--skillw", key: "deck-skillshelf-w", side: "right", min: 160, max: 520, def: 256 },
])) makeColSplitter(col);

{
  const split = (/** @type {number} */ f) => {
    const a = $("#app")?.style;
    if (!a) return;
    a.setProperty("--chatfr", String(f));
    a.setProperty("--docfr", String(1 - f));
    a.setProperty("--chatcol", `${f}fr`);
    a.setProperty("--doccol", `${1 - f}fr`);
  };
  makeSplitter($("#docgrip"), {
    init() { const f = readSplit("deck-review-split", 0.15, 0.85); if (f) split(f); },
    measure() {
      const col = $("#screencol"), pane = $(PANES[S.pane.k].paneId), grip = $("#docgrip");
      if (!col || !pane || !grip) return () => 0.5;
      const c = col.getBoundingClientRect(), d = pane.getBoundingClientRect(), g = grip.getBoundingClientRect();
      const free = Math.max(1, c.width + d.width);
      return (ev) => Math.min(0.85, Math.max(0.15, (ev.clientX - g.width / 2 - c.left) / free));
    },
    apply: split,
    onDone(f) { writeJson("deck-review-split", Number(f.toFixed(3))); },
    onReset() { split(0.5); writeJson("deck-review-split", 0); },
  });
}

/** @param {Record<string, unknown> | undefined} l */
const layoutKeys = (l) => JSON.stringify(Object.entries(l || {}).sort((a, b) => a[0].localeCompare(b[0])));
const layoutSizes = () => ({ [uiKey()]: Math.round(uiZoom() * 100), [uiTextKey()]: Math.round(uiText() * 100), [fontKey()]: font() });
const layoutNow = () => ({ layout: { ...(S.prefs.layout || {}) }, sizes: layoutSizes() });
/** @param {Layout} x */
const isLayoutNow = (x) => layoutKeys(x.layout) === layoutKeys(S.prefs.layout)
  && Object.entries(x.sizes || {}).every(([k, v]) => (S.prefs[k] ?? (/font/.test(k) ? 13 : 100)) === v);
/** @param {Layout} x */
const layoutLabel = (x) => (/^\d+$/.test(x.name) ? `Layout ${x.name}` : x.name);

/** @param {Layout[]} list */
function saveLayouts(list) { saveState({ layouts: list }); renderLayouts(); }

/** @param {Layout} x */
function restoreLayout(x) {
  const sizes = Object.fromEntries(Object.entries(x.sizes || {}).filter(([k, v]) => S.prefs[k] !== v));
  if (Object.keys(sizes).length) void saveSetting({ layout: { ...x.layout }, ...sizes }).then(renderLayouts);
  else saveState({ layout: { ...x.layout } });
  applyLayout();
}

function renderLayouts() {
  const box = $("#layouts");
  if (!box || box.querySelector("input")) return;
  box.replaceChildren(...(S.prefs.layouts || []).map((x) => h("button", {
    class: "paneltoggle", type: "button", title: `Restore ${layoutLabel(x)} (right-click: rename, save over)`,
    "aria-pressed": String(isLayoutNow(x)), "data-layout": x.id,
    onclick: () => restoreLayout(x),
    oncontextmenu: (/** @type {MouseEvent} */ e) => { e.preventDefault(); layoutMenu(x, e.clientX, e.clientY); },
  }, layoutLabel(x))));
}

/** @param {Layout} x @param {number} px @param {number} py */
function layoutMenu(x, px, py) {
  popMenu(px, py, (item) => [
    item("Rename", () => renameLayout(x.id)),
    item("Save current layout here", () =>
      saveLayouts((S.prefs.layouts || []).map((y) => (y.id === x.id ? { ...y, ...layoutNow() } : y)))),
    item("Delete", (btn) => {
      if (btn && !confirmTwice(btn)) return false;
      saveLayouts((S.prefs.layouts || []).filter((y) => y.id !== x.id));
      return true;
    }),
  ]);
}

/** @param {string} id */
function renameLayout(id) {
  const btn = $(`#layouts [data-layout="${CSS.escape(id)}"]`);
  const x = (S.prefs.layouts || []).find((y) => y.id === id);
  if (!btn || !x) return;
  const input = h("input", { class: "tabname layoutname", value: x.name, "aria-label": "Layout name", maxlength: "30" });
  input.style.width = `${Math.max(8, x.name.length + 2)}ch`;
  btn.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  /** @param {boolean} save */
  const finish = (save) => {
    if (done) return;
    done = true;
    const name = input.value.trim();
    input.remove();
    if (save && name && name !== x.name) saveLayouts((S.prefs.layouts || []).map((y) => (y.id === id ? { ...y, name } : y)));
    else renderLayouts();
  };
  input.addEventListener("input", () => { input.style.width = `${Math.max(8, input.value.length + 2)}ch`; });
  input.addEventListener("keydown", (e) => { e.stopPropagation(); if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); });
  input.addEventListener("blur", () => finish(true));
}

/** @param {string} label @param {() => string} text @param {(d: number) => void} step */
function sizeRow(label, text, step) {
  const val = h("output", {}, text());
  /** @param {number} sign @param {string} name */
  const btn = (sign, name) => h("button", {
    type: "button", class: "sizebtn", "aria-label": `${label} ${name}`,
    onclick: () => { step(sign); val.textContent = text(); },
  }, sign < 0 ? "−" : "+");
  return h("div", { class: "sizerow" }, h("span", {}, label), btn(-1, "smaller"), val, btn(1, "bigger"));
}

/** @param {number} now @param {number} d */
function stepUiSize(now, d) {
  return d > 0 ? (UI_SIZES.find((x) => x > now) ?? now) : (UI_SIZES.findLast((x) => x < now) ?? now);
}

const layoutBtn = $("#layoutbtn");
if (layoutBtn) layoutBtn.onclick = (e) => {
  const owner = /** @type {HTMLElement} */ (e.currentTarget), r = owner.getBoundingClientRect(), list = S.prefs.layouts || [];
  const stepKey = (/** @type {string} */ key, /** @type {() => number} */ cur, /** @type {number} */ d) => {
    const now = Math.round(cur() * 100), next = stepUiSize(now, d);
    if (next === now) return;
    void saveSetting({ [key]: next });
    layoutBtn.click();
  };
  popMenu(r.left, r.bottom + 4, (item) => [
    sizeRow("UI size", () => `${Math.round(uiZoom() * 100)}%`, (d) => stepKey(uiKey(), uiZoom, d)),
    sizeRow("UI text", () => `${Math.round(uiText() * 100)}%`, (d) => stepKey(uiTextKey(), uiText, d)),
    sizeRow("Text size", () => `${font()}px`, (d) => {
      const next = Math.max(10, Math.min(36, font() + d));
      if (next !== font()) void saveSetting({ [fontKey()]: next });
    }),
    item("Save this layout", () => {
      const used = new Set(list.map((x) => x.name));
      let n = 1;
      while (used.has(String(n))) n++;
      saveLayouts([...list, { id: Date.now().toString(36), name: String(n), ...layoutNow() }]);
    }),
    ...list.map((x) => item(`Edit ${layoutLabel(x)}…`, () => layoutMenu(x, r.left, r.bottom + 4))),
  ], owner);
};

const toggleBottom = $("#togglebottom");
if (toggleBottom) toggleBottom.onclick = () => {
  saveLayout("nobottom", !$("#app")?.classList.contains("nobottom"));
  applyLayout();
};

wide.addEventListener("change", () => {
  if (!wide.matches && S.pane.k === "chat2") setPane({ k: "none" });
  if (wide.matches && S.view === "board") { setPane({ k: "board" }); show("term"); }
  else if (!wide.matches && S.pane.k === "board") { setPane({ k: "none" }); show("board"); }
  else show(S.view === "board" ? "board" : "term");
});

/** @param {HTMLElement | null} parent @param {HTMLElement[]} nodes @param {boolean} fromEnd */
function hasKids(parent, nodes, fromEnd) {
  if (!parent) return true;
  const c = [...parent.children];
  return nodes.every((n, i) => c[fromEnd ? c.length - nodes.length + i : i] === n);
}
/** @param {HTMLElement | null} parent @param {...(HTMLElement | null)} raw */
function putEnd(parent, ...raw) {
  const nodes = /** @type {HTMLElement[]} */ (raw.filter(Boolean));
  if (parent && nodes.length && !hasKids(parent, nodes, true)) parent.append(...nodes);
}
/** @param {HTMLElement | null} parent @param {...(HTMLElement | null)} raw */
function putStart(parent, ...raw) {
  const nodes = /** @type {HTMLElement[]} */ (raw.filter(Boolean));
  if (parent && nodes.length && !hasKids(parent, nodes, false)) parent.prepend(...nodes);
}
/** @param {HTMLElement | null} ref @param {HTMLElement | null} node */
function putAfter(ref, node) { if (ref && node && ref.nextElementSibling !== node) ref.after(node); }
/** @param {HTMLElement | null} ref @param {HTMLElement | null} node */
function putBefore(ref, node) { if (ref && node && ref.previousElementSibling !== node) ref.before(node); }

/** @param {HTMLElement} b @param {{ isAgy: boolean; hasMode: boolean; isOrch: boolean }} flags */
function isBtnHidden(b, flags) {
  const cl = b.classList;
  if (cl.contains("agyonly") && !flags.isAgy) return true;
  if (cl.contains("modeonly") && !flags.hasMode) return true;
  if (cl.contains("orchonly") && !flags.isOrch) return true;
  return cl.contains("noorch") && flags.isOrch;
}

/** @param {NodeListOf<Element>} buttons @param {boolean} isChat @param {string} curType @param {boolean} isOrch */
function syncToolbarVisibility(buttons, isChat, curType, isOrch) {
  const flags = { isAgy: curType === "agy", hasMode: Boolean(curType && curType !== "pi"), isOrch };
  for (const el of buttons) {
    const b = /** @type {HTMLElement} */ (el);
    b.hidden = !isChat || isBtnHidden(b, flags);
  }
}

function placeComposerNodes() {
  const sayEl = $("#say"), send = $("#say button[type=submit]");
  if (wide.matches && sayEl && !sayEl.hidden) {
    putEnd($("#say .msgfield"), $("#msgmenu"), $("#msgbar"));
    putStart($("#say .mbl"), $("#upbtn"), $("#mic"), $("#harnessbtn"));
    putEnd($("#say .msgact"), send);
  } else {
    putStart($(".keybar .keys"), $("#harnessbtn"), $("#msgbar"));
    putEnd($(".keybar"), $("#msgmenu"));
    putEnd($("#say .msgside"), $("#upbtn"), $("#mic"));
    putEnd(sayEl, send);
  }
  if (sayEl?.hidden) putEnd($(".keys .kright"), $("#upbtn"));
}

function placeSideViews() {
  if (wide.matches) {
    putAfter($("#webpane"), $("#view-screen"));
    putAfter($("#view-screen"), $("#view-board"));
  } else {
    putBefore($("#screengrip"), $("#view-screen"));
    putEnd($("#app"), $("#view-board"));
  }
  setHidden("#screengrip", S.pane.k !== "screen" || wide.matches);
}

/** @param {boolean} isChat */
function placeChatStatus(isChat) {
  if (!S.chatView || !isChat) return;
  if (wide.matches && !$("#say")?.hidden) putAfter($("#say .mbl"), S.chatView.status);
  else if (wide.matches) putAfter(S.chatView.box, S.chatView.status);
  else putAfter($("#chatstack") || S.chatView.box, S.chatView.status);
}

/** @param {HTMLElement | null} term @param {boolean} isChat */
function placeAgentBar(term, isChat) {
  if (wide.matches && isChat) putEnd(term, $("#agentbar"));
  else if (wide.matches) putBefore(term, $("#agentbar"));
  else putBefore($("#view-term .termwrap"), $("#agentbar"));
}

function placeHarness() {
  placeComposerNodes();
  const term = $("#term"), isChat = Boolean(term?.classList.contains("chat"));
  placeAgentBar(term, isChat);
  placeSideViews();
  syncSplit();
  placeChatStatus(isChat);
  const curType = S.sessions.find((s) => s.name === S.attached)?.type || "";
  const isOrch = curType === "agy" && Boolean(S.chatView?.orchestrator);
  syncToolbarVisibility(document.querySelectorAll("#say .chatonly, #msgbar .chatonly, #upbtn"), isChat, curType, isOrch);
  if (S.menuReq && !S.menuReq.isChat2 && S.menuSession !== S.attached) closeMenu();
}
wide.addEventListener("change", placeHarness);

export {
  applyLayout, applyMobileTabs, applyPrefs, computerScreen, holdPrefs, loadPrefs, loadSavedPane,
  placeHarness, restorePane, saveState, sessionKey, setPane, show, syncSplit, syncTabBar, syncToolbarVisibility,
};
