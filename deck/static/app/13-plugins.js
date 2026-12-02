// ---- Plugins: Antigravity-compatible plugin discovery, Settings toggles, and MCP Apps iframe host ----
import {
  $, api, boardOn, codeOn, fit, h, pluginsOn, reviewOn, setPluginsOn, shownTheme, toast, view, wide,
} from "./01-core.js";
import { screenOn, setBoard, setScreen, show, syncSplit } from "./02-prefs.js";
import { editInBox } from "./09-composer.js";
import { openLink, setReview, setWeb, webOn } from "./11-review.js";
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
let activeOpenSeq = 0;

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
    if (!pid) { fail(-32000, "No active plugin"); return; }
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

function setPlugins(on) {
  setPluginsOn(on);
  if (on && webOn) setWeb(false);
  if (on && reviewOn) setReview(false);
  if (on && codeOn) setCode(false);
  if (on && screenOn) { setScreen(false); window.deckScreen?.onShow("term"); }
  if (on && boardOn) setBoard(false);
  $("#app").classList.toggle("plugging", on);
  $("#pluginpane").hidden = !on;
  syncSplit();
  savePluginState();
  if (on) {
    loadPlugins().then(() => {
      if (!activePluginId) renderPluginHome();
      else if (!activeIframe) openPluginApp(activePluginId);
    });
  }
  fit?.fit();
}

function renderPluginTabs() {
  const bar = $("#plugintabs");
  if (!bar) return;
  const uiPlugins = pluginList.filter((p) => p.enabled && p.hasUi);
  const allBtn = h("button", {
    type: "button",
    class: `plugintab${!activePluginId ? " on" : ""}`,
    onclick: () => { activePluginId = ""; activeServer = ""; activeToolResult = null; activeIframe = null; savePluginState(); renderPluginTabs(); renderPluginHome(); },
  }, "All");
  const tabs = uiPlugins.map((p) =>
    h("button", {
      type: "button",
      class: `plugintab${activePluginId === p.id ? " on" : ""}`,
      title: p.description || p.displayName,
      onclick: () => openPluginApp(p.id),
    }, pluginLogo(p, "plugintabicon"), h("span", {}, p.displayName)));
  bar.replaceChildren(allBtn, ...tabs);
  const hasActive = !!activePluginId;
  $("#pluginreload").hidden = !hasActive;
  $("#pluginstop").hidden = !hasActive;
}

function pluginBadges(p) {
  const badges = [];
  if (p.hasUi) badges.push("App");
  if (p.hasMcp) badges.push("MCP");
  if (p.skills?.length) badges.push(`${p.skills.length} skill${p.skills.length === 1 ? "" : "s"}`);
  if (p.rules?.length) badges.push(`${p.rules.length} rule${p.rules.length === 1 ? "" : "s"}`);
  if (p.hasHooks) badges.push("Hooks");
  if (p.running) badges.push("Running");
  return badges;
}

function renderPluginHome() {
  const body = $("#pluginbody");
  if (!body) return;
  activeIframe = null;
  if (!pluginList.length) {
    body.replaceChildren(h("p", { class: "hint" },
      "No plugins found. Add Antigravity-compatible plugins (with plugin.json) to ~/.gemini/config/plugins or ~/.config/deck/plugins."));
    return;
  }
  const cards = pluginList.map((p) => {
    const acts = [];
    if (p.enabled && p.hasUi) {
      acts.push(h("button", { type: "button", class: "primary small", onclick: () => openPluginApp(p.id) }, "Open"));
    }
    acts.push(h("button", {
      type: "button",
      class: "ghost small",
      onclick: () => togglePlugin(p.id, !p.enabled),
    }, p.enabled ? "Disable" : "Enable"));
    const prompts = (p.enabled && p.suggestedPrompts?.length)
      ? h("div", { class: "pluginprompts" }, ...p.suggestedPrompts.slice(0, 3).map((pr) =>
        h("button", {
          type: "button",
          class: "pluginprompt",
          title: "Place prompt in chat box",
          onclick: () => { editInBox(pr); if (!wide.matches) { setPlugins(false); show("term"); } },
        }, pr)))
      : null;
    return h("div", { class: `plugincard${p.enabled ? "" : " off"}` },
      h("div", { class: "plugincardhead" },
        pluginLogo(p, "pluginlogo"),
        h("div", { class: "plugincardtitle" },
          h("b", {}, p.displayName),
          p.version ? h("span", { class: "pluginver" }, `v${p.version}`) : ""),
        h("div", { class: "plugincardacts" }, ...acts)),
      p.description ? h("p", { class: "plugincarddesc" }, p.description) : "",
      h("div", { class: "pluginbadges" }, ...pluginBadges(p).map((b) => h("span", { class: "pluginbadge" }, b))),
      prompts || "");
  });
  body.replaceChildren(h("div", { class: "plugincards" }, ...cards));
}

async function openPluginApp(pid, { forceReload = false } = {}) {
  const p = pluginList.find((x) => x.id === pid);
  if (!p || !p.enabled) {
    activePluginId = "";
    renderPluginTabs();
    renderPluginHome();
    return;
  }
  if (!pluginsOn || view !== "term") {
    setPlugins(true);
    show("term");
  }
  const seq = ++activeOpenSeq;
  activePluginId = pid;
  activeToolResult = null;
  activeIframe = null;
  savePluginState();
  renderPluginTabs();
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
    body.replaceChildren(iframe);
  } catch (err) {
    if (seq !== activeOpenSeq) return;
    body.replaceChildren(h("div", { class: "pluginerr" },
      h("p", {}, `Could not open ${p.displayName}: ${err.message}`),
      h("button", { type: "button", class: "ghost small", onclick: () => openPluginApp(pid, { forceReload: true }) }, "Retry")));
  }
}

async function togglePlugin(pid, enabled) {
  try {
    await api("POST", `/api/plugins/${encodeURIComponent(pid)}/toggle`, { enabled });
    if (!enabled && activePluginId === pid) {
      activePluginId = "";
      activeServer = "";
      activeToolResult = null;
      activeIframe = null;
      savePluginState();
    }
    await loadPlugins();
    if (pluginsOn && !activePluginId) renderPluginHome();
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
  const tab = $("#pluginstab");
  if (tab) tab.hidden = pluginList.length === 0;
  renderPluginTabs();
  renderSettingsPlugins();
  return pluginList;
}

$("#pluginreload")?.addEventListener("click", () => {
  if (activePluginId) openPluginApp(activePluginId, { forceReload: true });
});
$("#pluginstop")?.addEventListener("click", async () => {
  if (!activePluginId) return;
  const pid = activePluginId;
  await api("POST", `/api/plugins/${encodeURIComponent(pid)}/stop`).catch(() => {});
  activePluginId = "";
  activeServer = "";
  activeToolResult = null;
  activeIframe = null;
  savePluginState();
  await loadPlugins();
  renderPluginHome();
  toast("Plugin stopped");
});

export { loadPlugins, openPluginApp, pluginList, renderSettingsPlugins, rethemePlugins, setPlugins };
