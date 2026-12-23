// @ts-check
// ---- the shelf: saved turns/docs beside the chat, and the global Board ----
import {
  $, AGENT_NAME, api, closestEl, confirmTwice, copyText, errText, h, hostOf, popMenu, readJson, readKey, realName,
  renderList, S, since, startPointerDrag, toast, trashIcon, tryGet, uiZoom, wide, writeJson, writeKey,
} from "./01-core.js";
import { show } from "./02-prefs.js";
import { padOpen } from "./04-pad.js";
import { openSession } from "./06-terminal.js";
import { chatShell, sidePane, toolArg } from "./07-chat.js";
import { chatMarkdown } from "./08-markdown.js";
import { attachFromShelf, insertSkillIntoChat, invalidateSlashSkills } from "./09-composer.js";
import { docFileUrl, docTitle, editDoc, isTextDoc, openDoc, openLink, openSkillReview, saveDocText, setReview } from "./11-review.js";
import { saveSetting } from "./13-settings.js";

/** @typedef {HTMLElement & { blocks?: Block[]; _raw?: string }} ChatPart (07-chat.js keeps a reply's blocks and raw text on it) */
/** @typedef {{ name: string; description?: string; files: string[]; disabled?: boolean }} Skill */
/** @typedef {{ path?: string; skills: Skill[]; notes?: { path: string; files: string[] }; error?: boolean }} SkillList */
/** @typedef {"before" | "after" | "into"} Zone */
/** @typedef {{ k: "end" } | { k: "place"; id: string; zone: Zone }} MoveDrop */
/** @typedef {{ k: "reader" } | { k: "chat" } | MoveDrop} ShelfDrop */
/** @typedef {{ target: HTMLElement; el: HTMLElement; id: string; ghost: HTMLElement; drop: ShelfDrop | null }} ShelfDrag */
/** @typedef {{ k: "reader" } | { k: "chat"; pane: "main" | "chat2" }} SkillDrop */
/** @typedef {{ target: HTMLElement; el: HTMLElement; skill: string; path: string; ghost: HTMLElement; drop: SkillDrop | null }} SkillDrag */
/** @typedef {{ x: ShelfItem; kids: ShelfItem[] | null }} ShelfNode */

const markdown = /** @type {(text: string) => string} */ (chatMarkdown);

// ---- saving a turn ----
// The user's message a turn answers: the nearest one above its turn bar.
/** @param {HTMLElement} box @param {number} n */
function promptOf(box, n) {
  let head = box.querySelector(`.cturn[data-for="${n}"]`)?.previousElementSibling;
  while (head && !head.matches(".cmsg.user")) head = head.previousElementSibling;
  return head;
}
// A tool call: its name, its main argument and its output (cut at 4000 characters).
/** @param {Extract<Block, { kind: "tool" }>} b @param {ChatView} v */
function toolText(b, v) {
  const o = /** @type {HTMLElement | null | undefined} */ (v.tools.get(b.id)?.querySelector(".cout"));
  const res = (o?.dataset.raw ?? o?.textContent ?? "").trim();
  const out = res.length > 4000 ? `${res.slice(0, 4000)}\n…` : res;
  return `**${b.name}** \`${toolArg(b.args || {}).replace(/`/g, "'").slice(0, 300)}\`` + (res ? `\n\`\`\`\n${out}\n\`\`\`` : "");
}
/** @param {Block} b @param {ChatView} v @param {boolean} nl @returns {string[]} */
function blockText(b, v, nl) {
  if (b.kind === "text") return b.text.trim() ? [b.text.trim()] : [];
  return b.kind === "tool" && !nl ? [toolText(b, v)] : [];
}
/** @param {ChatPart} el @param {ChatView} v @param {boolean} nl @returns {string[]} */
function partText(el, v, nl) {
  if (el.blocks) return el.blocks.flatMap((b) => blockText(b, v, nl));
  if (el.matches(".cmsg.agent")) {
    const raw = [...el.children].map((c) => /** @type {ChatPart} */ (c)._raw ?? c.textContent).join("\n\n").trim();
    return raw ? [raw] : [];
  }
  if (!nl && el.matches(".cnote, .cask")) return [`*${el.querySelector(".cprose")?.textContent || el.textContent || ""}*`];
  return [];
}
// A turn as Markdown; "nl" keeps only the reply's own words (no prompt, tools or notes).
/** @param {number} n @param {string} kind @param {ChatView} v */
function turnText(n, kind, v) {
  const nl = kind === "nl", head = promptOf(v.box, n), out = [];
  const asked = head?.querySelector("span")?.textContent || "";
  if (head && !nl && asked) out.push(`**${head.matches(".cpeer") ? head.querySelector(".cfrom")?.textContent : "You"}:** ${asked}`);
  for (const el of v.box.querySelectorAll(`:scope > [data-turn="${n}"]`)) out.push(...partText(/** @type {ChatPart} */ (el), v, nl));
  return { text: out.join("\n\n"), title: asked.split("\n")[0].slice(0, 120) };
}
/** @param {number} n @param {string} kind @param {EventTarget | null} btn @param {ChatView} v */
async function saveTurn(n, kind, btn, v) {
  if (!(btn instanceof HTMLElement)) return;
  if (!wide.matches && !confirmTwice(btn)) return;
  const { text, title } = turnText(n, kind, v);
  const model = (v === S.chatView ? $("#agentbar").dataset.model || $("#agentbar .model")?.textContent : v.lastStatus?.parts[0]) || "";
  try {
    await api("POST", "/api/shelf", { kind, text, title, session: v.name, model });
    btn.textContent = "Saved ✓";
    void loadShelf();
  } catch (e) { btn.textContent = `Failed: ${errText(e)}`; }
}

