// ---- the shelf: saved turns/docs beside the chat, and the global Board ----
import {
  $, AGENT_NAME, api, attached, boardOn, chat2On, chatView, confirmTwice, copyText, fit, h, hostOf, pluginsOn, popMenu, prefs,
  realName, renderList, reviewOn, sessions, since, startPointerDrag, toast, trashIcon, uiZoom, view, wide,
} from "./01-core.js";
import { screenOn, show } from "./02-prefs.js";
import { padOpen } from "./04-pad.js";
import { openSession } from "./06-terminal.js";
import { chat2Name, chatShell, toolArg } from "./07-chat.js";
import { chatMarkdown } from "./08-markdown.js";
import { attachFromShelf, insertSkillIntoChat, invalidateSlashSkills } from "./09-composer.js";
import { docFileUrl, docTitle, editDoc, isTextDoc, openDoc, openLink, openSkillReview, saveDocText, setReview } from "./11-review.js";
import { saveSetting } from "./13-settings.js";

function turnText(n, kind, v = chatView) {
  const box = v.box, out = [], nl = kind === "nl";
  let head = box.querySelector(`.cturn[data-for="${n}"]`)?.previousElementSibling;
  while (head && !head.matches(".cmsg.user")) head = head.previousElementSibling;
  const asked = head?.querySelector("span")?.textContent || "";
  if (!nl && asked) out.push(`**${head.matches(".cpeer") ? head.querySelector(".cfrom").textContent : "You"}:** ${asked}`);
  for (const el of box.querySelectorAll(`:scope > [data-turn="${n}"]`)) {
    if (el.blocks) {
      for (const b of el.blocks) {
        if (b.kind === "text" && b.text?.trim()) out.push(b.text.trim());
        else if (b.kind === "tool" && !nl) {
          const o = v.tools.get(b.id)?.querySelector(".cout"), res = (o?.dataset.raw ?? o?.textContent ?? "").trim();
          out.push(`**${b.name}** \`${toolArg(b.args || {}).replace(/`/g, "'").slice(0, 300)}\`` +
            (res ? `\n\`\`\`\n${res.length > 4000 ? `${res.slice(0, 4000)}\n…` : res}\n\`\`\`` : ""));
        }
      }
    } else if (el.matches(".cmsg.agent")) {
      const raw = [...el.children].map((c) => c._raw ?? c.textContent).join("\n\n").trim();
      if (raw) out.push(raw);
    }
    else if (!nl && el.matches(".cnote, .cask")) out.push(`*${el.querySelector(".cprose")?.textContent || el.textContent}*`);
  }
  return { text: out.join("\n\n"), title: asked.split("\n")[0].slice(0, 120) };
}
async function saveTurn(n, kind, btn, v = chatView) {
  const { text, title } = turnText(n, kind, v);
  try {
    const model = (v === chatView ? ($("#agentbar")?.dataset.model || $("#agentbar .model")?.textContent) : (v?.lastStatus?.parts?.[0])) || "";
    await api("POST", "/api/shelf", { kind, text, title, session: v.name, model });
    btn.textContent = "Saved ✓";
    loadShelf();
  } catch (e) { btn.textContent = `Failed: ${e.message}`; }
}
let shelfOpen = !matchMedia("(max-width: 700px)").matches;
try { const s = localStorage.getItem("deck-shelf"); if (s) shelfOpen = s === "open"; } catch { /* default */ }
let shelfLive = [], shelfTrashOpen = false, shelfSeq = 0, shelfDeferred = false, shelfDragging = false;
const shelfOpenIds = new Set();
async function fullItem(it) {
  if (!it?.cut) return it;
  try { return await api("GET", `/api/shelf/${it.id}`); } catch { return it; }
}
async function loadShelf() {
  const shelf = $("#shelf");
  if (pluginsOn && !wide.matches) shelf.classList.remove("shut");
  else if (!screenOn && !boardOn) shelf.classList.toggle("shut", !shelfOpen);
  $("#shelfagents").checked = !!prefs.shelfagents;
  if (shelfDragging || $("#shelflist input:focus")) { shelfDeferred = true; return; }
  const seq = ++shelfSeq;
  let items = [];
  try { items = await api("GET", "/api/shelf"); } catch { return; }
  if (seq !== shelfSeq) return;
  if (shelfDragging || $("#shelflist input:focus")) { shelfDeferred = true; return; }
  const live = shelfLive = items.filter((it) => !it.deleted), trash = items.filter((it) => it.deleted);
  const folders = new Set(live.filter((it) => it.kind === "folder").map((it) => it.id));
  const act = (label, method, path) => h("button", { type: "button", onclick: async () => {
    await api(method, path).catch(() => {});
    loadShelf();
  } }, label);
  const bin = (it) => {
    let armed = 0;
    const b = h("button", { type: "button", class: "shelfdel", "aria-label": "Delete", onclick: (e) => {
      e.preventDefault(); e.stopPropagation();
      if (armed) { clearTimeout(armed); api("DELETE", `/api/shelf/${it.id}`).catch(() => {}).then(loadShelf); return; }
      b.classList.add("armed");
      armed = setTimeout(() => { armed = 0; b.classList.remove("armed"); }, 3000);
    } }, trashIcon());
    return b;
  };
  const keepOpen = (el, it) => {
    el.open = shelfOpenIds.has(it.id);
    el.addEventListener("toggle", () => { if (el.open) shelfOpenIds.add(it.id); else shelfOpenIds.delete(it.id); });
  };
  const card = (it, ...acts) => {
    const body = h("div", { class: "cprose" });
    const el = h("details", { class: `shelfitem kind-${it.kind || "turn"}`, "data-id": it.id },
      h("summary", {}, it.deleted ? null : bin(it),
        h("span", { class: "shelfglyph", "aria-hidden": "true" }),
        h("span", { class: "shelftitle" }, it.title || it.text.split("\n")[0].slice(0, 120)),
        it.kind === "link" ? h("a", { class: "shelfopen", href: it.url, target: "_blank", rel: "noopener noreferrer", title: it.url,
          "aria-label": "Open page", onclick: (e) => e.stopPropagation() }, "↗") : null,
      ),
      h("div", { class: "shelfacts" }, ...acts), body, metaBox(it));
    const fill = async () => {
      if (!el.open || body.innerHTML) return;
      if (it.kind === "doc") return body.append(h("pre", { class: "doctext" }, it.text.slice(0, 3000) + (it.cut ? "\n…" : "")));
      const f = await fullItem(it);
      if (body.innerHTML) return;
      body.innerHTML = chatMarkdown(f.text);
      if (it.kind === "link") body.prepend(h("a", { class: "shelfurl", href: it.url, target: "_blank", rel: "noopener noreferrer" }, it.url));
    };
    el.addEventListener("toggle", fill);
    if (!it.deleted) { keepOpen(el, it); fill(); }
    if (!it.deleted && it.kind !== "link") el.firstChild.addEventListener("dblclick", (e) => {
      if (!reviewOn || e.target.closest(".shelfdel, .shelfopen")) return;
      getSelection()?.removeAllRanges();
      openDoc(it.id);
    });
    return el;
  };
  const copy = (it) => h("button", { type: "button", onclick: (e) => {
    fullItem(it).then((f) => copyText(it.kind === "link" ? it.url : f.text)).then(() => { e.target.textContent = "Copied ✓"; }, () => { e.target.textContent = "Can't copy"; });
  } }, "Copy");
  const folder = (f) => {
    const kids = live.filter((it) => it.folder === f.id);
    const name = h("input", { class: "shelfname", value: f.title || "Folder", hidden: "", "aria-label": "Folder name" });
    let saved = false;
    const save = () => {
      if (saved) return;
      saved = true;
      api("POST", `/api/shelf/${f.id}/rename`, { title: name.value }).catch(() => {}).then(loadShelf);
    };
    name.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); if (e.key === "Escape") { saved = true; loadShelf(); } });
    name.addEventListener("blur", save);
    const el = h("details", { class: "shelfitem shelffolder", "data-id": f.id },
      h("summary", {}, bin(f), h("span", { class: "shelftitle" }, f.title || "Folder"), h("span", { class: "shelfcount" }, ` ${kids.length}`)),
      name, ...kids.map((it) => card(it, copy(it), ...docActs(it), ...mainAct(it))),
      h("div", { class: "shelfacts" }, h("button", { type: "button", onclick: () => { name.hidden = false; name.focus(); name.select(); } }, "Rename"),
        h("button", { type: "button", onclick: async (e) => {
          const b = e.target;
          b.disabled = true; b.textContent = "Naming…";
          try { await api("POST", `/api/shelf/${f.id}/autoname`); loadShelf(); }
          catch (err) { b.disabled = false; b.textContent = "Autoname"; toast(err.message); }
        } }, "Autoname")));
    keepOpen(el, f);
    return el;
  };
  const can = trash.length ? h("details", { class: "shelftrash", ontoggle: (e) => { shelfTrashOpen = e.target.open; } },
    h("summary", {}, trashIcon(), ` Trash (${trash.length})`),
    ...trash.map((it) => card(it, act("Restore", "POST", `/api/shelf/${it.id}/restore`),
      act("Delete forever", "DELETE", `/api/shelf/${it.id}?forever=1`)))) : null;
  if (can) can.open = shelfTrashOpen;
  renderDeckFiles();
  const listEl = $("#shelflist"), keepScroll = listEl.scrollTop;
  listEl.replaceChildren(
    ...live.filter((it) => !it.folder || !folders.has(it.folder)).map((it) => it.kind === "folder" ? folder(it) : card(it, copy(it), ...docActs(it), ...mainAct(it))),
    ...(can ? [can] : []));
  listEl.scrollTop = keepScroll;
  renderProjBar();
}

