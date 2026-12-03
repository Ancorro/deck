// ---- Deck: pad ----
import {
  $, AGENTS, AGENT_NAME, HOME_HOST, ICON, TEXT_LABEL, agentsOn, api, asksArg,
  buttons, clock, confirmTwice, fullName, h, hostBase, icon, poll, prefs, realName,
  route, sessions, setButtons, startPointerDrag, toast, view, wide,
} from "./01-core.js";
import { saveState, show } from "./02-prefs.js";
import { scriptMenu } from "./05-tabs.js";
import { openSession } from "./06-terminal.js";
import { saveFile } from "./10-shelf.js";
import { hostList } from "./13-settings.js";

// Populate agent pickers in #askagent and #edit .types from shared AGENTS config.
$("#askagent").replaceChildren(...AGENTS.filter((a) => !a.noBuild).map((a, i) =>
  h("label", { id: a.id === "opencode" || a.id === "pi" || a.id === "agy" ? `ask${a.id}` : null },
    h("input", { type: "radio", name: "agent", value: a.id, ...(i === 0 ? { checked: "" } : {}) }),
    h("span", {}, icon(a.id), " ", a.name))));
$("#edit .types").replaceChildren(
  h("label", {}, h("input", { type: "radio", name: "type", value: "shell" }), h("span", {}, `${ICON.shell} Shell`)),
  ...AGENTS.map((a) => h("label", {}, h("input", { type: "radio", name: "type", value: a.id }), h("span", {}, icon(a.id), " ", a.name))));

const BUTTONS_CACHE_KEY = "deck-buttons-cache";
try {
  const cachedBtns = JSON.parse(localStorage.getItem(BUTTONS_CACHE_KEY) || "null");
  if (Array.isArray(cachedBtns) && cachedBtns.length) setButtons(cachedBtns);
} catch { /* defaults */ }

async function loadButtons() {
  if (buttons.length) { renderPad(); applyScriptShut(); }
  const fresh = await api("GET", "/api/buttons");
  setButtons(fresh);
  try { localStorage.setItem(BUTTONS_CACHE_KEY, JSON.stringify(fresh)); } catch { /* private mode */ }
  renderPad();
  applyScriptShut();
}

function runFor(b) {
  const mine = sessions.filter((s) => s.button === b.id);
  return mine.find((s) => s.running) || null;
}

let padOrder = [], padBusy = false;
let padOpen = false;
try { padOpen = wide.matches && localStorage.getItem("deck-padcol") === "open"; } catch { /* default: shut */ }
const mobScrim = h("div", { id: "mobscrim", class: "mobscrim", hidden: "" });
$("#app")?.append(mobScrim);
const mobMenuBtn = h("button", {
  type: "button",
  id: "mobmenubtn",
  class: "mobmenubtn",
  "aria-label": "Chats and scripts",
  "aria-expanded": "false",
  title: "Chats and scripts",
});
mobMenuBtn.innerHTML = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><path d="M4 7h16M4 12h16M4 17h16"/></svg>';
const mobTitle = h("button", {
  type: "button",
  id: "mobtitle",
  class: "mobtitle",
  title: "Switch chat",
}, "Deck");
$(".top .brand")?.prepend(mobMenuBtn, mobTitle);

function syncPadDrawer() {
  $("#padcol").classList.toggle("shut", !padOpen);
  mobScrim.hidden = wide.matches || !padOpen;
  mobMenuBtn.setAttribute("aria-expanded", String(!wide.matches && padOpen));
}
syncPadDrawer();
$("#padhead").onclick = () => {
  padOpen = !padOpen;
  try { localStorage.setItem("deck-padcol", padOpen ? "open" : "shut"); } catch { /* this visit only */ }
  syncPadDrawer();
};
mobMenuBtn.onclick = () => {
  if (view === "board") {
    show("term");
    if (!padOpen) $("#padhead").click();
    return;
  }
  $("#padhead").click();
};
mobTitle.onclick = () => { if (!wide.matches && view === "term") mobMenuBtn.click(); };
mobScrim.onclick = () => { if (padOpen && !wide.matches) $("#padhead").click(); };
wide.addEventListener("change", () => {
  if (!wide.matches && padOpen) { padOpen = false; }
  syncPadDrawer();
});
$("#padcol").addEventListener("click", (e) => {
  if (wide.matches) return;
  if ([$("#padcol"), $("#padslot"), $("#pad"), $("#chips")].includes(e.target)) $("#padhead").click();
});