// ---- the shelf list ----
const savedShelf = readKey("deck-shelf");
let shelfOpen = savedShelf ? savedShelf === "open" : !matchMedia("(max-width: 700px)").matches;
/** @type {ShelfItem[]} */
let shelfLive = [];
let shelfTrashOpen = false, shelfSeq = 0, shelfDeferred = false, shelfDragging = false, shelfDragEnd = 0;
/** @type {Set<string>} */
const shelfOpenIds = new Set();
// The list cuts long texts; a cut item is asked for whole.
/** @param {ShelfItem} it @returns {Promise<ShelfItem>} */
async function fullItem(it) {
  if (!it.cut) return it;
  return tryGet(`/api/shelf/${it.id}`, it);
}
// A change to the shelf, then the shelf as the host has it (a refused change shows as no change).
/** @param {string} method @param {string} path @param {unknown} [body] */
async function shelfDo(method, path, body) {
  await api(method, path, body).catch(() => undefined);
  await loadShelf();
}
// The list waits while a row is dragged or a folder named; it loads once that ends.
const shelfBusy = () => shelfDragging || !!$("#shelflist input:focus");
function syncShelfShut() {
  const shelf = $("#shelf");
  if (S.pane.k === "review" && S.pane.shelf && !wide.matches) shelf.classList.remove("shut");
  else if (S.pane.k !== "screen" && S.pane.k !== "board") shelf.classList.toggle("shut", !shelfOpen);
}
async function loadShelf() {
  syncShelfShut();
  $("#shelfagents").checked = !!S.prefs.shelfagents;
  if (shelfBusy()) { shelfDeferred = true; return; }
  const seq = ++shelfSeq;
  /** @type {ShelfItem[] | null} */
  const items = await tryGet("/api/shelf", null);
  if (!items || seq !== shelfSeq) return;
  if (shelfBusy()) { shelfDeferred = true; return; }
  renderShelf(items);
}
/** @param {ShelfItem[]} items */
function renderShelf(items) {
  shelfLive = items.filter((it) => !it.deleted);
  const trash = items.filter((it) => it.deleted);
  const folders = new Set(shelfLive.filter((it) => it.kind === "folder").map((it) => it.id));
  renderDeckFiles();
  const listEl = $("#shelflist"), keepScroll = listEl.scrollTop;
  listEl.replaceChildren(
    ...shelfLive.filter((it) => !it.folder || !folders.has(it.folder)).map((it) => (it.kind === "folder" ? folderCard(it) : liveCard(it))),
    ...(trash.length ? [trashBox(trash)] : []));
  listEl.scrollTop = keepScroll;
  renderProjBar();
}
// Delete takes a second tap within 3 seconds.
/** @param {ShelfItem} it */
function binBtn(it) {
  /** @type {ReturnType<typeof setTimeout> | 0} */
  let armed = 0;
  const b = h("button", { type: "button", class: "shelfdel", "aria-label": "Delete", onclick: (/** @type {MouseEvent} */ e) => {
    e.preventDefault(); e.stopPropagation();
    if (armed) { clearTimeout(armed); void shelfDo("DELETE", `/api/shelf/${it.id}`); return; }
    b.classList.add("armed");
    armed = setTimeout(() => { armed = 0; b.classList.remove("armed"); }, 3000);
  } }, trashIcon());
  return b;
}
/** @param {HTMLDetailsElement} el @param {ShelfItem} it */
function keepOpen(el, it) {
  el.open = shelfOpenIds.has(it.id);
  el.addEventListener("toggle", () => { if (el.open) shelfOpenIds.add(it.id); else shelfOpenIds.delete(it.id); });
}
// A card's text, filled when it is first open.
/** @param {HTMLDetailsElement} el @param {HTMLElement} body @param {ShelfItem} it */
async function fillCard(el, body, it) {
  if (!el.open || body.innerHTML) return;
  if (it.kind === "doc") { body.append(h("pre", { class: "doctext" }, it.text.slice(0, 3000) + (it.cut ? "\n…" : ""))); return; }
  const f = await fullItem(it);
  if (body.innerHTML) return;
  body.innerHTML = markdown(f.text);
  if (it.kind === "link") body.prepend(h("a", { class: "shelfurl", href: it.url, target: "_blank", rel: "noopener noreferrer" }, it.url));
}
/** @param {ShelfItem} it @param {...HTMLElement} acts */
function shelfCard(it, ...acts) {
  const body = h("div", { class: "cprose" });
  const summary = h("summary", {}, it.deleted ? null : binBtn(it),
    h("span", { class: "shelfglyph", "aria-hidden": "true" }),
    h("span", { class: "shelftitle" }, it.title || it.text.split("\n")[0].slice(0, 120)),
    it.kind === "link" ? h("a", { class: "shelfopen", href: it.url, target: "_blank", rel: "noopener noreferrer", title: it.url,
      "aria-label": "Open page", onclick: (/** @type {MouseEvent} */ e) => e.stopPropagation() }, "↗") : null);
  const el = h("details", { class: `shelfitem kind-${it.kind || "turn"}`, "data-id": it.id }, summary,
    h("div", { class: "shelfacts" }, ...acts), body, metaBox(it));
  el.addEventListener("toggle", () => void fillCard(el, body, it));
  if (it.deleted) return el;
  keepOpen(el, it);
  void fillCard(el, body, it);
  if (it.kind !== "link") summary.addEventListener("dblclick", (e) => {
    if (S.pane.k !== "review" || closestEl(e.target, ".shelfdel, .shelfopen")) return;
    getSelection()?.removeAllRanges();
    void openDoc(it.id);
  });
  return el;
}
/** @param {ShelfItem} it */
function copyBtn(it) {
  const b = h("button", { type: "button", onclick: () => void fullItem(it).then((f) => copyText(it.kind === "link" ? it.url || "" : f.text))
    .then(() => { b.textContent = "Copied ✓"; }, () => { b.textContent = "Can't copy"; }) }, "Copy");
  return b;
}
/** @param {ShelfItem} it */
const liveCard = (it) => shelfCard(it, copyBtn(it), ...docActs(it), ...mainAct(it));
// A folder's name box: Enter or leaving it saves, Escape drops the change.
/** @param {ShelfItem} f */
function renameBox(f) {
  const name = h("input", { class: "shelfname", value: f.title || "Folder", hidden: "", "aria-label": "Folder name" });
  let saved = false;
  const save = () => {
    if (saved) return;
    saved = true;
    void shelfDo("POST", `/api/shelf/${f.id}/rename`, { title: name.value });
  };
  name.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); if (e.key === "Escape") { saved = true; void loadShelf(); } });
  name.addEventListener("blur", save);
  return name;
}
/** @param {ShelfItem} f */
function autonameBtn(f) {
  const b = h("button", { type: "button", onclick: async () => {
    b.disabled = true; b.textContent = "Naming…";
    try { await api("POST", `/api/shelf/${f.id}/autoname`); void loadShelf(); }
    catch (err) { b.disabled = false; b.textContent = "Autoname"; toast(errText(err)); }
  } }, "Autoname");
  return b;
}
/** @param {ShelfItem} f */
function folderCard(f) {
  const kids = shelfLive.filter((it) => it.folder === f.id), name = renameBox(f);
  const el = h("details", { class: "shelfitem shelffolder", "data-id": f.id },
    h("summary", {}, binBtn(f), h("span", { class: "shelftitle" }, f.title || "Folder"), h("span", { class: "shelfcount" }, ` ${kids.length}`)),
    name, ...kids.map((it) => liveCard(it)),
    h("div", { class: "shelfacts" }, h("button", { type: "button", onclick: () => { name.hidden = false; name.focus(); name.select(); } }, "Rename"),
      autonameBtn(f)));
  keepOpen(el, f);
  return el;
}
/** @param {ShelfItem[]} trash */
function trashBox(trash) {
  /** @param {string} label @param {string} method @param {string} path */
  const act = (label, method, path) => h("button", { type: "button", onclick: () => void shelfDo(method, path) }, label);
  const can = h("details", { class: "shelftrash", ontoggle: () => { shelfTrashOpen = can.open; } },
    h("summary", {}, trashIcon(), ` Trash (${trash.length})`),
    ...trash.map((it) => shelfCard(it, act("Restore", "POST", `/api/shelf/${it.id}/restore`),
      act("Delete forever", "DELETE", `/api/shelf/${it.id}?forever=1`))));
  can.open = shelfTrashOpen;
  return can;
}

