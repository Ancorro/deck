// @ts-check
// Custom interfaces: loads the chosen one, gives its script the `deck` object, and drops it if it breaks the page.
// The guide agents follow is docs/custom-ui.md: keep it in step with SLOTS, the events and customApi.
import {
  $, api, confirmTwice, copyText, errText, fullName, h, isRecord, onEvent, poll, popMenu, readJson, readKey, reloadWhenIdle, S, toast,
  wide, writeJson, writeKey,
} from "./01-core.js";
import { applyMobileTabs, loadPrefs, setPane, show } from "./02-prefs.js";
import { openAsk } from "./04-pad.js";
import { openSession, say } from "./06-terminal.js";
import { editInBox, isBuiltInCommand } from "./09-composer.js";
import { openLink } from "./11-review.js";
import { saveSetting } from "./13-settings.js";

/** @typedef {{ id: string; name: string; description: string; version: string; css: boolean; js: boolean; undo: boolean }} CustomUi */
/** @typedef {{ name: string; desc?: string; run: (args: string) => unknown }} CustomCommand */
/** @typedef {{ id: string; title: string; render: (el: HTMLElement) => unknown }} CustomTab */
/** @typedef {{ ui: CustomUi; undo: (() => void)[]; told: Set<string> }} Running */

const SLOTS = /** @type {const} */ ({
  "header": "#slot-header", "sidebar-top": "#slot-sidebar-top", "sidebar-bottom": "#slot-sidebar-bottom",
  "chat-top": "#slot-chat-top", "input-top": "#slot-input-top", "input-buttons": "#slot-input-buttons",
});
const PAGE = Math.random().toString(36).slice(2), BAD_KEY = "deck-ui-bad";
const SETTLE_MS = 4000, BEAT_MS = 500, FROZEN_MS = 1500, LOAD_MS = 8000;

/** Loads a script; tests replace it. */
const loader = { load: (/** @type {string} */ url) => /** @type {Promise<unknown>} */ (import(url)) };

/** @type {Map<string, CustomCommand>} */
const commands = new Map();
/** @type {Map<string, CustomTab>} */
const tabs = new Map();
/** @type {Record<"sessions" | "chat" | "settings", Set<(detail: unknown) => void>>} */
const listeners = { sessions: new Set(), chat: new Set(), settings: new Set() };
/** @type {Running | null} */
let running = null;
/** @type {Promise<void>} */
let work = Promise.resolve();
/** @type {(() => void) | null} */
let closePane = null;
/** @type {ReturnType<typeof setInterval> | undefined} */
let settleTimer;
/** @type {CustomUi | null} */
let trying = null;
let lastChat = "", loads = 0, shownKey = "";

/** @param {CustomUi} ui */
const keyOf = (ui) => `${ui.id}@${ui.version}`;
/** Where pages trying this version leave a mark. @param {CustomUi} ui */
const trialKey = (ui) => `deck-ui-trying-${keyOf(ui)}`;
const customUis = () => (Array.isArray(S.prefs.custom_uis) ? S.prefs.custom_uis : []);
/** `?ui=<id>` shows one on this page only; `?ui=default` shows none. */
let pageChoice = new URLSearchParams(location.search).get("ui");
function wantedUi() {
  const id = pageChoice ?? S.prefs.customui ?? "";
  const ui = customUis().find((x) => x.id === id);
  return ui && readKey(BAD_KEY) !== keyOf(ui) ? ui : null;
}

