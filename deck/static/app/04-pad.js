// @ts-check
import {
  $, AGENT_NAME, AGENTS, agentsOn, api, asksArg, clock, confirmTwice, errText, fullName, h, HOME_HOST, hostBase, ICON, icon,
  field, MODEL_LEVELS, poll, readJson, readKey, realName, route, S, startPointerDrag, TEXT_LABEL, toast, wide, writeJson, writeKey,
} from "./01-core.js";
import { scriptMenu } from "./05-tabs.js";
import { openSession } from "./06-terminal.js";
import { saveFile } from "./10-shelf.js";
import { hostList, tempTag } from "./13-settings.js";

$("#askagent").replaceChildren(...AGENTS.map((a, i) =>
  h("label", { id: ["opencode", "pi", "agy"].includes(a.id) ? `ask${a.id}` : null },
    h("input", { type: "radio", name: "agent", value: a.id, ...(i === 0 ? { checked: "" } : {}) }),
    h("span", {}, icon(a.id), " ", a.name))));
$("#edit").querySelector(".types")?.replaceChildren(
  h("label", {}, h("input", { type: "radio", name: "type", value: "shell" }), h("span", {}, `${ICON.shell} Shell`)),
  ...AGENTS.map((a) => h("label", {}, h("input", { type: "radio", name: "type", value: a.id }), h("span", {}, icon(a.id), " ", a.name))));

const BUTTONS_CACHE_KEY = "deck-buttons-cache";
S.buttons = readJson(BUTTONS_CACHE_KEY, /** @type {ButtonItem[]} */ ([]));

async function loadButtons() {
  if (S.buttons.length) renderPad();
  /** @type {ButtonItem[]} */
  const fresh = await api("GET", "/api/buttons");
  S.buttons = fresh;
  writeJson(BUTTONS_CACHE_KEY, fresh);
  renderPad();
}

/** @param {ButtonItem} b */
const runFor = (b) => S.sessions.find((s) => s.button === b.id && s.running) || null;

/** @type {string[]} */
let padOrder = [];
let padBusy = false;
let padOpen = readKey("deck-padcol") === "open";
const padTip = () => { $("#padhead").title = padOpen ? "Hide the session column" : "Show the session column"; };
$("#padcol").classList.toggle("shut", !padOpen);
padTip();
$("#padhead").onclick = () => {
  padOpen = !padOpen;
  writeKey("deck-padcol", padOpen ? "open" : "shut");
  $("#padcol").classList.toggle("shut", !padOpen);
  padTip();
};
$("#padcol").addEventListener("click", (e) => {
  if (wide.matches) return;
  if (e.target === $("#padcol") || e.target === $("#chips")) $("#padhead").click();
});

$("#padadd").onclick = () => openEdit(null);
function applyScriptShut() {
  const n = S.buttons.length, btn = $("#scriptsbtn");
  $("#padscripts").hidden = !(S.prefs.scripts || n);
  $("#scriptscount").textContent = String(n);
  $("#scriptscount").hidden = !n;
  $("#scriptsdlgcount").textContent = String(n);
  $("#scriptsempty").hidden = n > 0;
  const runs = S.buttons.flatMap((b) => runFor(b) ?? []);
  btn.classList.toggle("lit", runs.length > 0);
  btn.classList.toggle("needs", runs.some((r) => r.state === "needs_you"));
  btn.title = n ? `Scripts (${n})` : "Scripts";
}
$("#scriptsbtn").addEventListener("click", () => {
  renderPad();
  $("#scriptsdlg").showModal();
  void loadButtons();
});
$("#scriptsdlg").addEventListener("click", (e) => {
  if (e.target === $("#scriptsdlg")) $("#scriptsdlg").close();
});

