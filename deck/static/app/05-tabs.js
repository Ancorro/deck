// @ts-check
// ---- the tab column: every host's sessions as tabs (folders, drag to arrange, rename, menus), + for a new
// session, the trash of closed chats ----
import {
  $, AGENT_NAME, AGENT_TYPES, agentsOn, api, clearPendingDelete, clearSessionPatch, closestEl, confirmTwice, createDraft,
  dropDraft, errText, fullName, getDraft, h, HOME_HOST, hostBase, hostOf, hostRow, ICON, icon, isDraft, markPendingDelete,
  limit, patchSession, poll, popMenu, readJson, S, startPointerDrag, tint, toast, trashIcon, upsertSession, wide, writeJson,
} from "./01-core.js";
import { saveState, sessionKey } from "./02-prefs.js";
import { loadButtons, openEdit, padOpen, press } from "./04-pad.js";
import { attachNewest, detach, openSession } from "./06-terminal.js";
import {
  chatCache, evictChat, migrateDraftChat, openChat2,
  setOptimisticWorking, showOptimisticSending, sidePane, swapChats, syncChat2Picker,
} from "./07-chat.js";
import { shortPath } from "./10-shelf.js";
import { hostLabel, hostList, saveSetting } from "./13-settings.js";

/** @type {string[]} */
let tabOrder = S.prefs.tabs || [];
let tabDrag = false;
/** @typedef {{ host: string; els: HTMLElement[] }} ChipUnit */
const coarse = () => window.matchMedia("(pointer: coarse)").matches;
/** @param {Session} s */
const sessionGlyph = (s) => {
  if (s.type === "terminal") return "$";
  return s.computer ? ICON.computer : icon(s.type);
};
/** @param {Session} s */
const chipTitle = (s) => {
  if (s.host === HOME_HOST) return s.title || s.label;
  return `${s.title || s.label} · on ${hostLabel(s.host)}${s.offline ? " (offline)" : ""}`;
};
/** @param {string} host */
const hostLed = (host) => hostList.find((x) => x.name === host)?.led || "var(--screen-dim)";
/** @param {string} n */
const rankHost = (n) => {
  if (n === HOME_HOST) return -1;
  const i = hostList.findIndex((x) => x.name === n);
  return i < 0 ? 999 : i;
};

// The tabs in their order: the open session and every running one, arranged as saved, then by age.
function orderedTabs() {
  const ranks = tabOrder.map(fullName);
  /** @param {Session} s */
  const rank = (s) => { const i = ranks.indexOf(s.name); return i < 0 ? Infinity : i; };
  return S.sessions.filter((s) => s.running || s.name === S.attached)
    .sort((a, b) => a.created - b.created).sort((a, b) => rank(a) - rank(b) || 0);
}

/** @param {Session[]} order */
function chipStyler(order) {
  const folders = (S.prefs.tabfolders || []).map((f) => ({ ...f, tabs: order.filter((s) => f.tabs.includes(s.name)).map((s) => s.name) }))
    .filter((f) => f.tabs.length);
  /** @type {Map<string, TabFolder>} */
  const folderOf = new Map(folders.flatMap((f) => f.tabs.map((n) => /** @type {const} */ ([n, f]))));
  /** @param {Session} s */
  const cls = (s) => `chip c-${s.state || "idle"}${s.name === S.attached ? " on" : ""}` +
    `${s.host !== HOME_HOST ? " remote" : ""}${s.offline ? " off" : ""}${folderOf.has(s.name) ? " infolder" : ""}`;
  /** @param {TabFolder} f */
  const fcls = (f) => {
    const kids = order.filter((s) => f.tabs.includes(s.name));
    return `chip tabfolder${f.open ? " open" : ""}${kids.some((s) => s.name === S.attached) ? " hason" : ""}` +
      `${kids.some((s) => s.state === "needs_you") ? " c-needs_you" : ""}`;
  };
  return { folders, folderOf, cls, fcls };
}

// What the column shows, as text: when it is unchanged, only the classes and titles are refreshed.
/** @param {Session[]} order @param {TabFolder[]} folders */
function chipsKey(order, folders) {
  return order.map((s) => `${s.name}\t${s.label}\t${s.title || ""}\t${tint(s.name)}`).join("\n") +
    `\n${JSON.stringify(folders.map((f) => [f.id, f.title, f.open, f.tabs]))}\n${JSON.stringify(S.prefs.hostshut || [])}` +
    `\n${S.hostsSeen.map((x) => `${x.name}:${String(x.online)}`).join(",")}|${hostList.map((x) => `${x.name}:${x.aka || ""}:${x.led || ""}`).join(",")}|${String(S.prefs.hosting)}`;
}

/** @param {string} host @param {boolean} shut @param {number} count */
function hostFold(host, shut, count) {
  const x = hostList.find((y) => y.name === host);
  return h("button", { type: "button", class: "chfold", title: `${shut ? "Show" : "Hide"} ${hostLabel(host)}'s sessions`,
    "aria-expanded": String(!shut), onclick: () => toggleHost(host) },
    h("span", { class: "chled" }), h("span", { class: "chname" }, x?.aka || host),
    shut ? h("em", {}, String(count)) : null,
    h("span", { class: "fchev" }, "›"));
}
/** @param {string} host @param {ChipUnit[]} mine */
function hostHeader(host, mine) {
  const off = S.hostsSeen.find((x) => x.name === host)?.online === false;
  const shut = (S.prefs.hostshut || []).includes(host);
  const count = mine.reduce((k, u) => k + u.els.filter((e) => e.dataset.name).length, 0);
  const canStart = !off && !(host === HOME_HOST && S.prefs.hosting === false);
  return h("div", { class: `chiphost${host === HOME_HOST ? " here" : ""}${shut ? " shut" : ""}`, style: `--hostled: ${hostLed(host)}` },
    hostFold(host, shut, count),
    off ? h("em", {}, "offline") : null,
    canStart ? h("button", { class: "chnew", title: `New session on ${hostLabel(host)}`,
      "aria-label": `New session on ${hostLabel(host)}`, ...newPress(host) }, "+") : null);
}

