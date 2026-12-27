// @ts-check
// Pages of plugins that come with Deck: loads each one's page.js and style.css while it is on (plugins/README.md).
import { $, api, errText, h, onEvent, render, S, since, toast } from "./01-core.js";
import { setPane } from "./02-prefs.js";
import { openSession } from "./06-terminal.js";
import { chatMarkdown } from "./08-markdown.js";

/** @typedef {{ id: string; name: string; count: number; page: PluginPage | null; error: string; undo: (() => void)[]; ready: Promise<void> }} Loaded */

/** Loads a script; tests replace it. */
const loader = { load: (/** @type {string} */ url) => /** @type {Promise<unknown>} */ (import(url)) };
/** @type {Map<string, Loaded>} */
const loaded = new Map();
let shownId = "", lastRev = "";

/** @param {string} id */
const isOpen = (id) => S.view === "term" && S.pane.k === "plugin" && S.pane.id === id;
/** @param {Loaded} it @returns {DeckPage} */
function pageApi(it) {
  return {
    h, api, toast, errText, since, markdown: /** @type {(text: string) => string} */ (chatMarkdown),
    get sessions() { return S.sessions; },
    visible: () => isOpen(it.id),
    open: openSession,
    setCount: (n) => {
      if (it.count === n) return;
      it.count = n;
      document.querySelector("#plugindropbtn .tabcount")?.replaceWith(countBadge(allCounts()));
      render();
    },
  };
}

/** @param {Loaded} it */
function addStyle(it) {
  const link = h("link", { rel: "stylesheet", href: `/static/plugins/${it.id}/style.css` });
  const own = document.querySelector('link[rel="stylesheet"][href^="/static/style.css"]');
  if (own) own.after(link); else document.head.append(link);
  it.undo.push(() => link.remove());
}
/** @param {Loaded} it */
async function begin(it) {
  try {
    const mod = /** @type {{ default: (deck: DeckPage) => PluginPage }} */ (await loader.load(`/static/plugins/${it.id}/page.js`));
    if (loaded.get(it.id) !== it) return;
    addStyle(it);
    const page = mod.default(pageApi(it));
    it.page = page;
    it.undo.push(() => page.stop());
    page.update(true);
    render();
  } catch (e) {
    console.error(`plugin ${it.id}`, e);
    it.error = errText(e);
  }
}
/** @param {Loaded} it */
function end(it) {
  loaded.delete(it.id);
  if (S.pane.k === "plugin" && S.pane.id === it.id) setPane({ k: "none" });
  for (const fn of it.undo) fn();
}

/** Loads the pages of the plugins that are on, and drops the rest. @param {{ id: string; displayName: string }[]} on */
function syncPages(on) {
  for (const it of [...loaded.values()]) if (it.error || !on.some((p) => p.id === it.id)) end(it);
  for (const p of on.filter((x) => !loaded.has(x.id))) {
    /** @type {Loaded} */
    const it = { id: p.id, name: p.displayName, count: 0, page: null, error: "", undo: [], ready: Promise.resolve() };
    loaded.set(p.id, it);
    it.ready = begin(it);
  }
}

/** @param {string} id */
async function enterPage(id) {
  shownId = id;
  const pane = $("#pagepane"), it = loaded.get(id);
  pane.replaceChildren();
  pane.hidden = false;
  await it?.ready;
  if (shownId !== id) return;
  if (!it?.page) { pane.replaceChildren(h("p", { class: "hint" }, `Could not open ${it?.name ?? id}. ${it?.error ?? ""}`)); return; }
  pane.replaceChildren(it.page.el);
  it.page.shown();
}
function leavePage() {
  shownId = "";
  $("#pagepane").hidden = true;
}

/** @param {number} n */
const countText = (n) => (n > 99 ? "99+" : String(n));
/** @param {number} n */
const countBadge = (n) => h("span", { class: "tabcount", ...(n ? {} : { hidden: "" }) }, countText(n));
/** @param {string} id */
const pageCount = (id) => loaded.get(id)?.count ?? 0;
/** What is new on all pages, for the Plugins button. */
const allCounts = () => [...loaded.values()].reduce((n, it) => n + it.count, 0);
/** Pages ready to open, for the phone's buttons. */
const readyPages = () => [...loaded.values()].flatMap(({ id, name, count, page }) => (page ? [{ id, name, count, icon: page.icon }] : []));

onEvent("sessions", ({ rev }) => {
  const changed = rev !== lastRev;
  lastRev = rev;
  for (const it of loaded.values()) it.page?.update(changed);
});

export { allCounts, countBadge, enterPage, leavePage, loader, pageCount, readyPages, syncPages };
