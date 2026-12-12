// ---- host switcher ----
import {
  $, AGENTS, AGENT_NAME, HOME_HOST, agentsOn, api, copyText, font, fontKey, fullName,
  h, hostBase, led, poll, prefs, sessions, setLed, term, toast, uiKey, uiText, uiTextKey, uiZoom, wide,
} from "./01-core.js";
import { applyLayout, applyPrefs, holdPrefs, saveState } from "./02-prefs.js";
import { renderPad, setPadOrder } from "./04-pad.js";
import { loadTabTrash, renderChips, warmHostSettings } from "./05-tabs.js";
import { openSession, termTheme } from "./06-terminal.js";
import { refreshStatusBar, thinkBlock } from "./07-chat.js";
import { loadShelf, shelfLive } from "./10-shelf.js";
import { loadPlugins } from "./13-plugins.js";

// Luminance contrast for text over --power accent (relative luminance threshold 0.18).
function setPower(c) {
  const root = document.documentElement.style, m = /^#([0-9a-f]{6})$/i.exec(c || "");
  root.setProperty("--power", c);
  if (!m) return root.removeProperty("--on-accent");
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255).map((v) => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  root.setProperty("--on-accent", 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? "#121311" : "#fff6f0");
}
let hostList = [], hostCurrent = "", deckName = "", palette = [];
let siteWriter = "";
function applyHeaderHost() {
  const active = (siteWriter && hostList.find((x) => x.name === siteWriter))
    || hostList.find((x) => x.current);
  const shown = hostList.length > 1
    ? (active?.aka || active?.name || deckName || siteWriter || hostCurrent)
    : (active?.aka || deckName || active?.name || hostCurrent);
  if (!shown) return;
  const activeLed = active?.led || led;
  if (activeLed) {
    setLed(activeLed);
    setPower(activeLed);
    if (term) term.options.theme = termTheme();
  }
  $("#hostname").textContent = shown;
  document.title = `${shown} deck`;
  try { localStorage.setItem("deck-name", JSON.stringify({ name: shown, led: activeLed })); } catch { /* fine */ }
}
async function loadHosts() {
  try {
    const [info, site] = await Promise.all([
      api("GET", "/api/hosts"),
      api("GET", "/api/site").catch(() => null),
    ]);
    const { current, hosts } = info;
    const before = hostList.map((x) => x.name).join();
    hostList = hosts; hostCurrent = current; deckName = info.alias || ""; palette = info.palette || [];
    if (site) siteWriter = site.writer || "";
    if (hostList.map((x) => x.name).join() !== before) { loadTabTrash(); loadPlugins(hostList.map((x) => x.name)); warmHostSettings(hostList); }
    setPadOrder(info.pad || []); renderPad();
    if (info.led) setLed(info.led);
    applyHeaderHost();
    renderOrder();
    renderChips();
    refreshStatusBar();
  } catch { /* placeholder stays */ }
}
try {
  const seen = JSON.parse(localStorage.getItem("deck-name") || "null");
  if (seen) { $("#hostname").textContent = seen.name; setPower(seen.led); }
} catch { /* first visit */ }
$("#hostbtn").onclick = () => openSettings();

