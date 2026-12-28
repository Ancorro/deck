// @ts-check
import {
  $, api, confirmTwice, errText, h, HOME_HOST, hostBase, isRecord, readJson, readKey, S, toast, tryGet, wide, writeJson, writeKey,
} from "./01-core.js";
import { restorePane, setPane, show } from "./02-prefs.js";
import { chatMarkdown } from "./08-markdown.js";
import { attachQuote } from "./09-composer.js";
import { DOCX, addDoc, downloadItem, fullItem, loadShelf, shelfLive, shelfOpen } from "./10-shelf.js";

/** @typedef {{ id: string; url: string; title: string; slot: HTMLElement | null; frame: HTMLIFrameElement | null; loaded: boolean; req: number }} WebTab */
/** @typedef {{ url?: string; frameable?: boolean }} Probe */

const WEB_TABS_KEY = "deck-web-tabs";
const WEB_ACTIVE_KEY = "deck-web-active";
const WEB_WIDE_KEY = "deck-web-wide";
const GOOGLE_EMBED_URL = "https://www.google.com/webhp?igu=1";

/** @type {HTMLIFrameElement | null} */
let webFrame = null;
const isWebOn = () => S.pane.k === "web";
/** @type {WebTab[]} */
const webTabs = [];
let webActiveId = "", webTabSeq = 0;
let webWide = readKey(WEB_WIDE_KEY) === "1";