// With more than one host, each host's tabs sit under its own header (shut hosts show a count).
/** @param {ChipUnit[]} units */
function groupByHost(units) {
  const hostsHere = [...new Set([...(hostList.length > 1 ? hostList.map((x) => x.name) : []), ...units.map((u) => u.host)])];
  if (hostsHere.length < 2) return { multi: false, items: units.flatMap((u) => u.els) };
  /** @type {HTMLElement[]} */
  const items = [];
  for (const host of hostsHere.sort((a, b) => rankHost(a) - rankHost(b))) {
    const mine = units.filter((u) => u.host === host);
    items.push(hostHeader(host, mine));
    if (!(S.prefs.hostshut || []).includes(host)) items.push(...mine.flatMap((u) => u.els));
  }
  return { multi: true, items };
}

/** @param {HTMLElement} box */
function marqueeLongTitles(box) {
  for (const sub of box.querySelectorAll(".csub")) {
    const t = sub.firstElementChild;
    if (!(t instanceof HTMLElement) || t.scrollWidth <= sub.clientWidth) continue;
    t.append(`\u2003\u2003${t.textContent || ""}\u2003\u2003`);
    t.style.animationDuration = `${t.scrollWidth / 2 / 12}s`;
    sub.classList.add("tick");
  }
}

/** @param {Session[]} order @param {ReturnType<typeof chipStyler>} styler */
function restyleChips(order, { folders, cls, fcls }) {
  const box = $("#chips");
  for (const s of order) {
    const b = box.querySelector(`.chip[data-name="${CSS.escape(s.name)}"]`);
    if (b instanceof HTMLElement) { b.className = cls(s); b.title = chipTitle(s); }
  }
  for (const f of folders) box.querySelector(`.tabfolder[data-folder="${CSS.escape(f.id)}"]`)?.setAttribute("class", fcls(f));
}
// Each tab alone, or a folder's header followed by its tabs (hidden while the folder is shut).
/** @param {Session[]} order @param {ReturnType<typeof chipStyler>} styler @returns {ChipUnit[]} */
function chipUnits(order, { folderOf, cls, fcls }) {
  /** @param {Session} s */
  const chip = (s) => h("button", {
    class: cls(s), title: chipTitle(s), "data-name": s.name, onclick: (/** @type {MouseEvent} */ e) => tapChip(s.name, e),
    style: `--tint: ${tint(s.name)}`,
  }, h("span", { class: "cicon tinted", title: s.label }, sessionGlyph(s)), h("span", { class: "cidle" }),
    h("span", { class: "ctext" }, h("span", { class: "csub" }, h("span", {}, s.title || s.label))));
  /** @param {TabFolder} f */
  const header = (f) => h("button", { class: fcls(f), "data-folder": f.id, title: `${f.title} (${f.tabs.length})`,
    onclick: () => saveFolders((S.prefs.tabfolders || []).map((x) => x.id === f.id ? { ...x, open: !x.open } : x)) },
    h("span", { class: "cicon fchev" }, "›"),
    h("span", { class: "ctext" }, h("span", { class: "fname" }, f.title), h("span", { class: "fcount" }, f.tabs.length)));
  /** @type {ChipUnit[]} */
  const units = [];
  const done = new Set();
  for (const s of order) {
    if (done.has(s.name)) continue;
    const f = folderOf.get(s.name);
    if (!f) { units.push({ host: s.host, els: [chip(s)] }); continue; }
    /** @type {HTMLElement[]} */
    const els = [header(f)];
    for (const t of order.filter((x) => f.tabs.includes(x.name))) {
      done.add(t.name);
      const c = chip(t);
      c.dataset.folder = f.id;
      c.hidden = !f.open;
      els.push(c);
    }
    units.push({ host: s.host, els });
  }
  return units;
}
function renderChips() {
  if (tabDrag || S.renaming) return;
  const order = orderedTabs();
  const styler = chipStyler(order);
  const key = chipsKey(order, styler.folders);
  const box = $("#chips");
  if (box.dataset.key === key) { restyleChips(order, styler); syncChat2Picker(); return; }
  const prevCount = Number(box.dataset.count ?? -1);
  const added = prevCount >= 0 && order.length > prevCount;
  box.dataset.count = String(order.length);
  box.dataset.key = key;
  const { multi, items } = groupByHost(chipUnits(order, styler));
  box.replaceChildren(newChip(box, multi), ...items);
  syncChat2Picker();
  if (added) box.scrollTop = box.scrollHeight;
  if (coarse()) marqueeLongTitles(box);
}

// The + chip; while arranging tabs it reads "Done".
/** @param {HTMLElement} box @param {boolean} multi */
function newChip(box, multi) {
  const arranging = box.classList.contains("arranging"), label = arranging ? "Done arranging" : "New session";
  return h("button", { class: `chip newchip${multi ? " multi" : ""}`, "aria-label": label, title: label,
    ...newPress("", () => box.classList.contains("arranging")) }, arranging ? "Done" : "+");
}
/** @param {string} host */
function toggleHost(host) {
  const shut = new Set(S.prefs.hostshut || []);
  if (!shut.delete(host)) shut.add(host);
  saveState({ hostshut: [...shut] });
  $("#chips").dataset.key = "";
  renderChips();
}

