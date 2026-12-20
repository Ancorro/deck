// @ts-check
// ---- host switcher ----
import {
  $, AGENT_NAME, AGENTS, agentsOn, api, copyText, errText, field, font, fontKey, fullName, h, HOME_HOST, hostBase,
  isRecord, MODEL_LEVELS, poll, readJson, readKey, S, toast, tryCapture, tryGet, uiKey, uiText, uiTextKey, uiZoom, wide, writeJson,
  writeKey,
} from "./01-core.js";
import { applyLayout, applyPrefs, holdPrefs, saveState } from "./02-prefs.js";
import { renderPad, setPadOrder } from "./04-pad.js";
import { loadTabTrash, renderChips, warmHostSettings } from "./05-tabs.js";
import { openSession, termTheme } from "./06-terminal.js";
import { refreshStatusBar, thinkBlock } from "./07-chat.js";
import { loadShelf, shelfLive } from "./10-shelf.js";
import { loadPlugins } from "./13-plugins.js";

/** @typedef {{ writer?: string | null }} SiteInfo */
// One tool of GET /api/logins (deck/logins.py): `hosts` and `missing` only in the whole-Deck list.
/** @typedef {{ tool: string; name: string; what: string; optional?: boolean; signedin: boolean; hosts?: string[]; missing?: string[] }} Login */
/** @typedef {{ installed: boolean; account?: string | null }} ChromeState */
/** @typedef {{ model: string; displayName?: string }} ModelRow */
/** @typedef {{ id: string; label: string; size: string; mode: string }} SttOption */

const form = $("#setform");
/** @param {string} name */
const f = (name) => field(form, name);
/** @param {string} name */
const optField = (name) => {
  const el = form.elements.namedItem(name);
  return el instanceof HTMLInputElement || el instanceof HTMLSelectElement ? el : undefined;
};
// A control's value; a radio group (a RadioNodeList in the browser) checks its matching button.
/** @param {string} name @param {string} v */
function setValue(name, v) {
  const el = optField(name);
  if (el && el.type !== "radio") el.value = v;
  else for (const r of form.querySelectorAll("input")) if (r.type === "radio" && r.name === name && r.value === v) r.checked = true;
}

// Luminance contrast for text over --power accent (relative luminance threshold 0.18).
/** @param {string} c */
function setPower(c) {
  const root = document.documentElement.style, m = /^#([0-9a-f]{6})$/i.exec(c || "");
  root.setProperty("--power", c);
  if (!m) { root.removeProperty("--on-accent"); return; }
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255).map((v) => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  root.setProperty("--on-accent", 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.18 ? "#121311" : "#fff6f0");
}
/** @type {HostInfo[]} */
let hostList = [];
let hostCurrent = "", deckName = "";
let siteWriter = "";

// With several hosts the header names the one serving the site; with one, the Deck's own name comes first.
function headerHost() {
  const active = hostList.find((x) => x.name === siteWriter) || hostList.find((x) => x.current);
  const names = hostList.length > 1
    ? [active?.aka, active?.name, deckName, siteWriter, hostCurrent]
    : [active?.aka, deckName, active?.name, hostCurrent];
  return { shown: names.find(Boolean) || "", led: active?.led || S.led };
}
function applyHeaderHost() {
  const { shown, led } = headerHost();
  if (!shown) return;
  if (led) {
    S.led = led;
    setPower(led);
    if (S.term) S.term.options.theme = termTheme();
  }
  $("#hostname").textContent = shown;
  document.title = `${shown} deck`;
  writeJson("deck-name", { name: shown, led });
}
async function loadHosts() {
  /** @type {Promise<SiteInfo | null>} */
  const siteAnswer = tryGet("/api/site", null);
  /** @type {HostsInfo} */
  let info;
  try { info = await api("GET", "/api/hosts"); } catch { return; } // the placeholder stays
  const site = await siteAnswer;
  const before = hostList.map((x) => x.name).join();
  hostList = info.hosts; hostCurrent = info.current; deckName = info.alias || "";
  S.remoteHost = hostList.find((x) => !x.current && x.url)?.name || "";
  if (site) siteWriter = site.writer || "";
  if (hostList.map((x) => x.name).join() !== before) { void loadTabTrash(); void loadPlugins(hostList.map((x) => x.name)); warmHostSettings(hostList); }
  setPadOrder(info.pad || []); renderPad();
  if (info.led) S.led = info.led;
  applyHeaderHost();
  renderOrder();
  renderChips();
  refreshStatusBar();
}
{
  const seen = readJson("deck-name", /** @type {{ name: string; led: string } | null} */ (null));
  if (seen) { $("#hostname").textContent = seen.name; setPower(seen.led); }
}
$("#hostbtn").onclick = () => openSettings();

