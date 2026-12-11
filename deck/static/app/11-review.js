// ---- Web (PC): tabbed web viewer beside the chat, with embedded Google and expand mode ----
import { $, HOME_HOST, api, boardOn, chat2On, codeOn, confirmTwice, coreHooks, fit, h, hostBase, pluginsOn, reviewOn, setReviewOn, toast, view } from "./01-core.js";
import { screenOn, setBoard, setScreen, show, syncSplit } from "./02-prefs.js";
import { chatMarkdown } from "./08-markdown.js";
import { attachQuote } from "./09-composer.js";
import { DOCX, addDoc, downloadItem, fullItem, loadShelf, shelfLive, shelfOpen } from "./10-shelf.js";
import { setCode } from "./12-code.js";
import { setPlugins } from "./13-plugins.js";

const WEB_TABS_KEY = "deck-web-tabs";
const WEB_ACTIVE_KEY = "deck-web-active";
const WEB_WIDE_KEY = "deck-web-wide";
const GOOGLE_URL = "https://www.google.com/";
const GOOGLE_EMBED_URL = "https://www.google.com/webhp?igu=1";
const isLocalHost = typeof location !== "undefined" && (location.hostname === "127.0.0.1" || location.hostname === "localhost");
const isChromeApp = isLocalHost && (
  window.matchMedia?.("(display-mode: standalone)")?.matches
  || new URLSearchParams(location.search).get("chrome") === "1"
);
const deckHost = typeof window.deckHost === "function"
  ? window.deckHost
  : isChromeApp
    ? (raw) => api("POST", "/api/chrome/pane", JSON.parse(raw))
    : null;
const googleHomeUrl = () => (deckHost ? GOOGLE_URL : GOOGLE_EMBED_URL);

let webOn = false, webUrl = "", webFrame = null, pendingHostUrl = "";
let webTabs = [], webActiveId = "", webTabSeq = 0, webWide = false;
try { webWide = localStorage.getItem(WEB_WIDE_KEY) === "1"; } catch { /* fine */ }