/** @param {TabFolder[]} fs @param {Partial<Prefs>} [extra] */
function saveFolders(fs, extra = {}) {
  const live = new Set(S.sessions.map((s) => s.name));
  saveState({ ...extra, tabfolders: fs.map((f) => ({ ...f, tabs: f.tabs.filter((n) => live.has(n)) })).filter((f) => f.tabs.length) });
  $("#chips").dataset.key = "";
  renderChips();
}
// Rename in place: Enter or leaving the field saves, Escape keeps the old name; finish runs once.
/** @param {HTMLInputElement} input @param {(save: boolean) => void} finish */
function editInPlace(input, finish) {
  let done = false;
  /** @param {boolean} save */
  const end = (save) => {
    if (done) return;
    done = true;
    finish(save);
  };
  input.focus();
  input.select();
  input.addEventListener("keydown", (e) => { e.stopPropagation(); if (e.key === "Enter") end(true); if (e.key === "Escape") end(false); });
  input.addEventListener("blur", () => end(true));
  for (const ev of ["click", "pointerdown"]) input.addEventListener(ev, (e) => e.stopPropagation());
}
/** @param {HTMLElement} head */
function renameFolder(head) {
  if (S.renaming) return;
  const f = (S.prefs.tabfolders || []).find((x) => x.id === head.dataset.folder);
  if (!f) return;
  S.renaming = true;
  const input = h("input", { class: "tabname foldername", value: f.title, "aria-label": "Folder name", maxlength: "40" });
  head.replaceWith(input);
  editInPlace(input, (save) => {
    S.renaming = false;
    saveFolders((S.prefs.tabfolders || []).map((x) => x.id === f.id && save ? { ...x, title: input.value.trim() || "Folder" } : x));
  });
}
$("#chips").addEventListener("contextmenu", (e) => {
  const head = closestEl(e.target, ".tabfolder");
  if (!head) return;
  e.preventDefault();
  if (coarse()) { renameFolder(head); return; }
  popMenu(e.clientX, e.clientY, (item) => [
    item("Rename", () => renameFolder(head)),
    item("Ungroup", () => saveFolders((S.prefs.tabfolders || []).filter((x) => x.id !== head.dataset.folder)))]);
});

/** @param {boolean} on */
function arrangeTabs(on) {
  const box = $("#chips");
  box.classList.toggle("arranging", on);
  const done = box.querySelector(".newchip");
  if (!(done instanceof HTMLElement)) return;
  done.textContent = on ? "Done" : "+";
  done.setAttribute("aria-label", on ? "Done arranging" : "New session");
  done.title = on ? "Done arranging" : "New session";
}

