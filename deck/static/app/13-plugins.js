// ---- Plugins: Antigravity-compatible plugin discovery, per-plugin view tabs, built-in Shelf plugin, and MCP Apps host ----
import {
  $, HOME_HOST, api, boardOn, codeOn, fit, h, hostBase, hostsSeen, pluginsOn, popMenu, reviewOn, setPluginsOn, shownTheme, toast, uiZoom, view, wide,
} from "./01-core.js";
import { ensureNavIcons, screenOn, setBoard, setScreen, show, syncMobTitle, syncSplit } from "./02-prefs.js";
import { editInBox } from "./09-composer.js";
import { loadShelf, shelfOpen } from "./10-shelf.js";
import { openLink, setReviewPane, setWeb, webOn } from "./11-review.js";
import { setCode } from "./12-code.js";

const MCP_APPS_PROTOCOL = "2026-01-26";
const PROXIED_METHODS = new Set([
  "tools/list",
  "tools/call",
  "resources/list",
  "resources/templates/list",
  "resources/read",
  "prompts/list",
  "prompts/get",
  "ping",
]);

let pluginList = [];
let knownPluginHosts = [];
let loadSeq = 0;
let activePluginId = "";
let activeServer = "";
let activeToolResult = null;
let activeIframe = null;
let activeIframeFor = "";
let activeOpenSeq = 0;

const activePlugin = () => activePluginId;
const pluginKey = (p) => (p.builtin ? p.id : (p.host && p.host !== HOME_HOST ? `${p.host}/${p.id}` : p.id));
const pluginApiBase = (p) => hostBase(p?.host || HOME_HOST);
const findPlugin = (key) => (key ? (pluginList.find((x) => x.key === key) || pluginList.find((x) => x.id === key) || null) : null);

function pluginLogo(p, cls = "pluginlogo") {
  if (p.hasLogo) {
    return h("img", { class: cls, src: `${pluginApiBase(p)}/api/plugins/${encodeURIComponent(p.id)}/logo`, alt: "", loading: "lazy" });
  }
  const ch = (p.displayName || p.name || p.id || "P").trim()[0]?.toUpperCase() || "P";
  return h("span", { class: `${cls} pluginfallback`, "aria-hidden": "true" }, ch);
}

