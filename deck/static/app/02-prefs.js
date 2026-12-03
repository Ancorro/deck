// ---- prefs: the settings that shape this page (theme, font, columns), cached in localStorage so they apply
// before the server answers; the page's views (Board, Terminal, Review, Code, Web, Screen) and the PC's column layout ----
import {
  $, AGENT_NAME, agentsOn, api, applyAgentSpecs, attached, boardOn, chatView, codeOn, confirmTwice,
  fit, font, fontKey, h, menuReq, menuSession, pluginsOn, popMenu, prefs, render, reviewOn, sessions,
  setBoardOn, setPrefs, setView, shownTheme, sysDark, term, termFont, uiKey, uiText, uiTextKey, uiZoom, view, wide,
} from "./01-core.js";
import { applyScriptShut } from "./04-pad.js";
import { renderChips, setTabOrder, tabDrag } from "./05-tabs.js";
import { attach, attachNewest, detach, restoreTerminal, setTermTyping, termTheme } from "./06-terminal.js";
import { refreshBars, refreshStatusBar } from "./07-chat.js";
import { closeMenu, fitMsg } from "./09-composer.js";
import { loadBoard, shelfOpen } from "./10-shelf.js";
import { setReview, setWeb, webOn } from "./11-review.js";
import { codeRetheme, setCode } from "./12-code.js";
import { saveSetting } from "./13-settings.js";
import { rethemeMermaid } from "./08-markdown.js";
import { activePlugin, rethemePlugins, setPlugins, syncPluginTabs } from "./13-plugins.js";

let chatShape = ""; // the prefs the chat's heights depend on, as last applied
function applyPrefs() {
  // Agent choices (key editor, ask sheet) only for agents set up on this host; + follows on its next render.
  const setUp = agentsOn(prefs);
  for (const a of Object.keys(AGENT_NAME))
    for (const el of document.querySelectorAll(`input[value=${a}]`)) el.closest("label").style.display = setUp.includes(a) ? "" : "none";
  $("#docsendon").checked = $("#codesendon").checked = prefs.readernote !== false;
  $("#term").classList.toggle("notools", prefs.chattools === false);
  $("#app").classList.toggle("debug", !!prefs.debug);
  $("#app").classList.toggle("padfullshut", !!prefs.padfullshut);
  document.documentElement.dataset.theme = shownTheme();
  themeColor();
  if (term) term.options.theme = termTheme();
  codeRetheme();
  rethemePlugins();
  rethemeMermaid();
  document.documentElement.style.setProperty("--uizoom", uiZoom());
  document.documentElement.style.setProperty("--uitext", uiText());
  document.documentElement.style.setProperty("--chatfont", `${font()}px`);
  if (term && term.options.fontSize !== termFont()) { term.options.fontSize = termFont(); fit?.fit(); }
  // Measure Hide bars after zoom, UI text and chat font are updated.
  const shape = `${font()}|${uiZoom()}|${uiText()}|${prefs.chattools}|${prefs.debug}|${prefs.thinkopen}|${prefs.notesopen}`;
  if (chatView && shape !== chatShape) refreshBars();
  chatShape = shape;
  $("#say").hidden = prefs.composer === false && !chatView;
  placeHarness();
  refreshStatusBar();
  if (term) setTermTyping();
  for (const k of document.querySelectorAll("#view-term .keys [data-q]")) k.hidden = (prefs.hidekeys || []).includes(k.dataset.q);
  applyLayout();
  applyScriptShut();
}
function themeColor() {
  requestAnimationFrame(() => {
    const m = document.querySelector('meta[name="theme-color"]');
    if (m) m.content = getComputedStyle(document.body).backgroundColor;
  });
}
const savingPrefs = new Map();
const SAVE_SETTLE_MS = 8000;
function holdPrefs(fields) {
  const marks = {};
  for (const k of Object.keys(fields)) { marks[k] = { value: fields[k], until: Infinity }; savingPrefs.set(k, marks[k]); }
  return (ok) => {
    for (const [k, m] of Object.entries(marks)) {
      if (savingPrefs.get(k) !== m) continue;
      if (ok) m.until = Date.now() + SAVE_SETTLE_MS; else savingPrefs.delete(k);
    }
  };
}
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
    setPrefs(withSaving(await api("GET", "/api/settings")));
    applyAgentSpecs(prefs.agent_specs);
    try { localStorage.setItem("deck-prefs", JSON.stringify(prefs)); } catch { /* private mode */ }
    if (!tabDrag) setTabOrder(prefs.tabs || []);
    applyPrefs();
    renderChips();
  } catch { /* keep cached */ }
}
function saveState(fields) {
  Object.assign(prefs, fields);
  try { localStorage.setItem("deck-prefs", JSON.stringify(prefs)); } catch { /* private mode */ }
  const done = holdPrefs(fields);
  api("PUT", "/api/settings", fields).then(() => done(true), () => done(false));
}
function applyLayout() {
  const l = prefs.layout || {};
  $("#app").classList.toggle("nobottom", !!l.nobottom);
  $("#togglebottom").setAttribute("aria-pressed", !l.nobottom);
  renderLayouts();
}
function saveLayout(k, v) { saveState({ layout: { ...(prefs.layout || {}), [k]: v || undefined } }); }
sysDark.addEventListener("change", applyPrefs);