const isLocalWebUrl = (raw) => {
  try {
    const u = new URL(raw);
    if (u.origin === location.origin) return true;
    const host = (u.hostname || "").replace(/^\[|\]$/g, "").toLowerCase();
    if (!host || host === "localhost" || host === "127.0.0.1" || host === "::1") return true;
    if (host.endsWith(".localhost") || host.endsWith(".local") || host.endsWith(".internal") || host.endsWith(".ts.net")) return true;
    const m = /^(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/.exec(host);
    if (m) {
      const a = +m[1], b = +m[2];
      if (a === 10 || a === 127 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254)) return true;
    }
  } catch { /* invalid */ }
  return false;
};
const isGoogleHost = (host) => host === "google.com" || host === "www.google.com";
const isEmbeddableGoogleUrl = (raw) => {
  try {
    const u = new URL(raw);
    const host = u.hostname.toLowerCase();
    return isGoogleHost(host) && (u.pathname === "/webhp" || u.pathname === "/search") && u.searchParams.get("igu") === "1";
  } catch { return false; }
};
const looksLikeAddress = (raw) => {
  if (/\s/.test(raw)) return false;
  if (/^localhost(?::\d+)?(\/|$)/i.test(raw)) return true;
  if (/^(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(\/|$)/.test(raw)) return true;
  if (/^\[[0-9a-f:]+\](?::\d+)?(\/|$)/i.test(raw)) return true;
  return /^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d+)?(\/|$)/i.test(raw);
};
function normalizeWebUrl(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  let url = s;
  if (!/^https?:\/\//i.test(url)) {
    if (looksLikeAddress(url)) {
      const localScheme = /^(?:localhost|127\.|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|\[::1\])/i.test(url);
      url = `${localScheme ? "http" : "https"}://${url}`;
    } else if (/^[a-z][a-z0-9+.-]*:/i.test(url)) {
      return "";
    } else {
      url = deckHost
        ? `https://www.google.com/search?q=${encodeURIComponent(s)}`
        : `https://www.google.com/search?igu=1&q=${encodeURIComponent(s)}`;
    }
  }
  let u;
  try { u = new URL(url); } catch { return ""; }
  if (u.protocol !== "http:" && u.protocol !== "https:") return "";
  if (!deckHost && isGoogleHost(u.hostname.toLowerCase())) {
    if (u.pathname === "/" || u.pathname === "/webhp") {
      u.hostname = "www.google.com";
      u.pathname = "/webhp";
      u.searchParams.set("igu", "1");
    } else if (u.pathname === "/search") {
      u.hostname = "www.google.com";
      u.searchParams.set("igu", "1");
    }
  }
  return u.href;
}
function webTabLabel(url) {
  try {
    const u = new URL(url);
    const host = u.hostname.replace(/^www\./i, "");
    if (isGoogleHost(u.hostname.toLowerCase())) {
      const q = (u.searchParams.get("q") || "").trim();
      return q ? `Google: ${q.slice(0, 26)}` : "Google";
    }
    const seg = u.pathname && u.pathname !== "/" ? u.pathname.replace(/\/+$/, "").slice(0, 22) : "";
    return `${host}${u.port ? `:${u.port}` : ""}${seg}` || url;
  } catch {
    return url || "New tab";
  }
}
function saveWebTabs() {
  try {
    localStorage.setItem("deck-web", webOn ? webUrl || "1" : "");
    localStorage.setItem(WEB_TABS_KEY, JSON.stringify(webTabs.slice(0, 20).map((t) => ({ id: t.id, url: t.url }))));
    localStorage.setItem(WEB_ACTIVE_KEY, webActiveId || "");
    localStorage.setItem(WEB_WIDE_KEY, webWide ? "1" : "");
  } catch { /* fine */ }
}
try {
  const saved = JSON.parse(localStorage.getItem(WEB_TABS_KEY) || "[]");
  if (Array.isArray(saved)) {
    for (const item of saved.slice(0, 20)) {
      const norm = normalizeWebUrl(item?.url || "");
      if (!norm) continue;
      const id = typeof item.id === "string" && item.id ? item.id : `w${++webTabSeq}`;
      const num = parseInt(id.replace(/^w/, ""), 10);
      if (num > webTabSeq) webTabSeq = num;
      webTabs.push({ id, url: norm, title: webTabLabel(norm), slot: null, frame: null, loaded: false, req: 0 });
    }
  }
  const savedActive = localStorage.getItem(WEB_ACTIVE_KEY) || "";
  if (webTabs.some((t) => t.id === savedActive)) webActiveId = savedActive;
  else if (webTabs.length) webActiveId = webTabs[0].id;
} catch { /* none */ }