// ---- Deck files (AGENTS, Skills) ----
const deckFilesOpen = new Set();
try { for (const k of JSON.parse(localStorage.getItem("deck-files-open") || "[]")) deckFilesOpen.add(k); } catch { /* none */ }
let deckSkills = null;
function deckFold(key, cls, head, kids) {
  const el = h("details", { class: cls }, h("summary", {}, ...head), ...kids);
  el.open = deckFilesOpen.has(key);
  el.addEventListener("toggle", () => {
    if (el.open === deckFilesOpen.has(key)) return;
    if (el.open) deckFilesOpen.add(key); else deckFilesOpen.delete(key);
    try { localStorage.setItem("deck-files-open", JSON.stringify([...deckFilesOpen])); } catch { /* fine */ }
    if (key === "deck" && el.open && !deckSkills) loadDeckFiles();
  });
  return el;
}
async function loadDeckFiles() {
  try { deckSkills = await api("GET", "/api/skills"); } catch { deckSkills = { skills: [], notes: { files: [] }, error: true }; }
  renderDeckFiles();
  renderSkillShelf();
}
async function openSkillFile(path) {
  const id = `skill:${path}`;
  if (wide.matches) { setReview(true); show("term"); return openDoc(id); }
  try {
    const { text } = await api("GET", `/api/skills/file?path=${encodeURIComponent(path)}`);
    const label = path.startsWith("@notes/") ? path.slice(7) : path;
    readFull({ id, kind: "doc", title: label, text });
  } catch (e) { toast(e.message); }
}
function renderDeckFiles() {
  const box = $("#deckfiles");
  if (deckFilesOpen.has("deck") && !deckSkills) { loadDeckFiles(); return; }
  const noteList = deckSkills?.notes?.files || [];
  const noteFile = (f) => h("button", { type: "button", class: "dfile", title: f, onclick: () => openSkillFile(`@notes/${f}`) },
    h("span", { class: "dfdir" }, f.includes("/") ? f.slice(0, f.lastIndexOf("/") + 1) : ""), f.split("/").pop());
  const agents = deckFold("agents", "dsub",
    [h("span", { class: "dfoldname" }, "AGENTS"), h("span", { class: "dcount" }, deckSkills ? String(noteList.length) : "")],
    [deckSkills?.notes?.path ? h("div", { class: "dpath", title: deckSkills.notes.path }, shortPath(deckSkills.notes.path)) : null,
      ...(deckSkills?.error ? [h("div", { class: "dnone" }, "Couldn't read the notes folder")]
        : noteList.length ? noteList.map(noteFile) : deckSkills ? [h("div", { class: "dnone" }, "No AGENTS.md (DECK_NOTES)")] : [])]);
  const disabledSet = new Set(prefs.disabled_skills || []);
  const isSkillDisabled = (s) => disabledSet.has(s.name) || Boolean(s.disabled && !Array.isArray(prefs.disabled_skills));
  const list = deckSkills?.skills || [];
  const file = (s, f) => h("button", { type: "button", class: "dfile", title: `${s.name}/${f}`, onclick: () => openSkillFile(`${s.name}/${f}`) },
    h("span", { class: "dfdir" }, f.includes("/") ? f.slice(0, f.lastIndexOf("/") + 1) : ""), f.split("/").pop());
  const skill = (s) => {
    const off = isSkillDisabled(s);
    const el = deckFold(`skill:${s.name}`, `dskill${off ? " disabled" : ""}`,
      [h("span", { class: "dname" }, s.name), off ? h("span", { class: "skbadge" }, "off") : null, h("span", { class: "dcount" }, String(s.files.length))],
      [s.description ? h("div", { class: "ddesc", title: s.description }, s.description) : null, ...s.files.map((f) => file(s, f))]);
    const mainPath = `${s.name}/${(s.files || []).includes("SKILL.md") ? "SKILL.md" : (s.files?.[0] || "SKILL.md")}`;
    el.querySelector("summary")?.addEventListener("contextmenu", (e) => skillContextMenu(e, s, mainPath));
    return el;
  };
  const skills = deckFold("skills", "dsub",
    [h("span", { class: "dfoldname" }, "Skills"), h("span", { class: "dcount" }, deckSkills ? String(list.length) : "")],
    [deckSkills?.path ? h("div", { class: "dpath", title: deckSkills.path }, shortPath(deckSkills.path)) : null,
      ...(deckSkills?.error ? [h("div", { class: "dnone" }, "Couldn't read the skills folder")]
        : list.length ? list.map(skill) : deckSkills ? [h("div", { class: "dnone" }, "No skills (DECK_SKILLS)")] : [])]);
  const reload = h("button", { type: "button", class: "dreload", "aria-label": "Read again", title: "Read the folders again",
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); deckSkills = null; deckFilesOpen.add("deck"); loadDeckFiles(); } }, "↻");
  box.replaceChildren(deckFold("deck", "deckarea", [h("span", { class: "dglyph", "aria-hidden": "true" }), h("span", { class: "dtitle" }, "Deck files"), reload], [agents, skills]));
}