// ---- settings: data-driven model/effort rows, three tabs, auto-save with rollback ----
/** @param {string | undefined} c @param {string} [fallback] */
const hexColor = (c, fallback = "#ff4f12") => (c && /^#[0-9a-f]{6}$/i.test(c) ? c : fallback);
/** @param {string} name */
const hostLabel = (name) => hostList.find((x) => x.name === name)?.aka || name;
function renderSwatches() {
  const list = $("#sethosts");
  const active = document.activeElement;
  if (active && list.contains(active)) return; // preserve focused alias/colour inputs during background polls
  /** @param {string} name @param {string} alias @param {string} colour */
  const save = (name, alias, colour) => saveSetting({ hostnames: { [name]: { alias, led: hexColor(colour) } } });
  list.replaceChildren(...hostList.map((x) => {
    const c = hexColor(x.led);
    const alias = h("input", { value: x.aka || "", placeholder: x.name, maxlength: "24", autocomplete: "off", "aria-label": `${x.name}'s name` });
    const pick = h("input", { type: "color", value: c, "aria-label": `${x.name}'s colour` });
    const wheel = h("label", { class: "wheel", title: "Colour", style: `--c: ${c}` }, pick);
    alias.onchange = () => void save(x.name, alias.value, pick.value);
    pick.onchange = () => void save(x.name, alias.value, pick.value);
    const where = x.current ? " · this PC" : (x.via && ` · ${x.via}`) || "";
    return h("div", { class: "sethost" }, wheel, h("div", { class: "sethostname" }, alias, h("small", { class: "sethint" }, x.name + where)));
  }));
}
/** @param {string[]} order @param {number} i */
async function moveHostUp(order, i) {
  const next = [...order];
  [next[i - 1], next[i]] = [next[i], next[i - 1]];
  if (!await saveSetting({ order: next })) return;
  S.prefs.order = next;
  renderOrder();
  void loadSite();
  setTimeout(() => void loadSite(), 2500);
}
function renderOrder() {
  const order = [...(S.prefs.order || [])].filter((n) => hostList.some((x) => x.name === n));
  for (const x of hostList) if (!order.includes(x.name)) order.push(x.name);
  $("#setorder").replaceChildren(...order.map((name, i) =>
    h("div", { class: "sethost" },
      h("button", { type: "button", class: "ghost small", title: "Move up", disabled: i === 0 ? "" : null, onclick: () => void moveHostUp(order, i) }, "▲"),
      h("div", { class: "sethostname" }, h("b", {}, `${i + 1}. ${hostLabel(name)}`),
        h("small", { class: "sethint" }, name + (name === siteWriter ? " · serves the site now" : "") + (name === hostCurrent ? " · this PC" : ""))))));
}
async function loadSite() {
  /** @type {SiteInfo} */
  const s = await tryGet("/api/site", {});
  siteWriter = s.writer || "";
  applyHeaderHost();
  renderOrder();
}

// A row of on/off chips over a list of ids, saved under one setting.
/** @param {HTMLElement} row @param {[string, string][]} chips id and label @param {(id: string) => boolean} isOn @param {(on: Set<string>) => Record<string, unknown>} fields */
function renderChipRow(row, chips, isOn, fields) {
  const on = new Set(chips.map(([id]) => id).filter(isOn));
  row.replaceChildren(...chips.map(([id, label]) =>
    h("button", { type: "button", class: `fchip${on.has(id) ? " on" : ""}`, onclick: () => {
      if (on.has(id)) on.delete(id); else on.add(id);
      void saveSetting(fields(on)).then((ok) => { if (ok) renderChipRow(row, chips, isOn, fields); });
    } }, label)));
}
/** @type {[string, string][]} */
const STATUS_CHIPS = [
  ["model", "Model"], ["context", "Context"], ["limits", "Limits"], ["cost", "Cost"],
  ["mode", "Mode"], ["folder", "Folder"], ["host", "Host"], ["other", "Other"],
];
const STATUS_DEFAULTS = ["model", "context", "limits", "cost", "mode", "other"];
function renderStatusChips() {
  const shown = () => (Array.isArray(S.prefs.statusitems) ? S.prefs.statusitems : STATUS_DEFAULTS);
  renderChipRow($("#setstatusitems"), STATUS_CHIPS, (id) => shown().includes(id),
    (on) => ({ statusitems: STATUS_CHIPS.map(([k]) => k).filter((k) => on.has(k)) }));
}
function renderKeyChips() {
  /** @type {[string, string][]} */
  const keys = [...document.querySelectorAll("#view-term .keys [data-q]")]
    .flatMap((k) => (k instanceof HTMLElement && k.dataset.q ? [/** @type {[string, string]} */ ([k.dataset.q, k.textContent || ""])] : []));
  // keys hidden elsewhere (not on this screen) stay hidden
  renderChipRow($("#setkeys"), keys, (id) => !(S.prefs.hidekeys || []).includes(id),
    (on) => ({ hidekeys: [...new Set([...(S.prefs.hidekeys || []), ...keys.map(([k]) => k)])].filter((k) => !on.has(k)) }));
}
// Each project's newest main page (a pinned link marked "Main for …" on the shelf).
function projectMains() {
  /** @type {Map<string, ShelfItem>} */
  const mains = new Map();
  for (const it of shelfLive.filter((x) => x.kind === "link" && x.main && x.project).sort((a, b) => (b.main ?? 0) - (a.main ?? 0)))
    if (it.project && !mains.has(it.project)) mains.set(it.project, it);
  return [...mains].sort(([a], [b]) => a.localeCompare(b));
}
/** @param {ShelfItem} it */
async function dropMain(it) {
  try {
    await api("POST", `/api/shelf/${it.id}/main`, { project: "" });
    await loadShelf();
    renderProjects();
  } catch (err) { toast(errText(err)); }
}
function renderProjects() {
  const mains = projectMains();
  $("#setprojects").replaceChildren(...(mains.length ? mains.map(([p, it]) =>
    h("div", { class: "setproject" },
      h("span", { class: "projname", title: p }, p.split("/").pop()),
      h("a", { href: it.url, target: "_blank", rel: "noopener noreferrer", title: it.url }, it.title || it.url),
      h("button", { type: "button", class: "ghost small", title: "Not its main page any more", onclick: () => void dropMain(it) }, "×")))
    : [h("small", { class: "sethint" }, "none yet: a pinned page's \"Main for …\" on the shelf makes it one")]));
}

// ---- logins: one list for the whole Deck (or one host's, `only`), each tool's Log in on a host that lacks it ----
/** @type {ReturnType<typeof setInterval> | number} */
let loginWatch = 0;
// Ask `check` every `ms` (60 times at most) until it says done.
/** @param {number} ms @param {() => Promise<boolean>} check */
function watchLogin(ms, check) {
  clearInterval(loginWatch);
  let n = 0;
  const watch = setInterval(() => void check().then((done) => { if (done || ++n > 60) clearInterval(watch); }), ms);
  loginWatch = watch;
}
/** @typedef {{ box: HTMLElement; only: string }} LoginList */
// Where Log in goes (a host that lacks the tool's login, this one first) and what the row says.
/** @param {Login} t @param {string} only */
function loginPlan(t, only) {
  if (only) return { target: only, what: loginWhat(t, []) };
  const missing = t.missing ?? (t.signedin ? [] : [HOME_HOST]);
  const target = missing.includes(HOME_HOST) ? HOME_HOST : missing[0] || HOME_HOST;
  const some = missing.length > 0 && missing.length < (t.hosts ?? [HOME_HOST]).length;
  return { target, what: loginWhat(t, some ? missing : []) };
}
// A tool signed in on some hosts but not others names the others.
/** @param {Login} t @param {string[]} missingOn */
function loginWhat(t, missingOn) {
  if (t.signedin) return t.what;
  const where = missingOn.length ? ` · sign in on ${missingOn.map(hostLabel).join(", ")}` : "";
  return `${t.what}${where}${t.optional ? " (optional)" : ""}`;
}
/** @param {Login} t @param {LoginList} list */
function loginRow(t, list) {
  const { target, what } = loginPlan(t, list.only);
  const sw = h("button", { type: "button", class: "ghost small", title: `Sign out of ${t.name} and sign in with another account` }, "Switch account");
  sw.onclick = () => void startLogin(list.only || HOME_HOST, t, list, { btn: sw, switching: true });
  const btn = h("button", { type: "button", class: "ghost small" }, "Log in");
  btn.onclick = () => void startLogin(target, t, list, { btn });
  return h("div", { class: "setlogin" },
    h("span", { class: "loginname" }, t.name),
    h("span", { class: "loginwhat", title: what }, what),
    t.signedin ? h("span", { class: "loginok" }, "✓ Signed in", sw) : btn);
}
/** @param {HTMLElement} box @param {{ fresh?: boolean; only?: string }} [opts] */
async function renderLogins(box, opts = {}) {
  const only = opts.only ?? "";
  if (!box.childElementCount) box.replaceChildren(h("small", { class: "sethint" }, "Checking…"));
  const q = [only && "here=1", opts.fresh && "fresh=1"].filter(Boolean).join("&");
  /** @type {Login[]} */
  const list = await tryGet(`${hostBase(only)}/api/logins${q && "?"}${q}`, []);
  const rows = list.map((t) => loginRow(t, { box, only }));
  const chrome = only ? null : await chromeRow(box);
  if (chrome) rows.push(chrome);
  const emptyMsg = only
    ? "No agents installed yet. Install Claude Code, Codex, OpenCode, or Pi — or start a Terminal from + in the meantime."
    : "No agents or tools found on the hosts that answered.";
  box.replaceChildren(...(rows.length ? rows : [h("small", { class: "sethint" }, emptyMsg)]));
}
// The Deck Chrome window's own Chrome profile (deck chrome, deck/chrome_window.py): sign it in to Chrome for your
// extensions, passwords and sync. Only on the PC itself (/api/chrome answers 403 elsewhere).
/** @param {HTMLElement} box */
async function chromeRow(box) {
  /** @type {ChromeState | null} */
  const c = await tryGet("/api/chrome", null);
  if (!c?.installed) return null;
  const what = c.account ? `Deck's Chrome window · ${c.account}` : "Deck's Chrome window: extensions, passwords, sync";
  const btn = h("button", { type: "button", class: "ghost small" }, "Sign in");
  btn.onclick = () => void chromeSignin(box, btn);
  return h("div", { class: "setlogin" },
    h("span", { class: "loginname" }, "Chrome"),
    h("span", { class: "loginwhat", title: what }, what),
    c.account ? h("span", { class: "loginok" }, "✓ Signed in") : btn);
}
/** @param {HTMLElement} box @param {HTMLButtonElement} btn */
async function chromeSignin(box, btn) {
  btn.disabled = true;
  try {
    await api("POST", "/api/chrome/signin");
    toast("Chrome: sign in in the Deck Chrome window, then turn on sync");
    watchLogin(5000, async () => {
      /** @type {ChromeState | null} */
      const c = await tryGet("/api/chrome", null);
      if (!c?.account) return false;
      toast(`Chrome is signed in as ${c.account}`);
      void renderLogins(box);
      return true;
    });
  } catch (e) { toast(errText(e)); }
  finally { if (btn.isConnected) btn.disabled = false; }
}
// The login runs as a session on its host: open its tab once the column lists it, then watch for the sign-in.
/** @param {string} host @param {Login} t @param {LoginList} list @param {{ btn: HTMLButtonElement; switching?: boolean }} opts */
async function startLogin(host, t, list, { btn, switching = false }) {
  btn.disabled = true;
  try {
    /** @type {{ session: string }} */
    const { session } = await api("POST", `${hostBase(host)}/api/logins/${t.tool}${switching ? "?switch=1" : ""}`);
    const name = host === HOME_HOST ? session : `${host}/${session}`;
    for (let i = 0; i < 20 && !S.sessions.some((s) => s.name === fullName(name)); i++) {
      await poll(); await new Promise((r) => setTimeout(r, 250));
    }
    $("#settings").close(); $("#loginask").close();
    openSession(name);
    toast(`${t.name}: click the sign-in link in this tab, then approve in the browser`);
    clearInterval(loginWatch);
    if (switching) return;  // already signed in: the tab itself says when the new account is in
    watchLogin(10000, async () => {
      /** @type {Login[]} */
      const l = await tryGet(`${hostBase(host)}/api/logins?here=1&fresh=1`, []);
      if (!l.find((x) => x.tool === t.tool)?.signedin) return false;
      toast(`${t.name} is signed in on ${hostLabel(host)}`);
      void renderLogins(list.box, { fresh: true, only: list.only });
      return true;
    });
  } catch (e) { toast(errText(e)); }
  finally { if (btn.isConnected) btn.disabled = false; }
}

// ---- Default model and Default effort rows, from the agents ----
/** @typedef {{ id: string; name: string; hint?: string; blank?: string }} ModelEntry */
/** @type {ModelEntry} */
const COMPUTER = { id: "computer", name: "Computer", hint: "Claude Computer sessions; blank: Claude's (other agents use their own)", blank: "Claude's model" };
// Computer sessions run Claude, so they list Claude's models.
/** @type {Record<string, string>} */
const MODEL_LIST = { computer: "claude" };
/** @returns {ModelEntry[]} */
const modelEntries = () => [...AGENTS.filter((a) => !a.noModelList).map((a) => ({ id: a.id, name: a.name, hint: a.modelHint })), COMPUTER];
const levelAgents = () => AGENTS.filter((a) => !a.noModelList);
/** @type {Map<string, Promise<ModelRow[] | null>>} */
let levelModelsCache = new Map();
function renderAgentDefaults() {
  $("#setmodels").replaceChildren(...modelEntries().map((a) => h("label", { class: "setrow" },
    a.name,
    a.hint ? h("small", { class: "sethint" }, a.hint) : null,
    h("select", { name: `model-${a.id}`, "aria-label": `${a.name}${a.id === "computer" ? " session" : ""} default model` },
      h("option", { value: "" }, a.blank || "Agent default")))));
  $("#setlevels").replaceChildren(...MODEL_LEVELS.map((lvl) => h("div", { class: "setrow setlevel" },
    h("span", {}, lvl.label),
    h("div", { class: "setlevel-picks" },
      h("select", { name: `level-agent-${lvl.id}`, "aria-label": `${lvl.label} agent` },
        h("option", { value: "" }, "Unset"),
        ...levelAgents().map((a) => h("option", { value: a.id }, a.name))),
      h("select", { name: `level-model-${lvl.id}`, "aria-label": `${lvl.label} model` },
        h("option", { value: "" }, "Agent default"))))));
  $("#setefforts").replaceChildren(...AGENTS.flatMap((a) => (a.effort ? [h("label", { class: "setrow" },
    a.name,
    h("select", { name: `effort-${a.id}`, "aria-label": `${a.name} default effort` },
      h("option", { value: "" }, "Agent default"),
      ...a.effort.map((lvl) => h("option", {}, lvl))))] : [])));
}
renderAgentDefaults();

let settingsOpenSeq = 0;
// A saved model the host no longer lists stays a choice.
/** @param {HTMLSelectElement} select @param {string} kind @param {ModelRow[]} models @param {string} first */
function fillModels(select, kind, models, first) {
  const current = S.prefs.model?.[kind] || "";
  select.replaceChildren(h("option", { value: "" }, first),
    ...models.map((m) => h("option", { value: m.model }, m.displayName || m.model)));
  if (current && !models.some((m) => m.model === current)) select.append(h("option", { value: current }, current));
  select.value = current;
}
/** @typedef {Promise<{ data?: ModelRow[] }>} ModelsAnswer */
// One row's models: null when no host could list them.
/** @param {ModelsAnswer} answer */
async function modelsOf(answer) {
  try {
    const { data } = await answer;
    return (data || []).filter((m) => m.model);
  } catch {
    return null;
  }
}
/** @param {string} kind @param {ModelsAnswer | null} [sharedFetch] */
async function loadModelDefaults(kind, sharedFetch = null) {
  const seq = settingsOpenSeq;
  const select = optField(`model-${kind}`);
  if (!(select instanceof HTMLSelectElement)) return;
  const list = MODEL_LIST[kind] || kind;
  fillModels(select, kind, [], "Loading…"); select.disabled = true;
  const models = await modelsOf(sharedFetch || api("GET", `/api/models/${list}`));
  if (seq !== settingsOpenSeq) return;
  fillModels(select, kind, models ?? [], kind === "computer" ? "Claude's model" : "Agent default");
  if (!models) $("#seterr").textContent = `Could not load ${AGENT_NAME[list] || list} models on any host.`;
  select.disabled = false;
}
/** @param {HTMLSelectElement} select @param {string} current @param {ModelRow[] | null} models @param {string} first */
function fillLevelModels(select, current, models, first) {
  const rows = models || [];
  select.replaceChildren(h("option", { value: "" }, first),
    ...rows.map((m) => h("option", { value: m.model }, m.displayName || m.model)));
  if (current && !rows.some((m) => m.model === current)) select.append(h("option", { value: current }, current));
  select.value = current;
}
/** @param {string} agent */
function cachedLevelModels(agent) {
  const hit = levelModelsCache.get(agent);
  if (hit) return hit;
  const req = api("GET", `/api/models/${agent}`);
  req.catch(() => undefined);
  const loaded = modelsOf(req);
  levelModelsCache.set(agent, loaded);
  return loaded;
}
/** @param {ModelLevelKey} lvlId */
async function loadLevelModels(lvlId) {
  const seq = settingsOpenSeq;
  const select = optField(`level-model-${lvlId}`);
  const agent = S.prefs.model_levels?.[lvlId]?.agent;
  if (!(select instanceof HTMLSelectElement)) return;
  if (!agent) { fillLevelModels(select, "", [], "Select agent…"); select.disabled = true; return; }
  fillLevelModels(select, "", [], "Loading…");
  select.disabled = true;
  const models = await cachedLevelModels(agent);
  const latest = S.prefs.model_levels?.[lvlId];
  if (seq !== settingsOpenSeq || !latest || latest.agent !== agent) return;
  fillLevelModels(select, latest.model || "", models, "Agent default");
  select.disabled = false;
}

// ---- opening Settings: every control shows the current setting ----
const CHECKS_ON = ["chatjump", "chattools", "composer", "statusbar", "agentpick", "hosting"]; // on unless turned off
const CHECKS_OFF = ["yolo", "thinkopen", "notesopen", "sessionagents", "padfullshut", "debug", "scripts", "git_checkpoints"];
/** @type {[string, string][]} */
const TEXTS = [["theme", "system"], ["palette", "default"], ["shelfnew", "bottom"], ["sendmode", "queue"], ["folder", ""], ["statusfmt", ""], ["acp_command", ""]];
function fillControls() {
  for (const k of CHECKS_ON) syncValue(k, S.prefs[k] !== false);
  for (const k of CHECKS_OFF) syncValue(k, !!S.prefs[k]);
  for (const [k, dflt] of TEXTS) { const v = S.prefs[k]; setValue(k, typeof v === "string" && v ? v : dflt); }
  f("font").value = String(font());
  f("ui").value = String(Math.round(uiZoom() * 100));
  f("uitext").value = String(Math.round(uiText() * 100));
  $("#setfontval").textContent = `${font()}px`;
}
const lastAgentLabel = () => `Last used${AGENT_NAME[S.prefs.agent] ? ` (now ${AGENT_NAME[S.prefs.agent]})` : ""}`;
/** @param {string[]} here @param {string[]} agents */
function defaultAgentValue(here, agents) {
  if (S.prefs.agentlast) return "last";
  return agents.includes(S.prefs.agent) ? S.prefs.agent : here[0] || "claude";
}
function fillAgentControls() {
  const here = agentsOn(S.prefs), agents = Object.keys(AGENT_NAME);
  $("#setagent").replaceChildren(
    h("option", { value: "last" }, lastAgentLabel()),
    ...agents.map((a) => h("option", { value: a },
      here.includes(a) ? AGENT_NAME[a] : `${AGENT_NAME[a]} (not on this host)`)),
  );
  f("agent").value = defaultAgentValue(here, agents);
  $("#setagentwrap").hidden = S.prefs.agentpick !== false;
  for (const a of AGENTS) if (a.effort) f(`effort-${a.id}`).value = S.prefs.effort?.[a.id] || "";
  for (const a of modelEntries()) f(`model-${a.id}`).value = S.prefs.model?.[a.id] || "";
  showModelLevels();
}
/** @param {number} seq */
function fillStt(seq) {
  const sel = $("#sttmodels"), cur = S.prefs.stt_model || "auto";
  if (![...sel.options].some((o) => o.value === cur)) sel.append(h("option", { value: cur }, cur));
  sel.value = cur;
  updateSttHint();
  if (S.prefs.transcribe) void loadSttModels(seq);
}
// The STT service's own list (deck/api/transcribe.py); none: the built-in options stay.
/** @param {number} seq */
async function loadSttModels(seq) {
  /** @type {{ models?: unknown[]; reachable?: boolean; gpu?: boolean } | null} */
  const res = await tryGet("/api/transcribe/models", null);
  if (!res || seq !== settingsOpenSeq) return;
  sttServer = { reachable: res.reachable, gpu: !!res.gpu };
  if (Array.isArray(res.models) && res.models.length) applySttModelOptions($("#sttmodels"), res.models);
  updateSttHint();
}
function openSettings() {
  const seq = ++settingsOpenSeq;
  pendingSttOptions = null;
  renderAgentDefaults();
  $("#setform").querySelector("details.setsec")?.toggleAttribute("open", wide.matches);
  const saved = readKey("deck-settab");
  setTab(["general", "plugins", "hosts"].includes(saved) ? saved : "look");
  $("#setalias").value = deckName;
  $("#setalias").placeholder = hostCurrent;
  renderSwatches();
  $("#seterr").textContent = "";
  fillControls();
  fillAgentControls();
  fillStt(seq);
  /** @type {ModelsAnswer} */
  const claudeModels = api("GET", "/api/models/claude");
  claudeModels.catch(() => undefined); // each row reports its own failure
  levelModelsCache = new Map([["claude", modelsOf(claudeModels)]]);
  for (const a of modelEntries()) {
    const shared = (a.id === "claude" || a.id === "computer") ? claudeModels : null;
    const answer = shared || api("GET", `/api/models/${a.id}`);
    if (!shared) {
      answer.catch(() => undefined);
      levelModelsCache.set(a.id, modelsOf(answer));
    }
    void loadModelDefaults(a.id, answer);
  }
  for (const lvl of MODEL_LEVELS) void loadLevelModels(lvl.id);
  renderStatusChips();
  renderKeyChips();
  renderProjects();
  void loadPlugins();
  void renderLogins($("#setlogins"));
  renderAccent();
  updateApkLink();
  $("#settings").showModal();
}

// ---- voice model: the STT service's models, with size and streaming type ----
/** @type {unknown[] | null} */
let pendingSttOptions = null;
/** @type {{ reachable?: boolean; gpu: boolean } | null} */
let sttServer = null;
function sttServerNote() {
  if (sttServer?.reachable === false) return "STT server offline on this host";
  if (sttServer?.reachable) return sttServer.gpu ? "GPU active" : "CPU";
  return "";
}
function updateSttHint() {
  const list = $("#sttmodels");
  const opt = [...list.options].find((o) => o.value === (list.value || S.prefs.stt_model || "auto"));
  const { size, mode } = opt?.dataset ?? {};
  const parts = [size && `Size: ${size}`, mode && `Type: ${mode}`, sttServerNote()].filter(Boolean);
  $("#stthint").textContent = parts.length ? parts.join(" · ") : "speech-to-text backend (model size & streaming type)";
}
// One model as the service lists it: an id, or {id, label, size, mode | streaming}.
/** @param {unknown} v */
const text = (v) => (typeof v === "string" || typeof v === "number" ? String(v) : "");
/** @param {unknown} m @returns {SttOption | null} */
function sttOption(m) {
  if (typeof m === "string") return m ? { id: m, label: m, size: "", mode: "" } : null;
  if (!isRecord(m) || typeof m.id !== "string" || !m.id) return null;
  const streaming = { true: "Streaming", false: "Not streaming" }[String(m.streaming)] ?? "";
  return { id: m.id, label: text(m.label) || m.id, size: text(m.size), mode: text(m.mode) || streaming };
}
/** @param {unknown[]} items @param {string} cur */
function sttEntries(items, cur) {
  /** @type {Map<string, SttOption>} */
  const byId = new Map();
  for (const e of [...items, { id: "auto", label: "Auto" }].map(sttOption)) if (e && !byId.has(e.id)) byId.set(e.id, e);
  if (!byId.has(cur)) byId.set(cur, { id: cur, label: cur, size: "", mode: "" });
  return [...byId.values()];
}
// An open dropdown is not replaced under the user's finger: the new list waits for blur.
/** @param {HTMLSelectElement} list @param {unknown[]} items */
function applySttModelOptions(list, items) {
  const cur = S.prefs.stt_model || "auto";
  const entries = sttEntries(items, cur);
  const same = list.options.length === entries.length
    && entries.every((e, i) => list.options[i]?.value === e.id && list.options[i]?.textContent === e.label);
  if (same) {
    entries.forEach((e, i) => {
      const opt = list.options[i];
      if (e.size) opt.dataset.size = e.size;
      if (e.mode) opt.dataset.mode = e.mode;
    });
  } else if (document.activeElement === list) {
    pendingSttOptions = items;
    return;
  } else {
    pendingSttOptions = null;
    list.replaceChildren(...entries.map((e) => h("option", {
      value: e.id,
      ...(e.size ? { "data-size": e.size } : {}),
      ...(e.mode ? { "data-mode": e.mode } : {}),
    }, e.label)));
  }
  if (list.value !== cur) list.value = cur;
  updateSttHint();
}
$("#sttmodels").addEventListener("blur", () => {
  if (pendingSttOptions) applySttModelOptions($("#sttmodels"), pendingSttOptions);
});
$("#sttmodels").addEventListener("change", updateSttHint);

// ---- saving: applied at once, sent to the host, undone if the host refuses ----
/** @type {ReturnType<typeof setTimeout> | undefined} */
let savedTimer;
const showFont = () => { f("font").value = String(font()); $("#setfontval").textContent = `${font()}px`; };
const showUi = () => { f("ui").value = String(Math.round(uiZoom() * 100)); };
const showUiText = () => { f("uitext").value = String(Math.round(uiText() * 100)); };
/** @param {string} k @returns {(v: unknown) => void} */
const showMap = (k) => (v) => { if (isRecord(v)) for (const [m, mv] of Object.entries(v)) syncValue(`${k}-${m}`, mv); };
/** @param {ModelLevelKey} lvlId @param {ModelLevelSpec | undefined} entry */
function syncLevelRow(lvlId, entry) {
  const agent = typeof entry?.agent === "string" ? entry.agent : "";
  const model = typeof entry?.model === "string" ? entry.model : "";
  syncValue(`level-agent-${lvlId}`, agent);
  const mSel = optField(`level-model-${lvlId}`);
  if (!(mSel instanceof HTMLSelectElement)) return;
  if (!agent) {
    fillLevelModels(mSel, "", [], "Select agent…");
    mSel.disabled = true;
    return;
  }
  if (model && ![...mSel.options].some((o) => o.value === model)) mSel.append(h("option", { value: model }, model));
  mSel.value = model;
  mSel.disabled = false;
}
function showModelLevels() {
  for (const lvl of MODEL_LEVELS) syncLevelRow(lvl.id, S.prefs.model_levels?.[lvl.id]);
}
// Settings whose control is not simply the input of that name.
/** @type {Map<string, (v: unknown) => void>} */
const SHOW = new Map([
  ["font", showFont], ["pcfont", showFont], ["ui", showUi], ["pcui", showUi], ["uitext", showUiText], ["pcuitext", showUiText],
  ["statusitems", renderStatusChips], ["model", showMap("model")], ["model_levels", showModelLevels], ["effort", showMap("effort")],
  ["agent", () => {}], ["stt_model", (v) => { f("stt_model").value = text(v) || "auto"; updateSttHint(); }],
]);
/** @param {string} k @param {unknown} v */
function syncControl(k, v) {
  const show = SHOW.get(k);
  if (show) show(v);
  else if (typeof v !== "object") syncValue(k, v);
}
/** @param {string} name @param {unknown} v */
function syncValue(name, v) {
  const el = optField(name);
  if (el instanceof HTMLInputElement && el.type === "checkbox") el.checked = !!v;
  else setValue(name, text(v));
}
function refreshThinkBlocks() {
  for (const d of document.querySelectorAll(".cthink:not(.live)"))
    d.replaceWith(thinkBlock(d.lastChild?.textContent || ""));
}
function syncAgentSelect() {
  const sel = optField("agent");
  if (!sel) return;
  const lastOpt = sel.querySelector('option[value="last"]');
  if (lastOpt) lastOpt.textContent = lastAgentLabel();
  sel.value = S.prefs.agentlast ? "last" : (S.prefs.agent || "claude");
}
// Controls that show a setting changed elsewhere (another tab, a refused save rolled back).
/** @param {Record<string, unknown>} fields */
function syncSettingControls(fields) {
  for (const [k, v] of Object.entries(fields)) syncControl(k, v);
  if ("agent" in fields || "agentlast" in fields) syncAgentSelect();
  if ("thinkopen" in fields) refreshThinkBlocks();
  if ("notesopen" in fields) for (const d of document.querySelectorAll(".ctool.cnotes")) d.toggleAttribute("open", !!S.prefs.notesopen);
  if ("agentpick" in fields) $("#setagentwrap").hidden = !!S.prefs.agentpick;
}
// Objects merge key by key on the host, so the page merges them the same way.
const MERGED = new Set(["hostnames", "model", "model_levels", "effort"]);
/** @param {Record<string, unknown>} fields */
function applyLocally(fields) {
  // copies, so the rollback is not changed by the merge below
  const before = Object.fromEntries(Object.keys(fields).map((k) => [k, /** @type {unknown} */ (structuredClone(S.prefs[k]))]));
  for (const [k, v] of Object.entries(fields)) {
    const cur = S.prefs[k];
    S.prefs[k] = MERGED.has(k) && isRecord(v) && !Array.isArray(v) ? { ...(isRecord(cur) ? cur : {}), ...v } : v;
  }
  writeJson("deck-prefs", S.prefs);
  return before;
}
/** @param {Record<string, unknown>} before @param {unknown} err */
function rollBack(before, err) {
  for (const [k, v] of Object.entries(before)) { if (v === undefined) delete S.prefs[k]; else S.prefs[k] = v; }
  writeJson("deck-prefs", S.prefs);
  applyPrefs();
  if ("layout" in before) applyLayout();
  syncSettingControls(before);
  renderSwatches();
  renderKeyChips();
  $("#seterr").textContent = errText(err); toast(errText(err));
}
// A host busy syncing answers 503 with retry: one more try.
/** @param {Record<string, unknown>} fields */
async function putSettings(fields) {
  try {
    await api("PUT", "/api/settings", fields);
  } catch (err) {
    const e = /** @type {{ retry?: boolean; status?: number }} */ (err);
    if (!e.retry && e.status !== 503) throw err;
    await new Promise((r) => setTimeout(r, 700));
    await api("PUT", "/api/settings", fields);
  }
}
/** @param {Record<string, unknown>} fields */
async function saveSetting(fields) {
  $("#seterr").textContent = "";
  const before = applyLocally(fields);
  const done = holdPrefs(fields);
  applyPrefs();
  syncSettingControls(fields);
  try {
    await putSettings(fields);
  } catch (err) {
    done(false);
    rollBack(before, err);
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
// A default model or effort row: the whole map goes up, a cleared row as "" so the host drops it.
/** @param {"model" | "effort"} key @param {string} kind @param {string} value */
function saveDefault(key, kind, value) {
  const map = { ...S.prefs[key] };
  if (value) map[kind] = value; else delete map[kind];
  return saveSetting({ [key]: { ...map, [kind]: value } });
}
/** @param {ModelLevelSpec | undefined} cur @param {string} agent */
function nextLevelAgent(cur, agent) {
  if (!agent) return null;
  return cur?.effort && agent === cur.agent ? { agent, effort: cur.effort } : { agent };
}
/** @param {ModelLevelSpec | undefined} cur @param {string} fallbackAgent @param {string} model @returns {ModelLevelSpec | undefined} */
function nextLevelModel(cur, fallbackAgent, model) {
  const agent = cur?.agent || fallbackAgent;
  if (!agent) return undefined;
  return { agent, ...(model ? { model } : {}), ...(cur?.effort ? { effort: cur.effort } : {}) };
}
/** @param {ModelLevelKey} lvlId @param {"agent" | "model"} part @param {string} value */
async function saveLevel(lvlId, part, value) {
  const cur = S.prefs.model_levels?.[lvlId];
  const isAgent = part === "agent";
  const next = isAgent ? nextLevelAgent(cur, value) : nextLevelModel(cur, optField(`level-agent-${lvlId}`)?.value || "", value);
  if (next === undefined) return false;
  const saving = saveSetting({ model_levels: { [lvlId]: next } });
  if (isAgent) void loadLevelModels(lvlId);
  const ok = await saving;
  if (isAgent && !ok) void loadLevelModels(lvlId);
  return ok;
}
/** @param {HTMLInputElement | HTMLSelectElement} el */
function controlValue(el) {
  if (el instanceof HTMLInputElement && el.type === "checkbox") return el.checked;
  if (el.type === "range" || el.name === "ui" || el.name === "uitext") return +el.value;
  return el instanceof HTMLInputElement && el.type === "radio" ? el.value : el.value.trim();
}
// Sizes are saved per layout (PC or phone).
/** @param {string} name */
function prefKey(name) {
  switch (name) {
    case "font": return fontKey();
    case "ui": return uiKey();
    case "uitext": return uiTextKey();
    default: return name;
  }
}
/** @param {HTMLInputElement | HTMLSelectElement} el */
function saveControl(el) {
  const ml = /^level-(agent|model)-(weak|medium|big)$/.exec(el.name);
  if (ml) {
    const lvl = MODEL_LEVELS.find((x) => x.id === ml[2]);
    if (lvl) return saveLevel(lvl.id, ml[1] === "agent" ? "agent" : "model", el.value);
  }
  const m = /^(model|effort)-(.+)$/.exec(el.name);
  if (m?.[1] === "model") el.value = el.value.trim();
  if (m) return saveDefault(m[1] === "model" ? "model" : "effort", m[2], el.value);
  // Default agent: "Last used" keeps `agent` and follows each agent session started (05-tabs.js startAgent).
  if (el.name === "agent") return saveSetting(el.value === "last" ? { agentlast: true } : { agent: el.value, agentlast: false });
  return saveSetting({ [prefKey(el.name)]: controlValue(el) });
}
form.addEventListener("change", (e) => {
  const el = e.target;
  if ((el instanceof HTMLInputElement || el instanceof HTMLSelectElement) && el.name && el.name !== "appfailover") void saveControl(el);
});
form.addEventListener("submit", (e) => { e.preventDefault(); if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });

// The text-size slider: a sideways touch on its row slides it, an upward one scrolls the sheet.
const range = /** @type {HTMLInputElement} */ (f("font")); // <input type="range"> in index.html
range.oninput = () => { $("#setfontval").textContent = `${range.value}px`; };
{
  const row = range.closest("label");
  /** @type {{ x: number; y: number; pid: number; sliding: boolean } | null} */
  let touch = null;
  /** @param {number} x */
  const to = (x) => {
    const r = range.getBoundingClientRect(), lo = +range.min, hi = +range.max;
    range.value = String(Math.round(lo + Math.min(1, Math.max(0, (x - r.left) / r.width)) * (hi - lo)));
    range.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const unlisten = () => { removeEventListener("pointerup", end); removeEventListener("pointercancel", end); };
  /** @param {PointerEvent} ev */
  function end(ev) {
    if (touch && ev.pointerId !== touch.pid) return;
    unlisten();
    if (ev.type === "pointerup" && touch?.sliding) range.dispatchEvent(new Event("change", { bubbles: true }));
    touch = null;
  }
  row?.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse") return;
    touch = { x: e.clientX, y: e.clientY, pid: e.pointerId, sliding: false };
    addEventListener("pointerup", end);
    addEventListener("pointercancel", end);
  });
  row?.addEventListener("pointermove", (e) => {
    if (!touch || e.pointerId !== touch.pid) return;
    const dx = Math.abs(e.clientX - touch.x), dy = Math.abs(e.clientY - touch.y);
    if (!touch.sliding && dx > 8 && dx > dy) { touch.sliding = true; tryCapture(row, e.pointerId); }
    else if (!touch.sliding && dy > 8) { touch = null; unlisten(); return; }
    if (touch.sliding) to(e.clientX);
  });
}
$("#setclose").onclick = () => $("#settings").close();

// ---- tabs: Appearance, General, Plugins, and Hosts once there are two ----
const ONE_HOST = "Hosts applies once this Deck has more than one host configured.";
const oneHost = () => hostList.length < 2;
/** @param {string} tab */
function setTab(tab) {
  const one = oneHost();
  const hostsTab = $("#settabs").querySelector('[data-tab="hosts"]');
  hostsTab?.classList.toggle("off", one);
  hostsTab?.setAttribute("title", one ? ONE_HOST : "");
  $("#sethostsone").hidden = !one; $("#sethostsmany").hidden = one;
  if (one && tab === "hosts") tab = "look";
  form.dataset.tab = tab;
  for (const b of $("#settabs").querySelectorAll("[data-tab]")) b.setAttribute("aria-selected", String(b.getAttribute("data-tab") === tab));
  writeKey("deck-settab", tab);
}
for (const b of $("#settabs").querySelectorAll("[data-tab]")) b.addEventListener("click", () => {
  const tab = b.getAttribute("data-tab") || "look";
  if (tab === "hosts" && oneHost()) { toast(ONE_HOST); return; }
  setTab(tab); $("#settings").scrollTop = 0;
});
// One host: the page's colour comes from `led` (settings.hosts lists no hosts), so the accent saves it too.
function renderAccent() {
  const me = hostList.find((x) => x.current) || { name: hostCurrent, aka: "", led: S.led };
  const cur = hexColor(me.led, "#f1690e");
  $("#setaccent").value = cur;
  $("#setaccentwheel").style.setProperty("--c", cur);
  $("#setaccent").onchange = () => {
    const c = hexColor($("#setaccent").value, cur);
    $("#setaccentwheel").style.setProperty("--c", c);
    void saveSetting({ led: c, hostnames: { [me.name]: { alias: me.aka || "", led: c } } });
  };
}
function updateApkLink() {
  $("#apkbtn").hidden = !!window.Capacitor || !/Android/i.test(navigator.userAgent) || S.prefs.apk === false;
}
$("#guidebtn").onclick = () => { $("#guide").showModal(); $("#guide").scrollTop = 0; };
updateApkLink();
$("#appbtn").hidden = true;
if (window.Capacitor) {
  void Promise.resolve()
    .then(() => window.Capacitor?.Plugins?.Hosts?.info?.())
    .then((r) => { $("#appbtn").hidden = !!r?.playStore; })
    .catch(() => { $("#appbtn").hidden = false; });
}
$("#appbtn").onclick = async () => {
  $("#applinkurl").value = ""; $("#applinkerr").textContent = "";
  $("#applink").showModal();
  try {
    /** @type {{ url: string }} */
    const { url } = await api("POST", "/api/app/link");
    $("#applinkurl").value = url;
    $("#applinkopen").href = url;
  } catch (err) { $("#applinkerr").textContent = errText(err); }
};
$("#applinkcopy").onclick = () => copyText($("#applinkurl").value).then(
  () => { $("#applinkcopy").textContent = "Copied ✓"; }, () => { $("#applinkerr").textContent = "Can't copy: select the link and copy it"; });
$("#applinkurl").onclick = () => $("#applinkurl").select();
$("#hostsbtn").hidden = !window.Capacitor;
$("#hostsbtn").onclick = () => { location.href = "https://localhost/#hosts"; };
$("#guideclose").onclick = () => $("#guide").close();

$("#docsendon").onchange = () => saveState({ readernote: $("#docsendon").checked });
$("#codesendon").onchange = () => saveState({ readernote: $("#codesendon").checked });

export { hostLabel, hostList, loadHosts, renderLogins, saveSetting };