const clearPaneDrop = () => {
  for (const el of [$("#term"), $("#chat2pane"), $("#chat2rail")]) el.classList.remove("dropchat");
};
/** @typedef {{ target: HTMLElement; into: HTMLElement | null; dropPane: "left" | "right" | null; isLiveChat: boolean }} TabDrag */
// Dragged past the column: a live chat may drop on the right pane or rail (opens there) or the left pane.
/** @param {TabDrag} st @param {PointerEvent} e */
function aimAtPane(st, e) {
  $("#chips").querySelector(".dropinto")?.classList.remove("dropinto");
  st.into = null;
  clearPaneDrop();
  const hit = document.elementFromPoint(e.clientX, e.clientY);
  /** @type {[string, HTMLElement, "left" | "right"][]} */
  const targets = [["#chat2rail", $("#chat2rail"), "right"], ["#chat2pane", $("#chat2pane"), "right"]];
  if (S.pane.k === "chat2") targets.push(["#screencol", $("#term"), "left"]);
  const aim = targets.find(([sel]) => hit?.closest(sel));
  st.dropPane = aim ? aim[2] : null;
  aim?.[1].classList.add("dropchat");
}
// Within the column: the middle of a tab or folder groups into it; its top or bottom edge moves before or after it.
/** @param {TabDrag & { pid: number }} st @param {PointerEvent} e */
function aimInColumn(st, e) {
  const box = $("#chips"), r = st.target.getBoundingClientRect();
  const over = closestEl(document.elementFromPoint(r.left + r.width / 2, e.clientY), "#chips .chip[data-name], #chips .tabfolder");
  box.querySelector(".dropinto")?.classList.remove("dropinto");
  st.into = null;
  if (!over || over === st.target) return;
  const o = over.getBoundingClientRect();
  if (e.clientY > o.top + o.height * .3 && e.clientY < o.bottom - o.height * .3) { st.into = over; over.classList.add("dropinto"); return; }
  box.insertBefore(st.target, e.clientY < o.top + o.height / 2 ? over : over.nextSibling);
  tryCapture(st.target, st.pid);
}
/** @param {HTMLElement} el @param {number} pid */
function tryCapture(el, pid) {
  try { el.setPointerCapture(pid); } catch { return; } // the pointer is already gone
}
// The folders after a drop: the tab leaves its folder and joins the one it was dropped into or next to.
/** @param {HTMLElement} c @param {HTMLElement | null} into */
function foldersAfterDrop(c, into) {
  const box = $("#chips"), name = c.dataset.name || "";
  /** @param {TabFolder[]} fs @param {string | undefined} fid */
  const join = (fs, fid) => (fid ? fs.map((f) => f.id === fid ? { ...f, tabs: [...f.tabs, name] } : f) : fs);
  const fs = (S.prefs.tabfolders || []).map((f) => ({ ...f, tabs: f.tabs.filter((n) => n !== name) }));
  if (!into) return join(fs, folderAbove(c));
  if (into.classList.contains("tabfolder")) {
    const last = [...box.querySelectorAll(`.chip[data-folder="${CSS.escape(into.dataset.folder || "")}"]`)].pop();
    box.insertBefore(c, last?.nextSibling || into.nextSibling);
    return join(fs, into.dataset.folder);
  }
  box.insertBefore(c, into.nextSibling);
  if (into.dataset.folder) return join(fs, into.dataset.folder);
  return [...fs, { id: `f${Date.now().toString(36)}`, title: "Folder", open: true, tabs: [into.dataset.name || "", name] }];
}
// A tab moved just below an open folder's header or one of its tabs joins that folder.
/** @param {HTMLElement} c */
function folderAbove(c) {
  let prev = c.previousElementSibling;
  while (prev instanceof HTMLElement && prev.hidden) prev = prev.previousElementSibling;
  if (!(prev instanceof HTMLElement)) return undefined;
  if (prev.classList.contains("tabfolder") && !prev.classList.contains("open")) return undefined;
  return prev.dataset.folder;
}
// Keeps the places of tabs not shown now (a shut or offline host's) so they come back where they were.
function saveTabOrder() {
  const box = $("#chips");
  const vis = [...box.querySelectorAll(".chip[data-name]")].map((c) => (c instanceof HTMLElement ? c.dataset.name || "" : ""));
  const hiddenKept = tabOrder.filter((n) => !vis.includes(n)
    && (S.sessions.some((s) => s.name === n) || S.hostsSeen.some((x) => x.name === hostOf(n) && x.online !== true)));
  tabOrder = [...vis, ...hiddenKept];
}
/** @param {string} name @param {"left" | "right"} side */
function dropOnPane(name, side) {
  if (side === "right") openChat2(name);
  else if (name === sidePane.name) swapChats();
  else if (name !== S.attached) openSession(name);
}
// Drag a tab via shared pointer-drag helper; preserves collapsed/offline hosts' tabOrder entries and supports
// dragging a live chat tab out of the sidebar onto the left pane, right pane, or right-edge Split Chat rail.
startPointerDrag($("#chips"), {
  holdMs: 400, dist: 6, waitMove: true,
  onDown(e) {
    const c = closestEl(e.target, ".chip[data-name]");
    if (!c) return null;
    const s = S.sessions.find((x) => x.name === c.dataset.name);
    return { target: c, into: null, dropPane: null, isLiveChat: Boolean(s?.chat && !s.offline) };
  },
  immediate: (_, e) => e.pointerType === "mouse" || $("#chips").classList.contains("arranging"),
  onHold(st) {
    tabDrag = true;
    st.target.classList.add("lifted");
    navigator.vibrate?.(25);
  },
  onStart(st) {
    tabDrag = true;
    st.target.classList.add("lifted");
    tryCapture(st.target, st.pid);
  },
  onMove(st, e) {
    const box = $("#chips"), bx = box.getBoundingClientRect();
    if (wide.matches && st.isLiveChat && e.clientX > bx.right + 16) { aimAtPane(st, e); return; }
    if (st.dropPane) { st.dropPane = null; clearPaneDrop(); }
    aimInColumn(st, e);
    if (e.clientY < bx.top + 24) box.scrollTop -= 12; else if (e.clientY > bx.bottom - 24) box.scrollTop += 12;
  },
  onCancel(st) {
    st.target.classList.remove("lifted");
    $("#chips").querySelector(".dropinto")?.classList.remove("dropinto");
    clearPaneDrop();
    tabDrag = false;
    $("#chips").dataset.key = "";
    renderChips();
  },
  onEnd(st) {
    const box = $("#chips"), name = st.target.dataset.name || "";
    st.target.classList.remove("lifted");
    box.querySelector(".dropinto")?.classList.remove("dropinto");
    clearPaneDrop();
    tabDrag = false;
    if (st.dropPane) {
      box.dataset.key = "";
      renderChips();
      dropOnPane(name, st.dropPane);
      return;
    }
    if (st.moved) {
      const fs = foldersAfterDrop(st.target, st.into);
      saveTabOrder();
      saveFolders(fs, { tabs: tabOrder });
    }
    renderChips();
    if (!st.held || st.moved) return;
    const chip = closestEl(box.querySelector(`.chip[data-name="${CSS.escape(name)}"]`), ".chip");
    if (chip) tabMenu(chip, st.x, st.y);
  },
});
$("#chips").addEventListener("contextmenu", (e) => {
  const chip = closestEl(e.target, ".chip[data-name]");
  if (!chip) return;
  e.preventDefault();
  if (!coarse()) tabMenu(chip, e.clientX, e.clientY);
});

/** @param {string} name @param {MouseEvent | null} [ev] */
function tapChip(name, ev = null) {
  const s = S.sessions.find((x) => x.name === name);
  if (s?.offline) { toast(`${s.host} is offline: its chats wait there till it's back`); return; }
  if (padOpen && !wide.matches) $("#padhead").click();
  if (shiftToSide(s, ev)) toRightPane(name);
  else if (name !== S.attached) openSession(name);
}
// Shift-click on a wide screen puts a chat in the right pane.
/** @param {Session | undefined} s @param {MouseEvent | null} ev */
const shiftToSide = (s, ev) => wide.matches && Boolean(ev?.shiftKey) && Boolean(s?.chat);
/** @param {string} name */
function toRightPane(name) {
  if (name !== S.attached) openChat2(name);
  else if (S.pane.k === "chat2" && sidePane.name) swapChats();
}

// Close a tab that is not the open one: its chat goes to the host's trash.
/** @param {string} name */
function closeTab(name) {
  if (isDraft(name)) { dropDraft(name); evictChat(name); return; }
  markPendingDelete(name);
  evictChat(name);
  api("DELETE", `/api/sessions/${encodeURIComponent(name)}`)
    .then(() => { clearPendingDelete(name); return loadTabTrash(); })
    .catch((e) => { clearPendingDelete(name); toast(errText(e)); return poll(); });
}