// ---- Skill shelf (#skillshelf, PC Chat view): drag a skill into either chat to insert /skill, double-click to view & edit ----
let skillShelfOpen = false;
try { skillShelfOpen = localStorage.getItem("deck-skill-shelf") === "open"; } catch { /* default shut */ }
const skillShelfExpanded = new Set();
let skillShelfQuery = "";
const disabledSkillsSet = () => new Set(Array.isArray(prefs.disabled_skills) ? prefs.disabled_skills
  : (deckSkills?.skills || []).filter((x) => x.disabled).map((x) => x.name));
async function toggleSkillDisabled(name, disable) {
  const cur = new Set(disabledSkillsSet());
  if (disable) cur.add(name); else cur.delete(name);
  const next = [...cur].sort();
  if (deckSkills?.skills) {
    for (const s of deckSkills.skills) if (s.name === name) s.disabled = disable;
  }
  invalidateSlashSkills();
  try {
    await saveSetting({ disabled_skills: next });
    toast(disable ? `Disabled ${name}` : `Enabled ${name}`);
  } catch (e) {
    toast(e.message || "Could not update skill");
  }
  renderSkillShelf();
  renderDeckFiles();
}
function skillContextMenu(e, s, filePath) {
  e.preventDefault();
  e.stopPropagation();
  const off = disabledSkillsSet().has(s.name);
  popMenu(e.clientX, e.clientY, (item) => [
    ...(!off ? [
      item(`Insert /${s.name} into chat`, () => insertSkillIntoChat(s.name, "main")),
      ...(chat2On && chat2Name ? [item(`Insert /${s.name} into side chat`, () => insertSkillIntoChat(s.name, "chat2"))] : []),
    ] : []),
    item("Open & edit", () => (wide.matches ? openSkillReview(filePath) : openSkillFile(filePath))),
    item(off ? "Enable" : "Disable", () => toggleSkillDisabled(s.name, !off)),
  ]);
}
function renderSkillShelf() {
  const aside = $("#skillshelf"), listEl = $("#skillshelflist");
  if (!aside || !listEl) return;
  aside.classList.toggle("shut", !skillShelfOpen);
  if (skillShelfOpen && !deckSkills) {
    listEl.replaceChildren(h("div", { class: "skempty" }, "Loading skills…"));
    loadDeckFiles();
    return;
  }
  const offSet = disabledSkillsSet();
  const all = deckSkills?.skills || [];
  const q = skillShelfQuery.trim().toLowerCase();
  const matched = (q
    ? all.filter((s) => `${s.name} ${s.description || ""} ${(s.files || []).join(" ")}`.toLowerCase().includes(q))
    : [...all]).sort((a, b) => (offSet.has(a.name) ? 1 : 0) - (offSet.has(b.name) ? 1 : 0) || a.name.localeCompare(b.name));
  if (deckSkills?.error) {
    listEl.replaceChildren(h("div", { class: "skempty" }, "Couldn't read the skills folder"));
    return;
  }
  if (!matched.length) {
    listEl.replaceChildren(h("div", { class: "skempty" }, all.length ? "No matching skills" : "No skills (DECK_SKILLS)"));
    return;
  }
  listEl.replaceChildren(...matched.map((s) => {
    const off = offSet.has(s.name);
    const files = s.files || ["SKILL.md"];
    const hasExtra = files.length > 1;
    const isOpen = skillShelfExpanded.has(s.name) || Boolean(q && files.some((f) => f.toLowerCase().includes(q)));
    const mainPath = `${s.name}/${files.includes("SKILL.md") ? "SKILL.md" : files[0]}`;
    const tog = h("button", {
      type: "button",
      class: `sktog${hasExtra ? "" : " empty"}`,
      "aria-label": isOpen ? "Collapse files" : "Expand files",
      "aria-expanded": String(isOpen),
      onclick: (e) => {
        e.stopPropagation();
        if (skillShelfExpanded.has(s.name)) skillShelfExpanded.delete(s.name);
        else skillShelfExpanded.add(s.name);
        renderSkillShelf();
      },
    }, isOpen ? "▾" : "▸");
    const row = h("div", {
      class: "skrow",
      "data-skill": s.name,
      "data-path": mainPath,
      title: `${s.name}${off ? " (disabled)" : ""}${s.description ? ` — ${s.description}` : ""}\nDrag to a chat to insert /${s.name}, double-click to view & edit, right-click for menu`,
      ondblclick: (e) => {
        if (e.target.closest(".sktog")) return;
        e.preventDefault();
        openSkillReview(mainPath);
      },
      oncontextmenu: (e) => skillContextMenu(e, s, mainPath),
    },
      tog,
      h("span", { class: "skinfo" },
        h("span", { class: "skheadrow" },
          h("span", { class: "skname" }, s.name),
          off ? h("span", { class: "skbadge" }, "disabled") : null),
        s.description ? h("span", { class: "skdesc" }, s.description) : null));
    const subFiles = isOpen && hasExtra
      ? h("div", { class: "skfiles" }, ...files.map((f) => h("button", {
        type: "button",
        class: "skfile",
        "data-skill": s.name,
        "data-path": `${s.name}/${f}`,
        title: `${s.name}/${f}\nDrag to a chat to insert /${s.name}, double-click to view & edit, right-click for menu`,
        ondblclick: (e) => { e.preventDefault(); openSkillReview(`${s.name}/${f}`); },
        oncontextmenu: (e) => skillContextMenu(e, s, `${s.name}/${f}`),
      }, f)))
      : null;
    return h("div", { class: `skitem${off ? " disabled" : ""}`, "data-skill": s.name }, row, subFiles);
  }));
}
$("#skillshelfhead")?.addEventListener("click", () => {
  skillShelfOpen = !skillShelfOpen;
  try { localStorage.setItem("deck-skill-shelf", skillShelfOpen ? "open" : "shut"); } catch { /* fine */ }
  renderSkillShelf();
  fit?.fit();
});
$("#skillshelfreload")?.addEventListener("click", () => {
  deckSkills = null;
  loadDeckFiles();
});
$("#skillshelfq")?.addEventListener("input", (e) => {
  skillShelfQuery = e.target.value;
  renderSkillShelf();
});
if ($("#skillshelflist")) {
  const beginSkillDrag = (st) => {
    st.el.classList.add("dragging");
    st.ghost = h("div", { class: "shelfghost" }, `/${st.skill}`);
    document.body.append(st.ghost);
    navigator.vibrate?.(15);
  };
  startPointerDrag($("#skillshelflist"), {
    holdMs: 300, dist: 6, waitMove: true,
    allowClick: (t) => Boolean(t.closest?.(".sktog")),
    onDown(e) {
      const hit = e.target.closest?.(".skfile, .skrow");
      if (!hit || e.target.closest?.(".sktog")) return null;
      return { target: hit, el: hit.closest(".skitem") || hit, skill: hit.dataset.skill, path: hit.dataset.path, drop: null, ghost: null };
    },
    immediate: (_, e) => e.pointerType === "mouse",
    onHold: beginSkillDrag,
    onStart: beginSkillDrag,
    onMove(st, e) {
      st.ghost.style.transform = `translate(${e.clientX / uiZoom() + 12}px, ${e.clientY / uiZoom() - 14}px)`;
      clearDropMarks();
      const under = document.elementFromPoint(e.clientX, e.clientY);
      if (under?.closest("#docpane")) {
        st.drop = { reader: true };
        $("#docpane").classList.add("dropchat");
      } else if (under?.closest("#chat2pane")) {
        st.drop = { chat: "chat2" };
        $("#chat2pane").classList.add("dropchat");
      } else if (under?.closest("#term.chat") && !under.closest("#skillshelf")) {
        st.drop = { chat: "main" };
        $("#term").classList.add("dropchat");
      } else {
        st.drop = null;
      }
    },
    onCancel(st) {
      st.el.classList.remove("dragging");
      st.ghost?.remove();
      clearDropMarks();
    },
    onEnd(st) {
      st.el.classList.remove("dragging");
      st.ghost?.remove();
      clearDropMarks();
      if (!st.moved || !st.drop) return;
      if (st.drop.reader) openSkillReview(st.path);
      else if (st.drop.chat) insertSkillIntoChat(st.skill, st.drop.chat);
    },
  });
  renderSkillShelf();
}