// ---- Deck files (AGENTS, Skills) ----
const deckFilesOpen = new Set(readJson("deck-files-open", /** @type {string[]} */ ([])));
/** @type {SkillList | null} */
let deckSkills = null;
/** @param {string} key @param {string} cls @param {(Node | null)[]} head @param {(Node | null)[]} kids */
function deckFold(key, cls, head, kids) {
  const el = h("details", { class: cls }, h("summary", {}, ...head), ...kids);
  el.open = deckFilesOpen.has(key);
  el.addEventListener("toggle", () => {
    if (el.open === deckFilesOpen.has(key)) return;
    if (el.open) deckFilesOpen.add(key); else deckFilesOpen.delete(key);
    writeJson("deck-files-open", [...deckFilesOpen]);
    if (key === "deck" && el.open && !deckSkills) void loadDeckFiles();
  });
  return el;
}
async function loadDeckFiles() {
  deckSkills = await tryGet("/api/skills", { skills: [], error: true });
  renderDeckFiles();
  renderSkillShelf();
}
/** @param {string} path */
async function openSkillFile(path) {
  const id = `skill:${path}`;
  if (wide.matches) { setReview(true); show("term"); await openDoc(id); return; }
  try {
    /** @type {{ text: string }} */
    const { text } = await api("GET", `/api/skills/file?path=${encodeURIComponent(path)}`);
    void readFull({ id, kind: "doc", title: path.replace(/^@notes\//, ""), text });
  } catch (e) { toast(errText(e)); }
}
/** @param {string} path @param {string} f the file's path in its folder @param {string} title */
const fileRow = (path, f, title) => h("button", { type: "button", class: "dfile", title, onclick: () => void openSkillFile(path) },
  h("span", { class: "dfdir" }, f.includes("/") ? f.slice(0, f.lastIndexOf("/") + 1) : ""), f.split("/").pop());
/** @param {Node[]} rows @param {string} none @param {string} unread */
function deckRows(rows, none, unread) {
  if (!deckSkills) return [];
  if (deckSkills.error) return [h("div", { class: "dnone" }, unread)];
  return rows.length ? rows : [h("div", { class: "dnone" }, none)];
}
// The AGENTS or Skills fold: the folder, its rows, or why there are none.
/** @param {{ key: string; label: string; path?: string; rows: Node[]; none: string; unread: string }} f */
const deckList = ({ key, label, path, rows, none, unread }) => deckFold(key, "dsub",
  [h("span", { class: "dfoldname" }, label), h("span", { class: "dcount" }, deckSkills ? String(rows.length) : "")],
  [path ? h("div", { class: "dpath", title: path }, shortPath(path)) : null, ...deckRows(rows, none, unread)]);
/** @param {Skill} s */
const skillMain = (s) => `${s.name}/${s.files.includes("SKILL.md") ? "SKILL.md" : s.files[0] ?? "SKILL.md"}`;
/** @param {Skill} s @param {boolean} off */
function skillFold(s, off) {
  const el = deckFold(`skill:${s.name}`, `dskill${off ? " disabled" : ""}`,
    [h("span", { class: "dname" }, s.name), off ? h("span", { class: "skbadge" }, "off") : null, h("span", { class: "dcount" }, String(s.files.length))],
    [s.description ? h("div", { class: "ddesc", title: s.description }, s.description) : null,
      ...s.files.map((f) => fileRow(`${s.name}/${f}`, f, `${s.name}/${f}`))]);
  el.querySelector("summary")?.addEventListener("contextmenu", (e) => skillContextMenu(e, s, skillMain(s)));
  return el;
}
/** @param {SkillList | null} list */
function deckLists(list) {
  const off = disabledSkillsSet();
  const agents = deckList({ key: "agents", label: "AGENTS", path: list?.notes?.path,
    rows: (list?.notes?.files ?? []).map((f) => fileRow(`@notes/${f}`, f, f)),
    none: "No AGENTS.md (DECK_NOTES)", unread: "Couldn't read the notes folder" });
  const skills = deckList({ key: "skills", label: "Skills", path: list?.path,
    rows: (list?.skills ?? []).map((s) => skillFold(s, off.has(s.name))),
    none: "No skills (DECK_SKILLS)", unread: "Couldn't read the skills folder" });
  return [agents, skills];
}
function renderDeckFiles() {
  if (deckFilesOpen.has("deck") && !deckSkills) { void loadDeckFiles(); return; }
  const reload = h("button", { type: "button", class: "dreload", "aria-label": "Read again", title: "Read the folders again",
    onclick: (/** @type {MouseEvent} */ e) => { e.preventDefault(); e.stopPropagation(); deckSkills = null; deckFilesOpen.add("deck"); void loadDeckFiles(); } }, "↻");
  $("#deckfiles").replaceChildren(deckFold("deck", "deckarea", [h("span", { class: "dglyph", "aria-hidden": "true" }), h("span", { class: "dtitle" }, "Deck files"), reload], deckLists(deckSkills)));
}

// ---- Skill shelf (#skillshelf, PC Chat view): drag a skill into either chat to insert /skill, double-click to view & edit ----
let skillShelfOpen = readKey("deck-skill-shelf") === "open";
/** @type {Set<string>} */
const skillShelfExpanded = new Set();
let skillShelfQuery = "";
// The setting once there is one, else the skills the host lists as off.
const disabledSkillsSet = () => new Set(Array.isArray(S.prefs.disabled_skills) ? S.prefs.disabled_skills
  : (deckSkills?.skills ?? []).filter((x) => x.disabled).map((x) => x.name));
/** @param {string} name @param {boolean} disable */
async function toggleSkillDisabled(name, disable) {
  const cur = disabledSkillsSet();
  if (disable) cur.add(name); else cur.delete(name);
  for (const s of deckSkills?.skills ?? []) if (s.name === name) s.disabled = disable;
  invalidateSlashSkills();
  if (await saveSetting({ disabled_skills: [...cur].sort((a, b) => (a < b ? -1 : 1)) })) toast(disable ? `Disabled ${name}` : `Enabled ${name}`);
  renderSkillShelf();
  renderDeckFiles();
}
/** @param {MouseEvent} e @param {Skill} s @param {string} path */
function skillContextMenu(e, s, path) {
  e.preventDefault();
  e.stopPropagation();
  const off = disabledSkillsSet().has(s.name), side = !off && S.pane.k === "chat2" && !!sidePane.name;
  popMenu(e.clientX, e.clientY, (item) => [
    off ? null : item(`Insert /${s.name} into chat`, () => insertSkillIntoChat(s.name, "main")),
    side ? item(`Insert /${s.name} into side chat`, () => insertSkillIntoChat(s.name, "chat2")) : null,
    item("Open & edit", () => (wide.matches ? openSkillReview(path) : openSkillFile(path))),
    item(off ? "Enable" : "Disable", () => toggleSkillDisabled(s.name, !off)),
  ]);
}
const SKILL_HINT = "double-click to view & edit, right-click for menu";
/** @param {Skill} s @param {string} f */
const skillFileBtn = (s, f) => h("button", {
  type: "button", class: "skfile", "data-skill": s.name, "data-path": `${s.name}/${f}`,
  title: `${s.name}/${f}\nDrag to a chat to insert /${s.name}, ${SKILL_HINT}`,
  ondblclick: (/** @type {MouseEvent} */ e) => { e.preventDefault(); void openSkillReview(`${s.name}/${f}`); },
  oncontextmenu: (/** @type {MouseEvent} */ e) => skillContextMenu(e, s, `${s.name}/${f}`),
}, f);
/** @param {Skill} s @param {boolean} isOpen */
const skillToggle = (s, isOpen) => h("button", { type: "button", class: `sktog${s.files.length > 1 ? "" : " empty"}`,
  "aria-label": isOpen ? "Collapse files" : "Expand files", "aria-expanded": String(isOpen),
  onclick: (/** @type {MouseEvent} */ e) => {
    e.stopPropagation();
    if (skillShelfExpanded.has(s.name)) skillShelfExpanded.delete(s.name); else skillShelfExpanded.add(s.name);
    renderSkillShelf();
  } }, isOpen ? "▾" : "▸");
/** @param {Skill} s @param {boolean} off */
const skillTitle = (s, off) => `${s.name}${off ? " (disabled)" : ""}${s.description ? ` — ${s.description}` : ""}\nDrag to a chat to insert /${s.name}, ${SKILL_HINT}`;
/** @param {Skill} s @param {boolean} off @param {string} q */
function skillItem(s, off, q) {
  const files = s.files, mainPath = skillMain(s);
  const isOpen = skillShelfExpanded.has(s.name) || (!!q && files.some((f) => f.toLowerCase().includes(q)));
  const row = h("div", { class: "skrow", "data-skill": s.name, "data-path": mainPath, title: skillTitle(s, off),
    ondblclick: (/** @type {MouseEvent} */ e) => {
      if (closestEl(e.target, ".sktog")) return;
      e.preventDefault();
      void openSkillReview(mainPath);
    },
    oncontextmenu: (/** @type {MouseEvent} */ e) => skillContextMenu(e, s, mainPath) },
  skillToggle(s, isOpen),
  h("span", { class: "skinfo" },
    h("span", { class: "skheadrow" }, h("span", { class: "skname" }, s.name), off ? h("span", { class: "skbadge" }, "disabled") : null),
    s.description ? h("span", { class: "skdesc" }, s.description) : null));
  const subFiles = isOpen && files.length > 1 ? h("div", { class: "skfiles" }, ...files.map((f) => skillFileBtn(s, f))) : null;
  return h("div", { class: `skitem${off ? " disabled" : ""}`, "data-skill": s.name }, row, subFiles);
}
/** @param {string} text */
const skEmpty = (text) => h("div", { class: "skempty" }, text);
function renderSkillShelf() {
  const listEl = $("#skillshelflist");
  $("#skillshelf").classList.toggle("shut", !skillShelfOpen);
  if (skillShelfOpen && !deckSkills) {
    listEl.replaceChildren(skEmpty("Loading skills…"));
    void loadDeckFiles();
    return;
  }
  if (deckSkills?.error) { listEl.replaceChildren(skEmpty("Couldn't read the skills folder")); return; }
  const off = disabledSkillsSet(), all = deckSkills?.skills ?? [], q = skillShelfQuery.trim().toLowerCase();
  const matched = all.filter((s) => !q || `${s.name} ${s.description || ""} ${s.files.join(" ")}`.toLowerCase().includes(q))
    .sort((a, b) => Number(off.has(a.name)) - Number(off.has(b.name)) || a.name.localeCompare(b.name));
  listEl.replaceChildren(...(matched.length ? matched.map((s) => skillItem(s, off.has(s.name), q))
    : [skEmpty(all.length ? "No matching skills" : "No skills (DECK_SKILLS)")]));
}
$("#skillshelfhead").addEventListener("click", () => {
  skillShelfOpen = !skillShelfOpen;
  writeKey("deck-skill-shelf", skillShelfOpen ? "open" : "shut");
  renderSkillShelf();
  S.fit?.fit();
});
$("#skillshelfreload").addEventListener("click", () => {
  deckSkills = null;
  void loadDeckFiles();
});
$("#skillshelfq").addEventListener("input", () => {
  skillShelfQuery = $("#skillshelfq").value;
  renderSkillShelf();
});

// ---- dragging a shelf row or a skill ----
const clearDropMarks = () => document.querySelectorAll(".drop-before, .drop-after, .drop-into, .drop-end, .dropchat")
  .forEach((x) => x.classList.remove("drop-before", "drop-after", "drop-into", "drop-end", "dropchat"));
/** @template T @param {Element} el @param {string} cls @param {T} drop @returns {T} */
function mark(el, cls, drop) {
  el.classList.add(cls);
  return drop;
}
// A drag starts on a hold (touch) or a move (mouse), so a hold then a move starts it twice: the ghost is only moved.
/** @param {{ el: HTMLElement; ghost: HTMLElement }} st */
function beginDrag(st) {
  st.el.classList.add("dragging");
  document.body.append(st.ghost);
  navigator.vibrate?.(15);
}
/** @param {{ el: HTMLElement; ghost: HTMLElement }} st */
function endDrag(st) {
  st.el.classList.remove("dragging");
  st.ghost.remove();
  clearDropMarks();
}
/** @param {HTMLElement} ghost @param {PointerEvent} e */
const moveGhost = (ghost, e) => { ghost.style.transform = `translate(${e.clientX / uiZoom() + 12}px, ${e.clientY / uiZoom() - 14}px)`; };

/** @param {number} x @param {number} y @returns {SkillDrop | null} */
function skillDropAt(x, y) {
  clearDropMarks();
  const under = document.elementFromPoint(x, y);
  if (under?.closest("#docpane")) return mark($("#docpane"), "dropchat", { k: "reader" });
  if (under?.closest("#chat2pane")) return mark($("#chat2pane"), "dropchat", { k: "chat", pane: "chat2" });
  if (under?.closest("#term.chat") && !under.closest("#skillshelf")) return mark($("#term"), "dropchat", { k: "chat", pane: "main" });
  return null;
}
startPointerDrag($("#skillshelflist"), {
  holdMs: 300, dist: 6, waitMove: true,
  allowClick: (t) => !!closestEl(t, ".sktog"),
  /** @param {PointerEvent} e @returns {SkillDrag | null} */
  onDown(e) {
    const hit = closestEl(e.target, ".skfile, .skrow");
    if (!hit || closestEl(e.target, ".sktog")) return null;
    const skill = hit.dataset.skill ?? "";
    return { target: hit, el: closestEl(hit, ".skitem") ?? hit, skill, path: hit.dataset.path ?? "", drop: null,
      ghost: h("div", { class: "shelfghost" }, `/${skill}`) };
  },
  immediate: (_, e) => e.pointerType === "mouse",
  onHold: beginDrag,
  onStart: beginDrag,
  onMove(st, e) {
    moveGhost(st.ghost, e);
    st.drop = skillDropAt(e.clientX, e.clientY);
  },
  onCancel: endDrag,
  onEnd(st) {
    endDrag(st);
    if (!st.moved || !st.drop) return;
    if (st.drop.k === "reader") void openSkillReview(st.path);
    else insertSkillIntoChat(st.skill, st.drop.pane);
  },
});
renderSkillShelf();

// The shelf row under the pointer that the dragged row can go by; a folder only goes by top-level rows.
/** @param {Element | null} under @param {HTMLElement} dragged */
function shelfTargetEl(under, dragged) {
  const t = closestEl(under, "#shelflist details[data-id]");
  if (!t || t.closest(".shelftrash") || t === dragged || dragged.contains(t)) return null;
  const folder = closestEl(t.parentElement, ".shelffolder");
  return dragged.classList.contains("shelffolder") && folder ? folder : t;
}
/** @param {HTMLElement} t @param {number} y @param {boolean} canInto @returns {Zone} */
function zoneAt(t, y, canInto) {
  const r = (t.querySelector("summary") ?? t).getBoundingClientRect();
  if (canInto && y > r.top + r.height * .25 && y < r.bottom - r.height * .25) return "into";
  return y < r.top + r.height / 2 ? "before" : "after";
}
/** @param {HTMLElement} dragged @param {number} x @param {number} y @returns {ShelfDrop | null} */
function shelfDropAt(dragged, x, y) {
  clearDropMarks();
  const under = document.elementFromPoint(x, y);
  if (under?.closest("#docpane")) return mark($("#docpane"), "dropchat", { k: "reader" });
  if (under?.closest("#term.chat") && !under.closest("#shelf")) return mark($("#term"), "dropchat", { k: "chat" });
  return under ? placeAt(dragged, under, y) : null;
}
// Beside or into a shelf row, or the list's end.
/** @param {HTMLElement} dragged @param {Element} under @param {number} y @returns {MoveDrop | null} */
function placeAt(dragged, under, y) {
  const t = shelfTargetEl(under, dragged), dragFolder = dragged.classList.contains("shelffolder");
  if (t) {
    const zone = zoneAt(t, y, !dragFolder && !t.parentElement?.closest(".shelffolder"));
    return mark(t, `drop-${zone}`, { k: "place", id: t.dataset.id ?? "", zone });
  }
  if (!under.closest("#shelflist") || under.closest(".shelftrash") || dragFolder) return null;
  return mark($("#shelflist"), "drop-end", { k: "end" });
}

// The shelf as rows: top-level items, a folder with its items.
/** @returns {ShelfNode[]} */
function shelfTree() {
  const folders = new Set(shelfLive.filter((x) => x.kind === "folder").map((x) => x.id));
  return shelfLive.filter((x) => !x.folder || !folders.has(x.folder))
    .map((x) => ({ x, kids: x.kind === "folder" ? shelfLive.filter((k) => k.folder === x.id) : null }));
}
/** @param {ShelfNode[]} top @param {string} id @returns {ShelfNode | null} */
function takeNode(top, id) {
  for (const [i, n] of top.entries()) {
    if (n.x.id === id) return top.splice(i, 1)[0];
    const k = n.kids?.findIndex((c) => c.id === id) ?? -1;
    if (n.kids && k >= 0) return { x: n.kids.splice(k, 1)[0], kids: null };
  }
  return null;
}
// Into a row that is not a folder makes a new folder of the two; gives the folder made.
/** @param {ShelfNode[]} top @param {number} ti @param {ShelfNode} node @param {Zone} zone @returns {ShelfItem | null} */
function placeTop(top, ti, node, zone) {
  const t = top[ti];
  if (zone !== "into") { top.splice(zone === "after" ? ti + 1 : ti, 0, node); return null; }
  if (t.kids) { t.kids.push(node.x); return null; }
  /** @type {ShelfItem} */
  const f = { id: `f${Math.random().toString(16).slice(2, 11)}`, kind: "folder", title: "Folder", text: "" };
  top.splice(ti, 1, { x: f, kids: [t.x, node.x] });
  return f;
}
// Beside a row in a folder; a folder does not go into another.
/** @param {ShelfNode[]} top @param {ShelfNode} node @param {string} targetId @param {Zone} zone */
function placeInFolder(top, node, targetId, zone) {
  const p = top.find((n) => n.kids?.some((c) => c.id === targetId));
  if (!p?.kids || node.kids) return false;
  const k = p.kids.findIndex((c) => c.id === targetId);
  p.kids.splice(zone === "before" ? k : k + 1, 0, node.x);
  return true;
}
/** @param {string} id @param {MoveDrop} drop */
function shelfMove(id, drop) {
  const top = shelfTree(), node = takeNode(top, id);
  if (!node) return;
  /** @type {ShelfItem | null} */
  let made = null;
  if (drop.k === "end") top.push(node);
  else {
    const ti = top.findIndex((n) => n.x.id === drop.id);
    if (ti >= 0) made = placeTop(top, ti, node, drop.zone);
    else if (!placeInFolder(top, node, drop.id, drop.zone)) return;
  }
  const order = top.flatMap((n) => [{ id: n.x.id }, ...(n.kids || []).map((c) => ({ id: c.id, folder: n.x.id }))]);
  if (made) shelfOpenIds.add(made.id);
  void shelfDo("POST", "/api/shelf-arrange", { order, folders: made ? [{ id: made.id, title: made.title }] : [] });
}
/** @param {string} id @param {ShelfDrop} drop */
function dropShelf(id, drop) {
  switch (drop.k) {
    case "reader": {
      const it = shelfLive.find((x) => x.id === id);
      if (it?.kind === "link") void openLink(it.url || "");
      else { if (S.pane.k !== "review") setReview(true); void openDoc(id); }
      return;
    }
    case "chat": attachFromShelf(id); return;
    case "end": case "place": shelfMove(id, drop);
  }
}
/** @param {ShelfDrag} st */
function beginShelfDrag(st) {
  shelfDragging = true;
  beginDrag(st);
}
startPointerDrag($("#shelflist"), {
  holdMs: 350, dist: 8, waitMove: true,
  allowClick: (t) => !!closestEl(t, ".shelfopen"),
  /** @param {PointerEvent} e @returns {ShelfDrag | null} */
  onDown(e) {
    const bar = closestEl(e.target, "summary"), el = bar?.parentElement;
    if (!bar || !el?.dataset.id || el.closest(".shelftrash") || closestEl(e.target, ".shelfdel, .shelfopen")) return null;
    return { target: bar, el, id: el.dataset.id, drop: null,
      ghost: h("div", { class: "shelfghost" }, bar.querySelector(".shelftitle")?.textContent || "Item") };
  },
  immediate: (_, e) => e.pointerType === "mouse",
  onHold: beginShelfDrag,
  onStart: beginShelfDrag,
  onMove(st, e) {
    moveGhost(st.ghost, e);
    st.drop = shelfDropAt(st.el, e.clientX, e.clientY);
    const list = $("#shelflist"), r = list.getBoundingClientRect();
    if (e.clientY < r.top + 30) list.scrollTop -= 10; else if (e.clientY > r.bottom - 30) list.scrollTop += 10;
  },
  onCancel(st) {
    stopShelfDrag(st);
    loadDeferred();
  },
  onEnd(st) {
    if (st.moved || st.held) shelfDragEnd = Date.now();
    stopShelfDrag(st);
    if (st.moved && st.drop) dropShelf(st.id, st.drop);
    loadDeferred();
  },
});
/** @param {ShelfDrag} st */
function stopShelfDrag(st) {
  shelfDragging = false;
  endDrag(st);
}
function loadDeferred() {
  if (!shelfDeferred) return;
  shelfDeferred = false;
  void loadShelf();
}
$("#shelflist").addEventListener("contextmenu", (e) => { if (closestEl(e.target, "summary")) e.preventDefault(); });

$("#shelfhead").onclick = () => {
  shelfOpen = !shelfOpen;
  writeKey("deck-shelf", shelfOpen ? "open" : "shut");
  $("#shelf").classList.toggle("shut", !shelfOpen);
  if (shelfOpen) void loadShelf();
};
// On a phone the open shelf shuts on a tap outside it or on its empty space, not just after a drag, nor as the reader's list.
const shelfShuts = () => shelfOpen && !(S.pane.k === "review" && S.pane.shelf) && Date.now() - shelfDragEnd >= 500;
$("#shelf").addEventListener("click", (e) => {
  if (wide.matches || !shelfShuts()) return;
  if (e.target === $("#shelf") || e.target === $("#shelflist")) $("#shelfhead").click();
});
document.addEventListener("click", (e) => {
  if (wide.matches || closestEl(e.target, "dialog, #tabmenu, .fullread")) return;
  const padShut = padOpen && !closestEl(e.target, "#padcol");
  const shelfShut = shelfShuts() && !closestEl(e.target, "#shelf");
  if (padShut) $("#padhead").click();
  if (shelfShut) $("#shelfhead").click();
  if (padShut || shelfShut) { e.preventDefault(); e.stopPropagation(); }
}, true);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && S.chatView) void loadShelf(); });
$("#shelfagents").onchange = () => void saveSetting({ shelfagents: $("#shelfagents").checked });