// ---- settings: data-driven model/effort rows, three tabs, auto-save with rollback ----
const hexColor = (c, fallback = "#ff4f12") => /^#[0-9a-f]{6}$/i.test(c || "") ? c : fallback;
const hostLabel = (name) => hostList.find((x) => x.name === name)?.aka || name;
function renderSwatches() {
  const box = $("#sethosts");
  if (!box) return;
  const active = document.activeElement;
  if (active && box.contains(active)) return; // preserve focused alias/colour inputs during background polls
  const save = (name, alias, colour) => saveSetting({ hostnames: { [name]: { alias, led: hexColor(colour) } } });
  box.replaceChildren(...hostList.map((x) => {
    const c = hexColor(x.led);
    const alias = h("input", { value: x.aka || "", placeholder: x.name, maxlength: "24", autocomplete: "off", "aria-label": `${x.name}'s name` });
    const pick = h("input", { type: "color", value: c, "aria-label": `${x.name}'s colour` });
    const wheel = h("label", { class: "wheel", title: "Colour", style: `--c: ${c}` }, pick);
    alias.onchange = () => save(x.name, alias.value, pick.value);
    pick.onchange = () => save(x.name, alias.value, pick.value);
    return h("div", { class: "sethost" }, wheel, h("div", { class: "sethostname" }, alias, h("small", { class: "sethint" }, x.name + (x.current ? " · this PC" : x.via ? ` · ${x.via}` : ""))));
  }));
}
function renderOrder() {
  const order = [...(prefs.order || [])].filter((n) => hostList.some((x) => x.name === n));
  for (const x of hostList) if (!order.includes(x.name)) order.push(x.name);
  $("#setorder").replaceChildren(...order.map((name, i) =>
    h("div", { class: "sethost" },
      h("button", { type: "button", class: "ghost small", title: "Move up", disabled: i === 0 ? "" : null, onclick: () => {
        const next = [...order]; [next[i - 1], next[i]] = [next[i], next[i - 1]];
        saveSetting({ order: next }).then((ok) => {
          if (ok) { prefs.order = next; renderOrder(); loadSite(); setTimeout(loadSite, 2500); }
        });
      } }, "▲"),
      h("div", { class: "sethostname" }, h("b", {}, `${i + 1}. ${hostLabel(name)}`),
        h("small", { class: "sethint" }, name + (name === siteWriter ? " · serves the site now" : "") + (name === hostCurrent ? " · this PC" : ""))))));
}
async function loadSite() {
  try { const s = await api("GET", "/api/site"); siteWriter = s.writer || ""; } catch { siteWriter = ""; }
  applyHeaderHost();
  renderOrder();
}
const STATUS_CHIPS = [
  ["model", "Model"], ["context", "Context"], ["limits", "Limits"], ["cost", "Cost"],
  ["mode", "Mode"], ["folder", "Folder"], ["host", "Host"], ["other", "Other"],
];
const STATUS_DEFAULTS = ["model", "context", "limits", "cost", "mode", "other"];
function renderStatusChips() {
  const box = $("#setstatusitems");
  if (!box) return;
  const active = new Set(Array.isArray(prefs.statusitems) ? prefs.statusitems : STATUS_DEFAULTS);
  box.replaceChildren(...STATUS_CHIPS.map(([id, label]) =>
    h("button", { type: "button", class: `fchip${active.has(id) ? " on" : ""}`, onclick: () => {
      if (active.has(id)) active.delete(id); else active.add(id);
      const next = STATUS_CHIPS.map(([k]) => k).filter((k) => active.has(k));
      saveSetting({ statusitems: next }).then((ok) => { if (ok) renderStatusChips(); });
    } }, label)));
}
function renderKeyChips() {
  const hidden = new Set(prefs.hidekeys || []);
  $("#setkeys").replaceChildren(...[...document.querySelectorAll("#view-term .keys [data-q]")].map((k) =>
    h("button", { type: "button", class: `fchip${hidden.has(k.dataset.q) ? "" : " on"}`, onclick: () => {
      if (hidden.has(k.dataset.q)) hidden.delete(k.dataset.q); else hidden.add(k.dataset.q);
      saveSetting({ hidekeys: [...hidden] }).then((ok) => { if (ok) renderKeyChips(); });
    } }, k.textContent)));
}
function renderProjects() {
  const mains = new Map();
  for (const it of shelfLive.filter((x) => x.kind === "link" && x.main && x.project).sort((a, b) => b.main - a.main))
    if (!mains.has(it.project)) mains.set(it.project, it);
  $("#setprojects").replaceChildren(...(mains.size ? [...mains].sort(([a], [b]) => a.localeCompare(b)).map(([p, it]) =>
    h("div", { class: "setproject" },
      h("span", { class: "projname", title: p }, p.split("/").pop()),
      h("a", { href: it.url, target: "_blank", rel: "noopener noreferrer", title: it.url }, it.title || it.url),
      h("button", { type: "button", class: "ghost small", title: "Not its main page any more", onclick: () =>
        api("POST", `/api/shelf/${it.id}/main`, { project: "" }).then(loadShelf).then(renderProjects, (err) => toast(err.message)) }, "×")))
    : [h("small", { class: "sethint" }, "none yet: a pinned page's \"Main for …\" on the shelf makes it one")]));
}

