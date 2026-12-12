// ---- the tab column: every host's sessions as tabs (folders, drag to arrange, rename, menus), + for a new
// session, the trash of closed chats ----
import {
  $, AGENT_NAME, AGENT_TYPES, HOME_HOST, ICON, agentsOn, api, attached, chat2On, clearPendingDelete,
  clearSessionPatch, confirmTwice, createDraft, dropDraft, fullName, getDraft, h, hostBase,
  hostOf, hostRow, hostsSeen, icon, isDraft, markPendingDelete, patchSession, poll, popMenu,
  prefs, sessions, setAttached, startPointerDrag, tint, toast, trashIcon, upsertSession, wide,
} from "./01-core.js";
import { saveState, sessionKey } from "./02-prefs.js";
import { loadButtons, openEdit, padOpen, press } from "./04-pad.js";
import { attachNewest, detach, openSession } from "./06-terminal.js";
import {
  chat2Name, chatCache, evictChat, migrateDraftChat, openChat2,
  setOptimisticWorking, showOptimisticSending, swapChats, syncChat2Picker,
} from "./07-chat.js";
import { shortPath } from "./10-shelf.js";
import { hostLabel, hostList, saveSetting } from "./13-settings.js";

let tabOrder = prefs.tabs || [], tabDrag = false;
function renderChips() {
  if (tabDrag || renaming) return;
  const ranks = tabOrder.map(fullName);
  const rank = (s) => { const i = ranks.indexOf(s.name); return i < 0 ? Infinity : i; };
  const order = sessions.filter((s) => s.running || s.name === attached)
    .sort((a, b) => a.created - b.created).sort((a, b) => rank(a) - rank(b) || 0);
  const folders = (prefs.tabfolders || []).map((f) => ({ ...f, tabs: order.filter((s) => f.tabs.includes(s.name)).map((s) => s.name) }))
    .filter((f) => f.tabs.length);
  const folderOf = new Map(folders.flatMap((f) => f.tabs.map((n) => [n, f])));
  const cls = (s) => `chip c-${s.state || "idle"}${s.name === attached ? " on" : ""}` +
    `${s.host !== HOME_HOST ? " remote" : ""}${s.offline ? " off" : ""}${folderOf.has(s.name) ? " infolder" : ""}`;
  const fcls = (f) => {
    const kids = order.filter((s) => f.tabs.includes(s.name));
    return `chip tabfolder${f.open ? " open" : ""}${kids.some((s) => s.name === attached) ? " hason" : ""}` +
      `${kids.some((s) => s.state === "needs_you") ? " c-needs_you" : ""}`;
  };
  const title = (s) => `${s.title || s.label}${s.host !== HOME_HOST ? ` · on ${hostLabel(s.host)}${s.offline ? " (offline)" : ""}` : ""}`;
  const key = order.map((s) => `${s.name}\t${s.label}\t${s.title || ""}\t${tint(s.name)}`).join("\n") +
    `\n${JSON.stringify(folders.map((f) => [f.id, f.title, f.open, f.tabs]))}\n${JSON.stringify(prefs.hostshut || [])}` +
    `\n${hostsSeen.map((x) => `${x.name}:${x.online}`).join(",")}|${hostList.map((x) => `${x.name}:${x.aka || ""}:${x.led || ""}`).join(",")}|${prefs.hosting}`;
  const box = $("#chips");
  if (box.dataset.key === key) {
    for (const s of order) {
      const b = box.querySelector(`.chip[data-name="${CSS.escape(s.name)}"]`);
      if (b) { b.className = cls(s); b.title = title(s); }
    }
    for (const f of folders) { const b = box.querySelector(`.tabfolder[data-folder="${CSS.escape(f.id)}"]`); if (b) b.className = fcls(f); }
    syncChat2Picker();
    return;
  }
  const prevCount = +(box.dataset.count ?? -1);
  const added = prevCount >= 0 && order.length > prevCount;
  box.dataset.count = String(order.length);
  box.dataset.key = key;
  const chip = (s) => h("button", {
    class: cls(s), title: title(s), "data-name": s.name, onclick: (e) => tapChip(s.name, e),
    style: `--tint: ${tint(s.name)}`,
  }, h("span", { class: "cicon tinted", title: s.label }, s.type === "terminal" ? "$" : s.computer ? ICON.computer : icon(s.type)), h("span", { class: "cidle" }),
    h("span", { class: "ctext" }, h("span", { class: "csub" }, h("span", {}, s.title || s.label))));
  const header = (f) => h("button", { class: fcls(f), "data-folder": f.id, title: `${f.title} (${f.tabs.length})`,
    onclick: () => saveFolders((prefs.tabfolders || []).map((x) => x.id === f.id ? { ...x, open: !x.open } : x)) },
    h("span", { class: "cicon fchev" }, "›"),
    h("span", { class: "ctext" }, h("span", { class: "fname" }, f.title), h("span", { class: "fcount" }, f.tabs.length)));
  const units = [], done = new Set();
  for (const s of order) {
    if (done.has(s.name)) continue;
    const f = folderOf.get(s.name);
    if (!f) { units.push({ host: s.host, els: [chip(s)] }); continue; }
    const els = [header(f)];
    for (const n of f.tabs) {
      done.add(n);
      const c = chip(order.find((x) => x.name === n));
      c.dataset.folder = f.id;
      c.hidden = !f.open;
      els.push(c);
    }
    units.push({ host: s.host, els });
  }
  const hostsHere = [...new Set([...(hostList.length > 1 ? hostList.map((x) => x.name) : []), ...units.map((u) => u.host)])];
  const items = [];
  if (hostsHere.length < 2) items.push(...units.flatMap((u) => u.els));
  else {
    const rankHost = (n) => n === HOME_HOST ? -1 : (i => i < 0 ? 999 : i)(hostList.findIndex((x) => x.name === n));
    for (const host of hostsHere.sort((a, b) => rankHost(a) - rankHost(b))) {
      const off = hostsSeen.find((x) => x.name === host)?.online === false;
      const x = hostList.find((y) => y.name === host);
      const shut = (prefs.hostshut || []).includes(host), mine = units.filter((u) => u.host === host);
      items.push(h("div", { class: `chiphost${host === HOME_HOST ? " here" : ""}${shut ? " shut" : ""}`, style: `--hostled: ${x?.led || "var(--screen-dim)"}` },
        h("button", { type: "button", class: "chfold", title: shut ? `Show ${hostLabel(host)}'s sessions` : `Hide ${hostLabel(host)}'s sessions`,
          "aria-expanded": String(!shut), onclick: () => toggleHost(host) },
          h("span", { class: "chled" }), h("span", { class: "chname" }, x?.aka || host),
          shut ? h("em", {}, String(mine.reduce((k, u) => k + u.els.filter((e) => e.dataset.name).length, 0))) : null,
          h("span", { class: "fchev" }, "›")),
        off ? h("em", {}, "offline") : null,
        off || (host === HOME_HOST && prefs.hosting === false) ? null : h("button", { class: "chnew", title: `New session on ${hostLabel(host)}`,
          "aria-label": `New session on ${hostLabel(host)}`, ...newPress(host) }, "+")));
      if (!shut) items.push(...mine.flatMap((u) => u.els));
    }
  }
  const arranging = box.classList.contains("arranging");
  box.replaceChildren(h("button", { class: `chip newchip${hostsHere.length > 1 ? " multi" : ""}`, "aria-label": arranging ? "Done arranging" : "New session", title: arranging ? "Done arranging" : "New session",
    ...newPress("", () => box.classList.contains("arranging")) }, arranging ? "Done" : "+"), ...items);
  syncChat2Picker();
  if (added) box.scrollTop = box.scrollHeight;
  if (!window.matchMedia("(pointer: coarse)").matches) return;
  for (const sub of box.querySelectorAll(".csub")) {
    const t = sub.firstChild;
    if (t.scrollWidth <= sub.clientWidth) continue;
    t.append("\u2003\u2003" + t.textContent + "\u2003\u2003");
    t.style.animationDuration = `${t.scrollWidth / 2 / 12}s`;
    sub.classList.add("tick");
  }
}