/** @param {CustomUi} ui @param {boolean} ok @param {string} [error] */
function report(ui, ok, error = "") {
  const page = wide.matches ? "PC" : "phone";
  void api("POST", `/api/custom-ui/${ui.id}/report`, { version: ui.version, ok, error, page }).catch(() => undefined);
}
/** @param {Running} run @param {string} where @param {unknown} err */
function tellError(run, where, err) {
  const text = `${where}: ${errText(err)}`;
  if (run.told.has(text)) return;
  run.told.add(text);
  console.error(`custom interface ${run.ui.id}: ${where}`, err);
  report(run.ui, false, text);
  toast(`${run.ui.name}: ${text}`);
}
/** Runs the interface's own code so that its errors never reach Deck. @template {unknown[]} A @param {Running} run @param {string} where @param {(...args: A) => unknown} fn */
function guarded(run, where, fn) {
  return (/** @type {A} */ ...args) => {
    try {
      const out = fn(...args);
      if (out instanceof Promise) out.catch((e) => tellError(run, where, e));
      return out;
    } catch (e) {
      tellError(run, where, e);
      return undefined;
    }
  };
}

/** @param {Running} run @param {string} slot @param {Node} el */
function addToSlot(run, slot, el) {
  if (!Object.hasOwn(SLOTS, slot)) throw new Error(`no slot "${slot}": use ${Object.keys(SLOTS).join(", ")}`);
  $(SLOTS[/** @type {keyof typeof SLOTS} */ (slot)]).append(el);
  const remove = () => { el.parentNode?.removeChild(el); };
  run.undo.push(remove);
  return remove;
}
/** @param {Running} run @param {CustomCommand} cmd */
function addCommand(run, cmd) {
  if (!/^[a-z0-9][a-z0-9_-]*$/.test(cmd.name)) throw new Error(`command name "${cmd.name}": use lowercase letters, digits, - and _`);
  if (isBuiltInCommand(cmd.name)) throw new Error(`/${cmd.name} is Deck's own command: pick another name`);
  commands.set(cmd.name, { name: cmd.name, desc: cmd.desc || "", run: guarded(run, `/${cmd.name}`, cmd.run) });
  run.undo.push(() => commands.delete(cmd.name));
}
/** @param {Running} run @param {CustomTab} tab */
function addTab(run, tab) {
  if (!/^[a-z0-9-]+$/.test(tab.id)) throw new Error(`tab id "${tab.id}": use lowercase letters, digits and -`);
  const btn = h("button", { type: "button", "data-view": `custom:${tab.id}` }, h("span", { class: "tl" }, tab.title));
  tabs.set(tab.id, { ...tab, render: guarded(run, `tab ${tab.id}`, tab.render) });
  $(".tabbar")?.append(btn);
  applyMobileTabs();
  run.undo.push(() => {
    if (S.pane.k === "custom" && S.pane.id === tab.id) setPane({ k: "none" });
    btn.remove();
    tabs.delete(tab.id);
  });
}
/** @param {Running} run @param {keyof typeof listeners} name @param {(detail: unknown) => void} fn */
function listen(run, name, fn) {
  if (!Object.hasOwn(listeners, name)) throw new Error(`no event "${name}": use ${Object.keys(listeners).join(", ")}`);
  const safe = guarded(run, `${name} event`, fn);
  listeners[name].add(safe);
  const stop = () => { listeners[name].delete(safe); };
  run.undo.push(stop);
  return stop;
}
/** @param {string} text @param {Record<string, unknown>} [opts] */
async function newChat(text, opts = {}) {
  const { session } = await api("POST", "/api/agent", { agent: S.prefs.agent, yolo: S.prefs.yolo, ...opts, text });
  await poll();
  openSession(String(session));
  return fullName(String(session));
}
/** @param {Running} run */
function customApi(run) {
  const { ui } = run, saved = `deck-ui-data-${ui.id}`;
  return Object.freeze({
    h, toast, api, copyText, openLink,
    get isPhone() { return !wide.matches; },
    get sessions() { return structuredClone(S.sessions); },
    get chat() { return S.attached || ""; },
    get settings() { return structuredClone(S.prefs); },
    slots: Object.keys(SLOTS),
    add: (/** @type {string} */ slot, /** @type {Node} */ el) => addToSlot(run, slot, el),
    command: (/** @type {CustomCommand} */ cmd) => addCommand(run, cmd),
    tab: (/** @type {CustomTab} */ tab) => addTab(run, tab),
    openTab: (/** @type {string} */ id) => {
      if (!tabs.has(id)) throw new Error(`no tab "${id}"`);
      setPane({ k: "custom", id });
      show("term");
    },
    on: (/** @type {keyof typeof listeners} */ name, /** @type {(detail: unknown) => void} */ fn) => listen(run, name, fn),
    onRemove: (/** @type {() => void} */ fn) => { run.undo.push(guarded(run, "onRemove", fn)); },
    open: openSession, send: (/** @type {string} */ text) => say(text), write: editInBox, newChat,
    file: (/** @type {string} */ name) => fileUrl(ui, name),
    load: () => readJson(saved, /** @type {unknown} */ (null)),
    save: (/** @type {unknown} */ value) => writeJson(saved, value),
  });
}

