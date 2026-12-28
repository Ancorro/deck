// @ts-check
import {
  $, api, confirmTwice, errText, h, HOME_HOST, hostBase, isRecord, limit, onEvent, poll, popMenu, readJson, readKey, S, shownTheme,
  toast, wide, writeJson, writeKey,
} from "./01-core.js";
import { applyMobileTabs, setPane, show } from "./02-prefs.js";
import { openSession } from "./06-terminal.js";
import { editInBox } from "./09-composer.js";
import { openLink } from "./11-review.js";
import { hostList } from "./13-settings.js";
import { allCounts, countBadge, enterPage, leavePage, pageCount, syncPages } from "./17-pages.js";

/** @typedef {{ id: string; name: string; displayName: string; version: string; description: string; enabled: boolean; builtin?: boolean; page?: boolean; removable?: boolean; isLink?: boolean; hasLogo: boolean; hasMcp: boolean; hasUi: boolean; hasHooks: boolean; running: boolean; skills: string[]; rules: string[] }} PluginInfo */
/** @typedef {PluginInfo & { host: string; key: string }} Plugin */
/** @typedef {{ url: string; origin: string; externalUrl?: string; peerKey?: string; mirrorPort?: number; enterPath?: string }} WebApp */
/** @typedef {{ server?: string; resourceUri?: string; toolResult?: unknown; webApp?: WebApp | null; htmlEtag?: string; cached?: boolean; stale?: boolean }} OpenAnswer */
/** @typedef {{ result?: unknown; error?: { code?: number; message?: string } }} RpcAnswer */
/** @typedef {{ key: string; host: string; id: string; el: HTMLIFrameElement; origin: string; server: string; toolResult: unknown; initialized: boolean; openedAt: number; webAppUrl: string; externalUrl: string; webAppTimer: ReturnType<typeof setTimeout> | undefined; refreshing: boolean }} MountedFrame */

const MCP_APPS_PROTOCOL = "2026-01-26";
const WIDE_KEY = "deck-plugin-wide";
const PLUGINS_CACHE_KEY = "deck-plugins";
const WEB_APP_WAIT_MS = 12000;
const MAX_FRAMES = 6;
const FRAME_STALE_MS = 30_000;
const WARM_TTL_MS = 5 * 60_000;
const WARM_FAIL_MS = 60_000;
const PROXIED_METHODS = new Set([
  "tools/list",
  "tools/call",
  "resources/list",
  "resources/templates/list",
  "resources/read",
  "prompts/list",
  "prompts/get",
]);

/** @type {Plugin[]} */
let pluginList = loadCachedPlugins();
/** @type {string[]} */
let knownPluginHosts = [];
let loadSeq = 0;
let lastRenderedSig = "";
let shownPrefs = "";
let activePluginId = "";
let lastPluginId = "";
let pluginsLoadedFromServer = false;
let pluginWide = readKey(WIDE_KEY) === "1";
let activeOpenSeq = 0;
let autoWarmScheduled = false;
/** @type {Map<string, MountedFrame>} */
const frameCache = new Map();
/** @type {Map<string, number>} */
const warmedUntil = new Map();

/** @returns {Plugin[]} */
function loadCachedPlugins() {
  const raw = readJson(PLUGINS_CACHE_KEY, /** @type {unknown} */ ([]));
  if (!Array.isArray(raw)) return [];
  return /** @type {unknown[]} */ (raw).filter((x) => (
    isRecord(x) && typeof x.id === "string" && typeof x.key === "string" && typeof x.host === "string"
    && typeof x.displayName === "string"
  )).map((x) => /** @type {Plugin} */ (x));
}

/** @param {Plugin} p @param {string} what */
const pluginUrl = (p, what) => `${hostBase(p.host)}/api/plugins/${encodeURIComponent(p.id)}/${what}`;
/** @param {string} key */
const findPlugin = (key) => (key ? (pluginList.find((x) => x.key === key) || pluginList.find((x) => x.id === key) || null) : null);
/** @param {string} key */
const findPluginExact = (key) => (key ? (pluginList.find((x) => x.key === key) || null) : null);
/** @param {Plugin | null} p @returns {p is Plugin} */
const isExtUi = (p) => !!p && p.enabled && p.hasUi && !p.builtin;
/** Whether its page runs inside Deck. @param {Plugin | null} p */
const isPage = (p) => Boolean(p?.enabled && p.builtin && p.page);
/** Review is part of Deck itself, so no plugin list shows it. @param {Plugin} p */
const isListed = (p) => !(p.builtin && p.id === "shelf");
const extUiPlugins = () => pluginList.filter(isExtUi);
/** @param {Plugin} p @param {string} cls */
const hostTag = (p, cls) => (p.host !== HOME_HOST ? h("span", { class: cls }, p.host) : "");

/** @param {string} key */
function dropFrame(key) {
  const m = frameCache.get(key);
  if (!m) return;
  clearTimeout(m.webAppTimer);
  m.el.remove();
  frameCache.delete(key);
}

function hideAllFrames() {
  for (const m of frameCache.values()) {
    m.el.hidden = true;
    m.el.classList.remove("active");
  }
}