// ---- views ----
const sessionKey = () => wide.matches ? "pcsession" : "session";
wide.addEventListener("change", applyPrefs);
const isVisible = (id, v) => (id === "view-board" && wide.matches) ? (v === "term" && boardOn) : id === `view-${wide.matches && v !== "board" ? "term" : v}`;
let bootRestore = true;
const NAV_ICON_SVG = {
  term: '<svg class="ticon-nav" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a8.5 8.5 0 0 1-12.3 7.6L3 21l1.4-5.2A8.5 8.5 0 1 1 21 12z"/></svg>',
  "plugin:shelf": '<svg class="ticon-nav" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 4h10l4 4v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"/><path d="M14 4v5h5M8 13h8M8 17h5"/></svg>',
  plugins: '<svg class="ticon-nav" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="2"/><rect x="3" y="13.5" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="2"/></svg>',
  screen: '<svg class="ticon-nav" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/></svg>',
  board: '<svg class="ticon-nav" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="7" height="9" rx="1.5"/><rect x="14" y="4" width="7" height="5" rx="1.5"/><rect x="14" y="13" width="7" height="7" rx="1.5"/><rect x="3" y="17" width="7" height="3" rx="1.5"/></svg>',
  code: '<svg class="ticon-nav" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m8 9-4 3 4 3M16 9l4 3-4 3M13.5 6l-3 12"/></svg>',
};

function ensureNavIcons() {
  for (const btn of document.querySelectorAll(".tabbar button")) {
    if (btn.querySelector(".ticon-nav")) continue;
    const key = btn.id === "plugindropbtn" ? "plugins" : btn.dataset.view || "";
    const markup = NAV_ICON_SVG[key];
    if (markup) btn.insertAdjacentHTML("afterbegin", markup);
  }
}

function syncMobTitle() {
  const el = $("#mobtitle");
  if (!el) return;
  let label = "Deck";
  if (view === "board") label = "Board";
  else if (pluginsOn) {
    const active = document.querySelector(".tabbar button.on .tl")?.textContent?.trim();
    label = active || (activePlugin() === "shelf" ? "Review" : "Plugins");
  } else if (screenOn) label = "Stream";
  else {
    const s = attached && sessions.find((x) => x.name === attached);
    label = s?.title || s?.label || "Chat";
  }
  el.textContent = label;
}