function renderPad() {
  if (padBusy) return;
  /** @param {ButtonItem} b @param {number} i */
  const rank = (b, i) => { const p = padOrder.indexOf(b.id); return p < 0 ? i + padOrder.length : p; };
  const ordered = S.buttons.map((b, i) => ({ b, i, r: rank(b, i) })).sort((a, b) => a.r - b.r || a.i - b.i).map((x) => x.b);
  const pad = $("#pad");
  const k = ordered.map((b) => {
    const run = runFor(b);
    return `${b.id}\t${b.type}\t${b.label}\t${run?.state || ""}\t${run?.created || ""}`;
  }).join("\n");
  if (pad.dataset.key === k) { applyScriptShut(); return; }
  pad.dataset.key = k;
  pad.replaceChildren(...ordered.map(key));
  applyScriptShut();
}

/** @param {EventTarget | null} t */
const cellOf = (t) => (t instanceof Element ? t.closest("#pad .cell") : null);
startPointerDrag($("#pad"), {
  holdMs: 450, dist: 10, waitMove: true,
  onDown(e) {
    const cell = cellOf(e.target);
    return cell instanceof HTMLElement ? { target: cell } : null;
  },
  immediate: () => false,
  onHold(st) {
    padBusy = true;
    navigator.vibrate?.(25);
    st.target.classList.add("lifted");
  },
  onMove(st, e) {
    const over = cellOf(document.elementFromPoint(e.clientX, e.clientY));
    if (!over || over === st.target) return;
    const kids = [...$("#pad").children];
    $("#pad").insertBefore(st.target, kids.indexOf(over) < kids.indexOf(st.target) ? over : over.nextSibling);
  },
  onCancel(st) {
    st.target.classList.remove("lifted");
    padBusy = false;
    $("#pad").dataset.key = "";
    renderPad();
  },
  onEnd(st) {
    st.target.classList.remove("lifted");
    padBusy = false;
    if (st.moved) void savePadOrder();
    else if (st.held) openEdit(S.buttons.find((b) => b.id === st.target.dataset.id) ?? null);
  },
});
$("#pad").addEventListener("contextmenu", (e) => { if (cellOf(e.target)) e.preventDefault(); });

async function savePadOrder() {
  padOrder = [...$("#pad").children].flatMap((c) => (c instanceof HTMLElement && c.dataset.id ? [c.dataset.id] : []));
  try { await api("PUT", "/api/settings", { pad: padOrder }); }
  catch (e) { toast(errText(e)); }
}

/** @param {ButtonItem} b */
function key(b) {
  const run = runFor(b);
  const st = run?.state;
  const el = h("button", { type: "button", class: `key chip t-${b.type}${run ? " lit" : ""}${st === "needs_you" ? " needs" : ""}`, "aria-label": b.label,
    onclick: () => press(b, el) },
    h("span", { class: "kicon" }, icon(b.type)),
    h("span", { class: "klabel" }, b.label),
    h("span", { class: `kstate${run ? "" : " off"}`, "data-clock": run && st !== "needs_you" ? run.created : null },
      run ? clock(run.created) : "00:00"));
  const cell = h("div", { class: "cell", "data-id": b.id }, el);
  cell.addEventListener("contextmenu", (e) => {
    if (window.matchMedia("(pointer: coarse)").matches) return;
    e.preventDefault();
    scriptMenu(b, e.clientX, e.clientY);
  });
  return cell;
}

/** @param {ButtonItem} b @param {HTMLElement} el */
async function press(b, el) {
  navigator.vibrate?.(12);
  el.classList.add("pressed");
  setTimeout(() => el.classList.remove("pressed"), 350);
  $("#scriptsdlg").close();
  const run = runFor(b);
  if (run && b.type === "shell") showRun(run.name, b.label);
  else if (run && !b.pick_agent) openSession(run.name);
  else if ((AGENT_NAME[b.type] && (!b.text || b.pick_agent)) || asksArg(b)) await openAsk({ k: "key", b });
  else await launch(b);
}

