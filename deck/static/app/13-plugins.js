// ---- Plugins: Antigravity-compatible plugin discovery, per-plugin view tabs, built-in Shelf plugin, and MCP Apps host ----
import {
  $, api, boardOn, codeOn, fit, h, pluginsOn, popMenu, reviewOn, setPluginsOn, shownTheme, toast, view, wide,
} from "./01-core.js";
import { screenOn, setBoard, setScreen, show, syncSplit } from "./02-prefs.js";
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
let activePluginId = "";
let activeServer = "";
let activeToolResult = null;
let activeIframe = null;
let activeIframeFor = "";
let activeOpenSeq = 0;

const activePlugin = () => activePluginId;

function pluginLogo(p, cls = "pluginlogo") {
  if (p.hasLogo) {
    return h("img", { class: cls, src: `/api/plugins/${encodeURIComponent(p.id)}/logo`, alt: "", loading: "lazy" });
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
    const pid = activePluginId;
    const srv = activeServer;
    if (!pid || pid === "shelf") { fail(-32000, "No active MCP plugin"); return; }
    try {
      const res = await api("POST", `/api/plugins/${encodeURIComponent(pid)}/rpc`, {
        method,
        params: params && typeof params === "object" ? params : {},
        ...(srv ? { server: srv } : {}),
      });
      if (pid !== activePluginId) return;
      if (res?.error) fail(res.error.code ?? -32000, res.error.message || "Plugin error");
      else reply(res?.result ?? {});
    } catch (err) {
      if (pid === activePluginId) fail(-32000, err.message || "RPC failed");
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
  const activeExt = pluginsOn && view === "term" ? ext.find((p) => p.id === activePluginId) : null;
  const drop = $("#plugindropbtn");
  if (drop) {
    drop.classList.toggle("on", !!activeExt);
    const label = drop.querySelector(".tl");
    if (label) label.textContent = activeExt ? activeExt.displayName : "Plugins";
  }
}

function openPluginsMenu(btn) {
  const ext = extUiPlugins();
  if (!ext.length) return;
  const r = btn.getBoundingClientRect();
  popMenu(r.left, r.bottom + 4, (item) => ext.map((p) => {
    const isOn = pluginsOn && view === "term" && activePluginId === p.id;
    const el = item("", () => {
      setPlugins(true, p.id);
      show("term");
    });
    el.className = `pluginmenuitem${isOn ? " on" : ""}`;
    el.replaceChildren(
      pluginLogo(p, "plugintabicon"),
      h("span", { class: "pluginmenuname" }, p.displayName),
      isOn ? h("span", { class: "pluginmenucheck", "aria-hidden": "true" }, "✓") : "");
    return el;
  }), btn);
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
      "data-view": `plugin:${p.id}`,
      "data-plugin": p.id,
      class: `plugintabbtn${pluginsOn && view === "term" && activePluginId === p.id ? " on" : ""}`,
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
  syncPluginTabs();
}

function setPlugins(on, pid = "") {
  if (on) {
    const enabledUi = pluginList.filter((p) => p.enabled && p.hasUi);
    const chosen = (pid && enabledUi.some((p) => p.id === pid)) ? pid
      : (activePluginId && enabledUi.some((p) => p.id === activePluginId)) ? activePluginId
        : (enabledUi[0]?.id || "");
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
  const p = pluginList.find((x) => x.id === pid);
  if (!p || !p.enabled) {
    setPlugins(false);
    show("term");
    return;
  }
  const seq = ++activeOpenSeq;
  activePluginId = pid;
  activeToolResult = null;
  activeIframe = null;
  activeIframeFor = "";
  savePluginState();
  const titleEl = $("#plugintitle");
  if (titleEl) titleEl.replaceChildren(pluginLogo(p, "plugintabicon"), h("span", {}, p.displayName));
  $("#pluginreload").hidden = false;
  $("#pluginstop").hidden = false;
  const body = $("#pluginbody");
  body.replaceChildren(h("div", { class: "pluginloading" }, `Starting ${p.displayName}…`));
  try {
    if (forceReload) {
      await api("POST", `/api/plugins/${encodeURIComponent(pid)}/stop`).catch(() => {});
    }
    const res = await api("POST", `/api/plugins/${encodeURIComponent(pid)}/open`, {});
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
      src: `/api/plugins/${encodeURIComponent(pid)}/ui?${qs.toString()}`,
      sandbox: "allow-scripts allow-forms allow-downloads allow-popups",
    });
    activeIframe = iframe;
    activeIframeFor = pid;
    body.replaceChildren(iframe);
  } catch (err) {
    if (seq !== activeOpenSeq) return;
    body.replaceChildren(h("div", { class: "pluginerr" },
      h("p", {}, `Could not open ${p.displayName}: ${err.message}`),
      h("button", { type: "button", class: "ghost small", onclick: () => mountPluginApp(pid, { forceReload: true }) }, "Retry")));
  }
}

async function openPluginApp(pid, { forceReload = false } = {}) {
  const p = pluginList.find((x) => x.id === pid);
  if (!p || !p.enabled) {
    setPlugins(false);
    show("term");
    return;
  }
  if (pid === "shelf") {
    setPlugins(true, "shelf");
    show("term");
    return;
  }
  if (forceReload) {
    activeIframeFor = "";
    activeIframe = null;
  }
  const already = pluginsOn && activePluginId === pid;
  setPlugins(true, pid);
  show("term");
  if (already && forceReload) mountPluginApp(pid, { forceReload: true });
}

async function togglePlugin(pid, enabled) {
  try {
    await api("POST", `/api/plugins/${encodeURIComponent(pid)}/toggle`, { enabled });
    if (!enabled && activePluginId === pid) {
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
    chk.onchange = () => togglePlugin(p.id, chk.checked);
    return h("div", { class: "setplugin" },
      pluginLogo(p, "pluginlogo small"),
      h("div", { class: "setplugininfo" },
        h("div", { class: "setpluginhead" },
          h("b", {}, p.displayName),
          p.version ? h("span", { class: "pluginver" }, `v${p.version}`) : ""),
        h("small", { class: "sethint" }, p.description || pluginBadges(p).join(" · "))),
      p.enabled && p.hasUi ? h("button", {
        type: "button",
        class: "ghost small",
        onclick: () => { $("#settings")?.close(); openPluginApp(p.id); },
      }, "Open") : "",
      h("label", { class: "setplugintog", title: p.enabled ? "Disable plugin" : "Enable plugin" }, chk));
  }));
}

async function loadPlugins() {
  try {
    const res = await api("GET", "/api/plugins");
    pluginList = Array.isArray(res?.plugins) ? res.plugins : [];
  } catch {
    pluginList = [];
  }
  renderPluginViewTabs();
  renderSettingsPlugins();
  return pluginList;
}

$("#pluginreload")?.addEventListener("click", () => {
  if (activePluginId && activePluginId !== "shelf") openPluginApp(activePluginId, { forceReload: true });
});
$("#pluginstop")?.addEventListener("click", async () => {
  if (!activePluginId || activePluginId === "shelf") return;
  const pid = activePluginId;
  await api("POST", `/api/plugins/${encodeURIComponent(pid)}/stop`).catch(() => {});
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