/** @param {HTMLElement} chip @param {number} x @param {number} y */
function tabMenu(chip, x, y) {
  const s = S.sessions.find((v) => v.name === chip.dataset.name);
  if (!s) return;
  const agentChat = s.chat && !s.draft && AGENT_TYPES.includes(s.type);
  popMenu(x, y, (item) => [
    wide.matches && s.chat ? item("Open in right pane", () => openChat2(s.name)) : null,
    item("Rename", () => renameTab(chip)),
    agentChat ? item("Restart", async () => {
      try { await api("POST", `/api/sessions/${encodeURIComponent(s.name)}/restart`); toast("Restarting…"); }
      catch (e) { toast(errText(e)); }
    }) : null,
    agentChat && s.type !== "agy" ? item("Move host", () => {
      if (s.name !== S.attached) openSession(s.name);
      $("#movesess").click();
    }) : null,
    coarse() ? item("Arrange", () => arrangeTabs(true)) : null,
    item("Close", () => (s.name === S.attached ? killCurrent() : closeTab(s.name)))]);
}

/** @param {ButtonItem} b @param {number} x @param {number} y */
function scriptMenu(b, x, y) {
  popMenu(x, y, (item) => [
    item("Run", () => {
      const key = $(`#pad .cell[data-id="${CSS.escape(b.id)}"] .key`);
      if (key) void press(b, key);
    }),
    item("Edit", () => openEdit(b)),
    item("Delete", async (btn) => {
      if (btn && !confirmTwice(btn)) return false;
      await api("DELETE", `/api/buttons/${encodeURIComponent(b.id)}`).catch((e) => toast(errText(e)));
      await loadButtons();
      return true;
    })]);
}

/** @param {Session} s @param {string} title */
function saveTabTitle(s, title) {
  if (isDraft(s.name)) {
    patchSession(s.name, { title: title || "New chat", customTitle: Boolean(title) });
    return;
  }
  patchSession(s.name, { title });
  api("POST", `/api/sessions/${encodeURIComponent(s.name)}/rename`, { title })
    .then(() => clearSessionPatch(s.name))
    .catch((e) => { clearSessionPatch(s.name); toast(errText(e)); return poll(); });
}

// Rename a tab in place: opens #padcol if shut and replaces the button with a <div class="chip on"> holding an input.
/** @param {HTMLElement} chip */
function renameTab(chip) {
  if (S.renaming) return;
  const s = S.sessions.find((x) => x.name === chip.dataset.name);
  if (!s) return;
  if ($("#padcol").classList.contains("shut")) $("#padhead").click();
  S.renaming = true;
  const input = h("input", { class: "tabname", value: s.title || s.label, "aria-label": "Tab name", maxlength: "80" });
  const wrap = h("div", { class: "chip on", style: `--tint: ${tint(s.name)}` },
    h("span", { class: "cicon tinted" }, sessionGlyph(s)),
    h("span", { class: "ctext" }, input));
  chip.replaceWith(wrap);
  editInPlace(input, (save) => {
    const nextTitle = input.value.trim();
    S.renaming = false;
    $("#chips").dataset.key = "";
    if (save && nextTitle !== (s.title || s.label)) saveTabTitle(s, nextTitle);
    else renderChips();
  });
}