const shortPath = (/** @type {string | undefined} */ p) => (p || "").replace(/\\/g, "/").replace(/^(\/home\/[^/]+|\/Users\/[^/]+|[A-Za-z]:\/Users\/[^/]+|\/[a-z]\/Users\/[^/]+)(?=\/|$)/, "~")
  .split("/").slice(-2).join("/");
const when = (/** @type {number} */ t) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
/** @param {SessionMeta} m */
const agentName = (m) => (m.agent ? AGENT_NAME[m.agent] || m.agent : "");
/** @param {ShelfItem} it */
function metaLine(it) {
  const m = it.meta || {};
  return [m.model || agentName(m), shortPath(m.folder), m.host, it.at && when(it.at)].filter(Boolean).join(" · ");
}
/** @param {ShelfItem} it */
function metaBox(it) {
  const m = it.meta;
  if (!m) return null;
  const rows = [["Host", m.host], ["Agent", agentName(m)], ["Model", m.model], ["Tab", m.title || m.label],
    ["Folder", m.folder], ["Session", m.session], ["Started", m.started && when(m.started)],
    ["Conversation", m.conversation], ["Saved", it.at && when(it.at)]].filter(([, v]) => v);
  return h("details", { class: "shelfmeta" }, h("summary", {}, metaLine(it)),
    h("dl", { class: "shelfmetafull" }, ...rows.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])));
}