$("#padadd").onclick = () => openEdit(null);
function applyScriptShut() {
  $("#padcol").classList.toggle("scriptshut", !!prefs.scriptshut);
  $("#padfold").setAttribute("aria-expanded", String(!prefs.scriptshut));
  $("#padcol").classList.toggle("noscripts", !prefs.scripts && !buttons.length);
}
$("#padfold").onclick = () => { saveState({ scriptshut: !prefs.scriptshut }); applyScriptShut(); };

function renderPad() {
  if (padBusy) return;
  const rank = (b, i) => { const p = padOrder.indexOf(b.id); return p < 0 ? i + padOrder.length : p; };
  const ordered = buttons.map((b, i) => ({ b, i, r: rank(b, i) })).sort((a, b) => a.r - b.r || a.i - b.i).map((x) => x.b);
  const pad = $("#pad");
  const k = ordered.map((b) => {
    const run = runFor(b);
    return `${b.id}\t${b.type}\t${b.label}\t${run?.state || ""}\t${run?.created || ""}`;
  }).join("\n");
  if (pad.dataset.key === k) return;
  pad.dataset.key = k;
  pad.replaceChildren(...ordered.map(key));
}

// Pad reorder via shared pointer drag.
startPointerDrag($("#pad"), {
  holdMs: 450, dist: 10, waitMove: true,
  onDown(e) {
    const cell = e.target.closest(".cell");
    return cell ? { target: cell, cell } : null;
  },
  immediate: () => false,
  onHold(st) {
    padBusy = true;
    navigator.vibrate?.(25);
    st.cell.classList.add("lifted");
  },
  onMove(st, e) {
    const over = document.elementFromPoint(e.clientX, e.clientY)?.closest("#pad .cell");
    if (!over || over === st.cell) return;
    const kids = [...$("#pad").children];
    $("#pad").insertBefore(st.cell, kids.indexOf(over) < kids.indexOf(st.cell) ? over : over.nextSibling);
  },
  onCancel(st) {
    st.cell.classList.remove("lifted");
    padBusy = false;
    $("#pad").dataset.key = "";
    renderPad();
  },
  onEnd(st) {
    st.cell.classList.remove("lifted");
    padBusy = false;
    if (st.moved) savePadOrder();
    else if (st.held) openEdit(buttons.find((b) => b.id === st.cell.dataset.id));
  },
});
$("#pad").addEventListener("contextmenu", (e) => { if (e.target.closest(".cell")) e.preventDefault(); });

async function savePadOrder() {
  padOrder = [...$("#pad").children].map((c) => c.dataset.id);
  try { await api("PUT", "/api/settings", { pad: padOrder }); }
  catch (e) { toast(e.message); }
}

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

async function press(b, el) {
  navigator.vibrate?.(12);
  el.classList.add("pressed");
  setTimeout(() => el.classList.remove("pressed"), 350);
  const run = runFor(b);
  if (run) return b.type === "shell" ? showRun(run.name, b.label) : openSession(run.name);
  if ((AGENT_NAME[b.type] && !b.text) || asksArg(b)) return openAsk(b);
  await launch(b);
}

async function launch(b, overrides) {
  try {
    const away = b.host && b.host !== HOME_HOST;
    const body = { ...b, ...Object.fromEntries(Object.entries(overrides || {}).filter(([k, v]) => k === "yolo" || v)) };
    const { session } = away ? await api("POST", `${hostBase(b.host)}/api/run`, body)
      .then((r) => ({ session: `${b.host}/${r.session}` })) : await api("POST", `/api/run/${encodeURIComponent(b.id)}`, overrides);
    await poll();
    if (b.type !== "shell") openSession(session);
    else showRun(fullName(session), b.label);
  } catch (e) { toast(e.message); }
}