function show(v, connect = true) {
  setView(v);
  const savedView = v === "term" && boardOn && wide.matches ? "board"
    : v === "term" && screenOn && !screenAuto ? "screen" : v;
  try { localStorage.setItem("deck-view", savedView); } catch { /* this visit only */ }
  $("#chips").hidden = v !== "term";
  for (const el of document.querySelectorAll(".view")) el.hidden = !isVisible(el.id, v);
  const on = v !== "term" ? v : boardOn ? "board" : screenOn ? "screen" : pluginsOn ? `plugin:${activePlugin()}` : codeOn ? "code" : "term";
  for (const t of document.querySelectorAll(".tabbar button")) t.classList.toggle("on", t.dataset.view === on);
  syncPluginTabs();
  if (connect) {
    if (v === "term") {
      if (bootRestore) { bootRestore = false; if (attached) restoreTerminal(); else attachNewest(); }
      else if (attached) attach(attached); else attachNewest();
    }
    else detach();
  }
  window.deckScreen?.onShow(v === "term" && screenOn && !webOn ? "screen" : v);
  if (v === "board" || (v === "term" && boardOn && wide.matches)) loadBoard(true);
  if (v === "term") requestAnimationFrame(() => { if ($("#msg") && !$("#say").hidden) fitMsg($("#msg")); });
  ensureNavIcons();
  syncMobTitle();
  render();
}
let screenOn = false, screenAuto = false, screenFor = "", screenDismissed = "";
function syncSplit() {
  $("#app").classList.toggle("review", reviewOn || webOn || codeOn || pluginsOn || ((screenOn || boardOn) && wide.matches));
}
function setBoard(on) {
  setBoardOn(on);
  if (on && reviewOn) setReview(false);
  if (on && codeOn) setCode(false);
  if (on && pluginsOn) setPlugins(false);
  if (on && screenOn) { setScreen(false); window.deckScreen?.onShow("term"); }
  if (wide.matches) $("#view-board").hidden = !on;
  syncSplit();
  if (on) loadBoard(true);
  fit?.fit();
}
function setScreen(on, { forWeb = false } = {}) {
  screenOn = on;
  if (!on) screenAuto = false;
  if (on && reviewOn) setReview(false);
  if (on && codeOn) setCode(false);
  if (on && pluginsOn) setPlugins(false);
  if (on && boardOn) setBoard(false);
  $("#view-screen").hidden = !on;
  $("#screengrip").hidden = !on || wide.matches;
  $("#app").classList.toggle("screening", on);
  if (!on && webOn) {
    setWeb(false, { keepMode: true });
  } else if (on && !forWeb) {
    let wantWeb = false;
    try { wantWeb = localStorage.getItem("deck-screen-mode") === "web"; } catch { /* vnc */ }
    if (window.deckScreen?.hasVnc && !window.deckScreen.hasVnc()) wantWeb = true;
    setWeb(wantWeb, { keepMode: true });
  }
  syncSplit();
  fit?.fit();
}
function computerScreen() {
  const s = view === "term" && attached ? sessions.find((x) => x.name === attached) : null;
  if (s?.computer && screenDismissed !== s.name) {
    if (!screenOn) { setReview(false); setCode(false); setPlugins(false); setBoard(false); setScreen(true, { forWeb: true }); setWeb(false, { keepMode: true }); screenAuto = true; }
    if (screenFor !== s.name && window.deckScreen) { screenFor = s.name; window.deckScreen.follow(s.host, true); }
  } else {
    screenFor = "";
    if (!screenAuto) return;
    setScreen(false); window.deckScreen?.onShow("term");
  }
  if (view === "term") {
    const on = boardOn ? "board" : screenOn ? "screen" : pluginsOn ? `plugin:${activePlugin()}` : codeOn ? "code" : "term";
    for (const t of document.querySelectorAll(".tabbar button")) t.classList.toggle("on", t.dataset.view === on);
    syncPluginTabs();
  }
}
$(".tabbar").addEventListener("click", (e) => {
  const t = e.target.closest("button[data-view]");
  if (!t) return;
  const v = t.dataset.view;
  const cur = attached && sessions.find((x) => x.name === attached);
  screenDismissed = cur?.computer && v !== "screen" ? cur.name : "";
  if (v === "board" && !wide.matches) {
    setBoard(false);
    setPlugins(false);
    show("board");
    return;
  }
  if (v.startsWith("plugin:")) {
    setReview(false); setCode(false); setScreen(false); setBoard(false);
    setPlugins(true, v.slice(7));
    show("term");
    return;
  }
  if (["term", "code", "screen", "board"].includes(v)) {
    setCode(v === "code"); setPlugins(false); setScreen(v === "screen"); setBoard(v === "board");
  }
  show("term");
});