const shortPath = (p) => (p || "").replace(/\\/g, "/").replace(/^(\/home\/[^/]+|\/Users\/[^/]+|[A-Za-z]:\/Users\/[^/]+|\/[a-z]\/Users\/[^/]+)(?=\/|$)/, "~")
  .split("/").slice(-2).join("/");
const when = (t) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
function metaLine(it) {
  const m = it.meta || {};
  return [m.model || AGENT_NAME[m.agent] || m.agent, shortPath(m.folder), m.host, it.at && when(it.at)].filter(Boolean).join(" · ");
}
function metaBox(it) {
  const m = it.meta;
  if (!m) return null;
  const rows = [["Host", m.host], ["Agent", AGENT_NAME[m.agent] || m.agent], ["Model", m.model], ["Tab", m.title || m.label],
    ["Folder", m.folder], ["Session", m.session], ["Started", m.started && when(m.started)],
    ["Conversation", m.conversation], ["Saved", it.at && when(it.at)]].filter(([, v]) => v);
  return h("details", { class: "shelfmeta" }, h("summary", {}, metaLine(it)),
    h("dl", { class: "shelfmetafull" }, ...rows.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])));
}

// Dragging on the shelf via shared pointer-drag helper.
const clearDropMarks = () => document.querySelectorAll(".drop-before, .drop-after, .drop-into, .drop-end, .dropchat")
  .forEach((x) => x.classList.remove("drop-before", "drop-after", "drop-into", "drop-end", "dropchat"));