function activeWebTab() {
  return webTabs.find((t) => t.id === webActiveId) || webTabs[0] || null;
}
function syncWebWide() {
  $("#app")?.classList.toggle("webwide", Boolean(webOn && webWide));
  const btn = $("#webwide");
  if (btn) {
    btn.setAttribute("aria-pressed", String(Boolean(webWide)));
    btn.title = webWide ? "Show chat beside viewer" : "Expand viewer (hide chat)";
  }
}
let lastHostKey = "";
function syncHost(url = "", { open = false } = {}) {
  if (!deckHost) return;
  const r = $("#webbody").getBoundingClientRect();
  const covered = !webOn || !webUrl || r.width < 40 || r.height < 40
    || Boolean(document.querySelector("dialog[open], #tabmenu"));
  if (covered) {
    if (url && open) pendingHostUrl = url;
    if (lastHostKey === "hide") return;
    lastHostKey = "hide";
    deckHost(JSON.stringify({ t: "hide" })).catch(() => {});
    return;
  }
  const sendUrl = (open ? url : "") || pendingHostUrl;
  pendingHostUrl = "";
  const key = `${Math.round(r.left)},${Math.round(r.top)},${Math.round(r.width)},${Math.round(r.height)},${window.innerWidth},${window.innerHeight},${devicePixelRatio}`;
  if (!sendUrl && key === lastHostKey) return;
  lastHostKey = key;
  deckHost(JSON.stringify({ t: sendUrl ? "open" : "bounds", url: sendUrl,
    x: r.left, y: r.top, w: r.width, h: r.height,
    iw: window.innerWidth, ih: window.innerHeight, dpr: devicePixelRatio })).catch(() => {});
}
if (deckHost) {
  if (isChromeApp) $("#webpane")?.classList.add("chrome-pane");
  let queued = 0;
  const later = () => { if (webOn && !queued) queued = requestAnimationFrame(() => { queued = 0; syncHost(); }); };
  new ResizeObserver(later).observe($("#webbody"));
  window.addEventListener("resize", later);
  const dlgObs = new MutationObserver(later);
  for (const d of document.querySelectorAll("dialog")) dlgObs.observe(d, { attributes: true, attributeFilter: ["open"] });
  new MutationObserver(later).observe(document.body, { childList: true });
  if (isChromeApp) {
    window.addEventListener("pagehide", () => {
      navigator.sendBeacon?.("/api/chrome/pane", new Blob([JSON.stringify({ t: "hide" })], { type: "application/json" }));
    });
  }
}
function renderWebTabs() {
  const strip = $("#webtabs");
  if (!strip) return;
  strip.replaceChildren(...webTabs.map((t) => {
    const on = t.id === webActiveId;
    return h("div", { class: `doctab webtab${on ? " on" : ""}`, role: "tab", "aria-selected": String(on), title: t.url,
      onauxclick: (e) => { if (e.button === 1) { e.preventDefault(); closeWebTab(t.id); } } },
      h("button", { type: "button", class: "doctabname", onclick: () => activateWebTab(t.id) }, t.title || webTabLabel(t.url)),
      h("button", { type: "button", class: "doctabx", "aria-label": "Close tab", onclick: (e) => { e.stopPropagation(); closeWebTab(t.id); } }, "×"));
  }));
}
function showWebEmpty() {
  webUrl = "";
  webFrame = null;
  $("#webaddr").value = "";
  $("#webout").removeAttribute("href");
  $("#webbody").replaceChildren(
    h("div", { class: "hint" },
      h("p", {}, "Click a link in the chat, search above, or open Google."),
      h("button", { type: "button", class: "ghost small", onclick: () => openWeb(googleHomeUrl(), { newTab: true, fresh: true }) }, "Open Google")));
  syncHost();
}
function syncWebSlots() {
  if (deckHost) return;
  const body = $("#webbody");
  if (!webTabs.length) return showWebEmpty();
  for (const el of [...body.children]) if (!el.classList.contains("webtabbody")) el.remove();
  for (const t of webTabs) {
    if (t.slot) t.slot.hidden = t.id !== webActiveId;
  }
}
function directWebFrame(url) {
  return h("iframe", { src: url, title: url, referrerpolicy: "no-referrer",
    sandbox: "allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals",
    allow: "clipboard-write; fullscreen" });
}
async function loadWebTab(tab, url, { open = false } = {}) {
  tab.url = url;
  tab.title = webTabLabel(url);
  tab.loaded = true;
  if (tab.id === webActiveId) {
    webUrl = url;
    $("#webaddr").value = url;
    $("#webout").href = url;
  }
  renderWebTabs();
  saveWebTabs();
  const body = $("#webbody");
  if (deckHost) {
    webFrame = null;
    body.replaceChildren();
    if (tab.id === webActiveId) requestAnimationFrame(() => syncHost(url, { open }));
    return;
  }
  if (!tab.slot) {
    tab.slot = h("div", { class: "webtabbody" });
    body.append(tab.slot);
  }
  syncWebSlots();
  if (isLocalWebUrl(url) || isEmbeddableGoogleUrl(url)) {
    tab.req++;
    const frame = directWebFrame(url);
    tab.frame = frame;
    if (tab.id === webActiveId) webFrame = frame;
    tab.slot.replaceChildren(frame);
    return;
  }
  const seq = ++tab.req;
  tab.frame = null;
  if (tab.id === webActiveId) webFrame = null;
  tab.slot.replaceChildren(h("p", { class: "hint" }, "Loading…"));
  const probe = await api("GET", `/api/web/probe?url=${encodeURIComponent(url)}`).catch((e) => ({ frameable: false, error: e.message }));
  if (seq !== tab.req || !webTabs.includes(tab)) return;
  const finalUrl = probe?.url || url;
  tab.url = finalUrl;
  tab.title = webTabLabel(finalUrl);
  if (tab.id === webActiveId) {
    webUrl = finalUrl;
    $("#webaddr").value = finalUrl;
    $("#webout").href = finalUrl;
  }
  renderWebTabs();
  saveWebTabs();
  if (probe?.frameable) {
    const frame = directWebFrame(finalUrl);
    tab.frame = frame;
    if (tab.id === webActiveId) webFrame = frame;
    tab.slot.replaceChildren(frame);
    return;
  }
  const frame = h("iframe", {
    src: `/api/web/proxy?url=${encodeURIComponent(finalUrl)}`,
    title: finalUrl,
    referrerpolicy: "no-referrer",
    sandbox: "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox",
  });
  tab.frame = frame;
  if (tab.id === webActiveId) webFrame = frame;
  const notice = h("div", { class: "webnotice" },
    h("span", {}, "Proxied view (site blocks framing)"),
    h("span", { class: "webnotice-acts" },
      h("a", { href: finalUrl, target: "_blank", rel: "noopener noreferrer" }, "Open tab ↗"),
      h("button", { type: "button", class: "webnotice-x", "aria-label": "Dismiss notice", onclick: () => notice.remove() }, "×")));
  tab.slot.replaceChildren(notice, frame);
}
function activateWebTab(id, { reload = false } = {}) {
  const tab = webTabs.find((t) => t.id === id);
  if (!tab) return;
  webActiveId = tab.id;
  webUrl = tab.url;
  webFrame = tab.frame;
  $("#webaddr").value = tab.url;
  $("#webout").href = tab.url;
  renderWebTabs();
  saveWebTabs();
  if (deckHost) {
    $("#webbody").replaceChildren();
    requestAnimationFrame(() => syncHost(tab.url));
    return;
  }
  if (!tab.loaded || reload || !tab.slot) loadWebTab(tab, tab.url);
  else syncWebSlots();
}
function closeWebTab(id) {
  const idx = webTabs.findIndex((t) => t.id === id);
  if (idx < 0) return;
  const [gone] = webTabs.splice(idx, 1);
  gone.slot?.remove();
  if (webActiveId === id) {
    const next = webTabs[idx] || webTabs[idx - 1] || null;
    if (next) {
      activateWebTab(next.id);
      return;
    }
    webActiveId = "";
    renderWebTabs();
    showWebEmpty();
    saveWebTabs();
    return;
  }
  renderWebTabs();
  saveWebTabs();
}
function setWeb(on, { sync = true } = {}) {
  webOn = on;
  if (on && reviewOn) setReview(false);
  if (on && codeOn) setCode(false);
  if (on && pluginsOn) setPlugins(false);
  if (on && screenOn) { setScreen(false); window.deckScreen?.onShow("term"); }
  if (on && boardOn) setBoard(false);
  if (on && chat2On) coreHooks.setChat2?.(false, "", { suspend: true });
  $("#webpane").hidden = !on;
  syncWebWide();
  if (on) {
    if (!webTabs.length) {
      const url = googleHomeUrl();
      const tab = { id: `w${++webTabSeq}`, url, title: webTabLabel(url), slot: null, frame: null, loaded: false, req: 0 };
      webTabs.push(tab);
      webActiveId = tab.id;
      webUrl = url;
    }
    const cur = activeWebTab();
    if (cur) {
      webActiveId = cur.id;
      webUrl = cur.url;
      $("#webaddr").value = cur.url;
      $("#webout").href = cur.url;
      renderWebTabs();
      if (!deckHost && !cur.loaded) loadWebTab(cur, cur.url);
      else syncWebSlots();
    }
  }
  saveWebTabs();
  syncSplit();
  fit?.fit();
  if (sync || !on) syncHost("");
}
async function openWeb(raw, { showTerm = true, newTab = false, fresh = false, tabId = "" } = {}) {
  const url = normalizeWebUrl(raw);
  if (!url) {
    const cur = activeWebTab();
    webUrl = "";
    webFrame = null;
    if (cur?.slot && !deckHost) cur.slot.replaceChildren(h("p", { class: "hint" }, "Invalid address."));
    else $("#webbody").replaceChildren(h("p", { class: "hint" }, "Invalid address."));
    syncHost();
    return;
  }
  let tab = tabId ? webTabs.find((t) => t.id === tabId) : null;
  if (!tab && newTab && !fresh) tab = webTabs.find((t) => t.url === url) || null;
  if (!tab && newTab) {
    tab = { id: `w${++webTabSeq}`, url, title: webTabLabel(url), slot: null, frame: null, loaded: false, req: 0 };
    webTabs.push(tab);
  }
  if (!tab) tab = activeWebTab();
  if (!tab) {
    tab = { id: `w${++webTabSeq}`, url, title: webTabLabel(url), slot: null, frame: null, loaded: false, req: 0 };
    webTabs.push(tab);
  }
  webActiveId = tab.id;
  webUrl = url;
  $("#webaddr").value = url;
  $("#webout").href = url;
  const reuseLoaded = newTab && !fresh && tab.loaded && tab.url === url && tab.slot;
  if (!webOn || (showTerm && view !== "term")) { setWeb(true, { sync: false }); if (showTerm) show("term"); }
  else setWeb(true, { sync: false });
  if (reuseLoaded && !deckHost) {
    activateWebTab(tab.id);
    return;
  }
  await loadWebTab(tab, url, { open: newTab });
}
window.addEventListener("message", (e) => {
  if (!webFrame || e.source !== webFrame.contentWindow) return;
  if (e.data?.type !== "deck-web-nav" || typeof e.data?.url !== "string") return;
  try {
    const u = new URL(e.data.url);
    if (u.protocol === "http:" || u.protocol === "https:") openWeb(u.href);
  } catch { /* ignore */ }
});
$("#webform").onsubmit = (e) => { e.preventDefault(); if ($("#webaddr").value.trim()) openWeb($("#webaddr").value.trim()); };
$("#webnew")?.addEventListener("click", () => openWeb(googleHomeUrl(), { newTab: true, fresh: true }));
$("#webgoogle")?.addEventListener("click", (e) => openWeb(googleHomeUrl(), { newTab: e.ctrlKey || e.metaKey, fresh: e.ctrlKey || e.metaKey }));
$("#webwide")?.addEventListener("click", () => {
  webWide = !webWide;
  syncWebWide();
  saveWebTabs();
  fit?.fit();
  syncHost();
});
$("#docreload").onclick = () => { if (reviewDoc) openDoc(reviewDoc, true); };
$("#webreload").onclick = () => { const cur = activeWebTab(); if (cur) loadWebTab(cur, cur.url); };
document.addEventListener("click", (e) => {
  const a = webOn && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.button === 0 && e.target.closest?.("a[href]");
  if (!a || a.closest("#webpane, dialog") || a.hasAttribute("data-tab") || !/^https?:/i.test(a.href)) return;
  try { if (new URL(a.href).origin === location.origin) return; } catch { return; }
  e.preventDefault(); e.stopPropagation();
  openWeb(a.href, { newTab: true });
}, true);
const openLink = (url) => webOn ? openWeb(url, { newTab: true }) : window.open(url, "_blank", "noopener");