// Shared splitter-resize helper (#screengrip vertical, #docgrip horizontal), cleaning up both pointerup and pointercancel.
function makeSplitter(grip, { init, measure, apply, onDone, onReset }) {
  init?.();
  grip.addEventListener("pointerdown", (e) => {
    if (e.button > 0) return;
    e.preventDefault();
    try { grip.setPointerCapture(e.pointerId); } catch { /* fine */ }
    grip.classList.add("drag"); $("#app").classList.add("resizing");
    const calc = measure();
    let f = null, frame = 0;
    const move = (ev) => {
      if (ev.pointerId !== e.pointerId) return;
      f = calc(ev);
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; if (f !== null) apply(f); });
    };
    const up = (ev) => {
      if (ev.pointerId !== undefined && ev.pointerId !== e.pointerId) return;
      grip.removeEventListener("pointermove", move);
      grip.removeEventListener("pointerup", up);
      grip.removeEventListener("pointercancel", up);
      cancelAnimationFrame(frame);
      grip.classList.remove("drag"); $("#app").classList.remove("resizing");
      if (f === null) return;
      apply(f); fit?.fit();
      if (ev?.type === "pointerup") onDone?.(f);
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", up);
    grip.addEventListener("pointercancel", up);
  });
  grip.addEventListener("dblclick", () => { onReset?.(); fit?.fit(); });
}

{
  const split = (f) => $("#app").style.setProperty("--scrfr", f);
  makeSplitter($("#screengrip"), {
    init() { try { const f = +localStorage.getItem("deck-screen-split"); if (f > 0.1 && f < 0.9) split(f); } catch { /* default */ } },
    measure() {
      const top = $("#view-screen").getBoundingClientRect().top, bottom = $("#term").getBoundingClientRect().bottom;
      return (ev) => Math.min(0.9, Math.max(0.1, (ev.clientY - top) / Math.max(1, bottom - top)));
    },
    apply: split,
    onDone(f) { try { localStorage.setItem("deck-screen-split", f.toFixed(3)); } catch { /* fine */ } },
    onReset() { $("#app").style.removeProperty("--scrfr"); try { localStorage.removeItem("deck-screen-split"); } catch { /* fine */ } },
  });
}

// Saved layouts (PC header)
const layoutKeys = (l) => JSON.stringify(Object.entries(l || {}).sort());
function sameLayout(a, b) { return layoutKeys(a) === layoutKeys(b); }
const layoutSizes = () => ({ [uiKey()]: Math.round(uiZoom() * 100), [uiTextKey()]: Math.round(uiText() * 100), [fontKey()]: font() });
const layoutNow = () => ({ layout: { ...(prefs.layout || {}) }, sizes: layoutSizes() });
const isLayoutNow = (x) => sameLayout(x.layout, prefs.layout) &&
  Object.entries(x.sizes || {}).every(([k, v]) => (prefs[k] ?? (/font/.test(k) ? 13 : 100)) === v);