/** @param {Node} content */
function showPluginMsg(content) {
  const msg = $("#pluginmsg");
  msg.replaceChildren(content);
  msg.hidden = false;
}

function hidePluginMsg() {
  const msg = $("#pluginmsg");
  msg.hidden = true;
  msg.replaceChildren();
}

function forgetActive() {
  activePluginId = "";
  lastPluginId = "";
}

/** @param {MountedFrame} m */
const isVisibleFrame = (m) => S.pane.k === "plugin" && S.view === "term" && activePluginId === m.key && !m.el.hidden;

/** @param {MountedFrame} m */
const isCurrentTarget = (m) => S.pane.k === "plugin" && S.view === "term" && activePluginId === m.key;

/** @param {Set<string>} respondedHosts */
function pruneFrames(respondedHosts) {
  for (const [key, m] of [...frameCache.entries()]) {
    if (!respondedHosts.has(m.host)) continue;
    if (isExtUi(findPluginExact(key))) continue;
    dropFrame(key);
    if (activePluginId === key || lastPluginId === key) {
      activeOpenSeq += 1;
      const wasActive = activePluginId === key;
      forgetActive();
      if (wasActive && S.pane.k === "plugin") hidePlugin();
    }
  }
}

/** @param {string} keepKey */
function evictExcessFrames(keepKey) {
  while (frameCache.size > MAX_FRAMES) {
    const oldest = [...frameCache.keys()].find((k) => k !== keepKey);
    if (!oldest) return;
    dropFrame(oldest);
  }
}

/** @param {MountedFrame} m */
function touchFrame(m) {
  frameCache.delete(m.key);
  frameCache.set(m.key, m);
}

/** @param {Plugin} p @param {string} [cls] */
function pluginLogo(p, cls = "pluginlogo") {
  if (p.hasLogo) return h("img", { class: cls, src: pluginUrl(p, "logo"), alt: "", loading: "lazy" });
  const ch = (p.displayName || p.name || p.id || "P").trim()[0]?.toUpperCase() || "P";
  return h("span", { class: `${cls} pluginfallback`, "aria-hidden": "true" }, ch);
}

function hostStyleVariables() {
  const cs = getComputedStyle(document.documentElement);
  /** @param {string} k @param {string} fb */
  const g = (k, fb) => cs.getPropertyValue(k).trim() || fb;
  const dark = shownTheme() === "dark";
  return {
    "--color-background-primary": g("--pane", dark ? "#161920" : "#ffffff"),
    "--color-background-secondary": g("--frame", dark ? "#1e222b" : "#f4f5f7"),
    "--color-background-tertiary": g("--frame-2", dark ? "#252a35" : "#eaedf2"),
    "--color-text-primary": g("--pane-text", dark ? "#e8ecf3" : "#181c24"),
    "--color-text-secondary": g("--pane-text-2", dark ? "#a8b2c3" : "#4b5563"),
    "--color-text-tertiary": g("--pane-text-3", dark ? "#7c879b" : "#6b7280"),
    "--color-border-primary": g("--pane-line", dark ? "#2d3340" : "#dde2ea"),
    "--color-border-secondary": g("--frame-line", dark ? "#2a303d" : "#e5e7eb"),
    "--color-ring-primary": g("--accent", "#ff4f12"),
    "--font-sans": g("--ui", "system-ui, -apple-system, sans-serif"),
    "--font-mono": g("--mono", "ui-monospace, monospace"),
  };
}

function buildHostContext() {
  return {
    theme: shownTheme(),
    displayMode: "inline",
    availableDisplayModes: ["inline", "fullscreen"],
    platform: wide.matches ? "desktop" : "mobile",
    locale: navigator.language || "en-US",
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    styles: { variables: hostStyleVariables() },
  };
}

/** @param {MountedFrame | undefined} m @param {Record<string, unknown>} msg */
function postToFrame(m, msg) {
  m?.el.contentWindow?.postMessage({ jsonrpc: "2.0", ...msg }, m.origin || "*");
}

/** @param {MountedFrame} m */
function rethemeFrame(m) {
  postToFrame(m, {
    method: "ui/notifications/host-context-changed",
    params: { theme: shownTheme(), styles: { variables: hostStyleVariables() } },
  });
}

function rethemePlugins() {
  for (const m of frameCache.values()) rethemeFrame(m);
}