// Logins list via consolidated hostBase().
let loginWatch = 0;
async function renderLogins(box, { fresh = false, only = "" } = {}) {
  if (!box.childElementCount) box.replaceChildren(h("small", { class: "sethint" }, "Checking…"));
  const q = fresh ? "?fresh=1" : "";
  const url = only ? `${hostBase(only)}/api/logins?here=1${fresh ? "&fresh=1" : ""}` : `/api/logins${q}`;
  const list = await api("GET", url).catch(() => null);
  const rows = [];
  for (const t of (list || [])) {
    const missing = Array.isArray(t.missing) ? t.missing : (t.signedin ? [] : [only || HOME_HOST]);
    const hosts = Array.isArray(t.hosts) ? t.hosts : [only || HOME_HOST];
    const target = only || (missing.includes(HOME_HOST) ? HOME_HOST : missing[0] || HOME_HOST);
    const partial = !only && missing.length > 0 && hosts.length > 1 && missing.length < hosts.length;
    const what = t.signedin ? t.what : `${t.what}${partial ? ` · sign in on ${missing.map(hostLabel).join(", ")}` : ""}${t.optional ? " (optional)" : ""}`;
    rows.push(h("div", { class: "setlogin" },
      h("span", { class: "loginname" }, t.name),
      h("span", { class: "loginwhat", title: what }, what),
      t.signedin ? h("span", { class: "loginok" }, "✓ Signed in",
        h("button", { type: "button", class: "ghost small", title: `Sign out of ${t.name} and sign in with another account`,
          onclick: (e) => startLogin(only || HOME_HOST, t, box, only, e.currentTarget, true) }, "Switch account"))
        : h("button", { type: "button", class: "ghost small", onclick: (e) => startLogin(target, t, box, only, e.currentTarget) }, "Log in")));
  }
  const chrome = only ? null : await chromeRow(box);
  if (chrome) rows.push(chrome);
  box.replaceChildren(...(rows.length ? rows : [h("small", { class: "sethint" }, "no agents or tools found on the hosts that answered")]));
}
// The Deck Chrome window's own Chrome profile (deck chrome, deck/chrome_window.py): sign it in to Chrome for your
// extensions, passwords and sync. Only on the PC itself (/api/chrome answers 403 elsewhere).
async function chromeRow(box) {
  const c = await api("GET", "/api/chrome").catch(() => null);
  if (!c?.installed) return null;
  const what = c.account ? `Deck's Chrome window · ${c.account}` : "Deck's Chrome window: extensions, passwords, sync";
  return h("div", { class: "setlogin" },
    h("span", { class: "loginname" }, "Chrome"),
    h("span", { class: "loginwhat", title: what }, what),
    c.account ? h("span", { class: "loginok" }, "✓ Signed in")
      : h("button", { type: "button", class: "ghost small", onclick: (e) => chromeSignin(box, e.currentTarget) }, "Sign in"));
}
async function chromeSignin(box, btn) {
  btn.disabled = true;
  try {
    await api("POST", "/api/chrome/signin");
    toast("Chrome: sign in in the Deck Chrome window, then turn on sync");
    clearInterval(loginWatch);
    let n = 0;
    loginWatch = setInterval(async () => {
      const c = await api("GET", "/api/chrome").catch(() => null);
      if (c?.account) { clearInterval(loginWatch); toast(`Chrome is signed in as ${c.account}`); renderLogins(box); }
      else if (++n > 60) clearInterval(loginWatch);
    }, 5000);
  } catch (e) { toast(e.message); }
  finally { if (btn.isConnected) btn.disabled = false; }
}
async function startLogin(host, t, box, only, btn = null, switching = false) {
  if (btn) btn.disabled = true;
  try {
    const { session } = await api("POST", `${hostBase(host)}/api/logins/${t.tool}${switching ? "?switch=1" : ""}`);
    const name = host === HOME_HOST ? session : `${host}/${session}`;
    for (let i = 0; i < 20 && !sessions.some((s) => s.name === fullName(name)); i++) {
      await poll(); await new Promise((r) => setTimeout(r, 250));
    }
    $("#settings").close(); $("#loginask").close();
    openSession(name);
    toast(`${t.name}: click the sign-in link in this tab, then approve in the browser`);
    clearInterval(loginWatch);
    if (switching) return;  // already signed in: the tab itself says when the new account is in
    let n = 0;
    loginWatch = setInterval(async () => {
      const l = await api("GET", `${hostBase(host)}/api/logins?here=1&fresh=1`).catch(() => null);
      if (l?.find((x) => x.tool === t.tool)?.signedin) { clearInterval(loginWatch); toast(`${t.name} is signed in on ${hostLabel(host)}`); renderLogins(box, { fresh: true, only }); }
      else if (++n > 60) clearInterval(loginWatch);
    }, 10000);
  } catch (e) { toast(e.message); }
  finally { if (btn?.isConnected) btn.disabled = false; }
}