/** @typedef {{ text?: string; cwd?: string; yolo?: boolean; worktree?: boolean; agent?: string; arg?: string; args?: string[] }} LaunchOpts */
/** @param {ButtonItem} b @param {string} chosen @param {LaunchOpts} ov */
function remoteKeyBody(b, chosen, ov) {
  const bin = b.bins?.[chosen] || (chosen === b.type ? b.bin : "");
  /** @type {Record<string, unknown>} */
  const body = { ...b, type: chosen, bin: bin || "" };
  if (chosen !== b.type) { delete body.model_level; delete body.model; }
  for (const [k, v] of Object.entries(ov)) if (k !== "agent" && (k === "yolo" || v)) body[k] = v;
  return body;
}
/** @param {ButtonItem} b @param {LaunchOpts} [overrides] */
async function startKey(b, overrides) {
  if (!b.host || b.host === HOME_HOST) {
    /** @type {{ session: string }} */
    const r = await api("POST", `/api/run/${encodeURIComponent(b.id)}`, overrides);
    return r.session;
  }
  const ov = overrides || {};
  const chosen = ov.agent && b.type !== "shell" ? ov.agent : b.type;
  /** @type {{ session: string }} */
  const r = await api("POST", `${hostBase(b.host)}/api/run`, remoteKeyBody(b, chosen, ov));
  return `${b.host}/${r.session}`;
}
/** @param {ButtonItem} b @param {LaunchOpts} [overrides] */
async function launch(b, overrides) {
  try {
    const session = await startKey(b, overrides);
    await poll();
    if (b.type !== "shell") openSession(session);
    else showRun(fullName(session), b.label);
  } catch (e) { toast(errText(e)); }
}

/** @type {ReturnType<typeof setInterval> | undefined} */
let runPoll;
let runName = "";
/** @type {Set<string>} */
const runSaving = new Set();
/** @param {string} text */
const tidyRun = (text) => text.replace(/\n*Pane is dead[^\n]*\s*$/, "").replace(/\n{3,}/g, "\n\n").trim();
/** @param {Session | undefined} s */
function runEnd(s) {
  if (!s) return "closed";
  const exit = /** @type {{ exit?: number | string | null }} */ (s).exit;
  return exit === "0" || exit === 0 ? "done" : `exited ${exit ?? ""}`.trim();
}
/** @param {string} name */
async function showRunText(name) {
  const box = $("#runtext"), atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 8;
  /** @type {{ text?: string; files?: { file: string }[] }} */
  const { text, files } = await api("GET", `/api/sessions/${encodeURIComponent(name)}/text`).catch(() => ({}));
  if (!$("#runout").open || runName !== name) return;
  if (files) void saveRunFiles(name, files);
  const shown = text === undefined ? null : tidyRun(text);
  if (shown === null || shown === box.textContent) return;
  box.textContent = shown;
  if (atEnd) box.scrollTop = box.scrollHeight;
}
/** @param {string} name @param {string} label */
function showRun(name, label) {
  if (runName !== name) {
    $("#runfiles").replaceChildren();
    runSaving.clear();
  }
  runName = name;
  $("#runtitle").textContent = label || realName(name);
  $("#runstate").textContent = "running";
  $("#runtext").textContent = "";
  $("#runstop").hidden = false;
  if (!$("#runout").open) $("#runout").showModal();
  clearInterval(runPoll);
  let seen = false, unseen = 0;
  const tick = async () => {
    if (!$("#runout").open || runName !== name) { clearInterval(runPoll); return; }
    await showRunText(name);
    await poll();
    if (runName !== name) return;
    const s = S.sessions.find((x) => x.name === name);
    seen ||= !!s;
    if (s ? !s.running : seen || ++unseen > 10) {
      $("#runstate").textContent = runEnd(s);
      $("#runstop").hidden = true;
      clearInterval(runPoll);
    }
  };
  void tick();
  runPoll = setInterval(() => void tick(), 1000);
}
/** @param {string} name */
async function pickSaveTarget(name) {
  if (!window.showSaveFilePicker || window.Capacitor?.Plugins.Filesystem) return undefined;
  return window.showSaveFilePicker({ suggestedName: name });
}
/** @param {string} url */
async function fetchBlob(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(r.statusText || `HTTP ${r.status}`);
  return r.blob();
}
/** @param {SavePickerFile} target @param {Blob} data */
async function writeTo(target, data) {
  await data.stream().pipeTo(await target.createWritable());
  return target.name;
}
/** @param {string} name @param {{ file: string }[]} files */
async function saveRunFiles(name, files) {
  for (const f of files) {
    if (runName !== name || !$("#runout").open) return;
    const path = `/api/sessions/${encodeURIComponent(name)}/files/${encodeURIComponent(f.file)}`;
    if (runSaving.has(f.file)) continue;
    runSaving.add(f.file);
    const status = h("span", { class: "hint", role: "status" }, `Fetching ${f.file}`);
    const button = h("button", { type: "button", class: "ghost" }, "Save on this device");
    $("#runfiles").append(h("div", { class: "row" }, button, status));
    /** @type {Blob | undefined} */
    let blob;
    let acknowledged = false;
    const acknowledge = async () => {
      if (acknowledged) return;
      acknowledged = true;
      acknowledged = await api("POST", `${path}/saved`).then(() => true, () => false);
    };
    /** @param {boolean} chooseLocation */
    const save = async (chooseLocation) => {
      button.disabled = true;
      try {
        const target = chooseLocation ? await pickSaveTarget(f.file) : undefined;
        blob ??= await fetchBlob(route(path));
        if (!button.isConnected) return;
        const where = target ? await writeTo(target, blob) : await saveFile(blob, f.file);
        status.textContent = where ? `Saved ${where}` : `Check browser downloads for ${f.file}`;
      } catch (e) {
        if (!(e instanceof Error && e.name === "AbortError")) status.textContent = `Can't save ${f.file}: ${errText(e)}`;
        return;
      } finally {
        button.disabled = false;
      }
      await acknowledge();
    };
    button.onclick = () => save(true);
    await save(false);
  }
}
$("#runclose").onclick = () => $("#runout").close();
$("#runopen").onclick = () => { $("#runout").close(); openSession(runName); };
$("#runstop").onclick = async () => {
  await api("DELETE", `/api/sessions/${encodeURIComponent(runName)}`).catch((e) => toast(errText(e)));
  $("#runstate").textContent = "stopped"; $("#runstop").hidden = true; clearInterval(runPoll); await poll();
};