const PRIVATE_SUFFIXES = [".localhost", ".local", ".internal", ".ts.net"];
const PRIVATE_IPV4 = [[10, 0, 255], [127, 0, 255], [192, 168, 168], [172, 16, 31], [100, 64, 127], [169, 254, 254]];
/** @param {string} host */
function isPrivateIp(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/.exec(host);
  return !!m && PRIVATE_IPV4.some(([a, lo, hi]) => +m[1] === a && +m[2] >= lo && +m[2] <= hi);
}
/** @param {string} raw */
function isLocalWebUrl(raw) {
  if (!URL.canParse(raw)) return false;
  const u = new URL(raw);
  if (u.origin === location.origin) return true;
  const host = u.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  return !host || host === "localhost" || host === "127.0.0.1" || host === "::1" || PRIVATE_SUFFIXES.some((s) => host.endsWith(s)) || isPrivateIp(host);
}
/** @param {string} host */
const isGoogleHost = (host) => host === "google.com" || host === "www.google.com";
/** @param {string} raw */
const isEmbeddableGoogleUrl = (raw) => {
  if (!URL.canParse(raw)) return false;
  const u = new URL(raw);
  return isGoogleHost(u.hostname.toLowerCase()) && (u.pathname === "/webhp" || u.pathname === "/search") && u.searchParams.get("igu") === "1";
};
const ADDRESS = [
  /^localhost(?::\d+)?(\/|$)/i, /^(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(\/|$)/, /^\[[0-9a-f:]+\](?::\d+)?(\/|$)/i,
  /^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d+)?(\/|$)/i,
];
/** @param {string} raw */
const looksLikeAddress = (raw) => !/\s/.test(raw) && ADDRESS.some((re) => re.test(raw));
/** @param {string} s */
function addressOf(s) {
  if (/^https?:\/\//i.test(s)) return s;
  if (looksLikeAddress(s)) {
    const localScheme = /^(?:localhost|127\.|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|\[::1\])/i.test(s);
    return `${localScheme ? "http" : "https"}://${s}`;
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(s)) return "";
  return `https://www.google.com/search?igu=1&q=${encodeURIComponent(s)}`;
}
/** @param {URL} u */
function embedGoogle(u) {
  if (u.pathname === "/" || u.pathname === "/webhp") u.pathname = "/webhp";
  else if (u.pathname !== "/search") return;
  u.hostname = "www.google.com";
  u.searchParams.set("igu", "1");
}
/** @param {string} raw */
function normalizeWebUrl(raw) {
  const s = String(raw || "").trim();
  const url = s && addressOf(s);
  if (!url || !URL.canParse(url)) return "";
  const u = new URL(url);
  if (u.protocol !== "http:" && u.protocol !== "https:") return "";
  if (isGoogleHost(u.hostname.toLowerCase())) embedGoogle(u);
  return u.href;
}
/** @param {string} url */
function webTabLabel(url) {
  if (!URL.canParse(url)) return url || "New tab";
  const u = new URL(url);
  if (isGoogleHost(u.hostname.toLowerCase())) {
    const q = (u.searchParams.get("q") || "").trim();
    return q ? `Google: ${q.slice(0, 26)}` : "Google";
  }
  const host = u.hostname.replace(/^www\./i, "");
  const seg = u.pathname && u.pathname !== "/" ? u.pathname.replace(/\/+$/, "").slice(0, 22) : "";
  return `${host}${u.port ? `:${u.port}` : ""}${seg}` || url;
}
function saveWebTabs() {
  writeJson(WEB_TABS_KEY, webTabs.slice(0, 20).map((t) => ({ id: t.id, url: t.url })));
  writeKey(WEB_ACTIVE_KEY, webActiveId || "");
  writeKey(WEB_WIDE_KEY, webWide ? "1" : "");
}
/** @param {string} url @param {string} [id] @returns {WebTab} */
function newWebTab(url, id = `w${++webTabSeq}`) {
  const tab = { id, url, title: webTabLabel(url), slot: null, frame: null, loaded: false, req: 0 };
  webTabs.push(tab);
  return tab;
}
for (const item of readJson(WEB_TABS_KEY, /** @type {{ id?: string; url?: string }[]} */ ([])).slice(0, 20)) {
  const norm = normalizeWebUrl(item.url || "");
  if (!norm) continue;
  const id = item.id || `w${++webTabSeq}`;
  webTabSeq = Math.max(webTabSeq, parseInt(id.replace(/^w/, ""), 10) || 0);
  newWebTab(norm, id);
}
{
  const savedActive = readKey(WEB_ACTIVE_KEY);
  webActiveId = webTabs.some((t) => t.id === savedActive) ? savedActive : webTabs[0]?.id || "";
}

function activeWebTab() {
  return webTabs.find((t) => t.id === webActiveId) || webTabs[0] || null;
}
function syncWebWide() {
  $("#app").classList.toggle("webwide", Boolean(isWebOn() && webWide));
  $("#webwide").setAttribute("aria-pressed", String(webWide));
  $("#webwide").title = webWide ? "Show chat beside viewer" : "Expand viewer (hide chat)";
}
/** @param {string} url */
function showAddress(url) {
  $("#webaddr").value = url;
  $("#webout").href = url;
}

/** @param {MouseEvent} e @param {string} id */
function closeOnMiddle(e, id) {
  if (e.button !== 1) return;
  e.preventDefault();
  closeWebTab(id);
}
function renderWebTabs() {
  $("#webtabs").replaceChildren(...webTabs.map((t) => {
    const on = t.id === webActiveId;
    return h("div", { class: `doctab webtab${on ? " on" : ""}`, role: "tab", "aria-selected": String(on), title: t.url,
      onauxclick: (/** @type {MouseEvent} */ e) => closeOnMiddle(e, t.id) },
      h("button", { type: "button", class: "doctabname", onclick: () => activateWebTab(t.id) }, t.title || webTabLabel(t.url)),
      h("button", { type: "button", class: "doctabx", "aria-label": "Close tab", onclick: (/** @type {MouseEvent} */ e) => { e.stopPropagation(); closeWebTab(t.id); } }, "×"));
  }));
}
function showWebEmpty() {
  showAddress("");
  webFrame = null;
  $("#webout").removeAttribute("href");
  $("#webbody").replaceChildren(
    h("div", { class: "hint" },
      h("p", {}, "Click a link in the chat, search above, or open Google."),
      h("button", { type: "button", class: "ghost small", onclick: () => void openWeb(GOOGLE_EMBED_URL, { newTab: true, fresh: true }) }, "Open Google")));
}
function syncWebSlots() {
  if (!webTabs.length) { showWebEmpty(); return; }
  for (const el of [...$("#webbody").children]) if (!el.classList.contains("webtabbody")) el.remove();
  for (const t of webTabs) if (t.slot) t.slot.hidden = t.id !== webActiveId;
}
/** @param {string} url */
function directWebFrame(url) {
  return h("iframe", { src: url, title: url, referrerpolicy: "no-referrer",
    sandbox: "allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals",
    allow: "clipboard-write; fullscreen" });
}
/** @param {string} url */
function proxiedWebFrame(url) {
  const frame = h("iframe", {
    src: `/api/web/proxy?url=${encodeURIComponent(url)}`,
    title: url,
    referrerpolicy: "no-referrer",
    sandbox: "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox",
  });
  const notice = h("div", { class: "webnotice" },
    h("span", {}, "Proxied view (site blocks framing)"),
    h("span", { class: "webnotice-acts" },
      h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, "Open tab ↗"),
      h("button", { type: "button", class: "webnotice-x", "aria-label": "Dismiss notice", onclick: () => notice.remove() }, "×")));
  return { frame, shown: [notice, frame] };
}
/** @param {WebTab} tab @param {HTMLIFrameElement | null} frame @param {Node[]} shown */
function mountFrame(tab, frame, shown) {
  tab.frame = frame;
  if (tab.id === webActiveId) webFrame = frame;
  tab.slot?.replaceChildren(...shown);
}
/** @param {WebTab} tab @param {string} url */
function setTabUrl(tab, url) {
  tab.url = url;
  tab.title = webTabLabel(url);
  if (tab.id === webActiveId) showAddress(url);
  renderWebTabs();
  saveWebTabs();
}
/** @param {WebTab} tab @param {string} url */
async function loadWebTab(tab, url) {
  tab.loaded = true;
  setTabUrl(tab, url);
  if (!tab.slot) $("#webbody").append(tab.slot = h("div", { class: "webtabbody" }));
  syncWebSlots();
  const seq = ++tab.req;
  if (isLocalWebUrl(url) || isEmbeddableGoogleUrl(url)) {
    const frame = directWebFrame(url);
    mountFrame(tab, frame, [frame]);
    return;
  }
  await probeAndMount(tab, url, seq);
}
/** @param {WebTab} tab @param {string} url @param {number} seq */
async function probeAndMount(tab, url, seq) {
  mountFrame(tab, null, [h("p", { class: "hint" }, "Loading…")]);
  /** @type {Probe} */
  const probe = await tryGet(`/api/web/probe?url=${encodeURIComponent(url)}`, { frameable: false });
  if (seq !== tab.req || !webTabs.includes(tab)) return;
  const finalUrl = probe.url || url;
  setTabUrl(tab, finalUrl);
  if (probe.frameable) {
    const frame = directWebFrame(finalUrl);
    mountFrame(tab, frame, [frame]);
  } else {
    const { frame, shown } = proxiedWebFrame(finalUrl);
    mountFrame(tab, frame, shown);
  }
}
/** @param {string} id @param {{ reload?: boolean }} [opts] */
function activateWebTab(id, { reload = false } = {}) {
  const tab = webTabs.find((t) => t.id === id);
  if (!tab) return;
  webActiveId = tab.id;
  webFrame = tab.frame;
  showAddress(tab.url);
  renderWebTabs();
  saveWebTabs();
  if (!tab.loaded || reload || !tab.slot) void loadWebTab(tab, tab.url);
  else syncWebSlots();
}
/** @param {string} id */
function closeWebTab(id) {
  const idx = webTabs.findIndex((t) => t.id === id);
  if (idx < 0) return;
  const [gone] = webTabs.splice(idx, 1);
  gone.slot?.remove();
  const next = webActiveId === id ? webTabs[idx] || webTabs[idx - 1] : null;
  if (next) { activateWebTab(next.id); return; }
  if (webActiveId === id) {
    webActiveId = "";
    showWebEmpty();
  }
  renderWebTabs();
  saveWebTabs();
}
function enterWeb() {
  $("#webpane").hidden = false;
  $("#app").classList.toggle("plugging", !wide.matches);
  syncWebWide();
  const cur = activeWebTab() || newWebTab(GOOGLE_EMBED_URL);
  webActiveId = cur.id;
  showAddress(cur.url);
  renderWebTabs();
  if (!cur.loaded) void loadWebTab(cur, cur.url);
  else syncWebSlots();
  saveWebTabs();
}
function leaveWeb() {
  $("#webpane").hidden = true;
  $("#app").classList.remove("webwide", "plugging");
  saveWebTabs();
}
function showBadAddress() {
  const cur = activeWebTab();
  webFrame = null;
  const msg = h("p", { class: "hint" }, "Invalid address.");
  if (cur?.slot) cur.slot.replaceChildren(msg);
  else $("#webbody").replaceChildren(msg);
}
/** @param {string} url @param {{ newTab: boolean; fresh: boolean; tabId: string }} opts */
function tabFor(url, { newTab, fresh, tabId }) {
  const named = tabId ? webTabs.find((t) => t.id === tabId) : null;
  if (named) return named;
  const showing = newTab && !fresh ? webTabs.find((t) => t.url === url) : null;
  if (showing) return showing;
  return (newTab ? null : activeWebTab()) || newWebTab(url);
}
/** @param {WebTab} tab @param {string} url */
const showsAlready = (tab, url) => tab.loaded && tab.url === url && !!tab.slot;
/** @param {boolean} showTerm */
function showWebPane(showTerm) {
  const wasOn = isWebOn();
  setPane({ k: "web" });
  if (showTerm && (!wasOn || S.view !== "term")) show("term");
}
/** @param {string} s */
function safeDecode(s) {
  try { return decodeURIComponent(s); } catch { return ""; }
}
/** @param {URL} u */
function parseLoopbackMirror(u) {
  if (u.protocol !== "http:" || u.hostname !== "127.0.0.1" || !u.port) return null;
  if (!/^\/mirror(\/|$)/.test(u.pathname)) return null;
  const peer = S.peerMirrors.get(u.port);
  if (!peer) return null;
  return {
    peer,
    mirrorPath: u.pathname,
    search: u.search,
    hash: u.hash,
    path: `/peer/${encodeURIComponent(peer.name)}${u.pathname}${u.search}${u.hash}`,
    isPeerRoute: false,
  };
}
/** @param {URL} u */
function parsePeerPathMirror(u) {
  if (u.origin !== location.origin) return null;
  const m = /^\/peer\/([^/]+)(\/mirror\/\d{1,5}(?:\/.*)?)$/.exec(u.pathname);
  if (!m) return null;
  const name = safeDecode(m[1]);
  const peer = name ? [...S.peerMirrors.values()].find((p) => p.name === name) : undefined;
  if (!peer) return null;
  return {
    peer,
    mirrorPath: m[2],
    search: u.search,
    hash: u.hash,
    path: `${u.pathname}${u.search}${u.hash}`,
    isPeerRoute: true,
  };
}
/** @param {string} raw */
function parsePeerMirror(raw) {
  if (!URL.canParse(raw)) return null;
  const u = new URL(raw);
  return parseLoopbackMirror(u) || parsePeerPathMirror(u);
}
/** @param {string} raw */
function syncPeerMirrorUrl(raw) {
  const hit = parsePeerMirror(raw);
  return hit ? `${location.origin}${hit.path}` : raw;
}
/** @param {unknown} opened @param {unknown} rawTicket @param {string} hash */
function formatPeerTicketUrl(opened, rawTicket, hash) {
  const port = isRecord(opened) && typeof opened.port === "number" ? opened.port : 0;
  const ticket = isRecord(rawTicket) ? rawTicket : null;
  if (!port || !ticket || typeof ticket.mirrorPort !== "number" || typeof ticket.enterPath !== "string") return "";
  return `http://s${ticket.mirrorPort}.localhost:${port}${ticket.enterPath}${hash}`;
}
/** @param {string} raw */
async function resolvePeerMirrorUrl(raw) {
  const hit = parsePeerMirror(raw);
  if (!hit) return raw;
  const fallback = `${location.origin}${hit.path}`;
  const Tunnel = window.Capacitor?.Plugins.Tunnel;
  if (!Tunnel || !hit.peer.key || !/^\/mirror\/\d{1,5}(\/|$)/.test(hit.mirrorPath)) return fallback;
  try {
    const sep = hit.search ? "&" : "?";
    const ticketPath = `/peer/${encodeURIComponent(hit.peer.name)}${hit.mirrorPath}${hit.search}${sep}_deck_format=json`;
    const [opened, rawTicket] = await Promise.all([Tunnel.open({ key: hit.peer.key }), api("GET", ticketPath)]);
    return formatPeerTicketUrl(opened, rawTicket, hit.hash) || fallback;
  } catch { return fallback; }
}
/** @param {string} raw @param {{ showTerm?: boolean; newTab?: boolean; fresh?: boolean; tabId?: string }} [opts] */
async function openWeb(raw, { showTerm = true, newTab = false, fresh = false, tabId = "" } = {}) {
  const url = normalizeWebUrl(await resolvePeerMirrorUrl(raw));
  if (!url) { showBadAddress(); return; }
  const tab = tabFor(url, { newTab, fresh, tabId });
  webActiveId = tab.id;
  showAddress(url);
  const reuse = newTab && !fresh && showsAlready(tab, url);
  showWebPane(showTerm);
  if (reuse) activateWebTab(tab.id);
  else await loadWebTab(tab, url);
}
window.addEventListener("message", (e) => {
  if (!webFrame || e.source !== webFrame.contentWindow) return;
  const data = /** @type {unknown} */ (e.data);
  if (!isRecord(data) || data.type !== "deck-web-nav" || typeof data.url !== "string" || !URL.canParse(data.url)) return;
  const u = new URL(data.url);
  if (u.protocol === "http:" || u.protocol === "https:") void openWeb(u.href);
});
$("#webform").onsubmit = (e) => { e.preventDefault(); if ($("#webaddr").value.trim()) void openWeb($("#webaddr").value.trim()); };
$("#webnew").addEventListener("click", () => void openWeb(GOOGLE_EMBED_URL, { newTab: true, fresh: true }));
$("#webgoogle").addEventListener("click", (e) => void openWeb(GOOGLE_EMBED_URL, { newTab: e.ctrlKey || e.metaKey, fresh: e.ctrlKey || e.metaKey }));
$("#webwide").addEventListener("click", () => {
  webWide = !webWide;
  syncWebWide();
  saveWebTabs();
  S.fit?.fit();
});
$("#docreload").onclick = () => { if (reviewDoc) void openDoc(reviewDoc, true); };
$("#webreload").onclick = () => { const cur = activeWebTab(); if (cur) void loadWebTab(cur, cur.url); };
/** @param {MouseEvent} e */
const plainClick = (e) => !e.ctrlKey && !e.metaKey && !e.shiftKey && e.button === 0;
/** @param {MouseEvent} e */
function webLinkOf(e) {
  if (!isWebOn() || !plainClick(e) || !(e.target instanceof Element)) return null;
  const a = e.target.closest("a[href]");
  if (!(a instanceof HTMLAnchorElement) || a.closest("#webpane, dialog") || a.hasAttribute("data-tab") || !/^https?:/i.test(a.href)) return null;
  return URL.canParse(a.href) && new URL(a.href).origin !== location.origin ? a.href : null;
}
/** @param {string} url */
function openResolved(url) {
  if (isWebOn()) void openWeb(url, { newTab: true });
  else window.open(url, "_blank", "noopener");
}
/** @param {MouseEvent} e */
function peerMirrorAnchor(e) {
  if (!plainClick(e) || !(e.target instanceof Element)) return null;
  const a = e.target.closest("a[href]");
  if (!(a instanceof HTMLAnchorElement) || a.closest("#webpane, dialog") || a.hasAttribute("data-tab")) return null;
  return a;
}
/** @param {MouseEvent} e */
function handlePeerMirrorClick(e) {
  const a = peerMirrorAnchor(e);
  const hit = a ? parsePeerMirror(a.href) : null;
  const hasTunnel = !!window.Capacitor?.Plugins.Tunnel;
  if (!a || !hit || (hit.isPeerRoute && !hasTunnel)) return false;
  e.preventDefault(); e.stopPropagation();
  if (hasTunnel) void resolvePeerMirrorUrl(a.href).then(openResolved);
  else openResolved(syncPeerMirrorUrl(a.href));
  return true;
}
document.addEventListener("click", (e) => {
  if (handlePeerMirrorClick(e)) return;
  const href = webLinkOf(e);
  if (!href) return;
  e.preventDefault(); e.stopPropagation();
  void openWeb(href, { newTab: true });
}, true);
/** @param {string} url */
const openLink = (url) => {
  if (parsePeerMirror(url) && window.Capacitor?.Plugins.Tunnel) {
    return resolvePeerMirrorUrl(url).then(openResolved);
  }
  openResolved(syncPeerMirrorUrl(url));
  return undefined;
};