// ---- documents ----
/** @param {File} f */
const isPdf = (f) => f.type === "application/pdf" || /\.pdf$/i.test(f.name);
const DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
/** @param {File} f */
const isDocx = (f) => f.type === DOCX || /\.docx$/i.test(f.name);
/** @param {File} file */
function docType(file) {
  if (isPdf(file)) return "application/pdf";
  if (isDocx(file)) return DOCX;
  return file.type.startsWith("text/") ? file.type : "text/plain";
}
/** @param {File} file @returns {Promise<ShelfItem>} */
async function addDoc(file) {
  const data = new Uint8Array(await file.arrayBuffer());
  if (data.length > 30 * 1024 * 1024) throw new Error(`${file.name}: too big (30 MB at most)`);
  let text = isPdf(file) || isDocx(file) ? `(${file.name})` : new TextDecoder().decode(data);
  if (!text.trim()) text = `(${file.name})`;
  if (text.length > 2000000) text = `${text.slice(0, 2000000)}\n\n(cut: too long)`;
  /** @type {ShelfItem} */
  const it = await api("POST", "/api/shelf", { kind: "doc", text, title: file.name });
  try {
    return await api("PUT", `/api/shelf/${it.id}/file?name=${encodeURIComponent(file.name)}&type=${encodeURIComponent(docType(file))}`, data);
  } catch (e) {
    await api("DELETE", `/api/shelf/${it.id}?forever=1`).catch(() => undefined); // the error below says what failed
    throw e;
  }
}
async function addPickedFiles() {
  const input = $("#docfile"), files = [...(input.files ?? [])];
  input.value = "";
  /** @type {ShelfItem | null} */
  let last = null;
  for (const f of files) {
    try { toast(`Reading ${f.name}…`); last = await addDoc(f); }
    catch (err) { toast(errText(err) || `${f.name}: couldn't read it`); }
  }
  if (shelfOpen) void loadShelf();
  if (!last) return;
  toast(files.length > 1 ? `${files.length} files on the shelf` : `${docTitle(last)} is on the shelf`);
  if (S.pane.k === "review") void openDoc(last.id);
}
$("#docfile").onchange = () => void addPickedFiles();
$("#shelffile").onclick = () => $("#docfile").click();
// + Note: a new empty Markdown document on the shelf, opened to write in: the reader's editor on a wide screen, a full
// screen editor on a phone (user 2026-12-11: "Let me add item to the shelf, Right now it does not open a text editor")
const noteTitle = () => {
  const d = new Date(), p = (/** @type {number} */ n) => String(n).padStart(2, "0");
  return `Note ${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}.${p(d.getMinutes())}.md`;
};
async function newNote() {
  /** @type {ShelfItem} */
  const it = await api("POST", "/api/shelf", { kind: "doc", text: "", title: noteTitle() });
  shelfOpenIds.add(it.id);
  if (shelfOpen) void loadShelf();
  if (wide.matches) { setReview(true); show("term"); return editDoc(it.id); }
  return writeFull(it);
}
$("#shelfnote").onclick = (e) => {
  const b = /** @type {HTMLButtonElement} */ (e.currentTarget);
  b.disabled = true;
  void newNote().catch((err) => toast(errText(err) || "Could not make a note")).finally(() => { b.disabled = false; });
};