function toggleHost(host) {
  const shut = new Set(prefs.hostshut || []);
  if (!shut.delete(host)) shut.add(host);
  saveState({ hostshut: [...shut] });
  $("#chips").dataset.key = "";
  renderChips();
}

function saveFolders(fs, extra = {}) {
  const live = new Set(sessions.map((s) => s.name));
  saveState({ ...extra, tabfolders: fs.map((f) => ({ ...f, tabs: f.tabs.filter((n) => live.has(n)) })).filter((f) => f.tabs.length) });
  $("#chips").dataset.key = "";
  renderChips();
}
function renameFolder(head) {
  if (renaming) return;
  const f = (prefs.tabfolders || []).find((x) => x.id === head.dataset.folder);
  if (!f) return;
  renaming = true;
  const input = h("input", { class: "tabname foldername", value: f.title, "aria-label": "Folder name", maxlength: "40" });
  head.replaceWith(input);
  input.focus(); input.select();
  let done = false;
  const finish = (save) => {
    if (done) return;
    done = true; renaming = false;
    saveFolders((prefs.tabfolders || []).map((x) => x.id === f.id && save ? { ...x, title: input.value.trim() || "Folder" } : x));
  };
  input.addEventListener("keydown", (e) => { e.stopPropagation(); if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); });
  input.addEventListener("blur", () => finish(true));
  for (const ev of ["click", "pointerdown"]) input.addEventListener(ev, (e) => e.stopPropagation());
}
$("#chips").addEventListener("contextmenu", (e) => {
  const head = e.target.closest(".tabfolder");
  if (!head) return;
  e.preventDefault();
  if (window.matchMedia("(pointer: coarse)").matches) return renameFolder(head);
  popMenu(e.clientX, e.clientY, (item) => [
    item("Rename", () => renameFolder(head)),
    item("Ungroup", () => saveFolders((prefs.tabfolders || []).filter((x) => x.id !== head.dataset.folder)))]);
});