// "+" chip: pass host explicitly into startOn / startAgent / newShell to avoid race across async awaits.
// Another host's agents are remembered, so its picker opens at once and is refreshed behind it.
/** @typedef {{ agents: string[]; computer?: boolean; at?: number }} HostAgents */
let newSessionRequest = 0;
const HOST_SETTINGS_KEY = "deck-host-settings";
/** @type {Map<string, HostAgents>} */
const hostSettingsCache = new Map();
/** @param {string} host */
function getCachedHostSettings(host) {
  const known = hostSettingsCache.get(host);
  if (known) return known;
  const stored = readJson(HOST_SETTINGS_KEY, /** @type {Record<string, HostAgents | undefined>} */ ({}))[host];
  if (!Array.isArray(stored?.agents)) return null;
  hostSettingsCache.set(host, stored);
  return stored;
}
/** @param {string} host @param {Partial<HostAgents>} data */
function saveCachedHostSettings(host, data) {
  if (!Array.isArray(data.agents)) return;
  const slim = { agents: [...data.agents], computer: Boolean(data.computer), at: Date.now() };
  hostSettingsCache.set(host, slim);
  writeJson(HOST_SETTINGS_KEY, { ...readJson(HOST_SETTINGS_KEY, {}), [host]: slim });
}
/** @param {string} host @returns {Promise<HostAgents>} */
async function fetchHostAgents(host) {
  /** @type {HostAgents} */
  const fresh = await api("GET", `${hostBase(host)}/api/settings`);
  saveCachedHostSettings(host, fresh);
  return fresh;
}
/** @param {HostInfo[]} hosts */
function warmHostSettings(hosts) {
  for (const x of hosts) {
    if (x.current || x.name === HOME_HOST) continue;
    fetchHostAgents(x.name).catch(() => undefined); // only a head start; the picker asks again
  }
}
/** @param {string} path @param {Record<string, unknown>} body @param {string} [host] */
async function startOn(path, body, host = "") {
  const here = !host || host === HOME_HOST;
  /** @type {{ session: string; row?: Session | null }} */
  const res = await api("POST", `${here ? "" : hostBase(host)}${path}`, body);
  return { session: here ? res.session : `${host}/${res.session}`, row: res.row || null };
}
/** @typedef {{ type: string; computer?: boolean; host?: string; worktree?: boolean; pane?: string }} NewAgent */
/** @param {NewAgent} opts */
function startAgent({ type, computer = false, host = "", worktree = false, pane = "" }) {
  const draft = createDraft({ host, type, computer, worktree });
  // Default agent "Last used" (user 2026-12-11: "each new session Previous agent used Not the set default")
  if (S.prefs.agentlast && type !== S.prefs.agent) void saveSetting({ agent: type });
  if (pane === "chat2") openChat2(draft.name); else openSession(draft.name);
  if (wide.matches) $(pane === "chat2" ? "#chat2msg" : "#msg").focus();
  return draft.name;
}
// A + button: tap for a new session, hold (or right-click) to always get the picker.
/** @param {string} host @param {() => boolean} [arranging] */
function newPress(host, arranging = () => false) {
  /** @type {ReturnType<typeof setTimeout> | undefined} */
  let timer;
  let held = false;
  /** @type {HTMLElement | null} */
  let target = null;
  const cancel = () => { clearTimeout(timer); if (target) { target.onpointermove = null; target = null; } };
  return {
    onpointerdown: (/** @type {PointerEvent} */ e) => {
      held = false; cancel();
      if (e.button > 0 || arranging() || !(e.currentTarget instanceof HTMLElement)) return;
      target = e.currentTarget;
      const x = e.clientX, y = e.clientY;
      timer = setTimeout(() => { held = true; cancel(); navigator.vibrate?.(25); void openNew(host, true); }, 450);
      target.onpointermove = (m) => { if (Math.hypot(m.clientX - x, m.clientY - y) > 8) cancel(); };
    },
    onpointerup: cancel, onpointercancel: cancel, onpointerleave: cancel,
    oncontextmenu: (/** @type {MouseEvent} */ e) => { e.preventDefault(); if (!held && !arranging()) void openNew(host, true); held = true; },
    onclick: () => { if (held) { held = false; return; } if (arranging()) arrangeTabs(false); else void openNew(host); },
  };
}
/** @param {string} host @param {boolean} inRight */
function pickerHeading(host, inRight) {
  const what = inRight ? "New chat" : "New session";
  return host ? `${what} on ${host}` : what;
}
// The picker's rows: Terminal, each agent set up on the host, and Computer (which asks for an agent when there are several).
/** @param {HTMLDialogElement} dlg @param {{ host: string; pane: string; heading: string; available: HostAgents | Prefs }} at */
function showChoices(dlg, { host, pane, heading, available }) {
  const inRight = pane === "chat2", agents = agentsOn(available);
  const head = /** @type {HTMLElement} */ (dlg.querySelector("h2"));
  /** @param {unknown} glyph @param {string} title @param {() => unknown} run @param {boolean} [keepOpen] */
  const row = (glyph, title, run, keepOpen = false) => hostRow({ glyph, title, onclick: () => { if (!keepOpen) dlg.close(); return run(); } });
  const worktree = () => $("#newwt").checked;
  /** @param {boolean} computer */
  const agentRows = (computer) => agents.map((a) => row(icon(a), AGENT_NAME[a], () => startAgent({ type: a, computer, host, worktree: worktree(), pane: computer ? "" : pane })));
  const pickComputer = () => {
    if (agents.length === 1) { dlg.close(); return startAgent({ type: agents[0], computer: true, host, worktree: worktree() }); }
    head.textContent = host ? `Computer on ${host}` : "Computer session";
    $("#newlist").replaceChildren(...agentRows(true), row("←", "Back", showMain, true));
    return null;
  };
  function showMain() {
    head.textContent = heading;
    $("#newlist").replaceChildren(
      ...(inRight ? [] : [row("$", "Terminal", () => newShell(host))]),
      ...agentRows(false),
      ...(!inRight && available.computer && agents.length ? [row(ICON.computer, "Computer", pickComputer, agents.length > 1)] : []),
      ...(agents.length ? [] : [h("p", {}, "No agents are set up on this host yet. Install Claude Code, Codex, OpenCode, Pi or Gemini (agy), then reopen.")]));
  }
  showMain();
}
/** @typedef {{ dlg: HTMLDialogElement; host: string; pane: string; heading: string; straight: boolean; request: number }} NewAsk */
/** @param {string} [host] @param {boolean} [pick] @param {{ pane?: string }} [opts] */
async function openNew(host = "", pick = false, { pane = "" } = {}) {
  const request = ++newSessionRequest;
  const remote = isRemote(host);
  const straight = !pick && S.prefs.agentpick === false; // "choose each time" off: the default agent at once
  if (straight && !remote) return startDefault({ host, pane, straight, request });
  const ask = prepPicker({ host, pane, straight, request });
  if (!remote) return renderChoices(ask, S.prefs);
  const cached = getCachedHostSettings(host);
  return cached ? showCached(ask, cached) : loadChoices(ask);
}
// The default agent starts at once when this computer has it; otherwise the picker opens.
/** @param {Omit<NewAsk, "dlg" | "heading">} o */
function startDefault(o) {
  return defaultReady(S.prefs) ? startAgent({ type: S.prefs.agent, host: o.host, pane: o.pane }) : renderChoices(prepPicker(o), S.prefs);
}
/** @param {string} host */
const isRemote = (host) => Boolean(host) && host !== HOME_HOST;
/** @param {Omit<NewAsk, "dlg" | "heading">} o @returns {NewAsk} */
function prepPicker(o) {
  const dlg = $("#newsess"), heading = pickerHeading(o.host, o.pane === "chat2");
  /** @type {HTMLElement} */ (dlg.querySelector("h2")).textContent = heading;
  $("#newwt").checked = false;
  return { ...o, dlg, heading };
}
/** @param {HostAgents | Prefs} available */
const defaultReady = (available) => agentsOn(available).includes(S.prefs.agent);
/** @param {NewAsk} ask @param {HostAgents | Prefs} available */
function renderChoices(ask, available) {
  const { dlg, host, pane, straight } = ask;
  if (straight && defaultReady(available)) { dlg.close(); return startAgent({ type: S.prefs.agent, host, pane }); }
  if (!dlg.open) dlg.showModal();
  showChoices(dlg, { ...ask, available });
  return undefined;
}
// A remote host's last known agents show at once; a changed fresh list redraws the picker.
/** @param {NewAsk} ask @param {HostAgents} cached */
function showCached(ask, cached) {
  const out = renderChoices(ask, cached);
  /** @param {HostAgents} x */
  const sig = (x) => `${agentsOn(x).join(",")}|${String(Boolean(x.computer))}`;
  fetchHostAgents(ask.host).then((fresh) => {
    if (ask.request === newSessionRequest && ask.dlg.open && sig(cached) !== sig(fresh)) renderChoices(ask, fresh);
  }).catch(() => undefined); // the cached list stays
  return out;
}
/** @param {NewAsk} ask */
async function loadChoices(ask) {
  const { dlg, straight, request } = ask;
  $("#newlist").replaceChildren(h("p", {}, "Loading agents…"));
  if (!straight) dlg.showModal();
  try {
    const available = await fetchHostAgents(ask.host);
    if (request !== newSessionRequest || (!straight && !dlg.open)) return undefined;
    return renderChoices(ask, available);
  } catch (e) {
    if (request !== newSessionRequest) return undefined;
    if (straight) toast(errText(e));
    else if (dlg.open) $("#newlist").replaceChildren(h("p", {}, errText(e)));
    return undefined;
  }
}
$("#newclose").onclick = () => $("#newsess").close();