/** @param {unknown} url */
function openAppLink(url) {
  if (typeof url !== "string" || !/^https?:\/\//i.test(url)) return { isError: true };
  void openLink(url);
  return {};
}

/** Keep what is already typed: it follows the plugin's text, and a new command replaces the old one. @param {string} text @param {string} draft */
function withDraft(text, draft) {
  const rest = /^\/[\w-]+$/.test(text) ? draft.replace(/^\/[\w-]+(?=\s|$)\s*/, "") : draft;
  if (!rest || rest === text) return text.startsWith("/") ? `${text} ` : text;
  return `${text}${text.startsWith("/") ? " " : "\n"}${rest}`;
}

/** @param {unknown} content */
function placeAppMessage(content) {
  const blocks = Array.isArray(content) ? /** @type {unknown[]} */ (content) : [];
  const text = blocks.flatMap((b) => (isRecord(b) && b.type === "text" && typeof b.text === "string" && b.text ? [b.text] : []))
    .join("\n").trim();
  if (text) {
    if (!wide.matches) hidePlugin();
    else if (pluginWide) setPluginWide(false);
    editInBox(withDraft(text, $("#msg").value.trim()));
    toast("Message placed in chat box");
  }
  return {};
}

/** Open a session once Deck lists it: a new one can take a moment. @param {string} name */
async function openWhenListed(name) {
  const listed = () => S.sessions.some((s) => s.name === name);
  for (let i = 0; i < 8 && !listed(); i += 1) {
    if (i) await new Promise((done) => { setTimeout(done, 400); });
    await poll();
  }
  if (!listed()) { toast("The chat is still starting: open it from the tabs"); return; }
  if (!wide.matches) hidePlugin();
  openSession(name);
}

/** A session name is on the plugin's own host unless it says which. @param {MountedFrame} m @param {unknown} name @param {unknown} host */
function openAppSession(m, name, host) {
  if (typeof name !== "string" || !/^[\w.-]+$/.test(name)) return { isError: true };
  const on = typeof host === "string" && host ? host : m.host;
  if (on !== m.host && on !== HOME_HOST && !S.hostsSeen.some((x) => x.name === on)) return { isError: true };
  void openWhenListed(`${on}/${name}`);
  return {};
}
/** @param {MountedFrame} m */
function reopenApp(m) {
  const key = m.key;
  setTimeout(() => { if (isVisibleFrame(m) && key === activePluginId) void mountPluginApp(key, true); }, 0);
  return {};
}

/** @typedef {(params: Record<string, unknown>, m: MountedFrame) => unknown} HostMethod */
/** @type {Record<string, HostMethod>} */
const HOST_METHODS = {
  "ui/initialize": () => ({
    protocolVersion: MCP_APPS_PROTOCOL,
    hostInfo: { name: "Deck", version: "1.0" },
    hostCapabilities: { openLinks: {}, serverTools: {}, serverResources: {}, logging: {}, message: { text: {} } },
    hostContext: buildHostContext(),
  }),
  "ui/open-link": (p, m) => (isVisibleFrame(m) ? openAppLink(p.url) : { isError: true }),
  "deck/open-session": (p, m) => (isVisibleFrame(m) ? openAppSession(m, p.name, p.host) : { isError: true }),
  "deck/reopen": (_p, m) => (isVisibleFrame(m) ? reopenApp(m) : { isError: true }),
  "ui/request-display-mode": (p) => ({ mode: p.mode || "inline" }),
  "ui/update-model-context": () => ({}),
  "ui/notifications/size-changed": () => ({}),
  "notifications/message": () => ({}),
  "ui/message": (p, m) => (isVisibleFrame(m) ? placeAppMessage(p.content) : { isError: true }),
  "ping": () => ({}),
};

/** @typedef {{ reply: (result: unknown) => void; fail: (code: number, message: string) => void }} Answer */
/** @param {RpcAnswer} res @param {Answer} ans */
function relayRpc(res, ans) {
  if (res.error) ans.fail(res.error.code ?? -32000, res.error.message || "Plugin error");
  else ans.reply(res.result ?? {});
}

/** @param {MountedFrame} m @param {string} method @param {Record<string, unknown>} params @param {Answer} ans */
async function proxyRpc(m, method, params, ans) {
  const p = findPlugin(m.key);
  if (!p || p.builtin) { ans.fail(-32000, "No active MCP plugin"); return; }
  const srv = m.server;
  try {
    /** @type {RpcAnswer} */
    const res = await api("POST", pluginUrl(p, "rpc"), { method, params, ...(srv ? { server: srv } : {}) });
    if (frameCache.get(m.key) === m) relayRpc(res, ans);
  } catch (err) {
    if (frameCache.get(m.key) === m) ans.fail(-32000, errText(err) || "RPC failed");
  }
}

/** @param {MessageEvent} ev */
function readAppCall(ev) {
  const m = [...frameCache.values()].find((x) => ev.source === x.el.contentWindow && (!x.origin || ev.origin === x.origin));
  if (!m) return null;
  const msg = /** @type {unknown} */ (ev.data);
  if (!isRecord(msg) || msg.jsonrpc !== "2.0") return null;
  const method = typeof msg.method === "string" ? msg.method : "";
  return { frame: m, id: msg.id, method, params: isRecord(msg.params) ? msg.params : {} };
}

/** @param {MessageEvent} ev */
function onAppMessage(ev) {
  const call = readAppCall(ev);
  if (!call) return;
  const { frame: m, id, method, params } = call;
  const hasId = id !== undefined && id !== null;
  /** @type {Answer} */
  const ans = {
    reply: (result) => { if (hasId) postToFrame(m, { id, result }); },
    fail: (code, message) => { if (hasId) postToFrame(m, { id, error: { code, message } }); },
  };
  clearTimeout(m.webAppTimer);
  if (method === "ui/notifications/initialized") {
    m.initialized = true;
    if (m.toolResult) postToFrame(m, { method: "ui/notifications/tool-result", params: m.toolResult });
  } else if (Object.hasOwn(HOST_METHODS, method)) {
    ans.reply(HOST_METHODS[method](params, m));
  } else if (PROXIED_METHODS.has(method)) {
    void proxyRpc(m, method, params, ans);
  } else if (method) {
    ans.fail(-32601, `Unsupported host method: ${method}`);
  }
}
window.addEventListener("message", onAppMessage);

/** The plugin showing in the plugin pane, if any. */
function openPlugin() {
  if (S.pane.k !== "plugin" || S.view !== "term") return null;
  const p = findPlugin(S.pane.id);
  return isPage(p) ? p : extUiPlugins().find((x) => x.key === activePluginId) ?? null;
}

function syncPluginTabs() {
  const open = openPlugin();
  const drop = $("#plugindropbtn");
  if (!drop) return;
  drop.classList.toggle("on", !!open);
  const label = drop.querySelector(".tl");
  if (label) label.textContent = open ? open.displayName : "Plugins";
}

/** @param {string} key */
function showPlugin(key) {
  setPane(key === "shelf" ? { k: "review", shelf: true } : { k: "plugin", id: key });
  show("term");
}
function hidePlugin() {
  if (S.pane.k === "plugin" || S.pane.k === "review") setPane({ k: "none" });
  show("term");
}

/** @param {Plugin} p */
function pluginSubtitle(p) {
  return [!p.enabled && "off", ...pluginBadges(p)].filter(Boolean).join(" · ");
}

function openPluginsSettings() {
  writeKey("deck-settab", "plugins");
  $("#hostbtn")?.click();
}

/** @param {string} host @param {boolean} includePeers */
function canWarm(host, includePeers) {
  if (host === HOME_HOST) return true;
  const online = S.hostsSeen.some((s) => s.name === host && s.online === true);
  return includePeers && online && !hostList.find((x) => x.name === host)?.temp;
}
/** @param {boolean} [includePeers] */
function warmPluginHosts(includePeers = false) {
  if (!pluginsLoadedFromServer) return;
  const now = Date.now();
  const hosts = [...new Set(extUiPlugins().map((p) => p.host))];
  for (const host of hosts) {
    if (!canWarm(host, includePeers) || now < (warmedUntil.get(host) ?? 0)) continue;
    warmedUntil.set(host, now + WARM_TTL_MS);
    void api("POST", `${hostBase(host)}/api/plugins/warm`, {}).catch(() => {
      warmedUntil.set(host, Date.now() + WARM_FAIL_MS);
    });
  }
}

function scheduleAutoWarm() {
  if (autoWarmScheduled || !pluginsLoadedFromServer || !wide.matches || !extUiPlugins().length) return;
  autoWarmScheduled = true;
  setTimeout(() => {
    if (document.visibilityState === "visible") warmPluginHosts(false);
  }, 1500);
}

/** @param {HTMLElement} btn */
function openPluginsMenu(btn) {
  warmPluginHosts(true);
  const ext = extUiPlugins();
  const list = [...pluginList.filter(isPage), ...(ext.length ? ext : pluginList.filter((p) => !p.builtin))];
  if (!list.length) return;
  const r = btn.getBoundingClientRect(), open = openPlugin();
  popMenu(r.left, r.bottom + 4, (item) => list.map((p) => {
    const isUi = isExtUi(p) || isPage(p);
    const isOn = open === p;
    const el = item("", () => (isUi ? showPlugin(p.key) : openPluginsSettings()));
    el.className = `pluginmenuitem${isOn ? " on" : ""}`;
    let meta = "";
    if (p.host !== HOME_HOST) meta = p.host;
    else if (!isUi) meta = pluginSubtitle(p);
    el.replaceChildren(
      pluginLogo(p, "plugintabicon"),
      h("span", { class: "pluginmenuname" }, p.displayName),
      meta ? h("span", { class: "pluginmenuhost" }, meta) : "",
      p.page ? countBadge(pageCount(p.id)) : "",
      isOn ? h("span", { class: "pluginmenucheck", "aria-hidden": "true" }, "✓") : "");
    return el;
  }), btn);
}

/** @param {Plugin} p */
function nativeTab(p) {
  const isOn = p.key === "shelf" && S.view === "term" && S.pane.k === "review" && S.pane.shelf;
  return h("button", {
    type: "button",
    "data-view": `plugin:${p.key}`,
    "data-plugin": p.key,
    class: `plugintabbtn${isOn ? " on" : ""}`,
    title: "Files, Git and Deck files",
  }, h("span", { class: "tl" }, p.displayName));
}

function renderPluginViewTabs() {
  const nav = $(".tabbar");
  if (!nav) return;
  for (const old of nav.querySelectorAll("button.plugintabbtn, #plugindropbtn")) old.remove();
  const native = pluginList.filter((p) => !isListed(p));
  for (const p of native) nav.insertBefore(nativeTab(p), $("#codetab"));
  if (pluginList.some((p) => !p.builtin || isPage(p))) {
    const drop = h("button", {
      type: "button", id: "plugindropbtn", class: "plugindropbtn", "aria-haspopup": "menu", title: "Plugins",
    }, h("span", { class: "tl" }, "Plugins"), countBadge(allCounts()), h("span", { class: "plugindropcaret", "aria-hidden": "true" }, "▾"));
    drop.onclick = (e) => { e.stopPropagation(); openPluginsMenu(drop); };
    nav.insertBefore(drop, $("#webtab"));
  }
  syncPluginTabs();
  applyMobileTabs();
}

/** @param {boolean} shown */
function syncPluginWide(shown) {
  $("#app").classList.toggle("plugwide", shown && pluginWide);
  $("#pluginwide").setAttribute("aria-pressed", String(pluginWide));
  $("#pluginwide").title = pluginWide ? "Show chat beside plugin" : "Expand plugin (hide chat)";
}

/** @param {boolean} on */
function setPluginWide(on) {
  pluginWide = on;
  writeKey(WIDE_KEY, on ? "1" : "");
  syncPluginWide(true);
  S.fit?.fit();
}

/** @param {Plugin} p */
function showPluginHead(p) {
  $("#plugintitle").replaceChildren(pluginLogo(p, "plugintabicon"), h("span", {}, p.displayName), hostTag(p, "pluginver"));
  $("#pluginreload").hidden = false;
  $("#pluginstop").hidden = false;
}
/** @param {Plugin} p @param {MountedFrame} m */
function revealFrame(p, m) {
  hideAllFrames();
  hidePluginMsg();
  m.el.hidden = false;
  m.el.classList.add("active");
  touchFrame(m);
  showPluginHead(p);
  $("#pluginout").hidden = !m.externalUrl;
  if (m.externalUrl) $("#pluginout").href = m.externalUrl;
  rethemeFrame(m);
}

/** The asked-for plugin, else the last one used, else the first. @param {string} pid */
function pluginToOpen(pid) {
  return [findPlugin(pid), findPlugin(activePluginId), findPlugin(lastPluginId), extUiPlugins()[0]].find(isExtUi)?.key || "";
}
/** @param {string} pid */
function enterPlugin(pid) {
  if (isPage(findPlugin(pid))) { activeOpenSeq += 1; void enterPage(pid); syncPluginTabs(); return; }
  const chosen = pluginToOpen(pid);
  if (!chosen) {
    leavePlugin();
    S.pane = { k: "none" };
    return;
  }
  activePluginId = chosen;
  lastPluginId = chosen;
  $("#app").classList.add("plugging");
  syncPluginWide(true);
  $("#pluginpane").hidden = false;
  const cached = frameCache.get(activePluginId);
  const p = findPlugin(activePluginId);
  if (cached && p) {
    activeOpenSeq += 1;
    revealFrame(p, cached);
    if (!cached.webAppUrl && Date.now() - cached.openedAt > FRAME_STALE_MS) void refreshMounted(p, cached);
  } else {
    void mountPluginApp(activePluginId);
  }
  syncPluginTabs();
  applyMobileTabs();
}
function leavePlugin() {
  activeOpenSeq += 1;
  activePluginId = "";
  leavePage();
  $("#app").classList.remove("plugging");
  syncPluginWide(false);
  $("#pluginpane").hidden = true;
  syncPluginTabs();
  applyMobileTabs();
}

/** @param {number} n @param {string} word */
const count = (n, word) => (n ? `${n} ${word}${n === 1 ? "" : "s"}` : "");
/** @param {Plugin} p */
function pluginBadges(p) {
  return [
    p.builtin ? "Built-in" : p.hasUi && "App", p.hasMcp && "MCP", count(p.skills.length, "skill"),
    count(p.rules.length, "rule"), p.hasHooks && "Hooks", p.running && "Running",
  ].filter(Boolean);
}

/** @param {Plugin} p @param {OpenAnswer} res @param {boolean} restart */
function pageFrameSrc(p, res, restart) {
  const qs = new URLSearchParams();
  if (res.server) qs.set("server", res.server);
  if (res.resourceUri) qs.set("uri", res.resourceUri);
  if (restart) {
    qs.set("fresh", "1");
    qs.set("t", String(Date.now()));
  } else if (res.htmlEtag) {
    qs.set("v", res.htmlEtag.replaceAll('"', ""));
  }
  return `${pluginUrl(p, "ui")}?${qs.toString()}`;
}

/** @param {Plugin} p @param {OpenAnswer} res @param {WebApp} app */
function mountWebAppFrame(p, res, app) {
  const el = h("iframe", {
    class: "pluginframe",
    hidden: "",
    title: p.displayName,
    src: app.url,
    referrerpolicy: "no-referrer",
    sandbox: "allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals",
    allow: "clipboard-write; fullscreen",
  });
  /** @type {MountedFrame} */
  const m = {
    key: p.key, host: p.host, id: p.id, el, origin: app.origin, server: res.server || "",
    toolResult: res.toolResult ?? null, initialized: false, openedAt: Date.now(),
    webAppUrl: app.url, externalUrl: app.externalUrl || app.url, webAppTimer: undefined, refreshing: false,
  };
  m.webAppTimer = setTimeout(() => {
    if (frameCache.get(p.key) !== m) return;
    const shown = isCurrentTarget(m);
    if (shown) toast(`${p.displayName} did not load here: showing its small page`);
    dropFrame(p.key);
    const fallback = mountPageFrame(p, res, false);
    if (shown) revealFrame(p, fallback);
  }, WEB_APP_WAIT_MS);
  dropFrame(p.key);
  $("#pluginbody").append(el);
  frameCache.set(p.key, m);
  evictExcessFrames(p.key);
  return m;
}

/** @param {Plugin} p @param {OpenAnswer} res @param {boolean} restart */
function mountPageFrame(p, res, restart) {
  const el = h("iframe", {
    class: "pluginframe",
    hidden: "",
    title: p.displayName,
    src: pageFrameSrc(p, res, restart),
    sandbox: "allow-scripts allow-forms allow-downloads allow-popups",
  });
  /** @type {MountedFrame} */
  const m = {
    key: p.key, host: p.host, id: p.id, el, origin: "", server: res.server || "",
    toolResult: res.toolResult ?? null, initialized: false, openedAt: Date.now(),
    webAppUrl: "", externalUrl: "", webAppTimer: undefined, refreshing: false,
  };
  dropFrame(p.key);
  $("#pluginbody").append(el);
  frameCache.set(p.key, m);
  evictExcessFrames(p.key);
  return m;
}

/** @param {WebApp} app @returns {Promise<WebApp>} */
async function resolveAppUrl(app) {
  const Tunnel = window.Capacitor?.Plugins.Tunnel;
  if (Tunnel && app.peerKey && app.mirrorPort && app.enterPath) {
    try {
      const opened = await Tunnel.open({ key: app.peerKey });
      if (typeof opened?.port === "number") {
        const origin = `http://s${app.mirrorPort}.localhost:${opened.port}`;
        return { ...app, url: `${origin}${app.enterPath}`, origin };
      }
    } catch { return app; }
  }
  return app;
}
/** @param {Plugin} p @param {OpenAnswer} res @param {boolean} restart */
async function createMountedFrame(p, res, restart) {
  if (res.webApp) {
    const app = await resolveAppUrl(res.webApp);
    if (app.origin !== location.origin) return mountWebAppFrame(p, res, app);
  }
  return mountPageFrame(p, res, restart);
}

/** @param {Plugin} p @param {MountedFrame} m @param {OpenAnswer} fresh */
async function applyFresh(p, m, fresh) {
  m.openedAt = Date.now();
  m.server = fresh.server || m.server;
  m.toolResult = fresh.toolResult ?? m.toolResult;
  if (!m.webAppUrl && fresh.webApp) {
    const app = await resolveAppUrl(fresh.webApp);
    if (app.origin !== location.origin) {
      const upgraded = mountWebAppFrame(p, fresh, app);
      if (isCurrentTarget(upgraded)) revealFrame(p, upgraded);
      return;
    }
  }
  if (m.initialized && fresh.toolResult) {
    postToFrame(m, { method: "ui/notifications/tool-result", params: fresh.toolResult });
  }
}
/** @param {Plugin} p @param {MountedFrame} m */
async function refreshMounted(p, m) {
  if (m.refreshing) return;
  m.refreshing = true;
  try {
    /** @type {OpenAnswer} */
    const fresh = await api("POST", pluginUrl(p, "open"), { fresh: false });
    if (frameCache.get(p.key) === m && isExtUi(findPlugin(p.key))) await applyFresh(p, m, fresh);
  } catch (err) {
    if (isCurrentTarget(m)) toast(`Could not refresh ${p.displayName}: ${errText(err)}`);
  } finally {
    m.refreshing = false;
  }
}

/** @param {Plugin} p @param {boolean} restart @returns {Promise<OpenAnswer>} */
async function requestOpen(p, restart) {
  if (restart) await api("POST", pluginUrl(p, "stop")).catch(() => undefined);
  return api("POST", pluginUrl(p, "open"), restart ? { fresh: true } : { fast: true });
}
/** Whether the user went elsewhere while a plugin was opening. @param {number} seq */
const leftPlugin = (seq) => seq !== activeOpenSeq || S.pane.k !== "plugin" || S.view !== "term";

/** @param {Plugin} p @param {OpenAnswer} res @param {boolean} restart @param {number} seq */
async function showOpenedFrame(p, res, restart, seq) {
  const m = await createMountedFrame(p, res, restart);
  if (leftPlugin(seq) || !isExtUi(findPlugin(p.key))) return;
  revealFrame(p, m);
  if (res.cached) void refreshMounted(p, m);
}
/** @param {string} key @param {boolean} [restart] */
async function mountPluginApp(key, restart = false) {
  const p = findPlugin(key);
  if (!p?.enabled) { hidePlugin(); return; }
  const seq = ++activeOpenSeq;
  activePluginId = p.key;
  lastPluginId = p.key;
  if (restart) dropFrame(p.key);
  hideAllFrames();
  showPluginHead(p);
  $("#pluginout").hidden = true;
  showPluginMsg(h("div", { class: "pluginloading" }, `Starting ${p.displayName}…`));
  try {
    const res = await requestOpen(p, restart);
    if (leftPlugin(seq) || !isExtUi(findPlugin(p.key))) return;
    await showOpenedFrame(p, res, restart, seq);
  } catch (err) {
    if (leftPlugin(seq)) return;
    showPluginMsg(h("div", { class: "pluginerr" },
      h("p", {}, `Could not open ${p.displayName}: ${errText(err)}`),
      h("button", { type: "button", class: "ghost small", onclick: () => void mountPluginApp(p.key, true) }, "Retry")));
  }
}

/** @param {string} key */
function openPluginApp(key) {
  const p = findPlugin(key);
  if (p?.enabled) showPlugin(p.key);
  else hidePlugin();
}

/** @param {string} key @param {boolean} enabled */
async function togglePlugin(key, enabled) {
  const p = findPlugin(key);
  if (!p) return;
  try {
    await api("POST", pluginUrl(p, "toggle"), { enabled });
    if (!enabled) dropPluginState(p);
    await loadPlugins();
  } catch (err) {
    toast(errText(err) || "Could not update plugin");
  }
}

/** @param {Plugin} p */
function dropPluginState(p) {
  dropFrame(p.key);
  if (activePluginId !== p.key && lastPluginId !== p.key) return;
  activeOpenSeq += 1;
  const wasActive = activePluginId === p.key;
  forgetActive();
  if (wasActive) hidePlugin();
}
/** @param {Plugin} p @param {HTMLButtonElement} btn */
async function removePlugin(p, btn) {
  btn.disabled = true;
  try {
    await api("DELETE", `${hostBase(p.host)}/api/plugins/${encodeURIComponent(p.id)}`);
    dropPluginState(p);
    if (S.prefs.plugins && Object.hasOwn(S.prefs.plugins, p.id)) {
      await api("PUT", "/api/settings", { plugins: { [p.id]: null } }).catch(() => undefined);
    }
    await loadPlugins();
    toast(`Removed ${p.displayName}`);
  } catch (err) {
    toast(errText(err) || "Could not remove plugin");
  } finally {
    if (btn.isConnected) btn.disabled = false;
  }
}
/** @param {Plugin} p */
function pluginRemoveBtn(p) {
  if (p.builtin || p.removable === false) return "";
  const btn = h("button", { type: "button", class: "ghost small danger" }, "Remove");
  btn.onclick = () => {
    if (!confirmTwice(btn, "Remove?")) return;
    void removePlugin(p, btn);
  };
  return btn;
}
function renderSettingsPlugins() {
  const box = $("#setplugins");
  const listed = pluginList.filter(isListed);
  if (!listed.length) {
    box.replaceChildren(h("small", { class: "sethint" }, "no plugins found in ~/.gemini/config/plugins or ~/.config/deck/plugins"));
    return;
  }
  box.replaceChildren(...listed.map((p) => {
    const chk = h("input", { type: "checkbox", ...(p.enabled ? { checked: "" } : {}) });
    chk.onchange = () => void togglePlugin(p.key, chk.checked);
    return h("div", { class: "setplugin" },
      pluginLogo(p, "pluginlogo small"),
      h("div", { class: "setplugininfo" },
        h("div", { class: "setpluginhead" },
          h("b", {}, p.displayName),
          p.version ? h("span", { class: "pluginver" }, `v${p.version}`) : "",
          hostTag(p, "pluginver")),
        h("small", { class: "sethint" }, p.description || pluginBadges(p).join(" · "))),
      p.enabled && p.hasUi ? h("button", {
        type: "button",
        class: "ghost small",
        onclick: () => { $("#settings").close(); openPluginApp(p.key); },
      }, "Open") : "",
      pluginRemoveBtn(p),
      h("label", { class: "setplugintog", title: p.enabled ? "Disable plugin" : "Enable plugin" }, chk));
  }));
}
function syncAddPluginHosts() {
  const sel = $("#pluginaddhost");
  const wrap = $("#pluginaddhostwrap");
  const names = hostList.length ? hostList.map((x) => x.name) : [HOME_HOST];
  const online = new Set(S.hostsSeen.filter((x) => x.online !== false).map((x) => x.name));
  const choices = names.filter((n) => n === HOME_HOST || online.has(n) || !S.hostsSeen.length);
  sel.replaceChildren(...choices.map((n) => h("option", { value: n === HOME_HOST ? "" : n }, n)));
  sel.value = "";
  wrap.hidden = choices.length < 2;
}
function closeAddPluginBox() {
  $("#pluginaddbox").hidden = true;
  $("#pluginaddbtn").hidden = false;
  $("#pluginaddsrc").value = "";
  $("#pluginaddid").value = "";
  $("#pluginadderr").textContent = "";
}
function openAddPluginBox() {
  syncAddPluginHosts();
  $("#pluginadderr").textContent = "";
  $("#pluginaddbtn").hidden = true;
  $("#pluginaddbox").hidden = false;
  $("#pluginaddsrc").focus();
}
async function submitAddPlugin() {
  const source = $("#pluginaddsrc").value.trim();
  const id = $("#pluginaddid").value.trim();
  const err = $("#pluginadderr");
  if (!source) { err.textContent = "Enter a folder path or Git URL"; return; }
  const host = $("#pluginaddhost").value.trim();
  const go = $("#pluginaddgo");
  go.disabled = true;
  err.textContent = "";
  try {
    /** @type {{ plugin?: PluginInfo }} */
    const res = await api("POST", `${hostBase(host)}/api/plugins/add`, id ? { source, id } : { source });
    await loadPlugins();
    closeAddPluginBox();
    toast(`Added ${res.plugin?.displayName || id || source}`);
  } catch (e) {
    err.textContent = errText(e) || "Could not add plugin";
  } finally {
    go.disabled = false;
  }
}
$("#pluginaddbtn").addEventListener("click", openAddPluginBox);
$("#pluginaddcancel").addEventListener("click", closeAddPluginBox);
$("#pluginaddgo").addEventListener("click", () => void submitAddPlugin());
for (const el of [$("#pluginaddsrc"), $("#pluginaddid")]) {
  el.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    void submitAddPlugin();
  });
}