/** @typedef {ShelfItem & { text?: string }} Doc */
let reviewDoc = "", docBodyDoc = "", docRender = 0;
/** @type {string[]} */
let docTabs = [];
/** @type {Doc | null} */
let reviewCur = null;
let docEditing = false;
let leaveDocOk = 0;
{
  const saved = readJson("deck-review-tabs", /** @type {string[] | { tabs?: string[]; doc?: string }} */ ([]));
  if (Array.isArray(saved)) docTabs = saved;
  else { docTabs = saved.tabs || []; reviewDoc = saved.doc || ""; }
}
function canLeaveDoc() {
  if (S.pane.k !== "review" || !docEditing || !S.docDirty || Date.now() <= leaveDocOk) return true;
  leaveDocOk = Date.now() + 3000;
  toast("This document has unsaved edits: click again to leave it");
  return false;
}
/** @param {Doc | undefined} it */
const docTitle = (it) => it?.title || it?.file?.name || (it?.text || "").split("\n")[0].slice(0, 60) || "untitled";
const saveReview = () => writeJson("deck-review-tabs", { tabs: docTabs, doc: reviewDoc });
/** @type {ReturnType<typeof setInterval> | number} */
let linkWatch = 0;
function clearDocWatch() { clearInterval(linkWatch); linkWatch = 0; }
/** @param {boolean} [withShelf] */
function enterReview(withShelf = true) {
  const showDoc = wide.matches;
  $("#docpane").hidden = !showDoc;
  $("#shelf").hidden = !withShelf;
  $("#app").classList.toggle("plugging", withShelf && !wide.matches);
  if (withShelf) {
    writeKey("deck-review-part", "deck");
    $("#shelf").classList.toggle("shut", wide.matches ? !shelfOpen : false);
    void loadShelf();
  }
  saveReview();
  if (!showDoc) return;
  void docTabsRender().then(() => { if (reviewDoc && !reviewCur) void openDoc(reviewDoc); });
  if (reviewCur) watchLinked(reviewCur);
}
/** @param {boolean} folded */
function foldSkill(folded) {
  const btn = $("#skillfold");
  $("#docpane").classList.toggle("skillfolded", folded);
  btn.setAttribute("aria-expanded", String(!folded));
  btn.title = folded ? "Expand skill" : "Collapse skill";
  btn.setAttribute("aria-label", btn.title);
  btn.textContent = folded ? "‹" : "›";
}
$("#skillfold").onclick = () => foldSkill(!$("#docpane").classList.contains("skillfolded"));
function leaveReview() {
  foldSkill(false);
  docEditing = false;
  S.docDirty = false;
  $("#docpane").hidden = true;
  $("#shelf").hidden = true;
  $("#app").classList.remove("plugging");
  clearDocWatch();
  saveReview();
}
/** @param {boolean} on @param {boolean} [withShelf] */
function setReview(on, withShelf = true) {
  if (on) setPane({ k: "review", shelf: withShelf });
  else if (S.pane.k === "review") setPane({ k: "none" });
}
/** @param {string} path */
function openSkillReview(path) {
  setPane({ k: "review", shelf: false });
  show("term");
  return openDoc(`skill:${path}`, true);
}