let shelfDragEnd = 0;
{
  const beginShelf = (st) => {
    shelfDragging = true;
    st.el.classList.add("dragging");
    st.ghost = h("div", { class: "shelfghost" }, st.bar.querySelector(".shelftitle")?.textContent || "Item");
    document.body.append(st.ghost);
    navigator.vibrate?.(15);
  };
  startPointerDrag($("#shelflist"), {
    holdMs: 350, dist: 8, waitMove: true,
    allowClick: (t) => !!t.closest?.(".shelfopen"),
    onDown(e) {
      const bar = e.target.closest("summary"), el = bar?.parentElement;
      if (!el?.dataset.id || el.closest(".shelftrash") || e.target.closest(".shelfdel, .shelfopen")) return null;
      return { target: bar, el, bar, id: el.dataset.id, drop: null, ghost: null };
    },
    immediate: (_, e) => e.pointerType === "mouse",
    onHold: beginShelf,
    onStart: beginShelf,
    onMove(st, e) {
      st.ghost.style.transform = `translate(${e.clientX / uiZoom() + 12}px, ${e.clientY / uiZoom() - 14}px)`;
      shelfTarget(st, e.clientX, e.clientY);
      const list = $("#shelflist"), r = list.getBoundingClientRect();
      if (e.clientY < r.top + 30) list.scrollTop -= 10; else if (e.clientY > r.bottom - 30) list.scrollTop += 10;
    },
    onCancel(st) {
      shelfDragging = false;
      st.el.classList.remove("dragging");
      st.ghost?.remove();
      clearDropMarks();
      if (shelfDeferred) { shelfDeferred = false; loadShelf(); }
    },
    onEnd(st) {
      shelfDragging = false;
      if (st.moved || st.held) shelfDragEnd = Date.now();
      st.el.classList.remove("dragging");
      st.ghost?.remove();
      clearDropMarks();
      if (!st.moved) { if (shelfDeferred) { shelfDeferred = false; loadShelf(); } return; }
      if (!st.drop) { if (shelfDeferred) { shelfDeferred = false; loadShelf(); } return; }
      if (st.drop.reader) {
        const it = shelfLive.find((x) => x.id === st.id);
        if (it?.kind === "link") openLink(it.url); else { if (!reviewOn) setReview(true); openDoc(st.id); }
      }
      else if (st.drop.chat) attachFromShelf(st.id);
      else shelfMove(st.id, st.drop.id, st.drop.zone);
      if (shelfDeferred) { shelfDeferred = false; loadShelf(); }
    },
  });
}
$("#shelflist").addEventListener("contextmenu", (e) => { if (e.target.closest("summary")) e.preventDefault(); });

function shelfTarget(d, x, y) {
  clearDropMarks();
  const under = document.elementFromPoint(x, y);
  if (under?.closest("#docpane")) {
    d.drop = { reader: true };
    $("#docpane").classList.add("dropchat");
    return;
  }
  if (under?.closest("#term.chat") && !under.closest("#shelf")) {
    d.drop = { chat: true };
    $("#term").classList.add("dropchat");
    return;
  }
  let t = under?.closest("#shelflist details[data-id]");
  if (t?.closest(".shelftrash") || t === d.el || d.el.contains(t)) t = null;
  const dragFolder = d.el.classList.contains("shelffolder");
  if (t && dragFolder && t.parentElement.closest(".shelffolder")) t = t.parentElement.closest(".shelffolder");
  d.drop = null;
  if (!t) {
    if (under?.closest("#shelflist") && !under.closest(".shelftrash") && !dragFolder) {
      d.drop = { id: null, zone: "end" };
      $("#shelflist").classList.add("drop-end");
    }
    return;
  }
  const r = t.querySelector("summary").getBoundingClientRect(), inFolder = !!t.parentElement.closest(".shelffolder");
  const canInto = !dragFolder && !inFolder;
  const zone = canInto && y > r.top + r.height * .25 && y < r.bottom - r.height * .25 ? "into"
    : y < r.top + r.height / 2 ? "before" : "after";
  d.drop = { id: t.dataset.id, zone };
  t.classList.add(`drop-${zone}`);
}

function shelfMove(id, targetId, zone) {
  const live = shelfLive, folders = new Set(live.filter((x) => x.kind === "folder").map((x) => x.id));
  const top = live.filter((x) => !x.folder || !folders.has(x.folder))
    .map((x) => ({ x, kids: x.kind === "folder" ? live.filter((k) => k.folder === x.id) : null }));
  let node = null;
  for (const [i, n] of top.entries()) {
    if (n.x.id === id) { node = top.splice(i, 1)[0]; break; }
    const k = n.kids?.findIndex((c) => c.id === id) ?? -1;
    if (k >= 0) { node = { x: n.kids.splice(k, 1)[0], kids: null }; break; }
  }
  if (!node) return;
  const made = [];
  const ti = top.findIndex((n) => n.x.id === targetId);
  if (zone === "end") top.push(node);
  else if (ti >= 0) {
    const t = top[ti];
    if (zone === "into" && t.kids) t.kids.push(node.x);
    else if (zone === "into") {
      const f = { id: `f${Math.random().toString(16).slice(2, 11)}`, kind: "folder", title: "Folder" };
      made.push({ id: f.id, title: f.title });
      top.splice(ti, 1, { x: f, kids: [t.x, node.x] });
    } else top.splice(zone === "after" ? ti + 1 : ti, 0, node);
  } else {
    const p = top.find((n) => n.kids?.some((c) => c.id === targetId));
    if (!p || node.kids) return;
    const k = p.kids.findIndex((c) => c.id === targetId);
    p.kids.splice(zone === "before" ? k : k + 1, 0, node.x);
  }
  const order = top.flatMap((n) => [{ id: n.x.id }, ...(n.kids || []).map((c) => ({ id: c.id, folder: n.x.id }))]);
  if (made.length) shelfOpenIds.add(made[0].id);
  api("POST", "/api/shelf-arrange", { order, folders: made }).catch(() => {}).then(loadShelf);
}
$("#shelfhead").onclick = () => {
  shelfOpen = !shelfOpen;
  try { localStorage.setItem("deck-shelf", shelfOpen ? "open" : "shut"); } catch { /* fine */ }
  $("#shelf").classList.toggle("shut", !shelfOpen);
  if (shelfOpen) loadShelf();
};
$("#shelf").addEventListener("click", (e) => {
  if (wide.matches || pluginsOn || !shelfOpen || Date.now() - shelfDragEnd < 500) return;
  if (e.target === $("#shelf") || e.target === $("#shelflist")) $("#shelfhead").click();
});
document.addEventListener("click", (e) => {
  if (wide.matches || e.target.closest("dialog, #tabmenu, .fullread")) return;
  let shut = false;
  if (padOpen && !e.target.closest("#padcol")) { $("#padhead").click(); shut = true; }
  if (!pluginsOn && shelfOpen && !e.target.closest("#shelf") && Date.now() - shelfDragEnd >= 500) { $("#shelfhead").click(); shut = true; }
  if (shut) { e.preventDefault(); e.stopPropagation(); }
}, true);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && chatView) loadShelf(); });
$("#shelfagents").onchange = (e) => saveSetting({ shelfagents: e.target.checked });