// Data-driven Default model & Default effort rows generated from AGENTS config.
const MODEL_ENTRIES = [
  ...AGENTS.filter((a) => !a.noModelList).map((a) => ({ id: a.id, name: a.name, hint: a.modelHint })),
  { id: "computer", name: "Computer", hint: "Claude Computer sessions; blank: Claude's (other agents use their own)", blank: "Claude's model", listOf: "claude" },
];
const MODEL_AGENTS = MODEL_ENTRIES.map((a) => a.id);
function renderAgentDefaults() {
  const entries = [
    ...AGENTS.filter((a) => !a.noModelList).map((a) => ({ id: a.id, name: a.name, hint: a.modelHint })),
    { id: "computer", name: "Computer", hint: "Claude Computer sessions; blank: Claude's (other agents use their own)", blank: "Claude's model", listOf: "claude" },
  ];
  MODEL_ENTRIES.splice(0, MODEL_ENTRIES.length, ...entries);
  MODEL_AGENTS.splice(0, MODEL_AGENTS.length, ...entries.map((a) => a.id));
  $("#setmodels").replaceChildren(...entries.map((a) => h("label", { class: "setrow" },
    a.name,
    a.hint ? h("small", { class: "sethint" }, a.hint) : null,
    h("select", { name: `model-${a.id}`, "aria-label": `${a.name}${a.id === "computer" ? " session" : ""} default model` },
      h("option", { value: "" }, a.blank || "Agent default")))));
  $("#setefforts").replaceChildren(...AGENTS.filter((a) => a.effort).map((a) => h("label", { class: "setrow" },
    a.name,
    h("select", { name: `effort-${a.id}`, "aria-label": `${a.name} default effort` },
      h("option", { value: "" }, "Agent default"),
      ...a.effort.map((lvl) => h("option", {}, lvl))))));
}
renderAgentDefaults();