/** @param {string[] | null} [hostNames] */
async function loadPlugins(hostNames = null) {
  if (hostNames) knownPluginHosts = hostNames.filter(Boolean);
  const offline = new Set(S.hostsSeen.filter((x) => x.online === false).map((x) => x.name));
  const peers = [...new Set([...knownPluginHosts, ...S.hostsSeen.map((x) => x.name)])]
    .filter((name) => name && name !== HOME_HOST && !offline.has(name));
  const hosts = [HOME_HOST, ...peers];
  const seq = ++loadSeq;
  /** @type {Map<string, PluginInfo[]>} */
  const byHost = new Map();
  const commit = () => {
    if (byHost.has(HOME_HOST)) pluginsLoadedFromServer = true;
    if (!byHost.has(HOME_HOST) && pluginList.length) return;
    /** @type {Map<string, Plugin[]>} */
    const prevByHost = new Map();
    for (const p of pluginList) {
      const list = prevByHost.get(p.host) ?? [];
      list.push(p);
      prevByHost.set(p.host, list);
    }
    const next = hosts.flatMap((host) => {
      if (byHost.has(host)) {
        return (byHost.get(host) ?? [])
          .filter((p) => host === HOME_HOST || !p.builtin)
          .map((p) => ({ ...p, host, key: host === HOME_HOST ? p.id : `${host}/${p.id}` }));
      }
      return prevByHost.get(host) ?? [];
    });
    const responded = new Set(byHost.keys());
    const sig = JSON.stringify(next);
    if (sig === lastRenderedSig) {
      if (byHost.has(HOME_HOST)) syncPages(pluginList.filter(isPage));
      pruneFrames(responded);
      return;
    }
    lastRenderedSig = sig;
    pluginList = next;
    writeJson(PLUGINS_CACHE_KEY, next);
    if (byHost.has(HOME_HOST)) syncPages(pluginList.filter(isPage));
    pruneFrames(responded);
    renderPluginViewTabs();
    renderSettingsPlugins();
  };
  await Promise.allSettled(hosts.map((host) => limit(async () => {
    /** @type {{ plugins?: PluginInfo[] }} */
    const res = await api("GET", `${hostBase(host)}/api/plugins`);
    if (seq !== loadSeq) return;
    byHost.set(host, Array.isArray(res.plugins) ? res.plugins : []);
    commit();
  })));
  scheduleAutoWarm();
}