/** @type {Map<string, Doc>} */
const skillDocs = new Map();
/** @param {string} id */
const isSkillId = (id) => id.startsWith("skill:");
/** @param {string} id @param {boolean} [fresh] */
async function skillDoc(id, fresh = false) {
  const had = skillDocs.get(id);
  if (!fresh && had) return had;
  const path = id.slice(6);
  const label = path.startsWith("@notes/") ? path.slice(7) : path;
  /** @type {{ text: string }} */
  const { text } = await api("GET", `/api/skills/file?path=${encodeURIComponent(path)}`);
  /** @type {Doc} */
  const it = Object.assign(had || { id, kind: /** @type {const} */ ("doc") }, { skill: path, title: label, text,
    file: { name: label, type: /\.(md|markdown)$/i.test(label) ? "text/markdown" : "text/plain", host: HOME_HOST, path: "" } });
  skillDocs.set(id, it);
  return it;
}
/** @param {Doc} it */
const docFileUrl = (it) => `${hostBase(it.file?.host)}/api/shelf/${it.id}/file`;

function resetDocBar() {
  foldSkill(false);
  $("#skillfold").hidden = true;
  docRender++;
  reviewCur = null;
  docBodyDoc = "";
  clearDocWatch();
  for (const id of /** @type {const} */ (["#docdl", "#docreload", "#docsrc", "#docedit", "#docsave"])) $(id).hidden = true;
  docEditing = false;
  S.docDirty = false;
  $("#docbody").replaceChildren(h("p", { class: "hint" }, "Drag something from the shelf here, or drop a PDF or text file."));
}
/** @param {string} id @param {Doc | undefined} it */
function docTab(id, it) {
  const name = h("button", { type: "button", class: "doctabname" }, docTitle(it));
  name.onclick = () => {
    if (id !== reviewDoc && docEditing && S.docDirty) {
      if (!confirmTwice(name, "Discard?")) return;
      S.docDirty = false;
    }
    void openDoc(id);
  };
  const x = h("button", { type: "button", class: "doctabx", "aria-label": "Close" }, "×");
  x.onclick = () => closeDoc(id, x);
  return h("div", { class: `doctab${id === reviewDoc ? " on" : ""}`, title: docTitle(it) }, name, x);
}
/** @param {boolean} fresh @returns {Promise<Doc[] | null>} */
async function docItems(fresh) {
  /** @type {ShelfItem[] | null} */
  const fetched = fresh || !shelfLive.length ? await tryGet("/api/shelf", null) : [...shelfLive];
  if (!fetched) return null;
  /** @type {Doc[]} */
  const items = fetched.filter((x) => !x.deleted && x.kind !== "folder");
  for (const id of docTabs.filter(isSkillId)) {
    const sd = await skillDoc(id).catch(() => null);
    if (sd) items.push(sd);
  }
  return items;
}
/** @param {Doc[]} items */
function renderCodeOtherDocs(items) {
  const box = $("#codeother");
  box.replaceChildren(...docTabs.map((id) => {
    const label = docTitle(items.find((x) => x.id === id));
    const name = h("button", { type: "button", class: "doctabname" }, label);
    name.onclick = () => {
      setPane({ k: "review", shelf: true });
      void openDoc(id);
    };
    const x = h("button", { type: "button", class: "doctabx", "aria-label": "Close" }, "×");
    x.onclick = () => closeDoc(id, x);
    return h("div", { class: "doctab", title: label }, name, x);
  }));
}
async function syncCodeOtherDocs() {
  if (!docTabs.length) { $("#codeother").replaceChildren(); return; }
  if ($("#codeother").childElementCount) return;
  const items = await docItems(false);
  if (items) renderCodeOtherDocs(items);
}
/** @param {boolean} [fresh] */
async function docTabsRender(fresh = true) {
  const items = await docItems(fresh);
  if (!items) return null;
  docTabs = docTabs.filter((id) => items.some((x) => x.id === id));
  if (!docTabs.includes(reviewDoc)) reviewDoc = docTabs.at(-1) || "";
  saveReview();
  $("#doctabs").replaceChildren(...docTabs.map((id) => docTab(id, items.find((x) => x.id === id))));
  renderCodeOtherDocs(items);
  if (!reviewDoc) resetDocBar();
  return items;
}
/** @param {string} id @param {HTMLElement} btn */
function closeDoc(id, btn) {
  if (reviewDoc === id && docEditing && S.docDirty && !confirmTwice(btn, "Discard?")) return;
  docTabs = docTabs.filter((x) => x !== id);
  if (reviewDoc === id) {
    docEditing = false;
    S.docDirty = false;
    reviewDoc = docTabs.at(-1) || "";
    if (reviewDoc) { void openDoc(reviewDoc); return; }
    if (S.pane.k === "review" && !S.pane.shelf) {
      saveReview();
      restorePane();
      return;
    }
  }
  void docTabsRender();
}