const MODEL_LIST = { computer: "claude" };
let settingsOpenSeq = 0;
async function loadModelDefaults(kind, sharedFetch = null) {
  const seq = settingsOpenSeq;
  const select = $("#setform").elements[`model-${kind}`];
  if (!select) return;
  const blank = kind === "computer" ? "Claude's model" : "Agent default";
  const fill = (models, first = blank) => {
    const current = prefs.model?.[kind] || "";
    select.replaceChildren(h("option", { value: "" }, first),
      ...models.map((m) => h("option", { value: m.model }, m.displayName || m.model)));
    if (current && !models.some((m) => m.model === current)) select.append(h("option", { value: current }, current));
    select.value = current;
  };
  fill([], "Loading…"); select.disabled = true;
  try {
    const list = MODEL_LIST[kind] || kind;
    const { data } = await (sharedFetch || api("GET", `/api/models/${list}`));
    if (seq !== settingsOpenSeq) return;
    fill((data || []).filter((m) => m.model));
  } catch {
    if (seq !== settingsOpenSeq) return;
    fill([]);
    const list = MODEL_LIST[kind] || kind;
    $("#seterr").textContent = `Could not load ${AGENT_NAME[list] || list} models on any host.`;
  }
  if (seq === settingsOpenSeq) select.disabled = false;
}
function openSettings() {
  const seq = ++settingsOpenSeq;
  pendingSttOptions = null;
  renderAgentDefaults();
  $("#setform details.setsec").open = wide.matches;
  let tab = "look";
  try { tab = ["general", "plugins", "hosts"].includes(localStorage.getItem("deck-settab")) ? localStorage.getItem("deck-settab") : "look"; } catch { /* first visit */ }
  setTab(tab);
  $("#setalias").value = deckName;
  $("#setalias").placeholder = hostCurrent;
  renderSwatches();
  $("#seterr").textContent = "";
  const f = $("#setform").elements;
  f.theme.value = prefs.theme || "system";
  if (f.palette) f.palette.value = prefs.palette || "default";
  f.shelfnew.value = prefs.shelfnew || "bottom";
  if (f.sendmode) f.sendmode.value = prefs.sendmode || "queue";
  f.folder.value = prefs.folder || ""; f.yolo.checked = !!prefs.yolo;
  f.chatjump.checked = prefs.chatjump !== false; f.chattools.checked = prefs.chattools !== false;
  f.thinkopen.checked = !!prefs.thinkopen; f.notesopen.checked = !!prefs.notesopen;
  f.sessionagents.checked = !!prefs.sessionagents;
  f.composer.checked = prefs.composer !== false; f.font.value = font();
  if (f.padfullshut) f.padfullshut.checked = !!prefs.padfullshut;
  if (f.ui) f.ui.value = String(Math.round(uiZoom() * 100));
  if (f.uitext) f.uitext.value = String(Math.round(uiText() * 100));
  if (f.statusbar) f.statusbar.checked = prefs.statusbar !== false;
  if (f.statusfmt) f.statusfmt.value = prefs.statusfmt || "";
  f.agentpick.checked = prefs.agentpick !== false;
  const here = agentsOn(prefs), agents = Object.keys(AGENT_NAME);
  const lastName = AGENT_NAME[prefs.agent] ? ` (now ${AGENT_NAME[prefs.agent]})` : "";
  $("#setagent").replaceChildren(h("option", { value: "last" }, `Last used${lastName}`), ...agents.map((a) => h("option", { value: a },
    here.includes(a) ? AGENT_NAME[a] : `${AGENT_NAME[a]} (not on this host)`)));
  f.agent.value = prefs.agentlast ? "last" : agents.includes(prefs.agent) ? prefs.agent : here[0] || "claude";
  $("#setagentwrap").hidden = prefs.agentpick !== false;
  f.hosting.checked = prefs.hosting !== false; f.debug.checked = !!prefs.debug; f.scripts.checked = !!prefs.scripts;
  if (f.git_checkpoints) f.git_checkpoints.checked = !!prefs.git_checkpoints;
  if (f.acp_command) f.acp_command.value = prefs.acp_command || "";
  if (f.stt_model) {
    const curStt = prefs.stt_model || "auto";
    if (![...f.stt_model.options].some((o) => o.value === curStt)) f.stt_model.append(h("option", { value: curStt }, curStt));
    f.stt_model.value = curStt;
    updateSttHint();
    if (prefs.transcribe) {
      api("GET", "/api/transcribe/models").then((res) => {
        if (seq !== settingsOpenSeq) return;
        const list = $("#sttmodels");
        sttServerMeta = { reachable: res?.reachable, gpu: !!res?.gpu, auto: res?.auto || "" };
        if (list && Array.isArray(res?.models) && res.models.length) applySttModelOptions(list, res.models);
        updateSttHint();
      }).catch(() => {});
    }
  }
  for (const a of AGENTS) if (a.effort) f[`effort-${a.id}`].value = prefs.effort?.[a.id] || "";
  for (const k of MODEL_AGENTS) f[`model-${k}`].value = prefs.model?.[k] || "";
  const claudeModels = api("GET", "/api/models/claude");
  claudeModels.catch(() => {});
  for (const k of MODEL_AGENTS) loadModelDefaults(k, (k === "claude" || k === "computer") ? claudeModels : null);
  $("#setfontval").textContent = `${font()}px`;
  renderStatusChips();
  renderKeyChips();
  renderProjects();
  loadPlugins();
  renderLogins($("#setlogins"));
  renderAccent();
  $("#settings").showModal();
}