function restoreLayout(x) {
  const sizes = Object.fromEntries(Object.entries(x.sizes || {}).filter(([k, v]) => prefs[k] !== v));
  if (Object.keys(sizes).length) {
    saveSetting({ layout: { ...x.layout }, ...sizes }).then(renderLayouts);
  } else {
    saveState({ layout: { ...x.layout } });
  }
  applyLayout();
}
const layoutLabel = (x) => /^\d+$/.test(x.name) ? `Layout ${x.name}` : x.name;
function renderLayouts() {
  const box = $("#layouts");
  if (!box || box.querySelector("input")) return;
  box.replaceChildren(...(prefs.layouts || []).map((x) => h("button", {
    class: "paneltoggle", type: "button", title: `Restore ${layoutLabel(x)} (right-click: rename, save over)`,
    "aria-pressed": isLayoutNow(x), "data-layout": x.id,
    onclick: () => restoreLayout(x),
    oncontextmenu: (e) => { e.preventDefault(); layoutMenu(x, e.clientX, e.clientY); },
  }, layoutLabel(x))));
}
function layoutMenu(x, px, py) {
  popMenu(px, py, (item) => [
    item("Rename", () => renameLayout(x.id)),
    item("Save current layout here", () =>
      saveLayouts((prefs.layouts || []).map((y) => y.id === x.id ? { ...y, ...layoutNow() } : y))),
    item("Delete", (btn) => {
      if (!confirmTwice(btn)) return false;
      saveLayouts((prefs.layouts || []).filter((y) => y.id !== x.id));
    })]);
}
function renameLayout(id) {
  const btn = $(`#layouts [data-layout="${CSS.escape(id)}"]`), x = (prefs.layouts || []).find((y) => y.id === id);
  if (!btn || !x) return;
  const input = h("input", { class: "tabname layoutname", value: x.name, "aria-label": "Layout name", maxlength: "30" });
  input.style.width = `${Math.max(8, x.name.length + 2)}ch`;
  btn.replaceWith(input);
  input.focus(); input.select();
  let done = false;
  const finish = (save) => {
    if (done) return;
    done = true;
    const name = input.value.trim();
    if (save && name && name !== x.name) saveLayouts((prefs.layouts || []).map((y) => y.id === id ? { ...y, name } : y));
    else { input.remove(); renderLayouts(); }
  };
  input.addEventListener("input", () => { input.style.width = `${Math.max(8, input.value.length + 2)}ch`; });
  input.addEventListener("keydown", (e) => { e.stopPropagation(); if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); });
  input.addEventListener("blur", () => finish(true));
}
function saveLayouts(list) { saveState({ layouts: list }); renderLayouts(); }
function sizeRow(label, text, step) {
  const val = h("output", {}, text());
  const btn = (sign, name) => h("button", { type: "button", class: "sizebtn", "aria-label": `${label} ${name}`,
    onclick: () => { step(sign); val.textContent = text(); } }, sign < 0 ? "−" : "+");
  return h("div", { class: "sizerow" }, h("span", {}, label), btn(-1, "smaller"), val, btn(1, "bigger"));
}
const UI_SIZES = [75, 80, 90, 100, 110, 125, 150];
$("#layoutbtn").onclick = (e) => {
  const owner = e.currentTarget, r = owner.getBoundingClientRect(), list = prefs.layouts || [];
  popMenu(r.left, r.bottom + 4, (item) => [
    sizeRow("UI size", () => `${Math.round(uiZoom() * 100)}%`, (d) => {
      const now = Math.round(uiZoom() * 100);
      const next = d > 0 ? UI_SIZES.find((x) => x > now) ?? now : UI_SIZES.findLast((x) => x < now) ?? now;
      if (next === now) return;
      saveSetting({ [uiKey()]: next });
      $("#layoutbtn").click();
    }),
    sizeRow("UI text", () => `${Math.round(uiText() * 100)}%`, (d) => {
      const now = Math.round(uiText() * 100);
      const next = d > 0 ? UI_SIZES.find((x) => x > now) ?? now : UI_SIZES.findLast((x) => x < now) ?? now;
      if (next === now) return;
      saveSetting({ [uiTextKey()]: next });
      $("#layoutbtn").click();
    }),
    sizeRow("Text size", () => `${font()}px`, (d) => {
      const next = Math.max(10, Math.min(36, font() + d));
      if (next !== font()) saveSetting({ [fontKey()]: next });
    }),
    item("Save this layout", () => {
      const used = new Set(list.map((x) => x.name));
      let n = 1;
      while (used.has(String(n))) n++;
      saveLayouts([...list, { id: Date.now().toString(36), name: String(n), ...layoutNow() }]);
    }),
    ...list.map((x) => item(`Edit ${layoutLabel(x)}…`, () => layoutMenu(x, r.left, r.bottom + 4)))], owner);
};

{
  const split = (f) => { const a = $("#app").style; a.setProperty("--chatfr", f); a.setProperty("--docfr", 1 - f); a.setProperty("--chatcol", `${f}fr`); a.setProperty("--doccol", `${1 - f}fr`); };
  makeSplitter($("#docgrip"), {
    init() { try { const f = +localStorage.getItem("deck-review-split"); if (f > 0.15 && f < 0.85) split(f); } catch { /* half and half */ } },
    measure() {
      const pane = codeOn ? $("#codepane") : pluginsOn ? (activePlugin() === "shelf" ? $("#docpane") : $("#pluginpane")) : screenOn ? $("#view-screen") : boardOn ? $("#view-board") : $("#docpane");
      const t = $("#term").getBoundingClientRect(), d = pane.getBoundingClientRect(), g = $("#docgrip").getBoundingClientRect();
      const a = t.left;
      const fixed = (el) => { const s = getComputedStyle(el); return ["paddingLeft", "paddingRight", "borderLeftWidth", "borderRightWidth"].reduce((n, k) => n + parseFloat(s[k]), 0); };
      const padT = fixed($("#term")) * uiZoom(), free = Math.max(1, t.width + d.width - padT - fixed(pane) * uiZoom());
      return (ev) => Math.min(0.85, Math.max(0.15, (ev.clientX - g.width / 2 - a - padT) / free));
    },
    apply: split,
    onDone(f) { try { localStorage.setItem("deck-review-split", f.toFixed(3)); } catch { /* fine */ } },
    onReset() { split(0.5); try { localStorage.removeItem("deck-review-split"); } catch { /* fine */ } },
  });
}