if (pluginList.length) renderPluginViewTabs();

$("#pluginwide").addEventListener("click", () => {
  setPluginWide(!pluginWide);
});
/** Another device may have turned a plugin on or off. */
onEvent("prefs", () => {
  const now = JSON.stringify(S.prefs.plugins ?? {}), first = !shownPrefs;
  if (now === shownPrefs) return;
  shownPrefs = now;
  if (!first) void loadPlugins();
});

$("#pluginreload").addEventListener("click", () => {
  if (!activePluginId) return;
  const p = findPlugin(activePluginId);
  if (!p?.enabled) { hidePlugin(); return; }
  const shown = S.pane.k === "plugin";
  dropFrame(p.key);
  showPlugin(p.key);
  if (shown) void mountPluginApp(p.key, true);
});
$("#pluginstop").addEventListener("click", () => void stopActivePlugin());
async function stopActivePlugin() {
  if (!activePluginId) return;
  activeOpenSeq += 1;
  const p = findPlugin(activePluginId);
  dropFrame(activePluginId);
  forgetActive();
  hidePlugin();
  if (p) await api("POST", pluginUrl(p, "stop")).catch(() => undefined);
  await loadPlugins();
  toast("Plugin stopped");
}

export { enterPlugin, leavePlugin, loadPlugins, rethemePlugins, syncPluginTabs };