let pendingSttOptions = null;
let sttServerMeta = null;
function updateSttHint() {
  const hint = $("#stthint"), list = $("#sttmodels");
  if (!hint) return;
  const opt = list && [...list.options].find((o) => o.value === (list.value || prefs.stt_model || "auto"));
  const size = opt?.dataset?.size || "";
  const mode = opt?.dataset?.mode || "";
  const parts = [];
  if (size) parts.push(`Size: ${size}`);
  if (mode) parts.push(`Type: ${mode}`);
  if (sttServerMeta?.reachable === false) parts.push("STT server offline on this host");
  else if (sttServerMeta?.reachable) parts.push(sttServerMeta.gpu ? "GPU active" : "CPU");
  hint.textContent = parts.length ? parts.join(" · ") : "speech-to-text backend (model size & streaming type)";
}
function applySttModelOptions(list, items) {
  if (!list || !Array.isArray(items) || !items.length) return;
  const cur = prefs.stt_model || "auto";
  const seen = new Set();
  const entries = [];
  for (const m of [...items, { id: "auto", label: "Auto" }]) {
    const id = typeof m === "string" ? m : m?.id;
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const label = typeof m === "object" && m?.label ? m.label : id;
    const size = typeof m === "object" && m?.size ? String(m.size) : "";
    const mode = typeof m === "object" && m?.mode ? String(m.mode)
      : (typeof m === "object" && typeof m?.streaming === "boolean" ? (m.streaming ? "Streaming" : "Not streaming") : "");
    entries.push({ id, label, size, mode });
  }
  if (!seen.has(cur)) entries.push({ id: cur, label: cur, size: "", mode: "" });
  const same = list.options.length === entries.length
    && entries.every((e, i) => list.options[i]?.value === e.id && list.options[i]?.textContent === e.label);
  if (same) {
    entries.forEach((e, i) => {
      const opt = list.options[i];
      if (!opt) return;
      if (e.size) opt.dataset.size = e.size;
      if (e.mode) opt.dataset.mode = e.mode;
    });
    if (list.value !== cur) list.value = cur;
    updateSttHint();
    return;
  }
  if (document.activeElement === list) {
    pendingSttOptions = items;
    return;
  }
  pendingSttOptions = null;
  list.replaceChildren(...entries.map((e) => h("option", {
    value: e.id,
    ...(e.size ? { "data-size": e.size } : {}),
    ...(e.mode ? { "data-mode": e.mode } : {}),
  }, e.label)));
  list.value = cur;
  updateSttHint();
}
$("#sttmodels")?.addEventListener("blur", () => {
  if (pendingSttOptions) applySttModelOptions($("#sttmodels"), pendingSttOptions);
});
$("#sttmodels")?.addEventListener("change", updateSttHint);