$("#docpane").addEventListener("dragover", (e) => {
  if (!e.dataTransfer?.types.includes("Files")) return;
  e.preventDefault();
  $("#docpane").classList.add("dropchat");
});
$("#docpane").addEventListener("dragleave", () => $("#docpane").classList.remove("dropchat"));
$("#docpane").addEventListener("drop", (e) => {
  e.preventDefault();
  $("#docpane").classList.remove("dropchat");
  void dropDocs([...e.dataTransfer?.files || []]);
});
/** @param {File[]} files */
async function dropDocs(files) {
  for (const f of files) {
    try {
      toast(`Reading ${f.name}…`);
      const it = await addDoc(f);
      await openDoc(it.id);
    }
    catch (err) { toast(errText(err) || `${f.name}: couldn't read it`); }
  }
  if (shelfOpen) void loadShelf();
}

let docSource = readKey("deck-doc-source") === "1";
const docSrcLabel = () => {
  $("#docsrc").textContent = docSource ? "Rendered" : "Source";
  $("#docsrc").title = docSource ? "Show this Markdown formatted" : "Show this Markdown's source text";
};
/** @param {string} t */
const frontMatterAsCode = (t) => t.replace(/^---\r?\n([\s\S]*?)\r?\n---(\r?\n|$)/, "```yaml\n$1\n```\n");
/** @param {Doc | undefined} it */
const isBinary = (it) => it?.file?.type === "application/pdf" || it?.file?.type === DOCX;

