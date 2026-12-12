// @ts-check
// ---- Plugins: Antigravity-compatible plugin discovery, per-plugin view tabs, built-in Shelf plugin, and MCP Apps host ----
import {
  $, api, errText, h, HOME_HOST, hostBase, limit, popMenu, S, shownTheme, toast, wide,
} from "./01-core.js";
import { setPane, show } from "./02-prefs.js";
import { editInBox } from "./09-composer.js";
import { openLink } from "./11-review.js";

// One entry of GET /api/plugins (deck/plugins.py), and the page's copy with the host it came from.
/** @typedef {{ id: string; name: string; displayName: string; version: string; description: string; enabled: boolean; builtin?: boolean; hasLogo: boolean; hasMcp: boolean; hasUi: boolean; hasHooks: boolean; running: boolean; skills: string[]; rules: string[] }} PluginInfo */
/** @typedef {PluginInfo & { host: string; key: string }} Plugin */
/** @typedef {{ server?: string; resourceUri?: string; toolResult?: unknown }} OpenAnswer */
/** @typedef {{ result?: unknown; error?: { code?: number; message?: string } }} RpcAnswer */

const MCP_APPS_PROTOCOL = "2026-01-26";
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
let pluginList = [];
/** @type {string[]} */
let knownPluginHosts = [];
let loadSeq = 0;
let activePluginId = "";
let activeServer = "";
/** @type {unknown} */
let activeToolResult = null;
/** @type {{ key: string; el: HTMLIFrameElement } | null} */
let frame = null;
let activeOpenSeq = 0;

/** @param {unknown} v @returns {v is Record<string, unknown>} */
const isRecord = (v) => typeof v === "object" && v !== null;
/** @param {Plugin} p @param {string} what */
const pluginUrl = (p, what) => `${hostBase(p.host)}/api/plugins/${encodeURIComponent(p.id)}/${what}`;
/** @param {string} key */
const findPlugin = (key) => (key ? (pluginList.find((x) => x.key === key) || pluginList.find((x) => x.id === key) || null) : null);
/** @param {Plugin | null} p @returns {p is Plugin} */
const isExtUi = (p) => !!p && p.enabled && p.hasUi && !p.builtin;
const extUiPlugins = () => pluginList.filter(isExtUi);
/** @param {Plugin} p @param {string} cls */
const hostTag = (p, cls) => (p.host !== HOME_HOST ? h("span", { class: cls }, p.host) : "");