let savedTimer;
function syncSettingControls(fields) {
  const f = $("#setform")?.elements;
  if (!f) return;
  for (const [k, v] of Object.entries(fields)) {
    if (k === "font" || k === "pcfont") { if (f.font) f.font.value = font(); const out = $("#setfontval"); if (out) out.textContent = `${font()}px`; continue; }
    if (k === "ui" || k === "pcui") { if (f.ui) f.ui.value = String(Math.round(uiZoom() * 100)); continue; }
    if (k === "uitext" || k === "pcuitext") { if (f.uitext) f.uitext.value = String(Math.round(uiText() * 100)); continue; }
    if (k === "statusitems") { renderStatusChips(); continue; }
    if (k === "model" && v && typeof v === "object") { for (const [m, mv] of Object.entries(v)) if (f[`model-${m}`]) f[`model-${m}`].value = mv || ""; continue; }
    if (k === "effort" && v && typeof v === "object") { for (const [e, ev] of Object.entries(v)) if (f[`effort-${e}`]) f[`effort-${e}`].value = ev || ""; continue; }
    const el = f[k];
    if (!el || typeof v === "object") continue;
    if (el.type === "checkbox") el.checked = !!v;
    else if (k === "stt_model") { el.value = v || "auto"; updateSttHint(); }
    else if (k === "agent") continue;
    else el.value = v ?? "";
  }
  if (("agent" in fields || "agentlast" in fields) && f.agent) {
    const lastOpt = f.agent.querySelector?.('option[value="last"]');
    if (lastOpt) lastOpt.textContent = `Last used${AGENT_NAME[prefs.agent] ? ` (now ${AGENT_NAME[prefs.agent]})` : ""}`;
    f.agent.value = prefs.agentlast ? "last" : (prefs.agent || "claude");
  }
  if ("thinkopen" in fields) for (const d of document.querySelectorAll(".cthink:not(.live)"))
    d.replaceWith(thinkBlock(d.lastChild.textContent));
  if ("notesopen" in fields) for (const d of document.querySelectorAll(".ctool.cnotes")) d.open = !!prefs.notesopen;
  if ("agentpick" in fields && $("#setagentwrap")) $("#setagentwrap").hidden = !!prefs.agentpick;
}
async function saveSetting(fields) {
  $("#seterr").textContent = "";
  const before = Object.fromEntries(Object.keys(fields).map((k) => {
    const v = prefs[k];
    return [k, Array.isArray(v) ? [...v] : (v && typeof v === "object" ? { ...v } : v)];
  }));
  for (const [k, v] of Object.entries(fields)) {
    if ((k === "hostnames" || k === "model" || k === "effort") && v && typeof v === "object" && !Array.isArray(v))
      prefs[k] = { ...(prefs[k] || {}), ...v };
    else prefs[k] = v;
  }
  try { localStorage.setItem("deck-prefs", JSON.stringify(prefs)); } catch { /* private mode */ }
  const done = holdPrefs(fields);
  applyPrefs();
  syncSettingControls(fields);
  try {
    try {
      await api("PUT", "/api/settings", fields);
    } catch (err) {
      if (err?.retry || err?.status === 503) {
        await new Promise((r) => setTimeout(r, 700));
        await api("PUT", "/api/settings", fields);
      } else {
        throw err;
      }
    }
  } catch (err) {
    done(false);
    for (const [k, v] of Object.entries(before)) { if (v === undefined) delete prefs[k]; else prefs[k] = v; }
    try { localStorage.setItem("deck-prefs", JSON.stringify(prefs)); } catch { /* fine */ }
    applyPrefs();
    if ("layout" in before) applyLayout();
    syncSettingControls(before);
    renderSwatches();
    renderKeyChips();
    $("#seterr").textContent = err.message; toast(err.message);
    return false;
  }
  done(true);
  if ("alias" in fields || "led" in fields || "hostnames" in fields) { await loadHosts(); renderSwatches(); renderChips(); }
  clearTimeout(savedTimer);
  $("#setsaved").textContent = "Saved";
  $("#setsaved").classList.add("on");
  savedTimer = setTimeout(() => $("#setsaved").classList.remove("on"), 1200);
  return true;
}
$("#setform").addEventListener("change", (e) => {
  const el = e.target;
  if (!el.name || el.name === "appfailover") return;
  if (el.name.startsWith("model-")) {
    const kind = el.name.slice(6), model = { ...prefs.model };
    el.value = el.value.trim();
    if (el.value) model[kind] = el.value; else delete model[kind];
    return saveSetting({ model: { ...model, [kind]: el.value } });
  }
  if (el.name.startsWith("effort-")) {
    const kind = el.name.slice(7), effort = { ...prefs.effort };
    if (el.value) effort[kind] = el.value; else delete effort[kind];
    return saveSetting({ effort: { ...effort, [kind]: el.value } });
  }
  // Default agent: "Last used" keeps `agent` and follows each agent session started (05-tabs.js startAgent)
  if (el.name === "agent") return saveSetting(el.value === "last" ? { agentlast: true } : { agent: el.value, agentlast: false });
  const key = el.name === "font" ? fontKey() : el.name === "ui" ? uiKey() : el.name === "uitext" ? uiTextKey() : el.name;
  const value = el.type === "checkbox" ? el.checked
    : (el.type === "range" || el.name === "ui" || el.name === "uitext") ? +el.value
      : el.type === "radio" ? el.value : el.value.trim();
  saveSetting({ [key]: value });
});
$("#setform").onsubmit = (e) => { e.preventDefault(); document.activeElement?.blur(); };
$("#setform").elements.font.oninput = (e) => { $("#setfontval").textContent = `${e.target.value}px`; };
{
  const range = $("#setform").elements.font, row = range.closest("label");
  let start = null, sliding = false, pid = null;
  const to = (x) => {
    const r = range.getBoundingClientRect(), lo = +range.min, hi = +range.max;
    range.value = Math.round(lo + Math.min(1, Math.max(0, (x - r.left) / r.width)) * (hi - lo));
    range.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const end = (ev) => {
    if (pid !== null && ev?.pointerId !== undefined && ev.pointerId !== pid) return;
    removeEventListener("pointerup", end);
    removeEventListener("pointercancel", end);
    if (ev?.type === "pointerup" && sliding) range.dispatchEvent(new Event("change", { bubbles: true }));
    start = null; sliding = false; pid = null;
  };
  row.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse") return;
    start = { x: e.clientX, y: e.clientY }; sliding = false; pid = e.pointerId;
    addEventListener("pointerup", end);
    addEventListener("pointercancel", end);
  });
  row.addEventListener("pointermove", (e) => {
    if (!start || e.pointerId !== pid) return;
    const dx = Math.abs(e.clientX - start.x), dy = Math.abs(e.clientY - start.y);
    if (!sliding && dx > 8 && dx > dy) {
      sliding = true;
      try { row.setPointerCapture(e.pointerId); } catch { /* fine */ }
    } else if (!sliding && dy > 8) {
      start = null;
      removeEventListener("pointerup", end);
      removeEventListener("pointercancel", end);
    }
    if (sliding) to(e.clientX);
  });
}
$("#setclose").onclick = () => $("#settings").close();