// A draft chat becomes a real session on its first message (or when a command needs one).
/** @param {string} draftName @param {{ text?: string }} [opts] @returns {Promise<string | null>} */
async function materializeDraft(draftName, { text = "" } = {}) {
  const draft = getDraft(draftName);
  if (!draft) return fullName(draftName);
  if (draft.commitPromise) return draft.commitPromise;
  draft.committing = true;
  const promise = commitDraft(draft, text);
  draft.commitPromise = promise;
  return promise;
}
// The start request for a draft: only the options it set.
/** @param {Session} draft @param {string} text */
function draftBody(draft, text) {
  return {
    agent: draft.type,
    ...(text.trim() ? { text } : {}),
    ...(draft.computer ? { computer: true } : {}),
    ...(draft.worktree ? { worktree: true } : {}),
    ...(draft.model ? { model: draft.model } : {}),
    ...(draft.effort ? { effort: draft.effort } : {}),
    ...(draft.cwd ? { cwd: draft.cwd } : {}),
  };
}
// The first message shows as sending, and names the tab unless the user named it.
/** @param {Session} draft @param {ChatView | undefined} v @param {string} text */
function showFirstMessage(draft, v, text) {
  const cleanText = text.trim();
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
/** @param {Session} draft @param {string} text */
async function commitDraft(draft, text) {
  const v = chatCache.get(draft.name);
  const prevTitle = draft.title;
  const cleanText = text.trim();
  if (cleanText) showFirstMessage(draft, v, text);
  const body = draftBody(draft, text);
  try {
    const { session: rawSession, row } = await startOn("/api/agent", body, draft.host);
    if (S.prefs.agentlast && draft.type && draft.type !== S.prefs.agent) void saveSetting({ agent: draft.type });
    const realFull = fullName(rawSession);
    /** @type {Session} */
    const fallback = {
      name: realFull, host: draft.host, label: draft.label, title: draft.title, type: draft.type,
      computer: draft.computer, chat: true, deck: true, running: true,
      created: draft.created, activity: Math.floor(Date.now() / 1000),
      state: cleanText ? "working" : "your_turn", preview: "", snippet: "", status: [], options: [],
    };
    migrateDraftChat(draft.name, realFull, row || fallback);
    if (draft.customTitle) {
      api("POST", `/api/sessions/${encodeURIComponent(realFull)}/rename`, { title: draft.title })
        .catch(() => undefined); // the agent's own title stays
    }
    return realFull;
  } catch (e) {
    draft.committing = false;
    draft.commitPromise = null;
    if (v) unsend(v);
    patchSession(draft.name, { state: "your_turn", title: prevTitle });
    toast(errText(e));
    return null;
  }
}
/** @param {ChatView} v */
function unsend(v) {
  v.pendingStart = null;
  for (const q of v.box.querySelectorAll('.csending[data-local="1"]')) q.remove();
  setOptimisticWorking(v, false);
}

/** @param {string} [host] */
async function newShell(host = "") {
  try {
    const { session, row } = await startOn("/api/shell", { new: true }, host);
    if (row) upsertSession(row, host || HOME_HOST);
    openSession(session);
    await poll();
  } catch (e) { toast(errText(e)); }
}

// Close the open tab and move to its neighbour (or the newest running session).
function killCurrent() {
  if (!S.attached) return;
  const name = S.attached;
  const tabs = [...document.querySelectorAll("#chips .chip[data-name]")].map((c) => (c instanceof HTMLElement ? c.dataset.name : ""));
  const i = tabs.indexOf(name), next = tabs[i + 1] ?? tabs[i - 1];
  detach(); S.attached = null; saveState({ [sessionKey()]: "" });
  closeTab(name);
  if (next && S.sessions.some((s) => s.name === next && s.running)) openSession(next);
  else void attachNewest();
}

/** @typedef {{ id: string; host: string; type: string; label: string; title: string; folder: string; deleted: number }} TrashItem */
/** @type {TrashItem[]} */
let trashItems = [];
let trashHost = "", trashQuery = "";
/** @param {number} t */
const trashAgo = (t) => {
  const sec = Math.max(0, Date.now() / 1000 - t);
  if (sec < 3600) return `${Math.max(1, Math.floor(sec / 60))}m ago`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h ago`;
  return `${Math.floor(sec / 86400)}d ago`;
};
/** @param {TrashItem} it @param {string} q */
const trashMatches = (it, q) => (!trashHost || it.host === trashHost)
  && `${it.title} ${it.label} ${it.folder} ${it.type} ${AGENT_NAME[it.type] || ""} ${hostLabel(it.host)}`.toLowerCase().includes(q);
/** @param {string[]} hosts */
function renderTrashHosts(hosts) {
  const bar = $("#tabtrashhosts");
  bar.hidden = hosts.length < 2;
  if (hosts.length < 2) return;
  /** @param {string} value @param {string} label @param {string | null} led */
  const chip = (value, label, led) => h("button", {
    type: "button",
    class: `fchip${trashHost === value ? " on" : ""}`,
    onclick: () => { trashHost = value; renderTabTrash(); },
  }, ...(led ? [h("span", { class: "trashdot", style: `--hostled: ${led}` })] : []), label);
  bar.replaceChildren(
    chip("", `All (${trashItems.length})`, null),
    ...hosts.map((host) => chip(host, `${hostLabel(host)} (${trashItems.filter((x) => x.host === host).length})`, hostLed(host))));
}
/** @param {string} label @param {string} cls @param {() => Promise<unknown>} run @param {string} title */
const trashAct = (label, cls, run, title) => h("button", {
  type: "button", class: cls, title,
  onclick: async (/** @type {MouseEvent} */ e) => {
    if (e.currentTarget instanceof HTMLButtonElement) e.currentTarget.disabled = true;
    try { await run(); } catch (err) { toast(errText(err)); }
    await loadTabTrash();
  },
}, label);
/** @param {TrashItem} it */
async function restoreTrashed(it) {
  /** @type {{ session: string }} */
  const { session } = await api("POST", `${hostBase(it.host)}/api/session-trash/${it.id}/restore`);
  $("#tabtrashdlg").close();
  await poll();
  openSession(it.host === HOME_HOST ? session : `${it.host}/${session}`);
}
/** @param {TrashItem} it */
const trashRow = (it) => h("div", { class: "trashrow" },
  h("span", { class: "trashicon", title: AGENT_NAME[it.type] || it.type }, icon(it.type)),
  h("div", { class: "trashinfo" },
    h("div", { class: "trashname" }, it.title || it.label || AGENT_NAME[it.type] || it.type),
    h("div", { class: "trashmeta" },
      h("span", { class: "trashhost", style: `--hostled: ${hostLed(it.host)}` }, hostLabel(it.host)),
      it.folder ? ` · ${shortPath(it.folder)}` : "",
      ` · ${trashAgo(it.deleted)}`)),
  h("div", { class: "trashacts" },
    trashAct("Restore", "ghost small", () => restoreTrashed(it), "Restore and resume conversation"),
    trashAct("Delete", "ghost small danger", () => api("DELETE", `${hostBase(it.host)}/api/session-trash/${it.id}`), "Delete forever")));
function renderTabTrash() {
  const hosts = [...new Set(trashItems.map((it) => it.host))];
  if (trashHost && !hosts.includes(trashHost)) trashHost = "";
  const q = trashQuery.trim().toLowerCase();
  const filtered = trashItems.filter((it) => trashMatches(it, q));
  $("#tabtrashcount").textContent = String(trashItems.length);
  const emptyBtn = $("#tabtrashempty");
  emptyBtn.hidden = !trashItems.length;
  if (!emptyBtn.dataset.armed) emptyBtn.textContent = trashHost ? `Empty ${hostLabel(trashHost)}` : "Empty trash";
  renderTrashHosts(hosts);
  if (!filtered.length) {
    $("#tabtrashlist").replaceChildren(h("p", { class: "hint trashempty" }, trashItems.length ? "No matching trashed chats." : "Trash is empty."));
    return;
  }
  $("#tabtrashlist").replaceChildren(...filtered.map(trashRow));
}
$("#tabtrashbtn").addEventListener("click", () => {
  renderTabTrash();
  $("#tabtrashdlg").showModal();
  $("#tabtrashq").focus();
  void loadTabTrash();
});
$("#tabtrashq").addEventListener("input", () => {
  trashQuery = $("#tabtrashq").value;
  renderTabTrash();
});
$("#tabtrashempty").addEventListener("click", () => void emptyTrash());
async function emptyTrash() {
  const btn = $("#tabtrashempty");
  const targets = trashHost ? [trashHost] : [...new Set(trashItems.map((it) => it.host))];
  if (!targets.length) return;
  if (!confirmTwice(btn, trashHost ? `Empty ${hostLabel(trashHost)}?` : `Empty all (${trashItems.length})?`)) return;
  btn.disabled = true;
  try {
    await Promise.all(targets.map((host) => limit(() => api("DELETE", `${hostBase(host)}/api/session-trash`))));
    await loadTabTrash();
  } catch (err) { toast(errText(err)); }
  finally { btn.disabled = false; }
}
/** @param {string} host @returns {Promise<TrashItem[] | null>} */
async function trashOf(host) {
  try {
    /** @type {TrashItem[]} */
    const l = await api("GET", `${hostBase(host)}/api/session-trash`);
    return l.map((it) => ({ ...it, host }));
  } catch {
    return null; // that host is away; its chats are not listed
  }
}
// One trash for the whole Deck: every host's, each row marked with its host. No list when this host does not answer.
async function loadTabTrash() {
  const hosts = [HOME_HOST, ...hostList.filter((x) => !x.current && x.name !== HOME_HOST).map((x) => x.name)];
  const lists = await Promise.all(hosts.map((host) => limit(() => trashOf(host))));
  if (lists[0] === null) return;
  trashItems = lists.flatMap((l) => l ?? []).sort((a, b) => b.deleted - a.deleted);
  $("#tabtrash").hidden = !trashItems.length;
  const btn = $("#tabtrashbtn");
  btn.title = `Closed chats trash (${trashItems.length})`;
  btn.replaceChildren(
    trashIcon(),
    h("span", { class: "ttlabel" }, "Trash"),
    h("span", { class: "ttcount" }, String(trashItems.length)),
  );
  if ($("#tabtrashdlg").open) renderTabTrash();
}

/** @param {string[]} v */
const setTabOrder = (v) => { tabOrder = v; };

export { loadTabTrash, materializeDraft, openNew, renderChips, scriptMenu, setTabOrder, tabDrag, warmHostSettings };