// ---- Review (PC): read-only document view beside the chat ----
let reviewDoc = "", docBodyDoc = "", docRender = 0, docTabs = [], reviewCur = null, docEditing = false, docDirty = false;
try { docTabs = JSON.parse(localStorage.getItem("deck-review-tabs") || "[]"); } catch { /* none */ }
const docTitle = (it) => it.title || it.file?.name || (it.text || "").split("\n")[0].slice(0, 60) || "untitled";
function saveReview() {
  try {
    localStorage.setItem("deck-review", reviewOn ? reviewDoc || "1" : "");
    localStorage.setItem("deck-review-tabs", JSON.stringify(docTabs));
  } catch { /* fine */ }
}
function clearDocWatch() { clearInterval(linkWatch); linkWatch = 0; }
function setReviewPane(on) {
  setReviewOn(on);
  $("#docpane").hidden = !on;
  saveReview();
  if (on) { docTabsRender(); if (reviewCur) watchLinked(reviewCur); }
  else clearDocWatch();
}
function setReview(on) {
  if (on) {
    setPlugins(true, "shelf");
    return;
  }
  docEditing = false;
  docDirty = false;
  setReviewPane(false);
  syncSplit();
  fit?.fit();
}
function openSkillReview(path) {
  if (webOn) setWeb(false);
  if (codeOn) setCode(false);
  if (pluginsOn) setPlugins(false);
  if (screenOn) { setScreen(false); window.deckScreen?.onShow("term"); }
  if (boardOn) setBoard(false);
  if (chat2On) coreHooks.setChat2?.(false, "", { suspend: true });
  setReviewPane(true);
  syncSplit();
  fit?.fit();
  show("term");
  return openDoc(`skill:${path}`, true);
}