function arrangeTabs(on) {
  const box = $("#chips");
  box.classList.toggle("arranging", on);
  const done = box.querySelector(".newchip");
  if (done) { done.textContent = on ? "Done" : "+"; done.setAttribute("aria-label", on ? "Done arranging" : "New session"); done.title = on ? "Done arranging" : "New session"; }
}

const clearPaneDrop = () => {
  for (const id of ["#term", "#chat2pane", "#chat2rail"]) $(id)?.classList.remove("dropchat");
};
// Drag a tab via shared pointer-drag helper; preserves collapsed/offline hosts' tabOrder entries and supports
// dragging a live chat tab out of the sidebar onto the left pane, right pane, or right-edge Split Chat rail.
startPointerDrag($("#chips"), {
  holdMs: 400, dist: 6, waitMove: true,
  onDown(e) {
    const c = e.target.closest(".chip[data-name]");
    if (!c) return null;
    const s = sessions.find((x) => x.name === c.dataset.name);
    return { target: c, c, into: null, dropPane: null, isLiveChat: Boolean(s?.chat && !s.offline) };
  },
  immediate: (_, e) => e.pointerType === "mouse" || $("#chips").classList.contains("arranging"),
  onHold(st) {
    tabDrag = true;
    st.c.classList.add("lifted");
    navigator.vibrate?.(25);
  },
  onStart(st) {
    tabDrag = true;
    st.c.classList.add("lifted");
    try { st.c.setPointerCapture?.(st.pid); } catch { /* fine */ }
  },
  onMove(st, e) {
    const box = $("#chips"), bx = box.getBoundingClientRect();
    if (wide.matches && st.isLiveChat && e.clientX > bx.right + 16) {
      box.querySelector(".dropinto")?.classList.remove("dropinto");
      st.into = null;
      clearPaneDrop();
      const hit = document.elementFromPoint(e.clientX, e.clientY);
      if (hit?.closest("#chat2rail")) {
        st.dropPane = "right";
        $("#chat2rail")?.classList.add("dropchat");
      } else if (hit?.closest("#chat2pane")) {
        st.dropPane = "right";
        $("#chat2pane")?.classList.add("dropchat");
      } else if (chat2On && hit?.closest("#screencol")) {
        st.dropPane = "left";
        $("#term")?.classList.add("dropchat");
      } else {
        st.dropPane = null;
      }
      return;
    }
    if (st.dropPane) { st.dropPane = null; clearPaneDrop(); }
    const r = st.c.getBoundingClientRect();
    const over = document.elementFromPoint(r.left + r.width / 2, e.clientY)?.closest("#chips .chip[data-name], #chips .tabfolder");
    box.querySelector(".dropinto")?.classList.remove("dropinto");
    st.into = null;
    if (over && over !== st.c) {
      const o = over.getBoundingClientRect();
      if (e.clientY > o.top + o.height * .3 && e.clientY < o.bottom - o.height * .3) { st.into = over; over.classList.add("dropinto"); }
      else {
        box.insertBefore(st.c, e.clientY < o.top + o.height / 2 ? over : over.nextSibling);
        try { st.c.setPointerCapture?.(st.pid); } catch { /* restore capture */ }
      }
    }
    if (e.clientY < bx.top + 24) box.scrollTop -= 12; else if (e.clientY > bx.bottom - 24) box.scrollTop += 12;
  },
  onCancel(st) {
    st.c.classList.remove("lifted");
    $("#chips").querySelector(".dropinto")?.classList.remove("dropinto");
    clearPaneDrop();
    tabDrag = false;
    $("#chips").dataset.key = "";
    renderChips();
  },
  onEnd(st) {
    const box = $("#chips");
    st.c.classList.remove("lifted");
    box.querySelector(".dropinto")?.classList.remove("dropinto");
    clearPaneDrop();
    if (st.dropPane) {
      const name = st.c.dataset.name, side = st.dropPane;
      tabDrag = false;
      box.dataset.key = "";
      renderChips();
      if (side === "right") openChat2(name);
      else if (name === chat2Name) swapChats();
      else if (name !== attached) openSession(name);
      return;
    }
    const menu = st.held && !st.moved ? { name: st.c.dataset.name, x: st.x, y: st.y } : null;
    if (st.moved) {
      const name = st.c.dataset.name, into = st.into;
      let fs = (prefs.tabfolders || []).map((f) => ({ ...f, tabs: f.tabs.filter((n) => n !== name) }));
      if (into?.classList.contains("tabfolder")) {
        box.insertBefore(st.c, [...box.querySelectorAll(`.chip[data-folder="${CSS.escape(into.dataset.folder)}"]`)].pop()?.nextSibling || into.nextSibling);
        fs = fs.map((f) => f.id === into.dataset.folder ? { ...f, tabs: [...f.tabs, name] } : f);
      } else if (into) {
        box.insertBefore(st.c, into.nextSibling);
        const fid = into.dataset.folder;
        fs = fid ? fs.map((f) => f.id === fid ? { ...f, tabs: [...f.tabs, name] } : f)
          : [...fs, { id: `f${Date.now().toString(36)}`, title: "Folder", open: true, tabs: [into.dataset.name, name] }];
      } else {
        let prev = st.c.previousElementSibling;
        while (prev?.hidden) prev = prev.previousElementSibling;
        const fid = prev?.classList.contains("tabfolder") ? (prev.classList.contains("open") ? prev.dataset.folder : "") : prev?.dataset.folder;
        if (fid) fs = fs.map((f) => f.id === fid ? { ...f, tabs: [...f.tabs, name] } : f);
      }
      const vis = [...box.querySelectorAll(".chip[data-name]")].map((c) => c.dataset.name);
      const hiddenKept = tabOrder.filter((n) => !vis.includes(n) && (sessions.some((s) => s.name === n) || hostsSeen.some((x) => x.name === hostOf(n) && x.online !== true)));
      tabOrder = [...vis, ...hiddenKept];
      saveFolders(fs, { tabs: tabOrder });
    }
    tabDrag = false;
    renderChips();
    if (menu) {
      const chip = box.querySelector(`.chip[data-name="${CSS.escape(menu.name)}"]`);
      if (chip) tabMenu(chip, menu.x, menu.y);
    }
  },
});
$("#chips").addEventListener("contextmenu", (e) => {
  const chip = e.target.closest(".chip[data-name]");
  if (!chip) return;
  e.preventDefault();
  if (!window.matchMedia("(pointer: coarse)").matches) tabMenu(chip, e.clientX, e.clientY);
});