// ---- documents ----
const isPdf = (f) => f.type === "application/pdf" || /\.pdf$/i.test(f.name);
const DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
const isDocx = (f) => f.type === DOCX || /\.docx$/i.test(f.name);
async function addDoc(file) {
  const data = new Uint8Array(await file.arrayBuffer());
  if (data.length > 30 * 1024 * 1024) throw new Error(`${file.name}: too big (30 MB at most)`);
  const type = isPdf(file) ? "application/pdf" : isDocx(file) ? DOCX : file.type.startsWith("text/") ? file.type : "text/plain";
  let text = isPdf(file) || isDocx(file) ? `(${file.name})` : new TextDecoder().decode(data);
  if (!text.trim()) text = `(${file.name})`;
  if (text.length > 2000000) text = `${text.slice(0, 2000000)}\n\n(cut: too long)`;
  const it = await api("POST", "/api/shelf", { kind: "doc", text, title: file.name });
  try {
    return await api("PUT", `/api/shelf/${it.id}/file?name=${encodeURIComponent(file.name)}&type=${encodeURIComponent(type)}`, data);
  } catch (e) {
    await api("DELETE", `/api/shelf/${it.id}?forever=1`).catch(() => {});
    throw e;
  }
}
$("#docfile").onchange = async (e) => {
  const files = [...e.target.files];
  e.target.value = "";
  let last = null;
  for (const f of files) {
    try { toast(`Reading ${f.name}…`); last = await addDoc(f); }
    catch (err) { toast(err.message || `${f.name}: couldn't read it`); }
  }
  if (shelfOpen) loadShelf();
  if (last) { toast(files.length > 1 ? `${files.length} files on the shelf` : `${last.title} is on the shelf`); if (reviewOn) openDoc(last.id); }
};
$("#shelffile").onclick = () => $("#docfile").click();
// + Note: a new empty Markdown document on the shelf, opened to write in: the reader's editor on a wide screen, a full
// screen editor on a phone (user 2026-12-11: "Let me add item to the shelf, Right now it does not open a text editor")
const noteTitle = () => {
  const d = new Date(), p = (n) => String(n).padStart(2, "0");
  return `Note ${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}.${p(d.getMinutes())}.md`;
};
async function newNote() {
  const it = await api("POST", "/api/shelf", { kind: "doc", text: "", title: noteTitle() });
  shelfOpenIds.add(it.id);
  if (shelfOpen) loadShelf();
  if (wide.matches) { setReview(true); show("term"); return editDoc(it.id); }
  return writeFull(it);
}
$("#shelfnote").onclick = (e) => {
  const b = e.currentTarget;
  b.disabled = true;
  newNote().catch((err) => toast(err.message || "Could not make a note")).finally(() => { b.disabled = false; });
};

const projBar = h("div", { class: "projbar", hidden: "" });
const chatProject = () => chatShell ? sessions.find((x) => x.name === attached)?.project || "" : "";
function renderProjBar() {
  const p = chatProject();
  const it = p && shelfLive.filter((x) => x.kind === "link" && x.main && x.project === p).sort((a, b) => b.main - a.main)[0];
  projBar.hidden = !it;
  const key = it ? `${p} ${it.id} ${it.title} ${it.url}` : "";
  if (projBar.dataset.key === key) return;
  projBar.dataset.key = key;
  projBar.replaceChildren(...(it ? [h("span", { class: "projname", title: p }, p.split("/").pop()),
    h("a", { href: it.url, target: "_blank", rel: "noopener noreferrer", title: it.url }, it.title || it.url),
    h("button", { type: "button", "aria-label": "Not the main page any more", title: "Not the main page any more", onclick: () =>
      api("POST", `/api/shelf/${it.id}/main`, { project: "" }).then(loadShelf, (err) => toast(err.message)) }, "×")] : []));
}
const mainAct = (it) => {
  const p = chatProject();
  if (it.kind !== "link" || !p || (it.main && it.project === p)) return [];
  return [h("button", { type: "button", title: p, onclick: () =>
    api("POST", `/api/shelf/${it.id}/main`, { project: p }).then(loadShelf, (err) => toast(err.message)) }, `Main for ${p.split("/").pop()}`)];
};
const downloadBtn = (it) => h("button", { type: "button", onclick: (e) => downloadItem(it, e.target) }, "Download");
const docActs = (it) => it.kind === "link" ? []
  : it.kind === "doc" && wide.matches ? [h("button", { type: "button", onclick: () => { setReview(true); show("term"); openDoc(it.id); } }, "Review"),
     downloadBtn(it)]
  : [...(wide.matches ? [] : [h("button", { type: "button", onclick: () => readFull(it) }, "Open")]), downloadBtn(it)];