/** @param {CustomUi} ui @param {string} name */
const fileUrl = (ui, name) => `/api/custom-ui/${ui.id}/${ui.version}/${encodeURIComponent(name)}`;
/** @param {Running} run */
async function addStyle(run) {
  const link = h("link", { rel: "stylesheet", href: fileUrl(run.ui, "style.css"), "data-custom-ui": run.ui.id });
  run.undo.push(() => link.remove());
  await new Promise((done, fail) => {
    link.addEventListener("load", done);
    link.addEventListener("error", () => fail(new Error("style.css did not load")));
    document.head.append(link);
  });
}
/** @param {Running} run */
async function runScript(run) {
  const mod = await loader.load(`${fileUrl(run.ui, "ui.js")}?n=${++loads}`);
  if (!isRecord(mod) || typeof mod.default !== "function") throw new Error("ui.js must `export default function (deck) { … }`");
  const begin = /** @type {(deck: unknown) => unknown} */ (mod.default);
  await begin(customApi(run));
}

/** @param {Running} run */
async function loadFiles(run) {
  if (run.ui.css) await addStyle(run);
  if (run.ui.js) await runScript(run);
}
/** @param {Promise<void>} job */
function inTime(job) {
  return Promise.race([job, new Promise((_done, fail) => {
    setTimeout(() => fail(new Error(`not ready after ${LOAD_MS / 1000} seconds`)), LOAD_MS);
  })]);
}
/** Whether this host can send the files now: a lost connection is not the interface's fault. @param {CustomUi} ui */
async function filesReachable(ui) {
  try {
    return (await fetch(fileUrl(ui, ui.js ? "ui.js" : "style.css"))).ok;
  } catch {
    return false;
  }
}

/** @param {Element} el @param {boolean} tap */
function canReach(el, tap) {
  if (typeof el.checkVisibility !== "function") return true;
  if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
  const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  const small = r.width < 8 || r.height < 8, outside = Math.min(x, y) < 0 || x > innerWidth || y > innerHeight;
  if (small || outside) return false;
  return !tap || Boolean(document.querySelector("dialog[open]")) || el.contains(document.elementFromPoint(x, y));
}
/** Whether the way into Settings can be seen and, with `tap`, tapped. @param {boolean} tap */
const settingsReachable = (tap) => [...document.querySelectorAll("#hostbtn, .mobfoot-who")].some((el) => canReach(el, tap));

function stopRunning() {
  const run = running;
  if (!run) return;
  running = null;
  for (const fn of run.undo.reverse()) fn();
}
/** Notes that an interface is on trial, with a beat a frozen page can't keep. @param {CustomUi} ui */
function startTrial(ui) {
  const ends = Date.now() + LOAD_MS + SETTLE_MS;
  const beat = () => {
    if (Date.now() > ends) settle();
    else writeKey(trialKey(ui), `${PAGE} ${Date.now()}`);
  };
  settle();
  trying = ui;
  beat();
  settleTimer = setInterval(beat, BEAT_MS);
}
/** Whether a page stopped answering while trying this version. @param {CustomUi} ui */
function frozeAPage(ui) {
  const [page = "", at = "0"] = readKey(trialKey(ui)).split(" ");
  return page !== "" && page !== PAGE && Date.now() - Number(at) > FROZEN_MS;
}
/** Ends this page's trial; another page's mark stays, as that page may be frozen. */
function settle() {
  clearInterval(settleTimer);
  if (trying && readKey(trialKey(trying)).startsWith(`${PAGE} `)) writeKey(trialKey(trying), "");
  trying = null;
}
/** @param {CustomUi} ui @param {string} why */
function giveUp(ui, why) {
  stopRunning();
  settle();
  writeKey(trialKey(ui), "");
  writeKey(BAD_KEY, keyOf(ui));
  report(ui, false, why);
  toast(`${ui.name} is off on this device, showing Default: ${why}`);
  renderCustoms();
}