function tapChip(name, ev = null) {
  const s = sessions.find((x) => x.name === name);
  if (s?.offline) return toast(`${s.host} is offline: its chats wait there till it's back`);
  if (padOpen && !wide.matches) $("#padhead").click();
  const isLiveChat = Boolean(s?.chat);
  if (wide.matches && ev?.shiftKey && isLiveChat) {
    if (name === attached && chat2On && chat2Name) return swapChats();
    if (name !== attached) { openChat2(name); return; }
  }
  if (name !== attached) openSession(name);
}

function tabMenu(chip, x, y) {
  const s = sessions.find((v) => v.name === chip.dataset.name);
  if (!s) return;
  const coarse = window.matchMedia("(pointer: coarse)").matches;
  popMenu(x, y, (item) => [
    wide.matches && s.chat ? item("Open in right pane", () => openChat2(s.name)) : null,
    item("Rename", () => renameTab(chip)),
    s.chat && !s.draft && AGENT_TYPES.includes(s.type) ? item("Restart", async () => {
      try { await api("POST", `/api/sessions/${encodeURIComponent(s.name)}/restart`); toast("Restarting…"); }
      catch (e) { toast(e.message); }
    }) : null,
    s.chat && !s.draft && AGENT_TYPES.includes(s.type) && s.type !== "agy" ? item("Move host", () => {
      if (s.name !== attached) openSession(s.name);
      $("#movesess").click();
    }) : null,
    coarse ? item("Arrange", () => arrangeTabs(true)) : null,
    item("Close", () => {
      if (s.name === attached) return killCurrent();
      if (isDraft(s.name)) { dropDraft(s.name); evictChat(s.name); return; }
      markPendingDelete(s.name);
      evictChat(s.name);
      api("DELETE", `/api/sessions/${encodeURIComponent(s.name)}`)
        .then(() => { clearPendingDelete(s.name); loadTabTrash(); })
        .catch((e) => { clearPendingDelete(s.name); toast(e.message); poll(); });
    })]);
}