const projBar = h("div", { class: "projbar", hidden: "" });
const chatProject = () => (chatShell ? S.sessions.find((x) => x.name === S.attached)?.project || "" : "");
/** @param {ShelfItem} it @param {string} project */
const setMain = (it, project) => api("POST", `/api/shelf/${it.id}/main`, { project }).then(loadShelf, (err) => toast(errText(err)));
// The chat's project's main page: the newest link marked "Main for" it.
function renderProjBar() {
  const p = chatProject();
  const it = p ? shelfLive.filter((x) => x.kind === "link" && x.main && x.project === p).sort((a, b) => (b.main ?? 0) - (a.main ?? 0))[0] : undefined;
  projBar.hidden = !it;
  const key = it ? `${p} ${it.id} ${it.title} ${it.url}` : "";
  if (projBar.dataset.key === key) return;
  projBar.dataset.key = key;
  projBar.replaceChildren(...(it ? [h("span", { class: "projname", title: p }, p.split("/").pop()),
    h("a", { href: it.url, target: "_blank", rel: "noopener noreferrer", title: it.url }, it.title || it.url),
    h("button", { type: "button", "aria-label": "Not the main page any more", title: "Not the main page any more",
      onclick: () => void setMain(it, "") }, "×")] : []));
}
/** @param {ShelfItem} it */
function mainAct(it) {
  const p = chatProject();
  if (it.kind !== "link" || !p || (it.main && it.project === p)) return [];
  return [h("button", { type: "button", title: p, onclick: () => void setMain(it, p) }, `Main for ${p.split("/").pop()}`)];
}
/** @param {ShelfItem} it */
function docActs(it) {
  if (it.kind === "link") return [];
  const dl = h("button", { type: "button", onclick: () => void downloadItem(it, dl) }, "Download");
  if (!wide.matches) return [h("button", { type: "button", onclick: () => void readFull(it) }, "Open"), dl];
  if (it.kind !== "doc") return [dl];
  return [h("button", { type: "button", onclick: () => { setReview(true); show("term"); void openDoc(it.id); } }, "Review"), dl];
}
/** @param {ShelfItem} it */
const fileName = (it) => (it.file?.name || `${docTitle(it).replace(/[\\/:*?"<>|\n]+/g, " ").trim().slice(0, 80) || "shelf"}.md`);
/** @param {ShelfItem} it */
async function readFull(it) {
  const f = await fullItem(it);
  const pre = it.kind === "doc" ? h("pre", { class: "doctext" }, f.text) : h("div", { class: "cprose fullprose" });
  if (it.kind !== "doc") pre.innerHTML = markdown(f.text);
  const close = h("button", { type: "button", class: "ghost small", onclick: () => box.remove() }, "Close");
  const edit = isTextDoc(it) ? h("button", { type: "button", class: "ghost small", onclick: () => { box.remove(); writeFull({ ...it, text: f.text }); } }, "Edit") : "";
  const box = h("div", { class: "fullread" }, h("div", { class: "fullhead" }, h("span", {}, docTitle(it)), edit, close), pre);
  document.body.append(box);
}
// A text document's full-screen editor (phones; the reader's editor on a wide screen): Save (or Ctrl+S) keeps it
/** @param {ShelfItem} it */
function writeFull(it) {
  const ta = h("textarea", { class: "doceditor fulledit", spellcheck: "true", "aria-label": `Edit ${docTitle(it)}` });
  ta.value = it.text || "";
  let saved = ta.value;
  const save = async () => {
    saveBtn.disabled = true;
    try { await saveDocText(it, ta.value); saved = ta.value; it.text = saved; toast("Saved"); if (shelfOpen) void loadShelf(); }
    catch (err) { saveBtn.disabled = false; toast(errText(err) || "Could not save"); }
  };
  const saveBtn = h("button", { type: "button", class: "primary small", disabled: "", onclick: () => void save() }, "Save");
  const close = h("button", { type: "button", class: "ghost small" }, "Close");
  close.onclick = () => {
    if (ta.value !== saved && !confirmTwice(close, "Discard?")) return;
    box.remove();
  };
  ta.addEventListener("input", () => { saveBtn.disabled = ta.value === saved; });
  ta.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "s") return;
    e.preventDefault();
    if (!saveBtn.disabled) void save();
  });
  const box = h("div", { class: "fullread" }, h("div", { class: "fullhead" }, h("span", {}, docTitle(it)), saveBtn, close), ta);
  document.body.append(box);
  ta.focus();
  return box;
}
/** @param {ShelfItem} it @param {HTMLElement} b */
async function downloadItem(it, b) {
  const f = await fullItem(it), name = fileName(it);
  const textName = it.file?.name && !/\.(md|txt)$/i.test(name) ? `${name}.txt` : name;
  const file = it.file ? await fetch(docFileUrl(it)).then((r) => (r.ok ? r.blob() : null)).catch(() => null) : null;
  try {
    const where = await saveFile(file || new Blob([f.text], { type: "text/plain;charset=utf-8" }), file ? name : textName);
    if (where) { b.textContent = "Saved ✓"; toast(`Saved to ${where}`); }
  } catch (err) { toast(`Can't save (${errText(err)}): opened it instead`); void readFull(it); }
}
/** @param {Blob} blob @returns {Promise<string>} */
const base64Of = (blob) => new Promise((ok, bad) => {
  const rd = new FileReader();
  rd.onload = () => ok(typeof rd.result === "string" ? rd.result.split(",")[1] : "");
  rd.onerror = () => bad(rd.error ?? new Error("can't read the file"));
  rd.readAsDataURL(blob);
});
// Documents/Deck in the phone app, else a browser download; gives where it went ("" for a download).
/** @param {Blob} blob @param {string} name */
async function saveFile(blob, name) {
  const fs = window.Capacitor?.Plugins.Filesystem;
  if (fs) {
    await fs.writeFile({ path: `Deck/${name}`, data: await base64Of(blob), directory: "DOCUMENTS", recursive: true });
    return `Documents/Deck/${name}`;
  }
  const a = h("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  return "";
}

// ---- the board: structured responsive card dashboard (side split pane on PC, full view on phone) ----
/** @type {BoardCard[]} */
let boardCards = [];
let boardTick = 0, boardStamp = "", boardFilter = "all", boardLoadSeq = 0;
/** @type {Map<string, { deleted: number; until: number }>} */
const boardPending = new Map();
const BOARD_SETTLE_MS = 8000;
const boardSeen = () => Number(readKey("deck-board-seen") || 0);
const boardVisible = () => S.view === "board" || (S.view === "term" && S.pane.k === "board" && wide.matches);
/** @type {Record<BoardKind, number>} */
const KIND_ORDER = { alert: 0, status: 1, list: 2, link: 3, note: 4 };
/** @type {Record<BoardKind, string>} */
const KIND_LABEL = { alert: "Alert", status: "Status", list: "List", link: "Link", note: "Note" };
// "note" is every card that is not an alert or a status.
/** @param {BoardCard} c @param {string} f */
const matchesFilter = (c, f) => f === "all" || (f === "note" ? c.kind !== "alert" && c.kind !== "status" : c.kind === f);
const boardCardsStamp = () => JSON.stringify([boardFilter, ...boardCards.map((c) => [c.id, c.at, c.deleted ? 1 : 0, c.kind, c.title, c.text, c.url])]);
/** @param {number} n */
const countText = (n) => (n > 99 ? "99+" : String(n));
// A card removed or restored here keeps that state until the host's list agrees (another host's copy may answer
// first), for at most BOARD_SETTLE_MS after the host said yes; a refused change lets go at once.
/** @param {string} id @param {number} deleted */
function holdBoardDelete(id, deleted) {
  const entry = { deleted, until: Infinity };
  boardPending.set(id, entry);
  return (/** @type {boolean} */ ok) => {
    if (boardPending.get(id) !== entry) return;
    if (ok) entry.until = Date.now() + BOARD_SETTLE_MS;
    else boardPending.delete(id);
  };
}
/** @param {BoardCard[]} cards */
function applyPendingBoard(cards) {
  const now = Date.now();
  for (const [id, p] of boardPending) {
    const card = cards.find((c) => c.id === id);
    const agreed = !card || Boolean(card.deleted) === Boolean(p.deleted);
    if (p.until < now || (agreed && p.until < Infinity)) boardPending.delete(id);
    else if (card && !agreed) {
      if (p.deleted) card.deleted = p.deleted; else delete card.deleted;
    }
  }
  return cards;
}
/** @param {boolean} open */
function showNewCount(open) {
  const fresh = boardCards.filter((c) => !c.deleted && c.at > boardSeen()).length;
  $("#boardnew").hidden = !fresh || open;
  $("#boardnew").textContent = countText(fresh);
}
// Shut, the board is asked every fifth time.
async function loadBoard(now = false) {
  const open = boardVisible();
  if (!now && !open && boardTick++ % 5) return;
  const seq = ++boardLoadSeq;
  /** @type {BoardCard[] | null} */
  const fresh = await tryGet("/api/board", null);
  if (!fresh || seq !== boardLoadSeq) return;
  boardCards = applyPendingBoard(fresh);
  if (open) writeKey("deck-board-seen", String(Date.now() / 1000));
  showNewCount(open);
  if (open && boardCardsStamp() !== boardStamp) renderBoardAndBin();
}
function renderBoardAndBin() {
  renderBoard();
  if ($("#boardbin").open) renderBin();
}
const cardFrom = (/** @type {BoardCard} */ c) => (c.meta?.host && c.session ? `${c.meta.host}/${c.session}` : c.session || "");
const filterBtns = $("#boardfilters").querySelectorAll("button");
function renderBoard() {
  boardStamp = boardCardsStamp();
  const active = boardCards.filter((c) => !c.deleted);
  const binned = boardCards.length - active.length;
  $("#boardtrashn").hidden = !binned;
  $("#boardtrashn").textContent = countText(binned);
  for (const b of filterBtns) {
    const f = b.dataset.f ?? "all", on = f === boardFilter;
    const count = f === "all" ? 0 : active.filter((c) => matchesFilter(c, f)).length;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
    b.textContent = count ? `${b.dataset.label} ${count}` : b.dataset.label ?? "";
  }
  const shown = active.filter((c) => matchesFilter(c, boardFilter)).sort((a, b) => (KIND_ORDER[a.kind] - KIND_ORDER[b.kind]) || ((b.at || 0) - (a.at || 0)));
  $("#boardempty").hidden = shown.length > 0;
  $("#boardcards").replaceChildren(...shown.map(boardCard));
  markCutCards();
}
// a card with more text than fits fades at its end (a click reads it all); the pane's width changes what fits
function markCutCards() {
  for (const t of document.querySelectorAll("#boardcards .boardtext")) t.classList.toggle("cut", t.scrollHeight > t.clientHeight + 2);
}
new ResizeObserver(markCutCards).observe($("#boardcards"));
for (const b of filterBtns) {
  b.dataset.label = b.textContent?.trim();
  b.onclick = () => { boardFilter = b.dataset.f ?? "all"; boardStamp = ""; renderBoard(); };
}
// Removes (deleted: the time) or restores (0) a card at once; the host's answer settles it.
/** @param {BoardCard} c @param {number} deleted */
async function setCardDeleted(c, deleted) {
  const done = holdBoardDelete(c.id, deleted);
  boardLoadSeq++;
  const live = boardCards.find((x) => x.id === c.id) ?? c;
  if (deleted) live.deleted = deleted; else delete live.deleted;
  renderBoardAndBin();
  try {
    await api(deleted ? "DELETE" : "POST", deleted ? `/api/board/${c.id}` : `/api/board/${c.id}/restore`);
    done(true);
  } catch (e) {
    done(false);
    toast(errText(e));
  }
  await loadBoard(true);
}
function renderBin() {
  const gone = boardCards.filter((c) => c.deleted).sort((a, b) => (b.deleted ?? 0) - (a.deleted ?? 0));
  renderList($("#boardbinlist"), gone.map((c) => h("div", { class: "boardbinrow" },
    h("span", {}, c.title || (c.text || c.url || "").split("\n")[0].slice(0, 80) || "Card"),
    h("button", { type: "button", class: "ghost", onclick: () => void setCardDeleted(c, 0) }, "Restore"))), "Empty.");
}
$("#boardtrash").onclick = () => { renderBin(); $("#boardbin").showModal(); };
/** @param {BoardCard} c */
function boardRead(c) {
  $("#boardreadh").textContent = c.title || KIND_LABEL[c.kind];
  $("#boardreadbody").innerHTML = markdown(c.text || "");
  $("#boardread").showModal();
}
/** @param {string} text */
function mdDiv(text) {
  const d = h("div", { class: "cprose boardtext" });
  d.innerHTML = markdown(text);
  return d;
}
// A note's text: a click (not on a link or a selection) reads it whole.
/** @param {BoardCard} c @param {string} text */
function noteText(c, text) {
  const d = mdDiv(text);
  d.onclick = (e) => {
    if (!closestEl(e.target, "a, button, summary, details") && window.getSelection()?.isCollapsed !== false) boardRead(c);
  };
  return d;
}
/** @param {BoardCard} c @param {number} i */
async function tickItem(c, i) {
  await api("PUT", `/api/board/${c.id}`, { tick: i }).catch((e) => toast(errText(e)));
  await loadBoard(true);
}
/** @param {BoardCard} c @param {string} ln @param {number} i */
function listItem(c, ln, i) {
  const done = ln.startsWith("[x] ");
  return h("li", { class: done ? "done" : "" }, h("button", { type: "button", class: "boardtick", "aria-pressed": String(done),
    "aria-label": done ? "Untick" : "Tick", onclick: () => void tickItem(c, i) }),
  h("span", {}, done ? ln.slice(4) : ln));
}
/** @param {BoardCard} c */
function linkBody(c) {
  const url = c.url || "", host = URL.canParse(url) ? new URL(url).hostname.replace(/^www\./, "") : "";
  return [h("a", { class: "boardh", href: c.url, target: "_blank", rel: "noopener" }, c.title || host || url),
    c.title && host ? h("div", { class: "boardsub" }, host) : null, c.text ? mdDiv(c.text) : null];
}
/** @param {BoardCard} c @returns {(HTMLElement | null)[]} */
function cardBody(c) {
  const head = c.title ? h("div", { class: "boardh" }, c.title) : null;
  switch (c.kind) {
    case "link": return linkBody(c);
    case "list": return [head, h("ul", { class: "boardlist" }, ...(c.text || "").split("\n").map((ln, i) => (ln.trim() ? listItem(c, ln, i) : null)))];
    case "note": case "status": case "alert": return [head, c.text ? noteText(c, c.text) : null];
  }
}
// Who posted it: a button that opens the session, while it is there.
/** @param {BoardCard} c */
function cardFoot(c) {
  const from = cardFrom(c);
  if (!from) return null;
  const s = S.sessions.find((x) => x.name === from), label = s?.title || s?.label || realName(from);
  return h("div", { class: "boardfoot" }, h("button", { type: "button", class: "boardfrom", disabled: s ? null : "",
    title: s ? `${label} · ${hostOf(from)}: open session` : `${from} (ended)`,
    onclick: () => { openSession(from); if (!wide.matches) show("term"); } }, label));
}
/** @param {BoardCard} c */
function boardCard(c) {
  const remove = h("button", { type: "button", class: "boardx", "aria-label": "Remove card", title: "Remove (restorable from Trash for 30 days)",
    onclick: (/** @type {MouseEvent} */ e) => { e.stopPropagation(); void setCardDeleted(c, Date.now() / 1000); } }, "×");
  const top = h("div", { class: "boardtop" }, h("span", { class: `boardkind k-${c.kind}` }, KIND_LABEL[c.kind]),
    c.at ? h("span", { class: "boardage" }, since(c.at)) : null, remove);
  return h("article", { class: `boardcard k-${c.kind}`, "data-id": c.id }, top, ...cardBody(c), cardFoot(c));
}
let boardType = "note";
/** @param {string} k */
function setBoardType(k) {
  boardType = k;
  for (const b of $("#boardftype").querySelectorAll("button")) b.classList.toggle("on", b.dataset.k === k);
  $("#boardfurl").hidden = k !== "link";
  $("#boardftext").hidden = k === "link";
  $("#boardftitle").placeholder = k === "list" ? "List name" : "Title (optional)";
  $("#boardftext").placeholder = k === "list" ? "One item per line" : "Note (Markdown)";
  (k === "link" ? $("#boardfurl") : $("#boardftext")).focus();
}
for (const b of $("#boardftype").querySelectorAll("button")) b.onclick = () => setBoardType(b.dataset.k ?? "note");
$("#boardadd").onclick = () => {
  $("#boardform").reset(); $("#boardferr").textContent = "";
  $("#boardnew-dlg").showModal(); setBoardType(boardType);
};
$("#boardfcancel").onclick = () => $("#boardnew-dlg").close();
// A list's items are its lines, trimmed, without blank ones.
function newCard() {
  const kind = boardType, title = $("#boardftitle").value, text = $("#boardftext").value;
  if (kind === "link") return { kind, title, url: $("#boardfurl").value.trim() };
  return { kind, title, text: kind === "list" ? text.split("\n").map((l) => l.trim()).filter(Boolean).join("\n") : text };
}
async function postCard() {
  try {
    await api("POST", "/api/board", newCard());
    $("#boardnew-dlg").close();
    void loadBoard(true);
  } catch (err) { $("#boardferr").textContent = errText(err); }
}
$("#boardform").onsubmit = (e) => { e.preventDefault(); void postCard(); };

export { DOCX, addDoc, downloadItem, fullItem, loadBoard, loadShelf, projBar, renderProjBar, saveFile, saveTurn, shelfLive, shelfOpen, shortPath };