/** @param {CustomUi} ui */
async function start(ui) {
  if (frozeAPage(ui)) { giveUp(ui, "it froze the page"); return; }
  const reachable = settingsReachable(true);
  /** @type {Running} */
  const run = { ui, undo: [], told: new Set() };
  running = run;
  startTrial(ui);
  try {
    await inTime(loadFiles(run));
  } catch (e) {
    if (await filesReachable(ui)) giveUp(ui, errText(e));
    else { stopRunning(); settle(); }
    return;
  }
  await new Promise((done) => { requestAnimationFrame(done); });
  if (reachable && !settingsReachable(true)) { giveUp(ui, "it hides or covers the Settings button"); return; }
  setTimeout(() => {
    if (running !== run) return;
    if (reachable && !settingsReachable(false)) giveUp(ui, "it hides the Settings button");
    else settle();
  }, SETTLE_MS);
  if (!run.told.size) report(ui, true);
}

/** @param {CustomUi | null} a @param {CustomUi | null} b */
const sameUi = (a, b) => (a ? keyOf(a) : "") === (b ? keyOf(b) : "");
/** @param {CustomUi | null} old @param {CustomUi | null} want */
const leavesScript = (old, want) => Boolean(old?.js) && old?.id !== want?.id;
async function changeUi() {
  const want = wantedUi(), old = running ? running.ui : null;
  if (sameUi(want, old)) return;
  const pane = S.pane.k === "custom" ? S.pane.id : "";
  stopRunning();
  if (want) await start(want);
  if (tabs.has(pane)) setPane({ k: "custom", id: pane });
  if (leavesScript(old, want)) reloadWhenIdle();
}
/** Brings the page to the chosen interface, one change at a time. */
function syncCustomUi() {
  work = work.then(changeUi).catch((e) => { console.error("custom interface", e); });
  return work;
}

function startCustomUi() {
  onEvent("prefs", () => {
    void syncCustomUi();
    renderCustoms();
    for (const fn of listeners.settings) fn(structuredClone(S.prefs));
  });
  onEvent("sessions", () => {
    if (!listeners.sessions.size) return;
    const now = structuredClone(S.sessions);
    for (const fn of listeners.sessions) fn(now);
  });
  onEvent("render", () => {
    if (lastChat === (S.attached || "")) return;
    lastChat = S.attached || "";
    for (const fn of listeners.chat) fn(lastChat);
  });
  window.addEventListener("pagehide", settle);
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") settle(); });
  return syncCustomUi();
}

/** @param {string} id */
const hasCustomTab = (id) => tabs.has(id);
/** @param {string} id */
function enterCustomPane(id) {
  const tab = tabs.get(id), body = h("div", { class: "custombody" });
  $("#custompane").replaceChildren(body);
  $("#custompane").hidden = false;
  const close = tab?.render(body);
  closePane = typeof close === "function" ? /** @type {() => void} */ (close) : null;
}
function leaveCustomPane() {
  const close = closePane;
  closePane = null;
  try {
    close?.();
  } catch (e) {
    if (running) tellError(running, "closing a tab", e);
  }
  $("#custompane").hidden = true;
  $("#custompane").replaceChildren();
}

