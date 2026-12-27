// @ts-check
// Trial phone layout (Settings → Appearance → Trial phone layout): Discord-inspired mobile UI
// with left host/folder rail, rounded Messages sheet, swipeable active cards, bottom host bar,
// and compact chat header + composer. Phone only.
import { $, h, HOME_HOST, ICON, icon, isRecord, onEvent, S, since, tint, toast, wide } from "./01-core.js";
import { setPane, show } from "./02-prefs.js";
import { hostMenu, openNew } from "./05-tabs.js";
import { openSession } from "./06-terminal.js";
import { hostLabel, tempLeft } from "./13-settings.js";
import { countBadge, readyPages } from "./17-pages.js";

let hubOpen = true;
let hubKey = "";
/** @type {string} "" = all, "host:<name>", "folder:<id>" */
let railFilter = "";
let searchOpen = false;
let searchQuery = "";

const on = () => Boolean(S.prefs.mobileui) && !wide.matches;

/** @param {string} d @param {number} [size] */
function svgIcon(d, size = 18) {
  const ns = "http://www.w3.org/2000/svg";
  const s = document.createElementNS(ns, "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("width", String(size));
  s.setAttribute("height", String(size));
  s.setAttribute("fill", "none");
  s.setAttribute("stroke", "currentColor");
  s.setAttribute("stroke-width", "2");
  s.setAttribute("stroke-linecap", "round");
  s.setAttribute("stroke-linejoin", "round");
  s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(ns, "path");
  p.setAttribute("d", d);
  s.append(p);
  return s;
}

const I_CHAT = "M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z";
const I_SEARCH = "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.35-4.35";
const I_PLUS = "M12 5v14M5 12h14";
const I_BACK = "M19 12H5M12 19l-7-7 7-7";
const I_GEAR = "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z";
const I_MORE = "M12 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2zM19 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2zM5 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2z";

/** @param {Session} s */
function glyph(s) {
  if (s.type === "terminal") return "$";
  return s.computer ? ICON.computer : icon(s.type);
}

/** @param {Session} s */
const avatar = (s) => h("span", { class: `mobav t-${s.type || "x"}`, style: `--tint: ${tint(s.name)}` },
  h("span", { class: "mobglyph" }, glyph(s)), h("i", { class: `mobdot c-${s.state || "idle"}` }));

const STATE_TEXT = /** @type {Record<string, string>} */ ({ working: "Working…", needs_you: "Needs you" });

/** @param {string} name */
function initials(name) {
  const clean = name.replace(/[^a-zA-Z0-9]+/g, " ").trim();
  const parts = clean.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return clean.slice(0, 2).toUpperCase() || "?";
}

/** @param {Session} s */
function rowLine(s) {
  const line = STATE_TEXT[s.state || ""] || (s.preview || "").trim() || s.label;
  return !railFilter.startsWith("host:") && s.host !== HOME_HOST ? `${hostLabel(s.host)}: ${line}` : line;
}

/** @param {Session} s */
function row(s) {
  const when = s.activity || s.created;
  return h("button", {
    type: "button", class: `mobrow c-${s.state || "idle"}${s.name === S.attached ? " on" : ""}${s.offline ? " off" : ""}`,
    "data-name": s.name, onclick: () => pick(s),
  }, avatar(s),
  h("span", { class: "mobtext" },
    h("span", { class: "mobtop" }, h("b", {}, s.title || s.label), h("small", {}, when ? since(when) : "")),
    h("span", { class: "mobline" }, rowLine(s))));
}

/** @param {Session} s */
function pick(s) {
  if (s.offline) { toast(`${hostLabel(s.host)} is offline`); return; }
  hubOpen = false;
  history.pushState({ deckMob: true }, "");
  openSession(s.name);
  sync();
}

function sessionsShown() {
  let list = S.sessions.filter((s) => s.running || s.name === S.attached);
  if (railFilter.startsWith("host:")) {
    const host = railFilter.slice(5);
    list = list.filter((s) => s.host === host);
  } else if (railFilter.startsWith("folder:")) {
    const fid = railFilter.slice(7);
    const folder = (S.prefs.tabfolders || []).find((f) => f.id === fid);
    const set = new Set(folder?.tabs || []);
    list = list.filter((s) => set.has(s.name));
  }
  const q = searchQuery.trim().toLowerCase();
  if (q) {
    list = list.filter((s) =>
      `${s.title || ""} ${s.label || ""} ${s.preview || ""} ${hostLabel(s.host)}`.toLowerCase().includes(q));
  }
  return list.sort((a, b) => (b.activity || b.created) - (a.activity || a.created));
}

/** @param {string} hname @param {boolean} active */
function railHostPress(hname, active) {
  /** @type {ReturnType<typeof setTimeout> | undefined} */
  let timer;
  let held = false;
  let sx = 0;
  let sy = 0;
  /** @type {HTMLElement | null} */
  let target = null;
  const cancel = () => { clearTimeout(timer); if (target) { target.onpointermove = null; target = null; } };
  return {
    onpointerdown: (/** @type {PointerEvent} */ e) => {
      held = false; cancel();
      if (e.button > 0 || !(e.currentTarget instanceof HTMLElement)) return;
      target = e.currentTarget;
      sx = e.clientX; sy = e.clientY;
      timer = setTimeout(() => {
        held = true; cancel(); navigator.vibrate?.(25);
        hostMenu(hname, sx, sy, { hideToggle: true });
      }, 450);
      target.onpointermove = (m) => { if (Math.hypot(m.clientX - sx, m.clientY - sy) > 8) cancel(); };
    },
    onpointerup: cancel, onpointercancel: cancel, onpointerleave: cancel,
    oncontextmenu: (/** @type {MouseEvent} */ e) => {
      e.preventDefault();
      if (!held) hostMenu(hname, e.clientX, e.clientY, { hideToggle: true });
      held = true;
    },
    onclick: () => {
      if (held) { held = false; return; }
      railFilter = active ? "" : `host:${hname}`; hubKey = ""; renderHub();
    },
  };
}

/** @param {string} hname */
function railHostButton(hname) {
  const hSess = S.sessions.filter((s) => s.host === hname && s.running);
  const hasNeeds = hSess.some((s) => s.state === "needs_you");
  const hasWork = hSess.some((s) => s.state === "working");
  const online = S.hostsSeen.find((x) => x.name === hname)?.online !== false;
  const active = railFilter === `host:${hname}`;
  const left = tempLeft(hname), name = hostLabel(hname) + (left ? ` (temporary, ${left})` : "");
  return h("button", {
    type: "button",
    class: `mobrailbtn${active ? " on" : ""}${!online ? " off" : ""}${left ? " temp" : ""}`,
    style: `--tint: ${tint(hname)}`,
    title: name, "aria-label": name,
    ...railHostPress(hname, active),
  }, h("span", { class: "mobrail-lbl" }, initials(hostLabel(hname))),
  ...(hasNeeds || hasWork ? [h("i", { class: `mobrail-badge ${hasNeeds ? "c-needs_you" : "c-working"}` })] : []));
}

/** @param {{ id: string; title: string; tabs: string[] }} f */
function railFolderButton(f) {
  const active = railFilter === `folder:${f.id}`;
  const fSess = f.tabs.slice(0, 4).map((name) => S.sessions.find((s) => s.name === name)).filter(Boolean);
  const grid = h("span", { class: "mobrail-grid" }, ...fSess.map((s) =>
    h("span", { class: `mobrail-mini t-${s?.type || "x"}`, style: `--tint: ${tint(s?.name || "")}` },
      s ? glyph(s) : "")));
  return h("button", {
    type: "button", class: `mobrailbtn mobrail-folder${active ? " on" : ""}`,
    title: f.title, "aria-label": f.title,
    onclick: () => { railFilter = active ? "" : `folder:${f.id}`; hubKey = ""; renderHub(); },
  }, grid);
}

function mobNewPress() {
  /** @type {ReturnType<typeof setTimeout> | undefined} */
  let timer;
  let held = false;
  const cancel = () => { clearTimeout(timer); };
  return {
    onpointerdown: (/** @type {PointerEvent} */ e) => {
      held = false; cancel();
      if (e.button > 0) return;
      timer = setTimeout(() => { held = true; navigator.vibrate?.(25); void openNew("", true); }, 450);
    },
    onpointerup: cancel, onpointercancel: cancel, onpointerleave: cancel,
    oncontextmenu: (/** @type {MouseEvent} */ e) => { e.preventDefault(); if (!held) void openNew("", true); held = true; },
    onclick: () => { if (held) { held = false; return; } hubOpen = false; history.pushState({ deckMob: true }, ""); void openNew(); sync(); },
  };
}

function renderRail() {
  const rail = $("#mobrail");
  if (!rail) return;
  const items = [];
  const allBtn = h("button", {
    type: "button", class: `mobrailbtn mobrail-all${!railFilter ? " on" : ""}`,
    title: "All sessions", "aria-label": "All sessions",
    onclick: () => { railFilter = ""; hubKey = ""; renderHub(); },
  }, svgIcon(I_CHAT, 21));
  items.push(allBtn, h("span", { class: "mobrail-sep", "aria-hidden": "true" }));

  const seenHosts = S.hostsSeen.length ? S.hostsSeen.map((x) => x.name) : [...new Set(S.sessions.map((s) => s.host))];
  items.push(...seenHosts.map(railHostButton));

  const folders = (S.prefs.tabfolders || []).filter((f) => f.tabs?.length);
  if (folders.length) {
    items.push(h("span", { class: "mobrail-sep", "aria-hidden": "true" }));
    items.push(...folders.slice(0, 6).map(railFolderButton));
  }

  items.push(h("button", {
    type: "button", class: "mobrailbtn mobrail-add", title: "New session", "aria-label": "New session",
    ...mobNewPress(),
  }, svgIcon(I_PLUS, 20)));
  rail.replaceChildren(...items);
}

function currentHeading() {
  if (railFilter.startsWith("host:")) {
    const name = railFilter.slice(5), left = tempLeft(name);
    return hostLabel(name) + (left ? ` · temp, ${left}` : "");
  }
  if (railFilter.startsWith("folder:")) {
    const f = (S.prefs.tabfolders || []).find((x) => x.id === railFilter.slice(7));
    return f?.title || "Folder";
  }
  return "Messages";
}

function renderFoot() {
  const foot = $("#mobfoot");
  if (!foot) return;
  const totalHosts = Math.max(S.hostsSeen.length, 1);
  const working = S.sessions.filter((s) => s.running && s.state === "working").length;
  const sub = working ? `${working} working · ${totalHosts} host${totalHosts === 1 ? "" : "s"}` : `${totalHosts} host${totalHosts === 1 ? "" : "s"} online`;
  const who = h("button", {
    type: "button", class: "mobfoot-who", onclick: () => $("#hostbtn").click(),
  },
  h("span", { class: "mobav mobfoot-av", style: `--tint: ${tint(HOME_HOST)}` },
    h("span", { class: "mobglyph" }, initials(hostLabel(HOME_HOST))),
    h("i", { class: "mobdot c-working" })),
  h("span", { class: "mobfoot-meta" },
    h("b", {}, `${hostLabel(HOME_HOST)} ⌄`),
    h("small", {}, sub)));
  const gear = h("button", {
    type: "button", class: "mobfoot-btn", "aria-label": "Settings", title: "Settings",
    onclick: () => $("#hostbtn").click(),
  }, svgIcon(I_GEAR, 19));
  foot.replaceChildren(who, gear);
}

/** An element this file adds to the page itself, so dom.d.ts does not list it. @param {string} sel */
const mobEl = (sel) => /** @type {HTMLElement} */ (document.querySelector(sel));

function renderHub() {
  const list = sessionsShown();
  const key = `${railFilter}|${searchOpen}|${searchQuery}|${S.hostsSeen.map((x) => `${x.name}:${x.online}:${tempLeft(x.name)}`).join(",")}|${readyPages().map((p) => `${p.id}:${p.count}`).join(",")}|`
    + list.map((s) => `${s.name}|${s.title}|${s.state}|${s.preview}|${since(s.activity || s.created)}|${String(s.offline)}`).join("\n") + S.attached;
  if (key === hubKey) return;
  hubKey = key;
  renderRail();
  renderFoot();
  const heading = $("#mobtitle");
  if (heading) heading.textContent = currentHeading();
  const searchWrap = $("#mobsearchwrap");
  if (searchWrap) searchWrap.hidden = !searchOpen;
  mobEl("#mobpages").replaceChildren(...readyPages().map((p) => h("button", {
    type: "button", class: "mobact-pill", onclick: () => openPage(p.id),
  }, svgIcon(p.icon, 16), h("span", {}, p.name), countBadge(p.count))));

  const cards = list.filter((s) => s.state === "needs_you" || s.state === "working");
  mobEl("#mobpinned").replaceChildren(...cards.slice(0, 6).map((s) => h("button", {
    type: "button", class: `mobcard c-${s.state || "idle"}`, onclick: () => pick(s),
  }, avatar(s),
  h("span", { class: "mobtext" },
    h("b", {}, s.title || s.label),
    h("span", { class: "mobcard-sub" }, (s.preview || STATE_TEXT[s.state || ""] || s.label).trim())))));
  mobEl("#mobpinned").hidden = !cards.length;
  mobEl("#moblist").replaceChildren(...(list.length ? list.map(row) : [h("p", { class: "mobempty" }, searchQuery ? "No matching sessions." : "No sessions yet. Tap + to start one.")]));
}

/** @param {string} id */
function openPage(id) {
  hubOpen = false;
  history.pushState({ deckMob: true }, "");
  setPane({ k: "plugin", id });
  show("term");
  sync();
}

/** Buttons for the other pages. Returns the name of the open one. */
function renderBarPages() {
  const pages = readyPages(), open = S.pane.k === "plugin" ? S.pane.id : "", page = pages.find((p) => p.id === open);
  mobEl("#mobbarpages").replaceChildren(...pages.filter((p) => p !== page).map((p) => h("button", {
    type: "button", class: "mobicon", "aria-label": p.name, title: p.name, onclick: () => openPage(p.id),
  }, svgIcon(p.icon, 18))));
  return page?.name ?? "";
}

function renderBar() {
  const page = renderBarPages();
  if (page) { mobEl("#mobbartitle").replaceChildren(h("b", {}, page)); return; }
  const s = S.sessions.find((x) => x.name === S.attached);
  mobEl("#mobbartitle").replaceChildren(...(s ? [avatar(s), h("span", { class: "mobbarname" },
    h("b", {}, `${s.title || s.label} ›`),
    h("small", {}, STATE_TEXT[s.state || ""] || (s.host !== HOME_HOST ? hostLabel(s.host) : s.label)))] : [h("b", {}, "Chat")]));
  const msg = $("#msg");
  if (msg instanceof HTMLTextAreaElement) {
    msg.placeholder = s ? `Message ${s.title || s.label}` : "Reply";
  }
}

function sync() {
  const active = on();
  const app = $("#app");
  app.classList.toggle("mob", active);
  const showHub = active && hubOpen;
  app.classList.toggle("mobhubon", showHub);
  app.classList.toggle("mobchat", active && !hubOpen && S.view === "term");
  mobEl("#mobhub").hidden = !showHub;
  mobEl("#mobbar").hidden = !(active && !hubOpen && S.view === "term");
  if (!active) {
    const msg = $("#msg");
    if (msg instanceof HTMLTextAreaElement && msg.placeholder.startsWith("Message ")) msg.placeholder = "Reply";
    return;
  }
  if (showHub) renderHub(); else renderBar();
}

function back() {
  if (S.pane.k === "plugin") setPane({ k: "none" });
  hubOpen = true;
  hubKey = "";
  sync();
}

function leaveChat() {
  /** @type {unknown} */
  const st = history.state;
  if (isRecord(st) && st.deckMob) history.back(); else back();
}

function build() {
  const searchIn = h("input", {
    id: "mobsearch", type: "search", placeholder: "Search sessions…", autocomplete: "off",
    oninput: (/** @type {Event} */ e) => {
      searchQuery = /** @type {HTMLInputElement} */ (e.target).value;
      hubKey = "";
      renderHub();
    },
  });
  const hub = h("section", { id: "mobhub", class: "mobhub", hidden: "" },
    h("div", { class: "mobsplit" },
      h("aside", { id: "mobrail", class: "mobrail", "aria-label": "Hosts and folders" }),
      h("div", { id: "mobmain", class: "mobmain" },
        h("header", { class: "mobhead" }, h("h1", { id: "mobtitle" }, "Messages")),
        h("div", { class: "mobactions" },
          h("button", {
            type: "button", class: "mobact-btn", "aria-label": "Search sessions", title: "Search",
            onclick: () => {
              searchOpen = !searchOpen;
              if (!searchOpen) { searchQuery = ""; searchIn.value = ""; }
              hubKey = "";
              renderHub();
              if (searchOpen) searchIn.focus();
            },
          }, svgIcon(I_SEARCH, 17)),
          h("span", { id: "mobpages", class: "mobpages" }),
          h("button", {
            type: "button", class: "mobact-add", "aria-label": "New session", title: "New session",
            ...mobNewPress(),
          }, svgIcon(I_PLUS, 19))),
        h("div", { id: "mobsearchwrap", class: "mobsearchwrap", hidden: "" }, searchIn),
        h("div", { id: "mobpinned", class: "mobpinned", hidden: "" }),
        h("div", { id: "moblist", class: "moblist" }))),
    h("footer", { id: "mobfoot", class: "mobfoot" }));

  const bar = h("div", { id: "mobbar", class: "mobbar", hidden: "" },
    h("button", {
      type: "button", class: "mobicon", "aria-label": "Back to sessions", title: "Back to sessions",
      onclick: leaveChat,
    }, svgIcon(I_BACK, 20)),
    h("button", {
      type: "button", id: "mobbartitle", class: "mobbartitle",
      onclick: () => $("#harnessbtn")?.click(),
    }),
    h("span", { class: "mobbar-acts" },
      h("span", { id: "mobbarpages", class: "mobbar-acts" }),
      h("button", {
        type: "button", class: "mobicon", "aria-label": "Session actions", title: "Session actions",
        onclick: () => $("#harnessbtn")?.click(),
      }, svgIcon(I_MORE, 19))));

  const app = $("#app");
  app.querySelector("header.top")?.after(hub);
  $("#view-term").prepend(bar);
}

build();
window.addEventListener("popstate", () => { if (on() && !hubOpen) back(); });
onEvent("sessions", sync);
onEvent("render", sync);
onEvent("prefs", sync);
wide.addEventListener("change", sync);
setInterval(() => { if (on() && hubOpen) renderHub(); }, 30000);
sync();