function forgetActive() {
  activePluginId = "";
  activeServer = "";
  activeToolResult = null;
  frame = null;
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

/** @param {Record<string, unknown>} msg */
function postToActive(msg) {
  frame?.el.contentWindow?.postMessage({ jsonrpc: "2.0", ...msg }, "*");
}

function rethemePlugins() {
  if (!frame) return;
  postToActive({
    method: "ui/notifications/host-context-changed",
    params: { theme: shownTheme(), styles: { variables: hostStyleVariables() } },
  });
}

/** @param {unknown} url */
function openAppLink(url) {
  if (typeof url !== "string" || !/^https?:\/\//i.test(url)) return { isError: true };
  void openLink(url);
  return {};
}

/** @param {unknown} content */
function placeAppMessage(content) {
  const blocks = Array.isArray(content) ? /** @type {unknown[]} */ (content) : [];
  const text = blocks.flatMap((b) => (isRecord(b) && b.type === "text" && typeof b.text === "string" && b.text ? [b.text] : []))
    .join("\n").trim();
  if (text) {
    editInBox(text);
    toast("Message placed in chat box");
  }
  return {};
}

/** @typedef {(params: Record<string, unknown>) => unknown} HostMethod */
// What the host answers itself, by method; the rest go to the plugin's MCP server (PROXIED_METHODS).
/** @type {Record<string, HostMethod>} */
const HOST_METHODS = {
  "ui/initialize": () => ({
    protocolVersion: MCP_APPS_PROTOCOL,
    hostInfo: { name: "Deck", version: "1.0" },
    hostCapabilities: { openLinks: {}, serverTools: {}, serverResources: {}, logging: {}, message: { text: {} } },
    hostContext: buildHostContext(),
  }),
  "ui/open-link": (p) => openAppLink(p.url),
  "ui/request-display-mode": (p) => ({ mode: p.mode || "inline" }),
  "ui/update-model-context": () => ({}),
  "ui/notifications/size-changed": () => ({}),
  "notifications/message": () => ({}),
  "ui/message": (p) => placeAppMessage(p.content),
  "ping": () => ({}),
};

/** @typedef {{ reply: (result: unknown) => void; fail: (code: number, message: string) => void }} Answer */
/** @param {RpcAnswer} res @param {Answer} ans */
function relayRpc(res, ans) {
  if (res.error) ans.fail(res.error.code ?? -32000, res.error.message || "Plugin error");
  else ans.reply(res.result ?? {});
}

/** @param {string} method @param {Record<string, unknown>} params @param {Answer} ans */
async function proxyRpc(method, params, ans) {
  const p = findPlugin(activePluginId);
  if (!p || p.builtin) { ans.fail(-32000, "No active MCP plugin"); return; }
  const srv = activeServer, pkey = p.key;
  try {
    /** @type {RpcAnswer} */
    const res = await api("POST", pluginUrl(p, "rpc"), { method, params, ...(srv ? { server: srv } : {}) });
    if (pkey === activePluginId) relayRpc(res, ans);
  } catch (err) {
    if (pkey === activePluginId) ans.fail(-32000, errText(err) || "RPC failed");
  }
}

// A JSON-RPC call from the open plugin's iframe (MCP Apps); null for anything else.
/** @param {MessageEvent} ev */
function readAppCall(ev) {
  if (!frame || ev.source !== frame.el.contentWindow) return null;
  const msg = /** @type {unknown} */ (ev.data);
  if (!isRecord(msg) || msg.jsonrpc !== "2.0") return null;
  const method = typeof msg.method === "string" ? msg.method : "";
  return { id: msg.id, method, params: isRecord(msg.params) ? msg.params : {} };
}

/** @param {MessageEvent} ev */
function onAppMessage(ev) {
  const call = readAppCall(ev);
  if (!call) return;
  const { id, method, params } = call;
  const hasId = id !== undefined && id !== null;
  /** @type {Answer} */
  const ans = {
    reply: (result) => { if (hasId) postToActive({ id, result }); },
    fail: (code, message) => { if (hasId) postToActive({ id, error: { code, message } }); },
  };
  if (method === "ui/notifications/initialized") {
    if (activeToolResult) postToActive({ method: "ui/notifications/tool-result", params: activeToolResult });
  } else if (Object.hasOwn(HOST_METHODS, method)) {
    ans.reply(HOST_METHODS[method](params));
  } else if (PROXIED_METHODS.has(method)) {
    void proxyRpc(method, params, ans);
  } else if (method) {
    ans.fail(-32601, `Unsupported host method: ${method}`);
  }
}
window.addEventListener("message", onAppMessage);

function syncPluginTabs() {
  const activeExt = S.pane.k === "plugin" && S.view === "term" ? extUiPlugins().find((p) => p.key === activePluginId) : null;
  const drop = $("#plugindropbtn");
  if (!drop) return;
  drop.classList.toggle("on", !!activeExt);
  const label = drop.querySelector(".tl");
  if (label) label.textContent = activeExt ? activeExt.displayName : "Plugins";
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

/** @param {HTMLElement} btn */
function openPluginsMenu(btn) {
  const ext = extUiPlugins();
  if (!ext.length) return;
  const r = btn.getBoundingClientRect();
  popMenu(r.left, r.bottom + 4, (item) => ext.map((p) => {
    const isOn = S.pane.k === "plugin" && S.view === "term" && activePluginId === p.key;
    const el = item("", () => showPlugin(p.key));
    el.className = `pluginmenuitem${isOn ? " on" : ""}`;
    el.replaceChildren(
      pluginLogo(p, "plugintabicon"),
      h("span", { class: "pluginmenuname" }, p.displayName),
      hostTag(p, "pluginmenuhost"),
      isOn ? h("span", { class: "pluginmenucheck", "aria-hidden": "true" }, "✓") : "");
    return el;
  }), btn);
}

/** @param {Plugin} p */
function nativeTab(p) {
  const isOn = S.view === "term" && ((p.key === "shelf" && S.pane.k === "review" && S.pane.shelf)
    || (S.pane.k === "plugin" && activePluginId === p.key));
  return h("button", {
    type: "button",
    "data-view": `plugin:${p.key}`,
    "data-plugin": p.key,
    class: `plugintabbtn${isOn ? " on" : ""}`,
    title: p.description || p.displayName,
  }, h("span", { class: "tl" }, p.displayName));
}

// Built-in plugins (the Shelf) get a tab before Code; the others share one Plugins menu before Web.
function renderPluginViewTabs() {
  const nav = $(".tabbar");
  if (!nav) return;
  for (const old of nav.querySelectorAll("button.plugintabbtn, #plugindropbtn")) old.remove();
  const uiPlugins = pluginList.filter((p) => p.enabled && p.hasUi);
  const nativePlugins = uiPlugins.filter((p) => p.builtin);
  for (const p of nativePlugins) nav.insertBefore(nativeTab(p), $("#codetab"));
  if (uiPlugins.some((p) => !p.builtin)) {
    const drop = h("button", {
      type: "button", id: "plugindropbtn", class: "plugindropbtn", "aria-haspopup": "menu", title: "Plugins",
    }, h("span", { class: "tl" }, "Plugins"), h("span", { class: "plugindropcaret", "aria-hidden": "true" }, "▾"));
    drop.onclick = (e) => { e.stopPropagation(); openPluginsMenu(drop); };
    nav.insertBefore(drop, $("#webtab"));
  }
  syncPluginTabs();
}

/** @param {string} pid */
function enterPlugin(pid) {
  const chosen = [findPlugin(pid), findPlugin(activePluginId)].find(isExtUi)?.key || extUiPlugins()[0]?.key || "";
  if (!chosen) {
    leavePlugin();
    S.pane = { k: "none" };
    return;
  }
  activePluginId = chosen;
  $("#app").classList.add("plugging");
  $("#pluginpane").hidden = false;
  if (frame?.key !== activePluginId) void mountPluginApp(activePluginId);
  syncPluginTabs();
}
function leavePlugin() {
  $("#app").classList.remove("plugging");
  $("#pluginpane").hidden = true;
  syncPluginTabs();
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

/** @param {Plugin} p @param {OpenAnswer} res */
function showAppFrame(p, res) {
  activeServer = res.server || "";
  activeToolResult = res.toolResult ?? null;
  const qs = new URLSearchParams();
  if (res.server) qs.set("server", res.server);
  if (res.resourceUri) qs.set("uri", res.resourceUri);
  qs.set("t", String(Date.now()));
  const el = h("iframe", {
    class: "pluginframe",
    title: p.displayName,
    src: `${pluginUrl(p, "ui")}?${qs.toString()}`,
    sandbox: "allow-scripts allow-forms allow-downloads allow-popups",
  });
  frame = { key: p.key, el };
  $("#pluginbody").replaceChildren(el);
}

// Start the plugin's MCP server (restart: stop it first) and show its app.
/** @param {string} key @param {boolean} [restart] */
async function mountPluginApp(key, restart = false) {
  const p = findPlugin(key);
  if (!p?.enabled) { hidePlugin(); return; }
  const seq = ++activeOpenSeq;
  forgetActive();
  activePluginId = p.key;
  $("#plugintitle").replaceChildren(pluginLogo(p, "plugintabicon"), h("span", {}, p.displayName), hostTag(p, "pluginver"));
  $("#pluginreload").hidden = false;
  $("#pluginstop").hidden = false;
  const body = $("#pluginbody");
  body.replaceChildren(h("div", { class: "pluginloading" }, `Starting ${p.displayName}…`));
  try {
    if (restart) await api("POST", pluginUrl(p, "stop")).catch(() => undefined); // a server that is not running is fine
    /** @type {OpenAnswer} */
    const res = await api("POST", pluginUrl(p, "open"), {});
    if (seq === activeOpenSeq) showAppFrame(p, res);
  } catch (err) {
    if (seq !== activeOpenSeq) return;
    body.replaceChildren(h("div", { class: "pluginerr" },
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
    if (!enabled && activePluginId === p.key) {
      forgetActive();
      hidePlugin();
    }
    await loadPlugins();
  } catch (err) {
    toast(errText(err) || "Could not update plugin");
  }
}

function renderSettingsPlugins() {
  const box = $("#setplugins");
  if (!pluginList.length) {
    box.replaceChildren(h("small", { class: "sethint" }, "no plugins found in ~/.gemini/config/plugins or ~/.config/deck/plugins"));
    return;
  }
  box.replaceChildren(...pluginList.map((p) => {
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
      h("label", { class: "setplugintog", title: p.enabled ? "Disable plugin" : "Enable plugin" }, chk));
  }));
}

// Each online host's plugins, in host order (this host first); a host's list shows as soon as it answers.
/** @param {string[] | null} [hostNames] the configured hosts, remembered for later calls */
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
    pluginList = hosts.flatMap((host) => (byHost.get(host) ?? [])
      .filter((p) => host === HOME_HOST || !p.builtin)
      .map((p) => ({ ...p, host, key: host === HOME_HOST ? p.id : `${host}/${p.id}` })));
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
}

$("#pluginreload").addEventListener("click", () => {
  if (!activePluginId) return;
  const p = findPlugin(activePluginId);
  if (!p?.enabled) { hidePlugin(); return; }
  const shown = S.pane.k === "plugin";
  if (!shown) frame = null;
  showPlugin(p.key);
  if (shown) void mountPluginApp(p.key, true);
});
$("#pluginstop").addEventListener("click", () => void stopActivePlugin());
async function stopActivePlugin() {
  if (!activePluginId) return;
  const p = findPlugin(activePluginId);
  if (p) await api("POST", pluginUrl(p, "stop")).catch(() => undefined); // already stopped is fine
  forgetActive();
  hidePlugin();
  await loadPlugins();
  toast("Plugin stopped");
}

export { enterPlugin, leavePlugin, loadPlugins, rethemePlugins, syncPluginTabs };