// Skill files ("skill:<skill>/<path>") as read-only Review tabs.
const skillDocs = new Map();
const isSkillId = (id) => id.startsWith("skill:");
async function skillDoc(id, fresh = false) {
  if (!fresh && skillDocs.has(id)) return skillDocs.get(id);
  const path = id.slice(6);
  const label = path.startsWith("@notes/") ? path.slice(7) : path;
  const { text } = await api("GET", `/api/skills/file?path=${encodeURIComponent(path)}`);
  const it = Object.assign(skillDocs.get(id) || {}, { id, kind: "doc", skill: path, title: label, text,
    file: { name: label, type: /\.(md|markdown)$/i.test(label) ? "text/markdown" : "text/plain", host: HOME_HOST } });
  skillDocs.set(id, it);
  return it;
}
const docFileUrl = (it) => `${hostBase(it.file?.host)}/api/shelf/${it.id}/file`;

async function docTabsRender(fresh = true) {
  let fetched = null;
  if (fresh || !shelfLive.length) {
    fetched = await api("GET", "/api/shelf").catch(() => null);
    if (fetched === null) return null;
  }
  const items = (fetched || [...shelfLive]).filter((x) => !x.deleted && x.kind !== "folder");
  for (const id of docTabs) if (isSkillId(id)) { const sd = await skillDoc(id).catch(() => null); if (sd) items.push(sd); }
  docTabs = docTabs.filter((id) => items.some((x) => x?.id === id));
  if (!docTabs.includes(reviewDoc)) reviewDoc = docTabs.at(-1) || "";
  saveReview();
  $("#doctabs").replaceChildren(...docTabs.map((id) => {
    const it = items.find((x) => x?.id === id);
    return h("div", { class: `doctab${id === reviewDoc ? " on" : ""}`, title: docTitle(it) },
      h("button", { type: "button", class: "doctabname", onclick: (e) => {
        if (id !== reviewDoc && docEditing && docDirty) {
          if (!confirmTwice(e.currentTarget, "Discard?")) return;
          docDirty = false;
        }
        openDoc(id);
      } }, docTitle(it)),
      h("button", { type: "button", class: "doctabx", "aria-label": "Close", onclick: (e) => closeDoc(id, e.currentTarget) }, "×"));
  }));
  if (!reviewDoc) {
    docRender++;
    reviewCur = null;
    docBodyDoc = "";
    clearDocWatch();
    $("#docdl").hidden = true;
    $("#docreload").hidden = true;
    $("#docsrc").hidden = true;
    if ($("#docedit")) $("#docedit").hidden = true;
    if ($("#docsave")) $("#docsave").hidden = true;
    docEditing = false;
    docDirty = false;
    $("#docbody").replaceChildren(h("p", { class: "hint" }, "Drag something from the shelf here, or drop a PDF or text file."));
  }
  return items;
}
function closeDoc(id, btn = null) {
  if (reviewDoc === id && docEditing && docDirty && btn && !confirmTwice(btn, "Discard?")) return;
  docTabs = docTabs.filter((x) => x !== id);
  if (reviewDoc === id) {
    docEditing = false;
    docDirty = false;
    reviewDoc = docTabs.at(-1) || "";
    if (reviewDoc) return openDoc(reviewDoc);
    if (!pluginsOn && reviewOn) {
      saveReview();
      setReview(false);
      coreHooks.restoreChat2?.();
      return;
    }
  }
  docTabsRender();
}