function hostStyleVariables() {
  const cs = getComputedStyle(document.documentElement);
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

function postToActive(msg) {
  try {
    activeIframe?.contentWindow?.postMessage(msg, "*");
  } catch { /* iframe detached */ }
}

function rethemePlugins() {
  if (!activeIframe) return;
  postToActive({
    jsonrpc: "2.0",
    method: "ui/notifications/host-context-changed",
    params: { theme: shownTheme(), styles: { variables: hostStyleVariables() } },
  });
}

window.addEventListener("message", async (ev) => {
  if (!activeIframe || ev.source !== activeIframe.contentWindow) return;
  const msg = ev.data;
  if (!msg || typeof msg !== "object" || msg.jsonrpc !== "2.0") return;
  const { id, method, params } = msg;
  const hasId = id !== undefined && id !== null;
  const reply = (result) => { if (hasId) postToActive({ jsonrpc: "2.0", id, result }); };
  const fail = (code, message) => { if (hasId) postToActive({ jsonrpc: "2.0", id, error: { code, message } }); };

  if (method === "ui/initialize") {
    reply({
      protocolVersion: MCP_APPS_PROTOCOL,
      hostInfo: { name: "Deck", version: "1.0" },
      hostCapabilities: {
        openLinks: {},
        serverTools: {},
        serverResources: {},
        logging: {},
        message: { text: {} },
      },
      hostContext: buildHostContext(),
    });
    return;
  }
  if (method === "ui/notifications/initialized") {
    if (activeToolResult) {
      postToActive({
        jsonrpc: "2.0",
        method: "ui/notifications/tool-result",
        params: activeToolResult,
      });
    }
    return;
  }
  if (method === "ui/open-link") {
    const url = params?.url;
    if (typeof url === "string" && /^https?:\/\//i.test(url)) {
      openLink(url);
      reply({});
    } else {
      reply({ isError: true });
    }
    return;
  }
  if (method === "ui/request-display-mode") {
    reply({ mode: params?.mode || "inline" });
    return;
  }
  if (method === "ui/update-model-context" || method === "ui/notifications/size-changed" || method === "notifications/message") {
    reply({});
    return;
  }
  if (method === "ui/message") {
    const blocks = Array.isArray(params?.content) ? params.content : [];
    const text = blocks.filter((b) => b?.type === "text" && b.text).map((b) => b.text).join("\n").trim();
    if (text) {
      editInBox(text);
      toast("Message placed in chat box");
    }
    reply({});
    return;
  }
  if (method === "ping") {
    reply({});
    return;
  }
  if (method && PROXIED_METHODS.has(method)) {
    const p = findPlugin(activePluginId);
    const srv = activeServer;
    if (!p || p.builtin) { fail(-32000, "No active MCP plugin"); return; }
    const pkey = p.key;
    try {
      const res = await api("POST", `${pluginApiBase(p)}/api/plugins/${encodeURIComponent(p.id)}/rpc`, {
        method,
        params: params && typeof params === "object" ? params : {},
        ...(srv ? { server: srv } : {}),
      });
      if (pkey !== activePluginId) return;
      if (res?.error) fail(res.error.code ?? -32000, res.error.message || "Plugin error");
      else reply(res?.result ?? {});
    } catch (err) {
      if (pkey === activePluginId) fail(-32000, err.message || "RPC failed");
    }
    return;
  }
  if (hasId && method) {
    fail(-32601, `Unsupported host method: ${method}`);
  }
});

function savePluginState() {
  try {
    localStorage.setItem("deck-plugins", JSON.stringify({ on: pluginsOn, id: activePluginId }));
  } catch { /* fine */ }
}

function extUiPlugins() {
  return pluginList.filter((p) => p.enabled && p.hasUi && !p.builtin);
}

function syncPluginTabs() {
  const ext = extUiPlugins();
  const activeExt = pluginsOn && view === "term" ? ext.find((p) => p.key === activePluginId) : null;
  const drop = $("#plugindropbtn");
  if (drop) {
    drop.classList.toggle("on", !!activeExt);
    const label = drop.querySelector(".tl");
    if (label) label.textContent = activeExt ? activeExt.displayName : "Plugins";
  }
  syncMobTitle();
}

function openPluginsMenu(btn) {
  const ext = extUiPlugins();
  if (!ext.length) return;
  const r = btn.getBoundingClientRect();
  const menu = popMenu(r.left, r.bottom + 4, (item) => ext.map((p) => {
    const isOn = pluginsOn && view === "term" && activePluginId === p.key;
    const el = item("", () => {
      setPlugins(true, p.key);
      show("term");
    });
    el.className = `pluginmenuitem${isOn ? " on" : ""}`;
    el.replaceChildren(
      pluginLogo(p, "plugintabicon"),
      h("span", { class: "pluginmenuname" }, p.displayName),
      p.host && p.host !== HOME_HOST ? h("span", { class: "pluginmenuhost" }, p.host) : "",
      isOn ? h("span", { class: "pluginmenucheck", "aria-hidden": "true" }, "✓") : "");
    return el;
  }), btn);
  if (menu && r.bottom > window.innerHeight - 140) {
    const mr = menu.getBoundingClientRect();
    menu.style.top = `${Math.max(8, r.top - mr.height - 8) / uiZoom()}px`;
  }
}

function renderPluginViewTabs() {
  const nav = $(".tabbar");
  if (!nav) return;
  for (const old of nav.querySelectorAll("button.plugintabbtn, #plugindropbtn")) old.remove();
  const uiPlugins = pluginList.filter((p) => p.enabled && p.hasUi);
  const nativePlugins = uiPlugins.filter((p) => p.builtin);
  const extPlugins = uiPlugins.filter((p) => !p.builtin);

  const codeAnchor = $("#codetab") || $("#screentab") || nav.querySelector('button[data-view="board"]');
  for (const p of nativePlugins) {
    const btn = h("button", {
      type: "button",
      "data-view": `plugin:${p.key}`,
      "data-plugin": p.key,
      class: `plugintabbtn${pluginsOn && view === "term" && activePluginId === p.key ? " on" : ""}`,
      title: p.description || p.displayName,
    }, h("span", { class: "tl" }, p.displayName));
    nav.insertBefore(btn, codeAnchor || null);
  }

  if (extPlugins.length) {
    const dropAnchor = $("#screentab") || nav.querySelector('button[data-view="board"]');
    const drop = h("button", {
      type: "button",
      id: "plugindropbtn",
      class: "plugindropbtn",
      "aria-haspopup": "menu",
      title: "Plugins",
      onclick: (e) => { e.stopPropagation(); openPluginsMenu(e.currentTarget); },
    }, h("span", { class: "tl" }, "Plugins"), h("span", { class: "plugindropcaret", "aria-hidden": "true" }, "▾"));
    nav.insertBefore(drop, dropAnchor || null);
  }
  ensureNavIcons();
  syncPluginTabs();
}

function setPlugins(on, pid = "") {
  if (on) {
    const enabledUi = pluginList.filter((p) => p.enabled && p.hasUi);
    const req = pid ? findPlugin(pid) : null;
    const cur = activePluginId ? findPlugin(activePluginId) : null;
    const chosen = (req && req.enabled && req.hasUi) ? req.key
      : (cur && cur.enabled && cur.hasUi) ? cur.key
        : (enabledUi[0]?.key || "");
    if (!chosen) {
      setPluginsOn(false);
      setReviewPane(false);
      $("#app").classList.remove("plugging");
      $("#pluginpane").hidden = true;
      $("#shelf").hidden = true;
      syncSplit();
      syncPluginTabs();
      savePluginState();
      return;
    }
    activePluginId = chosen;
  }
  setPluginsOn(on);
  if (on && codeOn) setCode(false);
  if (on && screenOn) { setScreen(false); window.deckScreen?.onShow("term"); }
  if (on && boardOn) setBoard(false);
  $("#app").classList.toggle("plugging", on);
  if (!on) {
    setReviewPane(false);
    $("#pluginpane").hidden = true;
    $("#shelf").hidden = true;
  } else if (activePluginId === "shelf") {
    $("#pluginpane").hidden = true;
    setReviewPane(wide.matches);
    $("#shelf").hidden = false;
    $("#shelf").classList.toggle("shut", wide.matches ? !shelfOpen : false);
    loadShelf();
  } else {
    setReviewPane(false);
    $("#shelf").hidden = true;
    $("#pluginpane").hidden = false;
    if (activeIframeFor !== activePluginId || !activeIframe) {
      mountPluginApp(activePluginId);
    }
  }
  syncSplit();
  syncPluginTabs();
  savePluginState();
  fit?.fit();
}

function pluginBadges(p) {
  const badges = [];
  if (p.builtin) badges.push("Built-in");
  if (p.hasUi && !p.builtin) badges.push("App");
  if (p.hasMcp) badges.push("MCP");
  if (p.skills?.length) badges.push(`${p.skills.length} skill${p.skills.length === 1 ? "" : "s"}`);
  if (p.rules?.length) badges.push(`${p.rules.length} rule${p.rules.length === 1 ? "" : "s"}`);
  if (p.hasHooks) badges.push("Hooks");
  if (p.running) badges.push("Running");
  return badges;
}

async function mountPluginApp(pid, { forceReload = false } = {}) {
  const p = findPlugin(pid);
  if (!p || !p.enabled) {
    setPlugins(false);
    show("term");
    return;
  }
  const base = pluginApiBase(p);
  const seq = ++activeOpenSeq;
  activePluginId = p.key;
  activeToolResult = null;
  activeIframe = null;
  activeIframeFor = "";
  savePluginState();
  const titleEl = $("#plugintitle");
  if (titleEl) {
    titleEl.replaceChildren(
      pluginLogo(p, "plugintabicon"),
      h("span", {}, p.displayName),
      p.host && p.host !== HOME_HOST ? h("span", { class: "pluginver" }, p.host) : "");
  }
  $("#pluginreload").hidden = false;
  $("#pluginstop").hidden = false;
  const body = $("#pluginbody");
  body.replaceChildren(h("div", { class: "pluginloading" }, `Starting ${p.displayName}…`));
  try {
    if (forceReload) {
      await api("POST", `${base}/api/plugins/${encodeURIComponent(p.id)}/stop`).catch(() => {});
    }
    const res = await api("POST", `${base}/api/plugins/${encodeURIComponent(p.id)}/open`, {});
    if (seq !== activeOpenSeq) return;
    activeServer = res.server || "";
    activeToolResult = res.toolResult || null;
    const qs = new URLSearchParams();
    if (res.server) qs.set("server", res.server);
    if (res.resourceUri) qs.set("uri", res.resourceUri);
    qs.set("t", String(Date.now()));
    const iframe = h("iframe", {
      class: "pluginframe",
      title: p.displayName,
      src: `${base}/api/plugins/${encodeURIComponent(p.id)}/ui?${qs.toString()}`,
      sandbox: "allow-scripts allow-forms allow-downloads allow-popups",
    });
    activeIframe = iframe;
    activeIframeFor = p.key;
    body.replaceChildren(iframe);
  } catch (err) {
    if (seq !== activeOpenSeq) return;
    body.replaceChildren(h("div", { class: "pluginerr" },
      h("p", {}, `Could not open ${p.displayName}: ${err.message}`),
      h("button", { type: "button", class: "ghost small", onclick: () => mountPluginApp(p.key, { forceReload: true }) }, "Retry")));
  }
}

async function openPluginApp(pid, { forceReload = false } = {}) {
  const p = findPlugin(pid);
  if (!p || !p.enabled) {
    setPlugins(false);
    show("term");
    return;
  }
  if (p.key === "shelf") {
    setPlugins(true, "shelf");
    show("term");
    return;
  }
  if (forceReload) {
    activeIframeFor = "";
    activeIframe = null;
  }
  const already = pluginsOn && activePluginId === p.key;
  setPlugins(true, p.key);
  show("term");
  if (already && forceReload) mountPluginApp(p.key, { forceReload: true });
}

async function togglePlugin(pid, enabled) {
  const p = findPlugin(pid);
  if (!p) return;
  try {
    await api("POST", `${pluginApiBase(p)}/api/plugins/${encodeURIComponent(p.id)}/toggle`, { enabled });
    if (!enabled && activePluginId === p.key) {
      activePluginId = "";
      activeServer = "";
      activeToolResult = null;
      activeIframe = null;
      activeIframeFor = "";
      setPlugins(false);
      show("term");
    }
    await loadPlugins();
  } catch (err) {
    toast(err.message || "Could not update plugin");
  }
}

function renderSettingsPlugins() {
  const box = $("#setplugins");
  if (!box) return;
  if (!pluginList.length) {
    box.replaceChildren(h("small", { class: "sethint" }, "no plugins found in ~/.gemini/config/plugins or ~/.config/deck/plugins"));
    return;
  }
  box.replaceChildren(...pluginList.map((p) => {
    const chk = h("input", { type: "checkbox", ...(p.enabled ? { checked: "" } : {}) });
    chk.onchange = () => togglePlugin(p.key, chk.checked);
    return h("div", { class: "setplugin" },
      pluginLogo(p, "pluginlogo small"),
      h("div", { class: "setplugininfo" },
        h("div", { class: "setpluginhead" },
          h("b", {}, p.displayName),
          p.version ? h("span", { class: "pluginver" }, `v${p.version}`) : "",
          p.host && p.host !== HOME_HOST ? h("span", { class: "pluginver" }, p.host) : ""),
        h("small", { class: "sethint" }, p.description || pluginBadges(p).join(" · "))),
      p.enabled && p.hasUi ? h("button", {
        type: "button",
        class: "ghost small",
        onclick: () => { $("#settings")?.close(); openPluginApp(p.key); },
      }, "Open") : "",
      h("label", { class: "setplugintog", title: p.enabled ? "Disable plugin" : "Enable plugin" }, chk));
  }));
}

async function loadPlugins(hostNames = null) {
  if (Array.isArray(hostNames)) knownPluginHosts = hostNames.filter(Boolean);
  const offline = new Set((hostsSeen || []).filter((x) => x.online === false).map((x) => x.name));
  const peers = [...new Set([
    ...knownPluginHosts,
    ...(hostsSeen || []).map((x) => x.name),
  ])].filter((name) => name && name !== HOME_HOST && !offline.has(name));
  const hosts = [HOME_HOST, ...peers];
  const seq = ++loadSeq;
  const byHost = new Map();
  const commit = () => {
    if (seq !== loadSeq) return;
    const merged = [];
    for (const host of hosts) {
      const list = byHost.get(host);
      if (!list) continue;
      for (const p of list) {
        if (host !== HOME_HOST && p.builtin) continue;
        const item = { ...p, host };
        item.key = pluginKey(item);
        merged.push(item);
      }
    }
    pluginList = merged;
    renderPluginViewTabs();
    renderSettingsPlugins();
  };
  await Promise.allSettled(hosts.map(async (host) => {
    const res = await api("GET", `${hostBase(host)}/api/plugins`);
    if (seq !== loadSeq) return;
    byHost.set(host, Array.isArray(res?.plugins) ? res.plugins : []);
    commit();
  }));
  return pluginList;
}

$("#pluginreload")?.addEventListener("click", () => {
  if (activePluginId && activePluginId !== "shelf") openPluginApp(activePluginId, { forceReload: true });
});
$("#pluginstop")?.addEventListener("click", async () => {
  if (!activePluginId || activePluginId === "shelf") return;
  const p = findPlugin(activePluginId);
  if (p) await api("POST", `${pluginApiBase(p)}/api/plugins/${encodeURIComponent(p.id)}/stop`).catch(() => {});
  activePluginId = "";
  activeServer = "";
  activeToolResult = null;
  activeIframe = null;
  activeIframeFor = "";
  setPlugins(false);
  show("term");
  await loadPlugins();
  toast("Plugin stopped");
});

export { activePlugin, loadPlugins, openPluginApp, pluginList, renderSettingsPlugins, rethemePlugins, setPlugins, syncPluginTabs };