/** @returns {SlashItem[]} */
const customSlashItems = () => [...commands.values()].map((c) => ({ name: c.name, desc: c.desc, source: running?.ui.name }));
/** Runs `/name args` when the interface has that command. @param {string} text */
function runCustomCommand(text) {
  const m = /^\/([a-z0-9_-]+)(?:\s+([\s\S]*))?$/.exec(text.trim()), cmd = m && commands.get(m[1]);
  if (!cmd) return false;
  cmd.run((m[2] || "").trim());
  return true;
}

/** @param {string} path @param {string} done */
async function changeCustom(path, done) {
  try {
    await api("POST", `/api/custom-ui/${path}`);
    await loadPrefs();
    toast(done);
  } catch (e) { toast(errText(e)); }
}
/** @param {CustomUi} ui */
async function removeCustom(ui) {
  if (S.prefs.customui === ui.id && !await saveSetting({ customui: "" })) return;
  try {
    await api("DELETE", `/api/custom-ui/${ui.id}`);
    await loadPrefs();
  } catch (e) { toast(errText(e)); }
}
/** @param {string} id */
function askForCustom(id) {
  $("#settings").close();
  void openAsk({ k: "ui", id });
}
/** @param {CustomUi} ui @param {HTMLElement} btn */
function customMenu(ui, btn) {
  const r = btn.getBoundingClientRect();
  popMenu(r.left, r.bottom + 4, (item) => [
    item("Change with an agent", () => askForCustom(ui.id)),
    ui.undo ? item("Undo last change", () => { void changeCustom(`${ui.id}/undo`, "Went back one version"); }) : null,
    item("Duplicate", () => { void changeCustom(`${ui.id}/copy`, "Copied"); }),
    item("Delete", (b) => {
      if (b && !confirmTwice(b)) return false;
      void removeCustom(ui);
      return true;
    }),
  ].filter(Boolean), btn);
}
/** Picks what this device shows, over what the address asked for. */
function retryCustom() {
  writeKey(BAD_KEY, "");
  if (pageChoice === null) return;
  pageChoice = null;
  const url = new URL(location.href);
  url.searchParams.delete("ui");
  history.replaceState(history.state, "", url);
}
/** @param {CustomUi} ui */
const isOff = (ui) => readKey(BAD_KEY) === keyOf(ui);
/** @param {CustomUi | null} ui */
function customRow(ui) {
  const radio = h("input", { type: "radio", name: "customui", value: ui?.id || "" });
  radio.addEventListener("change", retryCustom);
  const off = ui !== null && isOff(ui);
  let note = ui ? ui.description : "Deck as it comes";
  if (off) note = "off on this device because it broke the page; tap to retry";
  const row = h("label", { class: "customrow" }, radio,
    h("span", {}, ui ? ui.name : "Default", note ? h("small", { class: "sethint" }, note) : ""));
  if (off) radio.addEventListener("click", () => { retryCustom(); void syncCustomUi().then(renderCustoms); });
  if (!ui) return h("div", { class: "customline" }, row);
  const more = h("button", { type: "button", class: "ghost small", "aria-label": `${ui.name}: more`, title: "Change, undo, duplicate or delete" }, "⋯");
  more.onclick = () => customMenu(ui, more);
  return h("div", { class: "customline" }, row, more);
}
function renderCustoms() {
  const list = customUis(), box = $("#setcustoms");
  const key = JSON.stringify([list, list.map(isOff)]);
  if (key !== shownKey || !box.childElementCount) box.replaceChildren(customRow(null), ...list.map(customRow));
  shownKey = key;
  const using = list.some((x) => x.id === S.prefs.customui) ? S.prefs.customui : "";
  for (const el of box.querySelectorAll("input")) el.checked = el.value === using;
}
$("#customadd").onclick = () => askForCustom("");

export {
  customSlashItems, enterCustomPane, hasCustomTab, leaveCustomPane, loader, renderCustoms, runCustomCommand, startCustomUi, syncCustomUi,
};