$("#docpane").addEventListener("dragover", (e) => { if (e.dataTransfer?.types.includes("Files")) { e.preventDefault(); $("#docpane").classList.add("dropchat"); } });
$("#docpane").addEventListener("dragleave", () => $("#docpane").classList.remove("dropchat"));
$("#docpane").addEventListener("drop", async (e) => {
  e.preventDefault();
  $("#docpane").classList.remove("dropchat");
  for (const f of e.dataTransfer?.files || []) {
    try { toast(`Reading ${f.name}…`); const it = await addDoc(f); await openDoc(it.id); }
    catch (err) { toast(err.message || `${f.name}: couldn't read it`); }
  }
  if (shelfOpen) loadShelf();
});

let docSource = false;
try { docSource = localStorage.getItem("deck-doc-source") === "1"; } catch { /* formatted */ }
const docSrcLabel = () => {
  $("#docsrc").textContent = docSource ? "Rendered" : "Source";
  $("#docsrc").title = docSource ? "Show this Markdown formatted" : "Show this Markdown's source text";
};
const frontMatterAsCode = (t) => t.replace(/^---\r?\n([\s\S]*?)\r?\n---(\r?\n|$)/, "```yaml\n$1\n```\n");

async function openDoc(id, fresh = false) {
  if (docEditing && docDirty && (fresh || id !== reviewDoc) && !confirmTwice($("#docreload"), "Discard?")) return;
  const mine = ++docRender;
  reviewDoc = id;
  if (id && !docTabs.includes(id)) docTabs.push(id);
  if (isSkillId(id)) await skillDoc(id, true).catch((e) => toast(e.message));
  if (mine !== docRender) return;
  const items = await docTabsRender(fresh);
  if (!items || mine !== docRender) return;
  const body = $("#docbody");
  const found = items.find((d) => d?.id === id);
  const it = found?.file?.type === "application/pdf" || found?.file?.type === DOCX ? found
    : found && !found.skill && (found.file?.linked || fresh) ? await api("GET", `${hostBase(found.file?.host)}/api/shelf/${id}`).catch(() => found) : await fullItem(found);
  if (!it || mine !== docRender) return;
  const switching = docBodyDoc !== id;
  docBodyDoc = id;
  reviewCur = it;
  docEditing = false;
  docDirty = false;
  watchLinked(it);
  const md = it.kind !== "doc" || /\.(md|markdown)$/i.test(it.title || "") || it.file?.type === "text/markdown";
  const editBtn = $("#docedit"), saveBtn = $("#docsave");
  // Skill files and text documents (a note, a txt/md/code file) edit here; PDFs, Word files and saved turns don't
  const editable = !!it.skill || isTextDoc(it);
  const text = () => {
    docEditing = false;
    docDirty = false;
    $("#docsrc").hidden = !md;
    if (editBtn) { editBtn.hidden = !editable; editBtn.textContent = "Edit"; }
    if (saveBtn) { saveBtn.hidden = true; saveBtn.disabled = true; }
    body.replaceChildren(md && !docSource
      ? Object.assign(h("div", { class: "cprose" }), { innerHTML: chatMarkdown(frontMatterAsCode(it.text)) })
      : h("pre", { class: "doctext" }, it.text));
    if (switching) body.scrollTop = 0;
  };
  const enterEdit = () => {
    if (!editable) return;
    clearDocWatch();
    docEditing = true;
    docDirty = false;
    $("#docsrc").hidden = true;
    if (editBtn) { editBtn.hidden = false; editBtn.textContent = "Preview"; }
    const ta = h("textarea", { class: "doceditor", spellcheck: "false", "aria-label": `Edit ${docTitle(it)}` });
    ta.value = it.text || "";
    const save = async () => {
      if (!saveBtn || saveBtn.disabled) return;
      saveBtn.disabled = true;
      try {
        if (it.skill) await api("PUT", "/api/skills/file", { path: it.skill, text: ta.value });
        else await saveDocText(it, ta.value);
        it.text = ta.value;
        if (it.skill) skillDocs.set(id, it);
        docDirty = false;
        toast("Saved");
      } catch (err) {
        saveBtn.disabled = false;
        toast(err.message || "Could not save");
      }
    };
    if (saveBtn) {
      saveBtn.hidden = false;
      saveBtn.disabled = true;
      saveBtn.onclick = save;
    }
    ta.addEventListener("input", () => {
      docDirty = ta.value !== (it.text || "");
      if (saveBtn) saveBtn.disabled = !docDirty;
    });
    ta.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        save();
      }
    });
    body.replaceChildren(ta);
    ta.focus();
  };
  if (editBtn) {
    editBtn.hidden = !editable;
    editBtn.textContent = "Edit";
    editBtn.onclick = () => {
      if (!docEditing) { enterEdit(); return; }
      if (docDirty && !confirmTwice(editBtn, "Discard?")) return;
      text();
      watchLinked(it);
    };
  }
  if (saveBtn) { saveBtn.hidden = true; saveBtn.disabled = true; }
  $("#docsrc").hidden = true;
  docSrcLabel();
  $("#docsrc").onclick = () => {
    docSource = !docSource;
    try { localStorage.setItem("deck-doc-source", docSource ? "1" : ""); } catch { /* fine */ }
    docSrcLabel();
    const keep = body.scrollHeight ? body.scrollTop / body.scrollHeight : 0;
    text();
    body.scrollTop = keep * body.scrollHeight;
  };
  body.style.setProperty("--doczoom", docZoom);
  $("#doczoomval").textContent = `${Math.round(docZoom * 100)}%`;
  $("#docreload").hidden = false;
  $("#docdl").hidden = it.kind !== "doc" || !!it.skill;
  $("#docdl").textContent = "Download";
  $("#docdl").onclick = (e) => downloadItem(it, e.currentTarget);
  if (it.file?.type === "application/pdf" || it.file?.type === DOCX) {
    body.replaceChildren(
      h("div", { class: "docbinary" },
        h("p", { class: "hint" }, `${docTitle(it)} (${it.file.type === "application/pdf" ? "PDF" : "Word document"})`),
        h("div", { class: "docbinary-acts" },
          h("a", { class: "ghost small", href: docFileUrl(it), target: "_blank", rel: "noopener noreferrer" }, "Open in browser tab"),
          h("button", { type: "button", class: "ghost small", onclick: (e) => downloadItem(it, e.currentTarget) }, "Download"))),
    );
    return;
  }
  text();
  if (editNext === id) { editNext = ""; enterEdit(); }
}
// A text document: kind "doc" with no file (a note) or a text file; saved by the shelf's text route on the host that
// keeps its file (deck/shelf.py edit_text)
const isTextDoc = (it) => it?.kind === "doc" && !it.skill && (!it.file || String(it.file.type || "").startsWith("text/"));
const saveDocText = (it, text) => api("PUT", `${hostBase(it.file?.host)}/api/shelf/${it.id}/text`, { text });
let editNext = "";
// Open a document in the reader with its editor open (+ Note on the shelf)
function editDoc(id) {
  editNext = id;
  return openDoc(id);
}