const fileName = (it) => (it.file?.name || `${docTitle(it).replace(/[\\/:*?"<>|\n]+/g, " ").trim().slice(0, 80) || "shelf"}.md`);
async function readFull(it) {
  const f = await fullItem(it);
  let pre = h("pre", { class: "doctext" }, f.text);
  if (it.kind !== "doc") { pre = h("div", { class: "cprose fullprose" }); pre.innerHTML = chatMarkdown(f.text); }
  const close = h("button", { type: "button", class: "ghost small", onclick: () => box.remove() }, "Close");
  const edit = isTextDoc(it) ? h("button", { type: "button", class: "ghost small", onclick: () => { box.remove(); writeFull({ ...it, text: f.text }); } }, "Edit") : "";
  const box = h("div", { class: "fullread" }, h("div", { class: "fullhead" }, h("span", {}, docTitle(it)), edit, close), pre);
  document.body.append(box);
}
// A text document's full-screen editor (phones; the reader's editor on a wide screen): Save (or Ctrl+S) keeps it
function writeFull(it) {
  const ta = h("textarea", { class: "doceditor fulledit", spellcheck: "true", "aria-label": `Edit ${docTitle(it)}` });
  ta.value = it.text || "";
  let saved = ta.value;
  const save = async () => {
    saveBtn.disabled = true;
    try { await saveDocText(it, ta.value); saved = ta.value; it.text = saved; toast("Saved"); if (shelfOpen) loadShelf(); }
    catch (err) { saveBtn.disabled = false; toast(err.message || "Could not save"); }
  };
  const saveBtn = h("button", { type: "button", class: "primary small", disabled: "", onclick: save }, "Save");
  const close = h("button", { type: "button", class: "ghost small", onclick: (e) => {
    if (ta.value !== saved && !confirmTwice(e.currentTarget, "Discard?")) return;
    box.remove();
  } }, "Close");
  ta.addEventListener("input", () => { saveBtn.disabled = ta.value === saved; });
  ta.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); if (!saveBtn.disabled) save(); }
  });
  const box = h("div", { class: "fullread" }, h("div", { class: "fullhead" }, h("span", {}, docTitle(it)), saveBtn, close), ta);
  document.body.append(box);
  ta.focus();
  return box;
}
async function downloadItem(it, b) {
  const f = await fullItem(it), name = fileName(it);
  const textName = it.file?.name && !/\.(md|txt)$/i.test(name) ? `${name}.txt` : name;
  const file = it.file ? await fetch(docFileUrl(it)).then((r) => (r.ok ? r.blob() : null)).catch(() => null) : null;
  try {
    const where = await saveFile(file || new Blob([f.text], { type: "text/plain;charset=utf-8" }), file ? name : textName);
    if (where) { b.textContent = "Saved ✓"; toast(`Saved to ${where}`); }
  } catch (err) { toast(`Can't save (${err.message || err}): opened it instead`); readFull(it); }
}
async function saveFile(blob, name) {
  const fs = window.Capacitor?.Plugins?.Filesystem;
  if (fs) {
    const data = await new Promise((ok, bad) => {
      const rd = new FileReader();
      rd.onload = () => ok(String(rd.result).split(",")[1]); rd.onerror = () => bad(rd.error);
      rd.readAsDataURL(blob);
    });
    await fs.writeFile({ path: `Deck/${name}`, data, directory: "DOCUMENTS", recursive: true });
    return `Documents/Deck/${name}`;
  }
  const a = h("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  return "";
}

// ---- the board: structured responsive card dashboard (side split pane on PC, full view on phone) ----
let boardCards = [], boardTick = 0, boardStamp = "", boardFilter = "all", boardLoadSeq = 0;
const boardPending = new Map(); // id -> { deleted: number, until: number }
const BOARD_SETTLE_MS = 8000;
const boardSeen = () => +(localStorage.getItem("deck-board-seen") || 0);
const boardVisible = () => view === "board" || (view === "term" && boardOn && wide.matches);
const KIND_ORDER = { alert: 0, status: 1, list: 2, link: 3, note: 4 };
const KIND_LABEL = { alert: "Alert", status: "Status", list: "List", link: "Link", note: "Note" };
const matchesFilter = (c, f) => f === "all" || (f === "note" ? !["alert", "status"].includes(c.kind || "note") : c.kind === f);
const boardCardsStamp = () => JSON.stringify([boardFilter, ...boardCards.map((c) => [c.id, c.at, c.deleted ? 1 : 0, c.kind, c.title, c.text, c.url])]);
function holdBoardDelete(id, deleted) {
  const entry = { deleted, until: Infinity };
  boardPending.set(id, entry);
  return (ok) => {
    if (boardPending.get(id) !== entry) return;
    if (ok) entry.until = Date.now() + BOARD_SETTLE_MS;
    else boardPending.delete(id);
  };
}
function applyPendingBoard(cards) {
  const now = Date.now();
  for (const [id, p] of boardPending) {
    if (p.until < now) { boardPending.delete(id); continue; }
    const card = cards.find((c) => c.id === id);
    if (!card) {
      if (p.until < Infinity) boardPending.delete(id);
      continue;
    }
    if (Boolean(card.deleted) === Boolean(p.deleted)) {
      if (p.until < Infinity) boardPending.delete(id);
      continue;
    }
    if (p.deleted) card.deleted = p.deleted;
    else delete card.deleted;
  }
  return cards;
}
async function loadBoard(now = false) {
  const open = boardVisible();
  if (!now && !open && boardTick++ % 5) return;
  const seq = ++boardLoadSeq;
  let freshCards;
  try { freshCards = await api("GET", "/api/board"); } catch { return; }
  if (seq !== boardLoadSeq) return;
  boardCards = applyPendingBoard(freshCards);
  if (open) {
    try { localStorage.setItem("deck-board-seen", String(Date.now() / 1000)); } catch { /* fine */ }
  }
  const fresh = boardCards.filter((c) => !c.deleted && c.at > boardSeen()).length;
  $("#boardnew").hidden = !fresh || open;
  $("#boardnew").textContent = fresh > 99 ? "99+" : String(fresh);
  const stamp = boardCardsStamp();
  if (open && stamp !== boardStamp) {
    renderBoard();
    if ($("#boardbin")?.open) renderBin();
  }
}
const cardFrom = (c) => c.meta?.host && c.session ? `${c.meta.host}/${c.session}` : c.session || "";
function renderBoard() {
  boardStamp = boardCardsStamp();
  const active = boardCards.filter((c) => !c.deleted);
  const binned = boardCards.length - active.length;
  $("#boardtrashn").hidden = !binned;
  $("#boardtrashn").textContent = binned > 99 ? "99+" : String(binned);
  for (const b of $("#boardfilters").children) {
    const f = b.dataset.f, on = f === boardFilter;
    const count = f === "all" ? active.length : active.filter((c) => matchesFilter(c, f)).length;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
    b.textContent = count && f !== "all" ? `${b.dataset.label || b.textContent.replace(/\s+\d+$/, "")} ${count}`
      : (b.dataset.label || b.textContent.replace(/\s+\d+$/, ""));
    b.dataset.label ||= b.textContent.replace(/\s+\d+$/, "");
  }
  const shown = active.filter((c) => matchesFilter(c, boardFilter))
    .sort((a, b) => ((KIND_ORDER[a.kind || "note"] ?? 4) - (KIND_ORDER[b.kind || "note"] ?? 4)) || ((b.at || 0) - (a.at || 0)));
  $("#boardempty").hidden = shown.length > 0;
  $("#boardcards").replaceChildren(...shown.map(boardCard));
  markCutCards();
}
// a card with more text than fits fades at its end (a click reads it all); the pane's width changes what fits
function markCutCards() {
  for (const t of document.querySelectorAll("#boardcards .boardtext")) t.classList.toggle("cut", t.scrollHeight > t.clientHeight + 2);
}
if (typeof ResizeObserver === "function") new ResizeObserver(markCutCards).observe($("#boardcards"));
for (const b of $("#boardfilters").children) {
  b.dataset.label = b.textContent.trim();
  b.onclick = () => { boardFilter = b.dataset.f; boardStamp = ""; renderBoard(); };
}
function renderBin() {
  const gone = boardCards.filter((c) => c.deleted).sort((a, b) => b.deleted - a.deleted);
  renderList($("#boardbinlist"), gone.map((c) => h("div", { class: "boardbinrow" },
    h("span", {}, c.title || (c.text || c.url || "").split("\n")[0].slice(0, 80) || "Card"),
    h("button", { type: "button", class: "ghost", onclick: async () => {
      const done = holdBoardDelete(c.id, 0);
      boardLoadSeq++;
      const live = boardCards.find((x) => x.id === c.id);
      if (live) delete live.deleted;
      else delete c.deleted;
      renderBoard();
      renderBin();
      try {
        await api("POST", `/api/board/${c.id}/restore`);
        done(true);
      } catch (e) {
        done(false);
        toast(e.message);
      }
      await loadBoard(true);
      renderBin();
    } }, "Restore"))), "Empty.");
}
$("#boardtrash").onclick = () => { renderBin(); $("#boardbin").showModal(); };
function boardRead(c) {
  const dlg = $("#boardread");
  $("#boardreadh").textContent = c.title || KIND_LABEL[c.kind || "note"] || "Card";
  $("#boardreadbody").innerHTML = chatMarkdown(c.text || "");
  dlg.showModal();
}
function boardSessionName(f) {
  const s = sessions.find((x) => x.name === f);
  return s ? `${s.title || s.label || realName(f)} · ${hostOf(f)}` : f;
}
function boardCard(c) {
  const from = cardFrom(c), fromS = sessions.find((x) => x.name === from), live = !!fromS;
  const fromLabel = fromS?.title || fromS?.label || realName(from);
  const kind = c.kind || "note";
  const md = (t) => { const d = h("div", { class: "cprose boardtext" }); d.innerHTML = chatMarkdown(t); return d; };
  let body;
  if (kind === "link") {
    let host = "";
    try { host = new URL(c.url).hostname.replace(/^www\./, ""); } catch { /* as is */ }
    body = [h("a", { class: "boardh", href: c.url, target: "_blank", rel: "noopener" }, c.title || host || c.url),
      c.title && host ? h("div", { class: "boardsub" }, host) : null, c.text ? md(c.text) : null];
  } else if (kind === "list") {
    body = [c.title ? h("div", { class: "boardh" }, c.title) : null,
      h("ul", { class: "boardlist" }, ...(c.text || "").split("\n").map((ln, i) => {
        if (!ln.trim()) return null;
        const done = ln.startsWith("[x] ");
        return h("li", { class: done ? "done" : "" }, h("button", { type: "button", class: "boardtick", "aria-pressed": String(done), "aria-label": done ? "Untick" : "Tick",
          onclick: async () => { await api("PUT", `/api/board/${c.id}`, { tick: i }).catch((e) => toast(e.message)); loadBoard(true); } }),
        h("span", {}, done ? ln.slice(4) : ln));
      }))];
  } else {
    body = [c.title ? h("div", { class: "boardh" }, c.title) : null, c.text ? md(c.text) : null];
  }
  if (c.text && kind !== "list" && kind !== "link") {
    body[body.length - 1].onclick = (e) => {
      if (!e.target.closest("a, button, summary, details") && window.getSelection()?.isCollapsed !== false) boardRead(c);
    };
  }
  const remove = h("button", { type: "button", class: "boardx", "aria-label": "Remove card", title: "Remove (restorable from Trash for 30 days)",
    onclick: async (e) => {
      e.stopPropagation();
      const now = Date.now() / 1000;
      const done = holdBoardDelete(c.id, now);
      boardLoadSeq++;
      const live = boardCards.find((x) => x.id === c.id);
      if (live) live.deleted = now;
      else c.deleted = now;
      renderBoard();
      try {
        await api("DELETE", `/api/board/${c.id}`);
        done(true);
      } catch (err) {
        done(false);
        toast(err.message);
      }
      loadBoard(true);
    } }, "×");
  const top = h("div", { class: "boardtop" },
    h("span", { class: `boardkind k-${kind}` }, KIND_LABEL[kind] || "Note"),
    c.at ? h("span", { class: "boardage" }, since(c.at)) : null,
    remove);
  const foot = from ? h("div", { class: "boardfoot" },
    h("button", { type: "button", class: "boardfrom", disabled: live ? null : "", title: `${boardSessionName(from)}${live ? ": open session" : " (ended)"}`,
      onclick: () => { openSession(from); if (!wide.matches) show("term"); } }, fromLabel)) : null;
  const card = h("article", { class: `boardcard k-${kind}`, "data-id": c.id }, top, ...body, foot);
  return card;
}
let boardType = "note";
function setBoardType(k) {
  boardType = k;
  for (const b of $("#boardftype").children) b.classList.toggle("on", b.dataset.k === k);
  $("#boardfurl").hidden = k !== "link";
  $("#boardftext").hidden = k === "link";
  $("#boardftitle").placeholder = k === "list" ? "List name" : "Title (optional)";
  $("#boardftext").placeholder = k === "list" ? "One item per line" : "Note (Markdown)";
}
for (const b of $("#boardftype").children) b.onclick = () => { setBoardType(b.dataset.k); $(b.dataset.k === "link" ? "#boardfurl" : "#boardftext").focus(); };
$("#boardadd").onclick = () => {
  $("#boardform").reset(); $("#boardferr").textContent = ""; setBoardType(boardType);
  $("#boardnew-dlg").showModal(); $(boardType === "link" ? "#boardfurl" : "#boardftext").focus();
};
$("#boardfcancel").onclick = () => $("#boardnew-dlg").close();
$("#boardform").onsubmit = async (e) => {
  e.preventDefault();
  const k = boardType, body = { kind: k, title: $("#boardftitle").value };
  if (k === "link") body.url = $("#boardfurl").value.trim();
  else body.text = k === "list" ? $("#boardftext").value.split("\n").map((l) => l.trim()).filter(Boolean).join("\n") : $("#boardftext").value;
  try {
    await api("POST", "/api/board", body);
    $("#boardnew-dlg").close();
    loadBoard(true);
  } catch (err) { $("#boardferr").textContent = err.message; }
};

export { DOCX, addDoc, downloadItem, fullItem, loadBoard, loadShelf, projBar, renderProjBar, saveFile, saveTurn, shelfLive, shelfOpen, shortPath, when };