/** @typedef {{ k: "build" } | { k: "ui"; id: string } | { k: "key"; b: ButtonItem }} Asking */
/** @typedef {{ default: string; recent: string[]; projects: string[] }} Folders */
const ask = $("#ask");
/** @type {Asking} */
let asking = { k: "build" };
const checkedAskAgent = () => {
  const picked = $("#askform").querySelector("input[name=agent]:checked");
  return picked instanceof HTMLInputElement ? picked.value : "claude";
};
/** @param {string[]} allowed @param {string} selected */
function setAskAgents(allowed, selected) {
  const pick = allowed.includes(selected) ? selected : allowed[0] || selected;
  for (const el of $("#askagent").querySelectorAll("input[name=agent]")) {
    if (!(el instanceof HTMLInputElement)) continue;
    const lbl = /** @type {HTMLElement | null} */ (el.closest("label"));
    if (lbl) lbl.style.display = allowed.includes(el.value) ? "" : "none";
    el.checked = el.value === pick;
  }
}
/** @param {ButtonItem} b */
function askAgentOptions(b) {
  if (b.agents?.length) return b.agents;
  const setUp = agentsOn(S.prefs);
  if (b.wsl) return AGENTS.map((a) => a.id).filter((id) => id !== "acp" || setUp.includes("acp"));
  return [...new Set([...setUp, b.type, ...Object.keys(b.bins || {})])];
}
function syncAskAgentUI() {
  if (asking.k !== "key" || !asking.b.pick_agent) return;
  const agent = checkedAskAgent();
  $("#askicon").replaceChildren(icon(agent));
  $("#askprompt").placeholder = `What should ${AGENT_NAME[agent] || agent} do? (blank = empty session)`;
  $("#askyolowrap").hidden = agent === "pi";
}
for (const el of $("#askagent").querySelectorAll("input[name=agent]")) {
  if (el instanceof HTMLInputElement) el.onchange = syncAskAgentUI;
}
/** @param {string} p */
function pickFolder(p) {
  $("#askcwd").value = p;
  for (const c of $("#folderchips").children) {
    if (c instanceof HTMLElement) c.classList.toggle("on", c.dataset.path === p);
  }
}
/** @param {ButtonItem | null} b @param {boolean} arg @param {string[]} fields */
function askPlaceholder(b, arg, fields) {
  if (!b) return "e.g. a key that shows disk space and the 5 biggest folders in ~/work";
  if (arg) return fields[0] || "What should it do?";
  return `What should ${AGENT_NAME[b.type] || "Claude"} do? (blank = empty session)`;
}
function showBuildChoices() {
  const builders = agentsOn(S.prefs);
  const builderAgent = builders.includes(S.prefs.agent) ? S.prefs.agent : builders[0] || "claude";
  setAskAgents(builders, builderAgent);
  $("#askhosts").replaceChildren(...hostList.map((x) => {
    const chip = h("button", { type: "button", class: `fchip${x.current ? " on" : ""}`, onclick: () => {
      for (const c of $("#askhosts").children) c.classList.toggle("on", c === chip);
    } }, x.name + tempTag(x.name));
    chip.dataset.host = x.name; chip.dataset.current = x.current ? "1" : "";
    return chip;
  }));
}
/** @param {string} cwd */
async function showFolders(cwd) {
  /** @type {Folders} */
  const f = await api("GET", "/api/folders");
  const list = [...new Set([cwd, f.default, ...f.recent, ...f.projects].filter(Boolean))].slice(0, 10);
  $("#askcwd").placeholder = f.default;
  $("#folderchips").replaceChildren(...list.map((p) => {
    const chip = h("button", { type: "button", class: "fchip", onclick: () => pickFolder(p) }, p.replace(/^~\/work\//, ""));
    chip.dataset.path = p;
    return chip;
  }));
  pickFolder(cwd || f.recent[0] || f.default);
}
/** @param {ButtonItem | null} b */
function fillPrompt(b) {
  const arg = asksArg(b);
  const fields = arg ? b?.fields || [] : [];
  $("#askicon").replaceChildren(icon(b ? b.type : "claude"));
  $("#asktitle").textContent = b ? b.label : "Build a key";
  $("#askprompt").value = "";
  $("#askprompt").placeholder = askPlaceholder(b, arg, fields);
  $("#askprompt").rows = fields.length ? 2 : 4;
  $("#askfields").replaceChildren(...fields.slice(1).map((f) => h("input", { placeholder: f, "aria-label": f })));
  $("#askerr").textContent = "";
}
/** @param {ButtonItem | null} agentKey */
function showRunChoices(agentKey) {
  $("#askfolders").hidden = !agentKey;
  $("#askwtwrap").hidden = !agentKey || Boolean(agentKey.wsl);
  $("#askyolowrap").hidden = !agentKey || agentKey.type === "pi";
  $("#askyolo").checked = agentKey ? agentKey.yolo ?? true : false;
  $("#askwt").checked = false;
  $("#folderchips").replaceChildren();
}
/** @param {ButtonItem | null} agentKey */
function showAgentPicker(agentKey) {
  const pickAgent = Boolean(agentKey?.pick_agent);
  $("#askagent").hidden = Boolean(asking.k === "key") && !pickAgent;
  if (!agentKey || !pickAgent) return;
  setAskAgents(askAgentOptions(agentKey), agentKey.type);
  syncAskAgentUI();
}
/** @param {Asking} target */
async function openAsk(target) {
  asking = target;
  const b = target.k === "key" ? target.b : null;
  const agentKey = b && !asksArg(b) ? b : null;
  fillPrompt(b);
  if (target.k === "ui") {
    $("#asktitle").textContent = target.id ? "Change this interface" : "New custom interface";
    $("#askprompt").placeholder = "e.g. a calm green theme with bigger buttons, and a button that starts a daily summary";
  }
  $("#askhostwrap").hidden = target.k !== "build" || hostList.length < 2;
  if (!b) showBuildChoices();
  showRunChoices(agentKey);
  showAgentPicker(agentKey);
  ask.showModal();
  $("#askprompt").focus();
  if (agentKey) await offerFolders(agentKey);
}
/** @param {ButtonItem} b */
async function offerFolders(b) {
  const cwd = b.cwd || "";
  if (!b.wsl) { await showFolders(cwd).catch(() => undefined); return; }
  $("#askcwd").placeholder = cwd || "~/projects/<task>";
  pickFolder(cwd);
}
$("#askcancel").onclick = () => ask.close();
/** @param {string} text */
async function askBuild(text) {
  const agent = checkedAskAgent();
  const target = $("#askhosts .fchip.on");
  const at = target && !target.dataset.current ? target.dataset.host || "" : "";
  /** @type {{ session: string }} */
  const { session } = await api("POST", `${hostBase(at)}/api/build`, { request: text, agent });
  ask.close(); await poll(); openSession(at ? `${at}/${session}` : session);
}
/** @param {string} ui @param {string} text */
async function askUi(ui, text) {
  /** @type {{ session: string }} */
  const { session } = await api("POST", "/api/build-ui", { request: text, agent: checkedAskAgent(), ui });
  ask.close(); await poll(); openSession(session);
}
/** @param {ButtonItem} b @param {string} text */
async function askKey(b, text) {
  if (!asksArg(b)) {
    ask.close();
    const agent = b.pick_agent ? checkedAskAgent() : undefined;
    await launch(b, {
      text, cwd: $("#askcwd").value.trim(), yolo: $("#askyolo").checked,
      ...(agent ? { agent } : {}), ...($("#askwt").checked ? { worktree: true } : {}),
    });
    return;
  }
  if (!text) { $("#askerr").textContent = b.fields?.length ? `${b.fields[0]}?` : "say what it should do"; return; }
  const args = [text, ...[...$("#askfields").children].map((x) => (x instanceof HTMLInputElement ? x.value.trim() : ""))];
  ask.close();
  await launch(b, { arg: text, args });
}
$("#askform").onsubmit = async (ev) => {
  ev.preventDefault();
  const text = $("#askprompt").value.trim();
  try {
    if (asking.k === "ui") await askUi(asking.id, text);
    else if (asking.k === "build") await askBuild(text);
    else await askKey(asking.b, text);
  } catch (e) { $("#askerr").textContent = errText(e); }
};

const dlg = $("#edit"), form = $("#editform");
/** @param {string} name */
const f = (name) => field(form, name);
/** @type {ButtonItem | null} */
let editing = null;
const checkedType = () => {
  const r = form.querySelector("input[name=type]:checked");
  return r instanceof HTMLInputElement ? r.value : "";
};
/** @param {string} host */
function fillHosts(host) {
  const away = host && host !== HOME_HOST ? host : "";
  const names = [...new Set([HOME_HOST, ...hostList.map((x) => x.name), ...(away ? [away] : [])])];
  const runOn = f("host");
  runOn.replaceChildren(...names.map((n) => h("option", { value: n === HOME_HOST ? "" : n }, n === HOME_HOST ? `${n} (this host)` : n + tempTag(n))));
  runOn.value = away;
}
/** @param {ButtonItem | null} b */
function openEdit(b) {
  $("#scriptsdlg").close();
  editing = b;
  form.reset();
  $("#editerr").textContent = "";
  $("#edittitle").textContent = b ? "Edit script" : "New script";
  $("#del").hidden = $("#again").hidden = !b;
  $("#buildwith").hidden = !!b;
  fillEdit(b ?? { id: "", label: "", type: "claude", yolo: S.prefs.yolo });
  syncLabel();
  dlg.showModal();
}
/** @param {ModelLevelKey | ""} selected */
function fillEditModelLevels(selected) {
  const sel = f("model_level");
  if (!(sel instanceof HTMLSelectElement)) return;
  const levels = S.prefs.model_levels || {};
  sel.replaceChildren(
    h("option", { value: "" }, "Agent default"),
    ...MODEL_LEVELS.map(({ id, label }) => {
      const cfg = levels[id];
      const desc = cfg?.model || (cfg?.agent ? AGENT_NAME[cfg.agent] || cfg.agent : "");
      return h("option", { value: id }, desc ? `${label} (${desc})` : label);
    }),
  );
  sel.value = selected || "";
}
/** @param {ButtonItem} b */
function fillEdit({ id, label, text = "", cwd = "", fields = [], host = "", type, yolo, model_level = "" }) {
  f("id").value = id;
  f("label").value = label;
  f("text").value = text;
  f("cwd").value = cwd;
  f("fields").value = fields.join(", ");
  fillHosts(host);
  fillEditModelLevels(model_level);
  const yoloBox = f("yolo");
  if (yoloBox instanceof HTMLInputElement) yoloBox.checked = yolo ?? S.prefs.yolo;
  const tRadio = form.querySelector(`input[name=type][value=${type}]`);
  if (tRadio instanceof HTMLInputElement) tRadio.checked = true;
}
function syncLabel() {
  const type = checkedType();
  $("#textlabel").textContent = TEXT_LABEL[type] ?? "";
  $("#editmodelwrap").hidden = type === "shell";
  $("#edityolo").hidden = ["shell", "pi"].includes(type);
  $("#editfields").hidden = type !== "shell";
}
for (const r of form.querySelectorAll("input[name=type]")) {
  if (r instanceof HTMLInputElement) r.onchange = syncLabel;
}
$("#editcancel").onclick = () => dlg.close();
/** @param {Record<string, unknown>} data @param {ButtonItem | null} prev */
function preserveHiddenFields(data, prev) {
  if (data.type === "shell") { delete data.model_level; delete data.model; return; }
  if (data.model_level) delete data.model;
  if (!prev) return;
  for (const k of /** @type {const} */ (["clean", "wsl", "pick_agent", "agents", "bins"])) if (prev[k]) data[k] = prev[k];
  if (data.type !== prev.type) return;
  if (prev.bin) data.bin = prev.bin;
  if (!data.model_level && prev.model) data.model = prev.model;
}
form.onsubmit = async (/** @type {SubmitEvent} */ ev) => {
  ev.preventDefault();
  /** @type {Record<string, unknown>} */
  const data = Object.fromEntries(new FormData(form));
  preserveHiddenFields(data, editing);
  try { await api("POST", "/api/buttons", data); dlg.close(); await loadButtons(); }
  catch (e) { $("#editerr").textContent = errText(e); }
};
$("#del").onclick = async () => {
  if (!confirmTwice($("#del"))) return;
  await api("DELETE", `/api/buttons/${f("id").value}`);
  dlg.close(); await loadButtons();
};
$("#again").onclick = () => { dlg.close(); if (editing) void launch(editing); };
$("#buildwith").onclick = () => { dlg.close(); void openAsk({ k: "build" }); };

const bug = $("#bug");
const openBugDialog = () => {
  const settingsDlg = /** @type {HTMLDialogElement | null} */ ($("#settings"));
  if (settingsDlg?.open) settingsDlg.close();
  $("#bugtext").value = ""; $("#bugerr").textContent = "";
  const who = AGENT_NAME[S.prefs.agent] || "your Default agent";
  $("#bughint").textContent = `Starts ${who} (Default agent) in Deck's checkout to fix the bug and commit the fix locally. It pushes and deploys later.`;
  bug.showModal(); $("#bugtext").focus();
};
$("#bugbtn").onclick = openBugDialog;
if ($("#setbugbtn")) $("#setbugbtn").onclick = openBugDialog;
$("#bugcancel").onclick = () => bug.close();
$("#bugform").onsubmit = async (/** @type {SubmitEvent} */ ev) => {
  ev.preventDefault();
  try {
    await api("POST", "/api/bug", { report: $("#bugtext").value.trim() });
    bug.close(); toast("Bug fixer started"); void poll();
  } catch (e) { $("#bugerr").textContent = errText(e); }
};

/** @param {string[]} v */
const setPadOrder = (v) => { padOrder = v; };

export { applyScriptShut, loadButtons, openAsk, openEdit, padOpen, press, renderPad, setPadOrder };