/** @param {string} id @param {Doc | undefined} found @param {boolean} fresh @returns {Promise<Doc | undefined>} */
async function wholeDoc(id, found, fresh) {
  if (!found || isBinary(found)) return found;
  if (found.skill || !(found.file?.linked || fresh)) return fullItem(found);
  return tryGet(`${hostBase(found.file?.host)}/api/shelf/${id}`, found);
}

/** @param {string} id @param {boolean} fresh */
const keepsEdits = (id, fresh) => docEditing && S.docDirty && (fresh || id !== reviewDoc) && !confirmTwice($("#docreload"), "Discard?");
/** @param {string} id @param {boolean} fresh @param {number} mine */
async function fetchDoc(id, fresh, mine) {
  if (isSkillId(id)) await skillDoc(id, true).catch((e) => toast(errText(e)));
  if (mine !== docRender) return null;
  const items = await docTabsRender(fresh);
  if (!items || mine !== docRender) return null;
  const it = await wholeDoc(id, items.find((d) => d.id === id), fresh);
  return it && mine === docRender ? it : null;
}
/** @param {string} id @param {boolean} [fresh] */
async function openDoc(id, fresh = false) {
  foldSkill(false);
  if (keepsEdits(id, fresh)) return;
  const mine = ++docRender;
  reviewDoc = id;
  if (id && !docTabs.includes(id)) docTabs.push(id);
  const it = await fetchDoc(id, fresh, mine);
  if (!it) return;
  const switching = docBodyDoc !== id;
  docBodyDoc = id;
  reviewCur = it;
  docEditing = false;
  S.docDirty = false;
  watchLinked(it);
  showDoc(it, switching);
}