function scriptMenu(b, x, y) {
  popMenu(x, y, (item) => [
    item("Run", () => press(b, $(`#pad .cell[data-id="${CSS.escape(b.id)}"] .key`))),
    item("Edit", () => openEdit(b)),
    item("Delete", async (btn) => {
      if (!confirmTwice(btn)) return false;
      await api("DELETE", `/api/buttons/${encodeURIComponent(b.id)}`).catch((e) => toast(e.message));
      loadButtons();
    })]);
}

// Rename a tab in place: opens #padcol if shut and replaces the button with a <div class="chip on"> holding an input.
let renaming = false;
function renameTab(chip) {
  if (renaming) return;
  const s = sessions.find((x) => x.name === chip.dataset.name);
  if (!s) return;
  if ($("#padcol").classList.contains("shut")) $("#padhead").click();
  renaming = true;
  const input = h("input", { class: "tabname", value: s.title || s.label, "aria-label": "Tab name", maxlength: "80" });
  const wrap = h("div", { class: "chip on", style: `--tint: ${tint(s.name)}` },
    h("span", { class: "cicon tinted" }, s.type === "terminal" ? "$" : s.computer ? ICON.computer : icon(s.type)),
    h("span", { class: "ctext" }, input));
  chip.replaceWith(wrap);
  input.focus();
  input.select();
  let done = false;
  const finish = (save) => {
    if (done) return;
    done = true;
    const nextTitle = input.value.trim();
    const changed = save && nextTitle !== (s.title || s.label);
    renaming = false;
    $("#chips").dataset.key = "";
    if (changed) {
      if (isDraft(s.name)) {
        patchSession(s.name, { title: nextTitle || "New chat", customTitle: Boolean(nextTitle) });
      } else {
        patchSession(s.name, { title: nextTitle });
        api("POST", `/api/sessions/${encodeURIComponent(s.name)}/rename`, { title: input.value })
          .then(() => clearSessionPatch(s.name))
          .catch((e) => { clearSessionPatch(s.name); toast(e.message); poll(); });
      }
    } else {
      renderChips();
    }
  };
  input.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") finish(true);
    if (e.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));
  for (const ev of ["click", "pointerdown"]) input.addEventListener(ev, (e) => e.stopPropagation());
}