let runPoll = 0, runName = "";
const runSaving = new Set();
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
    if (!$("#runout").open || runName !== name) return clearInterval(runPoll);
    const box = $("#runtext"), atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 8;
    let { text, files } = await api("GET", `/api/sessions/${encodeURIComponent(name)}/text`).catch(() => ({ text: null }));
    if (!$("#runout").open || runName !== name) return;
    if (files) saveRunFiles(name, files);
    if (text !== null) text = text.replace(/\n*Pane is dead[^\n]*\s*$/, "").replace(/\n{3,}/g, "\n\n").trim();
    if (text !== null && text !== box.textContent) { box.textContent = text; if (atEnd) box.scrollTop = box.scrollHeight; }
    await poll().catch(() => {});
    if (runName !== name) return;
    const s = sessions.find((x) => x.name === name);
    seen ||= !!s;
    if (s ? !s.running : seen || ++unseen > 10) {
      $("#runstate").textContent = !s ? "closed" : s.exit === "0" || s.exit === 0 ? "done" : `exited ${s.exit ?? ""}`.trim();
      $("#runstop").hidden = true;
      clearInterval(runPoll);
    }
  };
  tick();
  runPoll = setInterval(tick, 1000);
}
async function saveRunFiles(name, files) {
  for (const f of files) {
    if (runName !== name || !$("#runout").open) return;
    const path = `/api/sessions/${encodeURIComponent(name)}/files/${encodeURIComponent(f.file)}`;
    if (runSaving.has(f.file)) continue;
    runSaving.add(f.file);
    const status = h("span", { class: "hint", role: "status" }, `Fetching ${f.file}`);
    const button = h("button", { type: "button", class: "ghost" }, "Save on this device");
    $("#runfiles").append(h("div", { class: "row" }, button, status));
    let blob, acknowledged = false;
    const save = async (chooseLocation) => {
      button.disabled = true;
      try {
        let target;
        if (chooseLocation && window.showSaveFilePicker && !window.Capacitor?.Plugins?.Filesystem) {
          target = await window.showSaveFilePicker({ suggestedName: f.file });
        }
        if (!blob) {
          const r = await fetch(route(path));
          if (!r.ok) throw new Error(r.statusText || `HTTP ${r.status}`);
          blob = await r.blob();
        }
        if (!button.isConnected) return;
        let where;
        if (target) {
          await blob.stream().pipeTo(await target.createWritable());
          where = target.name;
        } else {
          where = await saveFile(blob, f.file);
        }
        status.textContent = where ? `Saved ${where}` : `Check browser downloads for ${f.file}`;
      } catch (e) {
        if (e.name !== "AbortError") status.textContent = `Can't save ${f.file}: ${e.message || e}`;
        return;
      } finally {
        button.disabled = false;
      }
      if (!acknowledged) {
        acknowledged = true;
        try { await api("POST", `${path}/saved`); }
        catch { acknowledged = false; }
      }
    };
    button.onclick = () => save(true);
    await save(false);
  }
}
$("#runclose").onclick = () => $("#runout").close();
$("#runopen").onclick = () => { $("#runout").close(); openSession(runName); };
$("#runstop").onclick = async () => {
  await api("DELETE", `/api/sessions/${encodeURIComponent(runName)}`).catch((e) => toast(e.message));
  $("#runstate").textContent = "stopped"; $("#runstop").hidden = true; clearInterval(runPoll); poll();
};