$("#togglebottom").onclick = () => { saveLayout("nobottom", !$("#app").classList.contains("nobottom")); applyLayout(); };
wide.addEventListener("change", () => {
  if (wide.matches && view === "board") { setBoard(true); show("term"); }
  else if (!wide.matches && boardOn) { setBoard(false); show("board"); }
  else show(view === "board" ? "board" : "term");
});

function placeHarness() {
  const kids = (parent, nodes, fromEnd) => { const c = [...parent.children]; return nodes.every((n, i) => c[fromEnd ? c.length - nodes.length + i : i] === n); };
  const append = (parent, ...nodes) => { if (!kids(parent, nodes, true)) parent.append(...nodes); };
  const prepend = (parent, ...nodes) => { if (!kids(parent, nodes, false)) parent.prepend(...nodes); };
  const after = (ref, node) => { if (ref.nextElementSibling !== node) ref.after(node); };
  const before = (ref, node) => { if (ref.previousElementSibling !== node) ref.before(node); };
  const send = $("#say button[type=submit]");
  if (wide.matches && !$("#say").hidden) {
    append($("#say .msgfield"), $("#msgmenu"), $(".msgbar"));
    prepend($("#say .mbl"), $("#upbtn"), $("#mic"), $("#harnessbtn"));
    append($("#say .msgact"), send);
  } else {
    prepend($(".keybar .keys"), $("#harnessbtn"), $(".msgbar"));
    append($(".keybar"), $("#msgmenu"));
    append($("#say .msgside"), $("#upbtn"), $("#mic"));
    append($("#say"), send);
  }
  if (wide.matches && $("#term").classList.contains("chat")) append($("#term"), $("#agentbar"));
  else if (wide.matches) before($("#term"), $("#agentbar"));
  else before($("#view-term .termwrap"), $("#agentbar"));
  // Screen and Board sit beside Chat on PC (in .termwrap, sharing #docgrip with Review/Code/Web); on phones Screen is above Chat, Board is full-screen, and the view tabs live in a bottom nav bar.
  const tabbar = $(".tabbar");
  if (wide.matches) {
    if (tabbar) after($("#hostbtn"), tabbar);
    after($("#codepane"), $("#view-screen"));
    after($("#view-screen"), $("#view-board"));
  } else {
    before($("#screengrip"), $("#view-screen"));
    if (tabbar) append($("#app"), $("#view-board"), tabbar);
    else append($("#app"), $("#view-board"));
  }
  ensureNavIcons();
  syncMobTitle();
  $("#screengrip").hidden = !screenOn || wide.matches;
  syncSplit();
  if (chatView && $("#term").classList.contains("chat")) {
    if (wide.matches) after(chatView.box, chatView.status);
    else append($(".top .brand"), chatView.status);
  }
  if ($("#say").hidden) append($(".keys .kright"), $("#upbtn"));
  const isChat = $("#term").classList.contains("chat");
  const isAgy = sessions.find((s) => s.name === attached)?.type === "agy";
  const isOrch = isAgy && !!chatView?.orchestrator;
  for (const b of document.querySelectorAll("#say .chatonly, .msgbar .chatonly, #upbtn")) {
    b.hidden = !isChat
      || (b.classList.contains("agyonly") && !isAgy)
      || (b.classList.contains("orchonly") && !isOrch)
      || (b.classList.contains("noorch") && isOrch);
  }
  // another session: its menu goes; settings reload on same session keeps it open.
  if (menuReq && menuSession !== attached) closeMenu();
}
wide.addEventListener("change", placeHarness);
{
  let typingTimer = 0;
  $("#msg")?.addEventListener("focus", () => {
    clearTimeout(typingTimer);
    if (!wide.matches) $("#app").classList.add("typing");
  });
  $("#msg")?.addEventListener("blur", () => {
    clearTimeout(typingTimer);
    typingTimer = setTimeout(() => $("#app").classList.remove("typing"), 120);
  });
}

export {
  applyLayout, applyPrefs, computerScreen, ensureNavIcons, holdPrefs, loadPrefs,
  placeHarness, saveState, screenOn, sessionKey, setBoard, setScreen, show, syncMobTitle, syncSplit,
};