// "+" chip: pass host explicitly into startOn / startAgent / newShell to avoid race across async awaits.
let newSessionRequest = 0;
const HOST_SETTINGS_KEY = "deck-host-settings";
const hostSettingsCache = new Map();
function readStoredHostSettings() {
  try {
    const raw = JSON.parse(localStorage.getItem(HOST_SETTINGS_KEY) || "{}");
    return raw && typeof raw === "object" ? raw : {};
  } catch { return {}; }
}
function getCachedHostSettings(host) {
  if (!host) return null;
  if (hostSettingsCache.has(host)) return hostSettingsCache.get(host);
  const stored = readStoredHostSettings()[host];
  if (stored && Array.isArray(stored.agents)) {
    hostSettingsCache.set(host, stored);
    return stored;
  }
  return null;
}
function saveCachedHostSettings(host, data) {
  if (!host || !data || !Array.isArray(data.agents)) return;
  const slim = { agents: [...data.agents], computer: Boolean(data.computer), at: Date.now() };
  hostSettingsCache.set(host, slim);
  try {
    const all = readStoredHostSettings();
    all[host] = slim;
    localStorage.setItem(HOST_SETTINGS_KEY, JSON.stringify(all));
  } catch { /* private mode / quota */ }
}
function warmHostSettings(hosts) {
  for (const x of hosts || []) {
    if (!x?.name || x.current || x.name === HOME_HOST) continue;
    api("GET", `${hostBase(x.name)}/api/settings`).then((d) => saveCachedHostSettings(x.name, d)).catch(() => {});
  }
}
async function startOn(path, body, host = "") {
  const res = !host || host === HOME_HOST ? await api("POST", path, body) : await api("POST", `${hostBase(host)}${path}`, body);
  const full = !host || host === HOME_HOST ? res.session : `${host}/${res.session}`;
  return { session: full, row: res.row || null };
}
async function startAgent(type, computer = false, host = "", worktree = false, { pane = "" } = {}) {
  const draft = createDraft({ host, type, computer, worktree });
  // Default agent "Last used" (user 2026-12-11: "each new session Previous agent used Not the set default")
  if (prefs.agentlast && type !== prefs.agent) saveSetting({ agent: type }).catch(() => {});
  if (pane === "chat2") {
    openChat2(draft.name);
    if (typeof wide !== "undefined" && wide?.matches) $("#chat2msg")?.focus();
  } else {
    openSession(draft.name);
    if (typeof wide !== "undefined" && wide?.matches) $("#msg")?.focus();
  }
  return draft.name;
}
function newPress(host, arranging = () => false) {
  let timer = 0, held = false, target = null;
  const cancel = () => { clearTimeout(timer); if (target) { target.onpointermove = null; target = null; } };
  return {
    onpointerdown: (e) => {
      held = false; cancel();
      if (e.button > 0 || arranging()) return;
      target = e.currentTarget;
      const x = e.clientX, y = e.clientY;
      timer = setTimeout(() => { held = true; cancel(); navigator.vibrate?.(25); openNew(host, true); }, 450);
      target.onpointermove = (m) => { if (Math.hypot(m.clientX - x, m.clientY - y) > 8) cancel(); };
    },
    onpointerup: cancel, onpointercancel: cancel, onpointerleave: cancel,
    oncontextmenu: (e) => { e.preventDefault(); if (!held && !arranging()) openNew(host, true); held = true; },
    onclick: () => { if (held) { held = false; return; } if (arranging()) arrangeTabs(false); else openNew(host); },
  };
}
async function openNew(host = "", pick = false, { pane = "" } = {}) {
  const request = ++newSessionRequest;
  const dlg = $("#newsess");
  const inRight = pane === "chat2";
  const remote = host && host !== HOME_HOST;
  const straight = !pick && prefs.agentpick === false;
  if (straight && !remote && agentsOn(prefs).includes(prefs.agent)) return startAgent(prefs.agent, false, host, false, { pane });
  const heading = host ? (inRight ? `New chat on ${host}` : `New session on ${host}`) : (inRight ? "New chat" : "New session");
  dlg.querySelector("h2").textContent = heading;
  if ($("#newwt")) $("#newwt").checked = false;
  const renderChoices = (available) => {
    const agents = agentsOn(available);
    if (straight && agents.includes(prefs.agent)) { if (dlg.open) dlg.close(); return startAgent(prefs.agent, false, host, false, { pane }); }
    if (!dlg.open) dlg.showModal();
    const row = (glyph, title, run, keepOpen = false) => hostRow({ glyph, title, onclick: () => { if (!keepOpen) dlg.close(); return run(); } });
    const wantWt = () => Boolean($("#newwt")?.checked);
    const showMain = () => {
      dlg.querySelector("h2").textContent = heading;
      $("#newlist").replaceChildren(
        ...(inRight ? [] : [row("$", "Terminal", () => newShell(host))]),
        ...agents.map((a) => row(icon(a), AGENT_NAME[a], () => startAgent(a, false, host, wantWt(), { pane }))),
        ...(!inRight && available.computer && agents.length ? [row(ICON.computer, "Computer", () => {
          if (agents.length === 1) { dlg.close(); return startAgent(agents[0], true, host, wantWt()); }
          dlg.querySelector("h2").textContent = host ? `Computer on ${host}` : "Computer session";
          $("#newlist").replaceChildren(
            ...agents.map((a) => row(icon(a), AGENT_NAME[a], () => startAgent(a, true, host, wantWt()))),
            row("←", "Back", showMain, true));
        }, agents.length > 1)] : []),
        ...(agents.length ? [] : [h("p", {}, "No agents are set up on this host yet. Install Claude Code, Codex, OpenCode, Pi or Gemini (agy), then reopen.")]));
    };
    showMain();
  };
  if (!remote) return renderChoices(prefs);
  const cached = getCachedHostSettings(host);
  if (cached) {
    const out = renderChoices(cached);
    api("GET", `${hostBase(host)}/api/settings`).then((fresh) => {
      saveCachedHostSettings(host, fresh);
      const prevSig = `${agentsOn(cached).join(",")}|${Boolean(cached.computer)}`;
      const nextSig = `${agentsOn(fresh).join(",")}|${Boolean(fresh.computer)}`;
      if (request === newSessionRequest && dlg.open && prevSig !== nextSig) renderChoices(fresh);
    }).catch(() => {});
    return out;
  }
  $("#newlist").replaceChildren(h("p", {}, "Loading agents…"));
  if (!straight) dlg.showModal();
  let available;
  try {
    available = await api("GET", `${hostBase(host)}/api/settings`);
    saveCachedHostSettings(host, available);
  } catch (e) {
    if (request !== newSessionRequest) return;
    if (straight) return toast(e.message);
    if (dlg.open) $("#newlist").replaceChildren(h("p", {}, e.message));
    return;
  }
  if (request !== newSessionRequest || (!straight && !dlg.open)) return;
  return renderChoices(available);
}
$("#newclose").onclick = () => $("#newsess").close();

