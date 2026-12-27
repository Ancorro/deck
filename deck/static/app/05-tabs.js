// @ts-check
import {
  $, AGENT_NAME, AGENT_TYPES, agentsOn, api, clearPendingDelete, clearSessionPatch, closestEl, confirmTwice, createDraft,
  dropDraft, errText, fullName, getDraft, h, HOME_HOST, hostBase, hostOf, hostRow, ICON, icon, isDraft, markPendingDelete,
  limit, onEvent, patchSession, poll, popMenu, readJson, S, startPointerDrag, tint, toast, archiveIcon, tryCapture,
  upsertSession, wide, writeJson,
} from "./01-core.js";
import { saveState, sessionKey } from "./02-prefs.js";
import { loadButtons, openEdit, padOpen, press } from "./04-pad.js";
import { attachNewest, detach, openSession } from "./06-terminal.js";
import {
  chatCache, evictChat, migrateDraftChat, openChat2,
  setOptimisticWorking, showOptimisticSending, sidePane, swapChats, syncChat2Picker,
} from "./07-chat.js";
import { shortPath } from "./10-shelf.js";
import { loadPlugins } from "./13-plugins.js";
import { hostLabel, hostList, loadHosts, recordModelUse, tempLeft } from "./13-settings.js";
import { openTempHosts, syncHostsBadge, tempJob, tempMenuItems } from "./18-temphosts.js";
import { initNewWorkspace, isRepoMode, prepareWorkspaceForHost, selectedWorkspace } from "./19-workspace.js";

/** @typedef {NonNullable<Window["deckScreen"]> & { refresh?: () => Promise<void> }} DeckScreen */
/** @type {Map<string, boolean>} */
const hostOnline = new Map();

function syncHostOnline() {
  let cameOnline = false;
  for (const x of S.hostsSeen) {
    const on = x.online === true;
    if (on && hostOnline.get(x.name) !== true) cameOnline = true;
    hostOnline.set(x.name, on);
  }
  if (!cameOnline) return;
  warmHostSettings(hostList);
  void loadPlugins();
  void (/** @type {DeckScreen | undefined} */ (window.deckScreen))?.refresh?.();
}
onEvent("sessions", syncHostOnline);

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

function orderedTabs() {
  const ranks = tabOrder.map(fullName);
  /** @param {Session} s */
  const rank = (s) => { const i = ranks.indexOf(s.name); return i < 0 ? Infinity : i; };
  return S.sessions.filter((s) => s.running || s.name === S.attached)
    .sort((a, b) => a.created - b.created).sort((a, b) => rank(a) - rank(b) || 0);
}

const FOLDER_OPEN_KEY = "deck-folders-open";
/** Each browser keeps its own open folders: the shared list is rewritten by other devices and agents.
 * @type {Record<string, boolean>} */
const foldersOpen = readJson(FOLDER_OPEN_KEY, {});
/** @param {string} id @param {boolean} open */
function setFolderOpen(id, open) {
  foldersOpen[id] = open;
  for (const old of Object.keys(foldersOpen).slice(0, -300)) delete foldersOpen[old];
  writeJson(FOLDER_OPEN_KEY, foldersOpen);
}
/** @param {TabFolder} f */
function folderOpen(f) {
  if (!(f.id in foldersOpen)) setFolderOpen(f.id, f.open);
  return foldersOpen[f.id];
}