// ---- ask sheet ----
const ask = $("#ask");
let asking = null;
function pickFolder(p) {
  $("#askcwd").value = p;
  for (const c of $("#folderchips").children) c.classList.toggle("on", c.dataset.path === p);
}
async function openAsk(target) {
  asking = target;
  const build = target === "build";
  $("#askicon").replaceChildren(icon(build ? "claude" : target.type));
  $("#asktitle").textContent = build ? "Build a key" : target.label;
  $("#askprompt").value = "";
  const arg = !build && asksArg(target);
  const fields = arg ? target.fields || [] : [];
  $("#askprompt").placeholder = build
    ? "e.g. a key that shows disk space and the 5 biggest folders in ~/work"
    : arg ? fields[0] || "What should it do?"
    : `What should ${AGENT_NAME[target.type] || "Claude"} do? (blank = empty session)`;
  $("#askprompt").rows = fields.length ? 2 : 4;
  $("#askfields").replaceChildren(...fields.slice(1).map((f) => h("input", { placeholder: f, "aria-label": f })));
  $("#askerr").textContent = "";
  $("#askfolders").hidden = build || arg;
  $("#askyolowrap").hidden = build || arg || target.type === "pi";
  $("#askyolo").checked = !build && (target.yolo ?? true);
  if ($("#askwtwrap")) { $("#askwtwrap").hidden = build || arg; $("#askwt").checked = false; }
  const builders = agentsOn(prefs).filter((a) => !AGENTS.find((x) => x.id === a)?.noBuild);
  const builderAgent = builders.includes(prefs.agent) ? prefs.agent : builders[0] || "claude";
  if (build) {
    const rb = $("#askform").querySelector(`input[name=agent][value=${builderAgent}]`);
    if (rb) rb.checked = true;
  }
  $("#askagent").hidden = !build;
  $("#askhostwrap").hidden = !build || hostList.length < 2;
  if (build) {
    $("#askhosts").replaceChildren(...hostList.map((x) => {
      const chip = h("button", { type: "button", class: `fchip${x.current ? " on" : ""}`, onclick: () => {
        for (const c of $("#askhosts").children) c.classList.toggle("on", c === chip);
      } }, x.name);
      chip.dataset.host = x.name; chip.dataset.current = x.current ? "1" : "";
      return chip;
    }));
  }
  $("#folderchips").replaceChildren();
  ask.showModal();
  $("#askprompt").focus();
  if (build || arg) return;
  if (target.wsl) {
    $("#askcwd").placeholder = target.cwd || "~/projects/rv-tasks/<task>";
    pickFolder(target.cwd || "");
    return;
  }
  try {
    const f = await api("GET", "/api/folders");
    const list = [...new Set([target.cwd, f.default, ...f.recent, ...f.projects].filter(Boolean))].slice(0, 10);
    $("#askcwd").placeholder = f.default;
    $("#folderchips").replaceChildren(...list.map((p) => {
      const chip = h("button", { type: "button", class: "fchip", onclick: () => pickFolder(p) }, p.replace(/^~\/work\//, ""));
      chip.dataset.path = p;
      return chip;
    }));
    pickFolder(target.cwd || f.recent[0] || f.default);
  } catch { /* convenience */ }
}
$("#askcancel").onclick = () => ask.close();
$("#askform").onsubmit = async (ev) => {
  ev.preventDefault();
  const text = $("#askprompt").value.trim();
  try {
    if (asking === "build") {
      const agent = $("#askform").querySelector("input[name=agent]:checked")?.value || "claude";
      const target = $("#askhosts .fchip.on");
      if (target && !target.dataset.current) {
        const at = target.dataset.host;
        const { session } = await api("POST", `${hostBase(at)}/api/build`, { request: text, agent });
        ask.close(); await poll(); openSession(`${at}/${session}`);
        return;
      }
      const { session } = await api("POST", "/api/build", { request: text, agent });
      ask.close(); await poll(); openSession(session);
    } else {
      const b = asking;
      if (asksArg(b)) {
        if (!text) { $("#askerr").textContent = b.fields?.length ? `${b.fields[0]}?` : "say what it should do"; return; }
        const args = [text, ...[...$("#askfields").children].map((x) => x.value.trim())];
        ask.close();
        await launch(b, { arg: text, args });
        return;
      }
      ask.close();
      await launch(b, { text, cwd: $("#askcwd").value.trim(), yolo: $("#askyolo").checked, ...($("#askwt")?.checked ? { worktree: true } : {}) });
    }
  } catch (e) { $("#askerr").textContent = e.message; }
};

// ---- edit dialog ----
const dlg = $("#edit"), form = $("#editform");
let editing = null;
function openEdit(b) {
  editing = b;
  form.reset();
  $("#editerr").textContent = "";
  $("#edittitle").textContent = b ? "Edit script" : "New script";
  $("#del").hidden = $("#again").hidden = !b;
  $("#buildwith").hidden = !!b;
  form.elements.id.value = b?.id || "";
  form.elements.label.value = b?.label || "";
  form.elements.text.value = b?.text || "";
  form.elements.cwd.value = b?.cwd || "";
  form.elements.fields.value = (b?.fields || []).join(", ");
  const runOn = form.elements.host;
  const names = [...new Set([HOME_HOST, ...hostList.map((x) => x.name), ...(b?.host ? [b.host] : [])])];
  runOn.replaceChildren(...names.map((n) => h("option", { value: n === HOME_HOST ? "" : n }, n === HOME_HOST ? `${n} (this host)` : n)));
  runOn.value = b?.host && b.host !== HOME_HOST ? b.host : "";
  form.elements.yolo.checked = b?.yolo ?? prefs.yolo;
  const tRadio = form.querySelector(`input[name=type][value=${b?.type || "claude"}]`);
  if (tRadio) tRadio.checked = true;
  syncLabel();
  dlg.showModal();
}
function syncLabel() {
  $("#textlabel").textContent = TEXT_LABEL[form.elements.type.value];
  $("#edityolo").hidden = ["shell", "pi"].includes(form.elements.type.value);
  $("#editfields").hidden = form.elements.type.value !== "shell";
}
for (const r of form.querySelectorAll("input[name=type]")) r.onchange = syncLabel;
$("#editcancel").onclick = () => dlg.close();
form.onsubmit = async (ev) => {
  ev.preventDefault();
  const data = Object.fromEntries(new FormData(form));
  if (editing && data.type !== "shell") {
    if (editing.clean) data.clean = true;
    if (editing.wsl) data.wsl = true;
    if (editing.bin && data.type === editing.type) data.bin = editing.bin;
  }
  try { await api("POST", "/api/buttons", data); dlg.close(); loadButtons(); }
  catch (e) { $("#editerr").textContent = e.message; }
};
$("#del").onclick = async () => {
  if (!confirmTwice($("#del"))) return;
  await api("DELETE", `/api/buttons/${form.elements.id.value}`);
  dlg.close(); loadButtons();
};
$("#again").onclick = () => { dlg.close(); if (editing) launch(editing); };
$("#buildwith").onclick = () => { dlg.close(); openAsk("build"); };

// ---- bug report ----
const bug = $("#bug");
$("#bugbtn").onclick = () => {
  $("#bugtext").value = ""; $("#bugerr").textContent = "";
  const who = AGENT_NAME[prefs.agent] || "your Default agent";
  $("#bughint").textContent = `Starts ${who} (Default agent) in Deck's checkout to fix the bug, then pushes and deploys it to every host.`;
  bug.showModal(); $("#bugtext").focus();
};
$("#bugcancel").onclick = () => bug.close();
$("#bugform").onsubmit = async (ev) => {
  ev.preventDefault();
  try {
    const { session } = await api("POST", "/api/bug", { report: $("#bugtext").value.trim() });
    bug.close(); await poll(); openSession(session);
  } catch (e) { $("#bugerr").textContent = e.message; }
};

const setPadOrder = (v) => { padOrder = v; };

export { applyScriptShut, ask, dlg, key, launch, loadButtons, openEdit, padOpen, padOrder, press, renderPad, setPadOrder };