async function materializeDraft(draftName, { text = "" } = {}) {
  const draft = getDraft(draftName);
  if (!draft) return fullName(draftName);
  if (draft.commitPromise) return draft.commitPromise;
  const v = chatCache.get(draft.name);
  const prevTitle = draft.title;
  const cleanText = String(text || "").trim();
  draft.committing = true;
  if (cleanText) {
    if (v) {
      v.pendingStart = text;
      showOptimisticSending(v, text);
      setOptimisticWorking(v, true);
    }
    patchSession(draft.name, {
      state: "working",
      ...(!draft.customTitle ? { title: cleanText.replace(/\s+/g, " ").slice(0, 48) || draft.title } : {}),
    });
  }
  const body = {
    agent: draft.type,
    ...(cleanText ? { text } : {}),
    ...(draft.computer ? { computer: true } : {}),
    ...(draft.worktree ? { worktree: true } : {}),
    ...(draft.model ? { model: draft.model } : {}),
    ...(draft.effort ? { effort: draft.effort } : {}),
    ...(draft.cwd ? { cwd: draft.cwd } : {}),
  };
  const promise = (async () => {
    try {
      const { session: rawSession, row } = await startOn("/api/agent", body, draft.host);
      if (prefs.agentlast && draft.type && draft.type !== prefs.agent) saveSetting({ agent: draft.type }).catch(() => {});
      const realFull = fullName(rawSession);
      const fallback = {
        name: realFull, host: draft.host, label: draft.label, title: draft.title, type: draft.type,
        computer: draft.computer, chat: true, deck: true, running: true,
        created: draft.created, activity: Math.floor(Date.now() / 1000),
        state: cleanText ? "working" : "your_turn", preview: "", snippet: "", status: [], options: [],
      };
      migrateDraftChat(draft.name, realFull, row || fallback);
      if (draft.customTitle) {
        api("POST", `/api/sessions/${encodeURIComponent(realFull)}/rename`, { title: draft.title }).catch(() => {});
      }
      return realFull;
    } catch (e) {
      draft.committing = false;
      draft.commitPromise = null;
      if (v) {
        v.pendingStart = null;
        for (const q of v.box.querySelectorAll('.csending[data-local="1"]')) q.remove();
        setOptimisticWorking(v, false);
      }
      patchSession(draft.name, { state: "your_turn", title: prevTitle });
      toast(e.message);
      return null;
    }
  })();
  draft.commitPromise = promise;
  return promise;
}

async function newShell(host = "") {
  try {
    const { session, row } = await startOn("/api/shell", { new: true }, host);
    if (row) upsertSession(row, host || HOME_HOST);
    openSession(session);
    poll();
  } catch (e) { toast(e.message); }
}

async function killCurrent() {
  if (!attached) return;
  const name = attached;
  const tabs = [...document.querySelectorAll("#chips .chip[data-name]")].map((c) => c.dataset.name);
  const i = tabs.indexOf(name), next = tabs[i + 1] ?? tabs[i - 1];
  detach(); setAttached(null); saveState({ [sessionKey()]: "" });
  if (isDraft(name)) {
    dropDraft(name);
    evictChat(name);
    if (next && sessions.some((s) => s.name === next && s.running)) openSession(next);
    else attachNewest();
    return;
  }
  markPendingDelete(name);
  evictChat(name);
  if (next && sessions.some((s) => s.name === next && s.running)) openSession(next);
  else attachNewest();
  api("DELETE", `/api/sessions/${encodeURIComponent(name)}`)
    .then(() => { clearPendingDelete(name); loadTabTrash(); })
    .catch((e) => { clearPendingDelete(name); toast(e.message); poll(); });
}