let linkWatch = 0, linkBusy = false;
const docVersion = (it) => it.skill
  ? api("GET", `/api/skills/stat?path=${encodeURIComponent(it.skill)}`).then((m) => `${m.mtime}:${m.size}`)
  : api("GET", `${hostBase(it.file?.host)}/api/shelf/${it.id}/mtime`).then((m) => `${m.mtime}:${m.size}`);
function watchLinked(it) {
  clearDocWatch();
  if (!it.file?.linked && (it.kind !== "doc" || (it.file && !it.file.type.startsWith("text/")))) return;
  let seen = null;
  linkWatch = setInterval(async () => {
    if (reviewDoc !== it.id || !reviewOn || view !== "term") { clearDocWatch(); return; }
    if (document.hidden || linkBusy) return;
    linkBusy = true;
    try {
      const key = await docVersion(it).catch(() => null);
      if (key === null || reviewDoc !== it.id || !reviewOn || view !== "term") return;
      if (seen !== null && key !== seen) {
        const keep = $("#docbody").scrollTop;
        await openDoc(it.id, true);
        $("#docbody").scrollTop = keep;
      }
      seen = key;
    } finally { linkBusy = false; }
  }, 2000);
}

let docZoom = 1;
for (const [btn, by] of [["#doczoomout", -1], ["#doczoomin", 1]]) $(btn).onclick = () => {
  docZoom = Math.min(3, Math.max(0.5, Math.round((docZoom + by * 0.1) * 100) / 100));
  $("#doczoomval").textContent = `${Math.round(docZoom * 100)}%`;
  $("#docbody").style.setProperty("--doczoom", docZoom);
};
$("#docbody").addEventListener("pointerup", () => setTimeout(() => {
  if (docEditing) return;
  const sel = getSelection(), q = sel?.toString().trim();
  if (!q || q.length < 3 || !$("#docbody").contains(sel.anchorNode)) return;
  const doc = $("#doctabs .doctab.on")?.title || "the document";
  attachQuote({ id: "quote", kind: "quote", open: false, text: q,
    title: `${doc}: “${q.slice(0, 60)}${q.length > 60 ? "…" : ""}”`, from: doc });
}, 0));

export { docFileUrl, docTitle, editDoc, isTextDoc, openDoc, saveDocText, openLink, openSkillReview, openWeb, setReview, setReviewPane, setWeb, webOn };
coreHooks.docDirty = () => docEditing && docDirty;