/** @param {Session[]} order */
function chipStyler(order) {
  const folders = (S.prefs.tabfolders || []).map((f) => ({ ...f, open: folderOpen(f), tabs: order.filter((s) => f.tabs.includes(s.name)).map((s) => s.name) }))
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

/** @param {Session[]} order @param {TabFolder[]} folders */
function chipsKey(order, folders) {
  return order.map((s) => `${s.name}\t${s.label}\t${s.title || ""}\t${tint(s.name)}`).join("\n") +
    `\n${JSON.stringify(folders.map((f) => [f.id, f.title, f.open, f.tabs]))}\n${JSON.stringify(S.prefs.hostshut || [])}` +
    `\n${S.hostsSeen.map((x) => `${x.name}:${String(x.online)}`).join(",")}|${hostList.map((x) => `${x.name}:${x.aka || ""}:${x.led || ""}:${tempLeft(x.name)}:${tempJob(x.name)?.state || ""}`).join(",")}|${String(S.prefs.hosting)}`;
}

/** @param {string} host @param {boolean} shut @param {number} count */
function hostFold(host, shut, count) {
  const x = hostList.find((y) => y.name === host);
  const job = x?.temp ? tempJob(host) : null;
  const tempText = job ? `${job.state}…` : `temporary · ${tempLeft(host)}`;
  return h("button", { type: "button", class: "chfold", title: `${shut ? "Show" : "Hide"} ${hostLabel(host)}'s sessions`,
    "aria-expanded": String(!shut), onclick: () => toggleHost(host) },
    h("span", { class: "chled" }), h("span", { class: "chname" }, x?.aka || host),
    x?.temp ? h("span", { class: "chtemp", title: "Temporary machine: it stops at its end time, or earlier" }, tempText) : null,
    shut ? h("em", {}, String(count)) : null,
    h("span", { class: "fchev" }, "›"));
}
/** @param {string} host @param {ChipUnit[]} mine */
function hostHeader(host, mine) {
  const off = S.hostsSeen.find((x) => x.name === host)?.online === false;
  const shut = (S.prefs.hostshut || []).includes(host);
  const count = mine.reduce((k, u) => k + u.els.filter((e) => e.dataset.name).length, 0);
  const canStart = !off && !(host === HOME_HOST && S.prefs.hosting === false);
  return h("div", { class: `chiphost${tempLeft(host) && " temp"}${host === HOME_HOST ? " here" : ""}${shut ? " shut" : ""}`, "data-host": host, style: `--hostled: ${hostLed(host)}` },
    hostFold(host, shut, count),
    off ? h("em", {}, "offline") : null,
    canStart ? h("button", { class: "chnew", title: `New session on ${hostLabel(host)}`,
      "aria-label": `New session on ${hostLabel(host)}`, ...newPress(host) }, "+") : null);
}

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
/** @param {Session[]} order @param {ReturnType<typeof chipStyler>} styler @returns {ChipUnit[]} */
function chipUnits(order, { folderOf, cls, fcls }) {
  /** @param {Session} s */
  const chip = (s) => h("button", {
    class: cls(s), title: chipTitle(s), "data-name": s.name, onclick: (/** @type {MouseEvent} */ e) => tapChip(s.name, e),
    style: `--tint: ${tint(s.name)}`,
  }, h("span", { class: `cicon tinted${s.type ? ` t-${s.type}` : ""}`, title: s.label }, sessionGlyph(s)), h("span", { class: "cidle" }),
    h("span", { class: "ctext" }, h("span", { class: "csub" }, h("span", {}, s.title || s.label))));
  /** @param {TabFolder} f */
  const header = (f) => h("button", { class: fcls(f), "data-folder": f.id, title: `${f.title} (${f.tabs.length})`,
    onclick: () => { setFolderOpen(f.id, !f.open); renderChips(); } },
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
let hostsAsked = "";
/** A temporary host joins and drops off while the page is open. */
function followHosts() {
  const seen = S.hostsSeen.map((x) => x.name), known = hostList.map((x) => x.name), now = seen.join();
  if (!known.length || !now || now === hostsAsked) return;
  if (seen.length === known.length && seen.every((n) => known.includes(n))) return;
  hostsAsked = now;
  void loadHosts();
}
function renderChips() {
  syncHostsBadge();
  syncHostOnline();
  followHosts();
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

/** @param {TabFolder[]} fs */
function prunedFolders(fs) {
  const live = new Set(S.sessions.map((s) => s.name));
  const online = new Set(S.hostsSeen.filter((x) => x.online === true).map((x) => x.name));
  /** @param {string} n */
  const keep = (n) => live.has(n) || !online.has(hostOf(n));
  return fs.map((f) => ({ ...f, tabs: f.tabs.filter(keep) })).filter((f) => f.tabs.length);
}
/** @param {TabFolder[]} fs @param {Partial<Prefs>} [extra] */
function saveFolders(fs, extra = {}) {
  saveState({ ...extra, tabfolders: prunedFolders(fs) });
  $("#chips").dataset.key = "";
  renderChips();
}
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
/** A folder's rows, header first. @param {string} id @returns {HTMLElement[]} */
const folderRows = (id) => [...$("#chips").querySelectorAll(`.chip[data-folder="${CSS.escape(id)}"]`)]
  .map((c) => /** @type {HTMLElement} */ (c));
/** Moves a whole folder past the session or folder under the pointer. @param {HTMLElement} head @param {HTMLElement} over @param {PointerEvent} e */
function moveFolder(head, over, e) {
  const id = head.dataset.folder || "";
  if (over.dataset.folder === id) return;
  const rows = over.dataset.folder ? folderRows(over.dataset.folder) : [over];
  const shown = rows.filter((r) => !r.hidden);
  const top = shown[0].getBoundingClientRect().top, bottom = shown[shown.length - 1].getBoundingClientRect().bottom;
  const mine = folderRows(id);
  if (e.clientY < (top + bottom) / 2) rows[0].before(...mine); else rows[rows.length - 1].after(...mine);
}
/** @param {TabDrag & { pid: number }} st @param {PointerEvent} e */
function aimInColumn(st, e) {
  const box = $("#chips"), r = st.target.getBoundingClientRect();
  const over = closestEl(document.elementFromPoint(r.left + r.width / 2, e.clientY), "#chips .chip[data-name], #chips .tabfolder");
  box.querySelector(".dropinto")?.classList.remove("dropinto");
  st.into = null;
  if (!over || over === st.target) return;
  if (!st.target.dataset.name) { moveFolder(st.target, over, e); tryCapture(st.target, st.pid); return; }
  const o = over.getBoundingClientRect();
  if (e.clientY > o.top + o.height * .3 && e.clientY < o.bottom - o.height * .3) { st.into = over; over.classList.add("dropinto"); return; }
  box.insertBefore(st.target, e.clientY < o.top + o.height / 2 ? over : over.nextSibling);
  tryCapture(st.target, st.pid);
}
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
/** @param {HTMLElement} c */
function folderAbove(c) {
  let prev = c.previousElementSibling;
  while (prev instanceof HTMLElement && prev.hidden) prev = prev.previousElementSibling;
  if (!(prev instanceof HTMLElement)) return undefined;
  if (prev.classList.contains("tabfolder") && !prev.classList.contains("open")) return undefined;
  return prev.dataset.folder;
}
function saveTabOrder() {
  const box = $("#chips");
  const vis = [...box.querySelectorAll(".chip[data-name]")].map((c) => (c instanceof HTMLElement ? c.dataset.name || "" : ""));
  const hiddenKept = tabOrder.filter((n) => !vis.includes(n)
    && (S.sessions.some((s) => s.name === n) || S.hostsSeen.some((x) => x.name === hostOf(n) && x.online !== true)));
  tabOrder = [...vis, ...hiddenKept];
}
/** @param {HTMLElement} row @param {HTMLElement | null} into */
function saveDrop(row, into) {
  const fs = row.dataset.name ? foldersAfterDrop(row, into) : S.prefs.tabfolders || [];
  saveTabOrder();
  saveFolders(fs, { tabs: tabOrder });
}
/** @param {string} name @param {"left" | "right"} side */
function dropOnPane(name, side) {
  if (side === "right") openChat2(name);
  else if (name === sidePane.name) swapChats();
  else if (name !== S.attached) openSession(name);
}
startPointerDrag($("#chips"), {
  holdMs: 400, dist: 6, waitMove: true,
  onDown(e) {
    const c = closestEl(e.target, ".chip[data-name], .tabfolder");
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
    if (st.moved) saveDrop(st.target, st.into);
    renderChips();
    if (!name || !st.held || st.moved) return;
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
$("#chips").addEventListener("contextmenu", (e) => {
  if (closestEl(e.target, ".chnew")) return;
  const head = closestEl(e.target, ".chiphost[data-host]");
  if (!head?.dataset.host) return;
  e.preventDefault();
  hostMenu(head.dataset.host, e.clientX, e.clientY);
});

/** @param {string} name @param {MouseEvent | null} [ev] */
function tapChip(name, ev = null) {
  const s = S.sessions.find((x) => x.name === name);
  if (s?.offline) { toast(`${s.host} is offline: its chats wait there till it's back`); return; }
  if (padOpen && !wide.matches) $("#padhead").click();
  if (shiftToSide(s, ev)) toRightPane(name);
  else if (name !== S.attached) openSession(name);
}
/** @param {Session | undefined} s @param {MouseEvent | null} ev */
const shiftToSide = (s, ev) => wide.matches && Boolean(ev?.shiftKey) && Boolean(s?.chat);
/** @param {string} name */
function toRightPane(name) {
  if (name !== S.attached) openChat2(name);
  else if (S.pane.k === "chat2" && sidePane.name) swapChats();
}

/** @param {string} name */
function closeTab(name) {
  if (isDraft(name)) { dropDraft(name); evictChat(name); return; }
  markPendingDelete(name);
  evictChat(name);
  api("DELETE", `/api/sessions/${encodeURIComponent(name)}`)
    .then(() => { clearPendingDelete(name); return loadTabTrash(); })
    .catch((e) => { clearPendingDelete(name); toast(errText(e)); return poll(); });
}

/** @param {string} host @param {number} x @param {number} y @param {{ hideToggle?: boolean }} [opts] */
function hostMenu(host, x, y, opts) {
  const info = hostList.find((v) => v.name === host);
  const off = S.hostsSeen.find((v) => v.name === host)?.online === false;
  const canStart = !off && !(host === HOME_HOST && S.prefs.hosting === false);
  const shut = (S.prefs.hostshut || []).includes(host);
  const foldLabel = shut ? "Show sessions" : "Hide sessions";
  const showFold = !opts?.hideToggle;
  popMenu(x, y, (item) => [
    canStart ? item("New session", () => void openNew(host, true)) : null,
    showFold ? item(foldLabel, () => toggleHost(host)) : null,
    ...(info?.temp ? tempMenuItems(item, host) : []),
    item("Manage hosts…", () => openTempHosts())]);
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

/** @param {HTMLElement} chip */
function renameTab(chip) {
  if (S.renaming) return;
  const s = S.sessions.find((x) => x.name === chip.dataset.name);
  if (!s) return;
  if ($("#padcol").classList.contains("shut")) $("#padhead").click();
  S.renaming = true;
  const input = h("input", { class: "tabname", value: s.title || s.label, "aria-label": "Tab name", maxlength: "80" });
  const wrap = h("div", { class: "chip on", style: `--tint: ${tint(s.name)}` },
    h("span", { class: `cicon tinted${s.type ? ` t-${s.type}` : ""}` }, sessionGlyph(s)),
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

/** @typedef {{ agents: string[]; computer?: boolean; brain?: boolean; temphosts?: boolean; at?: number }} HostAgents */
let newSessionRequest = 0;
let newDialogInited = 0;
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
  const slim = { agents: [...data.agents], computer: Boolean(data.computer), brain: Boolean(data.brain), temphosts: Boolean(data.temphosts), at: Date.now() };
  hostSettingsCache.set(host, slim);
  writeJson(HOST_SETTINGS_KEY, { ...readJson(HOST_SETTINGS_KEY, {}), [host]: slim });
  if (slim.temphosts) syncHostsBadge();
}
/** @param {string} host */
const hostHasBrain = (host) => Boolean(!host || host === HOME_HOST ? S.prefs.brain : getCachedHostSettings(host)?.brain);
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
    fetchHostAgents(x.name).catch(() => undefined);
  }
}
/** @param {string} path @param {Record<string, unknown>} body @param {string} [host] */
async function startOn(path, body, host = "") {
  const here = !host || host === HOME_HOST;
  /** @type {{ session: string; row?: Session | null }} */
  const res = await api("POST", `${here ? "" : hostBase(host)}${path}`, body);
  return { session: here ? res.session : `${host}/${res.session}`, row: res.row || null };
}
/** @typedef {{ type: string; computer?: boolean; host?: string; worktree?: boolean; cwd?: string; pane?: string; workspace?: WorkspaceSpec | null }} NewAgent */
/** Only what was chosen, so a draft keeps its own defaults. @param {string} cwd @param {WorkspaceSpec | null} workspace */
const draftPlace = (cwd, workspace) => ({ ...(cwd ? { cwd } : {}), ...(workspace ? { workspace } : {}) });
/** @param {NewAgent} opts */
function startAgent({ type, computer = false, host = "", worktree = false, cwd = "", pane = "", workspace = null }) {
  const draft = createDraft({ host, type, computer, worktree, ...draftPlace(cwd, workspace) });
  if (pane === "chat2") openChat2(draft.name); else openSession(draft.name);
  if (wide.matches) $(pane === "chat2" ? "#chat2msg" : "#msg").focus();
  return draft.name;
}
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
/** @param {HTMLDialogElement} dlg @param {{ host: string; pane: string; heading: string; available: HostAgents | Prefs }} at */
function showChoices(dlg, { host, pane, heading, available }) {
  const inRight = pane === "chat2", agents = agentsOn(available);
  const head = /** @type {HTMLElement} */ (dlg.querySelector("h2"));
  /** @param {unknown} glyph @param {string} title @param {() => unknown} run @param {boolean} [keepOpen] */
  const row = (glyph, title, run, keepOpen = false) => hostRow({ glyph, title, onclick: () => { if (!keepOpen) dlg.close(); return run(); } });
  const workspace = () => selectedWorkspace();
  const worktree = () => (isRepoMode() && !workspace() ? false : $("#newwt").checked);
  const cwd = () => (isRepoMode() ? "" : (/** @type {HTMLInputElement | null} */ ($("#newcwd"))?.value.trim() || ""));
  /** @param {boolean} computer */
  const agentRows = (computer) => agents.map((a) => row(icon(a), AGENT_NAME[a], () => startAgent({
    type: a, computer, host, worktree: worktree(), cwd: cwd(), workspace: workspace(), pane: computer ? "" : pane,
  })));
  const pickComputer = () => {
    if (agents.length === 1) {
      dlg.close();
      return startAgent({ type: agents[0], computer: true, host, worktree: worktree(), cwd: cwd(), workspace: workspace() });
    }
    head.textContent = host ? `Computer on ${host}` : "Computer session";
    $("#newlist").replaceChildren(...agentRows(true), row("←", "Back", showMain, true));
    return null;
  };
  function showMain() {
    head.textContent = heading;
    $("#newlist").replaceChildren(
      ...(inRight ? [] : [row("$", "Terminal", () => newShell(host, cwd(), workspace()))]),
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
  const straight = !pick;
  if (straight && !remote) return startDefault({ host, pane, straight, request });
  const ask = prepPicker({ host, pane, straight, request });
  if (!remote) return renderChoices(ask, S.prefs);
  const cached = getCachedHostSettings(host);
  return cached ? showCached(ask, cached) : loadChoices(ask);
}
/** @param {Omit<NewAsk, "dlg" | "heading">} o */
function startDefault(o) {
  return defaultReady(S.prefs) ? startAgent({ type: S.prefs.agent, host: o.host, pane: o.pane }) : renderChoices(prepPicker(o), S.prefs);
}
/** @param {string} host */
const isRemote = (host) => Boolean(host) && host !== HOME_HOST;
/** @param {string} p */
function toggleNewFolder(p) {
  const inp = /** @type {HTMLInputElement | null} */ ($("#newcwd"));
  const chips = /** @type {HTMLElement | null} */ ($("#newfolderchips"));
  if (!inp || !chips) return;
  inp.value = inp.value.trim() === p ? "" : p;
  for (const c of chips.children) {
    if (c instanceof HTMLElement) c.classList.toggle("on", c.dataset.path === inp.value.trim());
  }
}
/** @param {string} p */
const folderLeaf = (p) => p.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p;
/** @param {string} host @param {number} request */
function loadNewFolders(host, request) {
  const inp = /** @type {HTMLInputElement | null} */ ($("#newcwd"));
  const chips = /** @type {HTMLElement | null} */ ($("#newfolderchips"));
  if (!inp || !chips) return;
  inp.value = "";
  inp.placeholder = S.prefs.folder || "~/work";
  chips.replaceChildren();
  void api("GET", `${hostBase(host)}/api/folders`).then((raw) => {
    if (request !== newSessionRequest) return;
    const f = /** @type {{ default?: string; recent?: string[]; projects?: string[] }} */ (raw);
    if (f.default) inp.placeholder = f.default;
    const list = [...new Set([f.default, ...(f.recent || []), ...(f.projects || [])].flatMap((x) => (x ? [x] : [])))].slice(0, 8);
    chips.replaceChildren(...list.map((p) => {
      const chip = h("button", { type: "button", class: "fchip", title: p, onclick: () => toggleNewFolder(p) }, folderLeaf(p));
      chip.dataset.path = p;
      return chip;
    }));
  }).catch(() => undefined);
}
/** @param {Omit<NewAsk, "dlg" | "heading">} o @returns {NewAsk} */
function prepPicker(o) {
  const dlg = $("#newsess"), heading = pickerHeading(o.host, o.pane === "chat2");
  /** @type {HTMLElement} */ (dlg.querySelector("h2")).textContent = heading;
  $("#newwt").checked = false;
  return { ...o, dlg, heading };
}
/** @param {HostAgents | Prefs} available */
const defaultReady = (available) => agentsOn(available).includes(S.prefs.agent);
/** @param {NewAsk} ask */
function initNewDialog(ask) {
  if (newDialogInited === ask.request) return;
  newDialogInited = ask.request;
  loadNewFolders(ask.host, ask.request);
  initNewWorkspace(ask.host, ask.request);
}
/** @param {NewAsk} ask @param {HostAgents | Prefs} available */
function renderChoices(ask, available) {
  const { dlg, host, pane, straight } = ask;
  if (straight && defaultReady(available)) { dlg.close(); return startAgent({ type: S.prefs.agent, host, pane }); }
  if (!dlg.open) dlg.showModal();
  initNewDialog(ask);
  showChoices(dlg, { ...ask, available });
  return undefined;
}
/** @param {NewAsk} ask @param {HostAgents} cached */
function showCached(ask, cached) {
  const out = renderChoices(ask, cached);
  /** @param {HostAgents} x */
  const sig = (x) => `${agentsOn(x).join(",")}|${String(Boolean(x.computer))}`;
  fetchHostAgents(ask.host).then((fresh) => {
    if (ask.request === newSessionRequest && ask.dlg.open && sig(cached) !== sig(fresh)) renderChoices(ask, fresh);
  }).catch(() => undefined);
  return out;
}
/** @param {NewAsk} ask */
async function loadChoices(ask) {
  const { dlg, straight, request } = ask;
  $("#newlist").replaceChildren(h("p", {}, "Loading agents…"));
  if (!straight) { dlg.showModal(); initNewDialog(ask); }
  try {
    /** @type {Promise<never>} */
    const timeout = new Promise((_, rej) => setTimeout(() => rej(new Error(`${ask.host} is not answering`)), 8000));
    const available = await Promise.race([fetchHostAgents(ask.host), timeout]);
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
/** @param {Session} draft @param {string} text */
function draftBody(draft, text) {
  return {
    agent: draft.type,
    ...(text.trim() ? { text } : {}),
    ...(draft.computer ? { computer: true } : {}),
    ...(draft.worktree ? { worktree: true } : {}),
    ...(draft.brain ? { brain: true } : {}),
    ...(draft.model ? { model: draft.model } : {}),
    ...(draft.effort ? { effort: draft.effort } : {}),
    ...(draft.cwd ? { cwd: draft.cwd } : {}),
  };
}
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
/** @param {Session} draft */
function recordDraftModel(draft) {
  const usedModel = draft.model || S.prefs.model?.[draft.type] || "";
  const usedEffort = draft.effort || S.prefs.effort?.[draft.type] || "";
  if (draft.type) void recordModelUse(draft.type, usedModel, null, usedEffort);
}
/** @param {Session} draft @param {string} name @param {boolean} working @returns {Session} */
const startedRow = (draft, name, working) => ({
  name, host: draft.host, label: draft.label, title: draft.title, type: draft.type,
  computer: draft.computer, brain: draft.brain, chat: true, deck: true, running: true,
  created: draft.created, activity: Math.floor(Date.now() / 1000),
  state: working ? "working" : "your_turn", preview: "", snippet: "", status: [], options: [],
});
/** @param {Record<string, unknown>} body @param {string} host @param {WorkspaceSpec} ws @param {string} hint */
async function applyWorkspace(body, host, ws, hint) {
  const prep = await prepareWorkspaceForHost(host, ws, hint);
  delete body.worktree;
  if (prep.cwd) body.cwd = prep.cwd;
  if (prep.workspacePayload) body.workspace = prep.workspacePayload;
}
/** @param {Session} draft @param {string} text */
async function commitDraft(draft, text) {
  const v = chatCache.get(draft.name);
  const prevTitle = draft.title;
  const cleanText = text.trim();
  if (cleanText) showFirstMessage(draft, v, text);
  /** @type {Record<string, unknown>} */
  const body = draftBody(draft, text);
  try {
    if (draft.workspace) await applyWorkspace(body, draft.host, draft.workspace, draft.type);
    const { session: rawSession, row } = await startOn("/api/agent", body, draft.host);
    recordDraftModel(draft);
    const realFull = fullName(rawSession);
    migrateDraftChat(draft.name, realFull, row || startedRow(draft, realFull, Boolean(cleanText)));
    if (draft.customTitle) {
      api("POST", `/api/sessions/${encodeURIComponent(realFull)}/rename`, { title: draft.title })
        .catch(() => undefined);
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

/** @param {string} [host] @param {string} [cwd] @param {WorkspaceSpec | null} [workspace] */
async function newShell(host = "", cwd = "", workspace = null) {
  try {
    /** @type {Record<string, unknown>} */
    const body = { new: true, ...(cwd ? { cwd } : {}) };
    if (workspace) await applyWorkspace(body, host || HOME_HOST, workspace, "shell");
    const { session, row } = await startOn("/api/shell", body, host);
    if (row) upsertSession(row, host || HOME_HOST);
    openSession(session);
    await poll();
  } catch (e) { toast(errText(e)); }
}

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

/** @typedef {{ id: string; host: string; type: string; label: string; title: string; folder: string; deleted: number; from?: string }} TrashItem */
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
  && `${it.title} ${it.label} ${it.from || ""} ${it.folder} ${it.type} ${AGENT_NAME[it.type] || ""} ${hostLabel(it.host)}`.toLowerCase().includes(q);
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
      it.from ? ` · from ${it.from}` : "",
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
  renderTrashHosts(hosts);
  if (!filtered.length) {
    $("#tabtrashlist").replaceChildren(h("p", { class: "hint trashempty" }, trashItems.length ? "No matching archived chats." : "Archive is empty."));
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
/** @param {string} host @returns {Promise<TrashItem[] | null>} */
async function trashOf(host) {
  try {
    /** @type {TrashItem[]} */
    const l = await api("GET", `${hostBase(host)}/api/session-trash`);
    return l.map((it) => ({ ...it, host }));
  } catch {
    return null;
  }
}
async function loadTabTrash() {
  const hosts = [HOME_HOST, ...hostList.filter((x) => !x.current && x.name !== HOME_HOST).map((x) => x.name)];
  const lists = await Promise.all(hosts.map((host) => limit(() => trashOf(host))));
  if (lists[0] === null) return;
  trashItems = lists.flatMap((l) => l ?? []).sort((a, b) => b.deleted - a.deleted);
  $("#tabtrash").hidden = !trashItems.length;
  const btn = $("#tabtrashbtn");
  btn.title = `Archived chats (${trashItems.length})`;
  btn.replaceChildren(
    archiveIcon(),
    h("span", { class: "ttlabel" }, "Archive"),
    h("span", { class: "ttcount" }, String(trashItems.length)),
  );
  if ($("#tabtrashdlg").open) renderTabTrash();
}

/** @param {string[]} v */
const setTabOrder = (v) => { tabOrder = v; };

export { getCachedHostSettings, hostHasBrain, hostMenu, loadTabTrash, materializeDraft, openNew, renderChips, scriptMenu, setTabOrder, startAgent, tabDrag, warmHostSettings };