/** @param {Doc | null | undefined} it */
const isTextDoc = (it) => it?.kind === "doc" && !it.skill && (!it.file || String(it.file.type || "").startsWith("text/"));
/** @param {Doc} it @param {string} text */
const saveDocText = (it, text) => api("PUT", `${hostBase(it.file?.host)}/api/shelf/${it.id}/text`, { text });
/** @param {Doc | null | undefined} it */
const isEditable = (it) => Boolean(it?.skill || isTextDoc(it));
let editNext = "";
/** @param {string} id */
function editDoc(id) {
  editNext = id;
  return openDoc(id);
}

const markdown = /** @type {(text: string) => string} */ (chatMarkdown);
/** @param {Doc} it */
const isMarkdown = (it) => it.kind !== "doc" || /\.(md|markdown)$/i.test(it.title || "") || it.file?.type === "text/markdown";
/** @param {Doc} it @param {boolean} switching */
function showText(it, switching) {
  const body = $("#docbody"), md = isMarkdown(it);
  docEditing = false;
  S.docDirty = false;
  $("#docsrc").hidden = !md;
  $("#docedit").hidden = !isEditable(it);
  $("#docedit").textContent = "Edit";
  $("#docsave").hidden = true;
  $("#docsave").disabled = true;
  body.replaceChildren(md && !docSource
    ? Object.assign(h("div", { class: "cprose" }), { innerHTML: markdown(frontMatterAsCode(it.text || "")) })
    : h("pre", { class: "doctext" }, it.text));
  if (switching) body.scrollTop = 0;
}
/** @param {Doc} it @param {HTMLTextAreaElement} ta */
async function saveDocFile(it, ta) {
  const saveBtn = $("#docsave");
  if (saveBtn.disabled) return;
  saveBtn.disabled = true;
  try {
    if (it.skill) {
      await api("PUT", "/api/skills/file", { path: it.skill, text: ta.value });
      skillDocs.set(it.id, it);
    } else {
      await saveDocText(it, ta.value);
    }
    it.text = ta.value;
    S.docDirty = false;
    toast("Saved");
  } catch (err) {
    saveBtn.disabled = false;
    toast(errText(err) || "Could not save");
  }
}
/** @param {Doc} it */
function enterEdit(it) {
  if (!isEditable(it)) return;
  clearDocWatch();
  docEditing = true;
  S.docDirty = false;
  $("#docsrc").hidden = true;
  $("#docedit").hidden = false;
  $("#docedit").textContent = "Preview";
  const ta = h("textarea", { class: "doceditor", spellcheck: "false", "aria-label": `Edit ${docTitle(it)}` });
  ta.value = it.text || "";
  $("#docsave").hidden = false;
  $("#docsave").disabled = true;
  $("#docsave").onclick = () => void saveDocFile(it, ta);
  ta.addEventListener("input", () => {
    S.docDirty = ta.value !== (it.text || "");
    $("#docsave").disabled = !S.docDirty;
  });
  ta.addEventListener("keydown", (e) => {
    if (!((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s")) return;
    e.preventDefault();
    void saveDocFile(it, ta);
  });
  $("#docbody").replaceChildren(ta);
  ta.focus();
}
/** @param {Doc} it */
function binaryCard(it) {
  const dl = h("button", { type: "button", class: "ghost small" }, "Download");
  dl.onclick = () => void downloadItem(it, dl);
  return h("div", { class: "docbinary" },
    h("p", { class: "hint" }, `${docTitle(it)} (${it.file?.type === "application/pdf" ? "PDF" : "Word document"})`),
    h("div", { class: "docbinary-acts" },
      h("a", { class: "ghost small", href: docFileUrl(it), target: "_blank", rel: "noopener noreferrer" }, "Open in browser tab"),
      dl));
}
/** @param {Doc} it @param {boolean} switching */
function showDoc(it, switching) {
  const body = $("#docbody"), editBtn = $("#docedit"), editable = isEditable(it);
  editBtn.hidden = !editable;
  editBtn.textContent = "Edit";
  editBtn.onclick = () => {
    if (!editable) return;
    if (!docEditing) { enterEdit(it); return; }
    if (S.docDirty && !confirmTwice(editBtn, "Discard?")) return;
    showText(it, false);
    watchLinked(it);
  };
  $("#docsave").hidden = true;
  $("#docsave").disabled = true;
  $("#docsrc").hidden = true;
  docSrcLabel();
  $("#docsrc").onclick = () => {
    docSource = !docSource;
    writeKey("deck-doc-source", docSource ? "1" : "");
    docSrcLabel();
    const keep = body.scrollHeight ? body.scrollTop / body.scrollHeight : 0;
    showText(it, false);
    body.scrollTop = keep * body.scrollHeight;
  };
  body.style.setProperty("--doczoom", String(docZoom));
  $("#doczoomval").textContent = `${Math.round(docZoom * 100)}%`;
  $("#skillfold").hidden = !it.skill;
  $("#docreload").hidden = false;
  $("#docdl").hidden = it.kind !== "doc" || !!it.skill;
  $("#docdl").textContent = "Download";
  $("#docdl").onclick = () => void downloadItem(it, $("#docdl"));
  if (isBinary(it)) {
    if (editNext === it.id) editNext = "";
    body.replaceChildren(binaryCard(it));
    return;
  }
  showText(it, switching);
  if (editNext === it.id) { editNext = ""; enterEdit(it); }
}

let linkBusy = false;
/** @param {Doc} it @returns {Promise<string>} */
async function docVersion(it) {
  /** @type {{ mtime: number; size: number }} */
  const m = await api("GET", it.skill ? `/api/skills/stat?path=${encodeURIComponent(it.skill)}` : `${hostBase(it.file?.host)}/api/shelf/${it.id}/mtime`);
  return `${m.mtime}:${m.size}`;
}
/** @param {Doc} it */
const watching = (it) => reviewDoc === it.id && S.pane.k === "review" && S.view === "term";
/** @param {Doc} it */
const isWatched = (it) => !!it.file?.linked || (it.kind === "doc" && (!it.file || !!it.file.type?.startsWith("text/")));
/** @param {Doc} it */
function watchLinked(it) {
  clearDocWatch();
  if (!isWatched(it)) return;
  /** @type {{ seen: string | null }} */
  const st = { seen: null };
  linkWatch = setInterval(() => {
    if (!watching(it)) { clearDocWatch(); return; }
    if (document.hidden || linkBusy) return;
    linkBusy = true;
    void checkDoc(it, st).finally(() => { linkBusy = false; });
  }, 2000);
}
/** @param {Doc} it @param {{ seen: string | null }} st */
async function checkDoc(it, st) {
  const key = await docVersion(it).catch(() => null);
  if (key === null || !watching(it)) return;
  if (st.seen !== null && key !== st.seen) {
    const keep = $("#docbody").scrollTop;
    await openDoc(it.id, true);
    $("#docbody").scrollTop = keep;
  }
  st.seen = key;
}

let docZoom = 1;
for (const [btn, by] of /** @type {const} */ ([["#doczoomout", -1], ["#doczoomin", 1]])) $(btn).onclick = () => {
  docZoom = Math.min(3, Math.max(0.5, Math.round((docZoom + by * 0.1) * 100) / 100));
  $("#doczoomval").textContent = `${Math.round(docZoom * 100)}%`;
  $("#docbody").style.setProperty("--doczoom", String(docZoom));
};
function selectedQuote() {
  const sel = getSelection(), q = sel?.toString().trim() ?? "";
  return !docEditing && q.length >= 3 && $("#docbody").contains(sel?.anchorNode ?? null) ? q : "";
}
$("#docbody").addEventListener("pointerup", () => setTimeout(() => {
  const q = selectedQuote();
  if (!q) return;
  const doc = $("#doctabs").querySelector(".doctab.on")?.getAttribute("title") || "the document";
  attachQuote({ id: "quote", kind: "quote", open: false, text: q,
    title: `${doc}: “${q.slice(0, 60)}${q.length > 60 ? "…" : ""}”`, from: doc });
}, 0));

export { canLeaveDoc, docFileUrl, docTitle, editDoc, enterReview, enterWeb, isTextDoc, leaveReview, leaveWeb, openDoc, openLink, openSkillReview, openWeb, saveDocText, setReview, syncCodeOtherDocs };