const oneHost = () => hostList.length < 2;
function setTab(tab) {
  const one = oneHost();
  const hostsTab = document.querySelector('#settabs [data-tab="hosts"]');
  hostsTab.classList.toggle("off", one);
  hostsTab.title = one ? "Hosts applies once this Deck has more than one host configured." : "";
  $("#sethostsone").hidden = !one; $("#sethostsmany").hidden = one;
  if (one && tab === "hosts") tab = "look";
  $("#setform").dataset.tab = tab;
  for (const b of document.querySelectorAll("#settabs [data-tab]")) b.setAttribute("aria-selected", String(b.dataset.tab === tab));
  try { localStorage.setItem("deck-settab", tab); } catch { /* fine */ }
}
for (const b of document.querySelectorAll("#settabs [data-tab]")) b.onclick = () => {
  if (b.dataset.tab === "hosts" && oneHost()) return toast("Hosts applies once this Deck has more than one host configured.");
  setTab(b.dataset.tab); $("#settings").scrollTop = 0;
};
function renderAccent() {
  const me = hostList.find((x) => x.current) || { name: hostCurrent, aka: "", led };
  const cur = hexColor(me.led, "#f1690e");
  $("#setaccent").value = cur;
  $("#setaccentwheel").style.setProperty("--c", cur);
  $("#setaccent").onchange = () => {
    const c = hexColor($("#setaccent").value, cur);
    $("#setaccentwheel").style.setProperty("--c", c);
    saveSetting({ led: c, hostnames: { [me.name]: { alias: me.aka || "", led: c } } });
  };
}
$("#guidebtn").onclick = () => { $("#guide").showModal(); $("#guide").scrollTop = 0; };
$("#apkbtn").hidden = !!window.Capacitor || !/Android/i.test(navigator.userAgent);
$("#appbtn").hidden = !window.Capacitor;
$("#appbtn").onclick = async () => {
  const d = $("#applink");
  $("#applinkurl").value = ""; $("#applinkerr").textContent = "";
  d.showModal();
  try {
    const { url } = await api("POST", "/api/app/link");
    $("#applinkurl").value = url;
    $("#applinkopen").href = url;
  } catch (err) { $("#applinkerr").textContent = err.message; }
};
$("#applinkcopy").onclick = () => copyText($("#applinkurl").value).then(
  () => { $("#applinkcopy").textContent = "Copied ✓"; }, () => { $("#applinkerr").textContent = "Can't copy: select the link and copy it"; });
$("#applinkurl").onclick = (e) => e.target.select();
$("#hostsbtn").hidden = !window.Capacitor;
$("#hostsbtn").onclick = () => { location.href = "https://localhost/#hosts"; };
$("#guideclose").onclick = () => $("#guide").close();

$("#docsendon").onchange = (e) => saveState({ readernote: e.target.checked });
$("#codesendon").onchange = (e) => saveState({ readernote: e.target.checked });

export { hostLabel, hostList, loadHosts, renderLogins, saveSetting };