let trashItems = [], trashHost = "", trashQuery = "";
const trashAgo = (t) => {
  const sec = Math.max(0, Date.now() / 1000 - t);
  if (sec < 3600) return `${Math.max(1, Math.floor(sec / 60))}m ago`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h ago`;
  return `${Math.floor(sec / 86400)}d ago`;
};
function renderTabTrash() {
  const dlg = $("#tabtrashdlg");
  if (!dlg) return;
  const hosts = [...new Set(trashItems.map((it) => it.host))];
  if (trashHost && !hosts.includes(trashHost)) trashHost = "";
  const q = trashQuery.trim().toLowerCase();
  const filtered = trashItems.filter((it) => {
    if (trashHost && it.host !== trashHost) return false;
    if (!q) return true;
    const hay = `${it.title || ""} ${it.label || ""} ${it.folder || ""} ${it.type || ""} ${AGENT_NAME[it.type] || ""} ${hostLabel(it.host)}`.toLowerCase();
    return hay.includes(q);
  });
  $("#tabtrashcount").textContent = String(trashItems.length);
  const emptyBtn = $("#tabtrashempty");
  emptyBtn.hidden = !trashItems.length;
  if (!emptyBtn.dataset.armed) emptyBtn.textContent = trashHost ? `Empty ${hostLabel(trashHost)}` : "Empty trash";
  const hostBar = $("#tabtrashhosts");
  hostBar.hidden = hosts.length < 2;
  if (hosts.length >= 2) {
    const chip = (value, label, led) => h("button", {
      type: "button",
      class: `fchip${trashHost === value ? " on" : ""}`,
      onclick: () => { trashHost = value; renderTabTrash(); },
    }, ...(led ? [h("span", { class: "trashdot", style: `--hostled: ${led}` })] : []), label);
    hostBar.replaceChildren(
      chip("", `All (${trashItems.length})`, null),
      ...hosts.map((host) => chip(
        host,
        `${hostLabel(host)} (${trashItems.filter((x) => x.host === host).length})`,
        hostList.find((x) => x.name === host)?.led || "var(--screen-dim)",
      )),
    );
  }
  const act = (label, cls, run, title) => h("button", {
    type: "button",
    class: cls,
    title: title || label,
    onclick: async (e) => {
      e.currentTarget.disabled = true;
      try { await run(); } catch (err) { toast(err.message); }
      await loadTabTrash();
    },
  }, label);
  const list = $("#tabtrashlist");
  if (!filtered.length) {
    list.replaceChildren(h("p", { class: "hint trashempty" }, trashItems.length ? "No matching trashed chats." : "Trash is empty."));
    return;
  }
  list.replaceChildren(...filtered.map((it) => {
    const led = hostList.find((x) => x.name === it.host)?.led || "var(--screen-dim)";
    return h("div", { class: "trashrow" },
      h("span", { class: "trashicon", title: AGENT_NAME[it.type] || it.type }, icon(it.type)),
      h("div", { class: "trashinfo" },
        h("div", { class: "trashname" }, it.title || it.label || AGENT_NAME[it.type] || it.type),
        h("div", { class: "trashmeta" },
          h("span", { class: "trashhost", style: `--hostled: ${led}` }, hostLabel(it.host)),
          it.folder ? ` · ${shortPath(it.folder)}` : "",
          ` · ${trashAgo(it.deleted)}`)),
      h("div", { class: "trashacts" },
        act("Restore", "ghost small", async () => {
          const { session } = await api("POST", `${hostBase(it.host)}/api/session-trash/${it.id}/restore`);
          if (dlg.open) dlg.close();
          await poll();
          openSession(it.host === HOME_HOST ? session : `${it.host}/${session}`);
        }, "Restore and resume conversation"),
        act("Delete", "ghost small danger", () => api("DELETE", `${hostBase(it.host)}/api/session-trash/${it.id}`), "Delete forever")));
  }));
}
$("#tabtrashbtn")?.addEventListener("click", () => {
  const dlg = $("#tabtrashdlg");
  if (!dlg) return;
  renderTabTrash();
  dlg.showModal();
  $("#tabtrashq")?.focus();
  loadTabTrash();
});
$("#tabtrashq")?.addEventListener("input", (e) => {
  trashQuery = e.target.value;
  renderTabTrash();
});
$("#tabtrashempty")?.addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const targets = trashHost ? [trashHost] : [...new Set(trashItems.map((it) => it.host))];
  if (!targets.length) return;
  if (!confirmTwice(btn, trashHost ? `Empty ${hostLabel(trashHost)}?` : `Empty all (${trashItems.length})?`)) return;
  btn.disabled = true;
  try {
    await Promise.all(targets.map((host) => api("DELETE", `${hostBase(host)}/api/session-trash`)));
    await loadTabTrash();
  } catch (err) { toast(err.message); }
  finally { btn.disabled = false; }
});
async function loadTabTrash() {
  const hosts = [HOME_HOST, ...hostList.filter((x) => !x.current && x.name !== HOME_HOST).map((x) => x.name)];
  const lists = await Promise.all(hosts.map((host) => api("GET", `${hostBase(host)}/api/session-trash`)
    .then((l) => l.map((it) => ({ ...it, host })), () => null)));
  if (lists[0] === null) return;
  trashItems = lists.flat().filter(Boolean).sort((a, b) => b.deleted - a.deleted);
  const box = $("#tabtrash"), btn = $("#tabtrashbtn");
  if (box) box.hidden = !trashItems.length;
  if (btn) {
    btn.title = `Closed chats trash (${trashItems.length})`;
    btn.replaceChildren(
      trashIcon(),
      h("span", { class: "ttlabel" }, "Trash"),
      h("span", { class: "ttcount" }, String(trashItems.length)),
    );
  }
  if ($("#tabtrashdlg")?.open) renderTabTrash();
}

const setTabOrder = (v) => { tabOrder = v; };

export { loadTabTrash, materializeDraft, openNew, renaming, renderChips, scriptMenu, setTabOrder, tabDrag, tabOrder, warmHostSettings };
