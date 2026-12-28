// @ts-check
// The Board: cards that the user and agents post. Deck loads this while the plugin is on (plugins/README.md).

/** @typedef {{ "#view-board": "section"; "#boardfilters": "div"; "#boardbar": "div"; "#boardsearch": "input"; "#boardleadbar": "div"; "#boardleadstate": "div"; "#boardleadsum": "span"; "#boardadd": "button"; "#boardtrash": "button"; "#boardtrashn": "span"; "#boardbody": "div"; "#boardcards": "div"; "#boardempty": "p"; "#boardnew-dlg": "dialog"; "#boardform": "form"; "#boardftype": "div"; "#boardftitle": "input"; "#boardftext": "textarea"; "#boardfurl": "input"; "#boardferr": "p"; "#boardfcancel": "button"; "#boardread": "dialog"; "#boardreadh": "h2"; "#boardreadbody": "div"; "#boardbin": "dialog"; "#boardbinlist": "div" }} BoardIds */
/** @typedef {"note" | "link" | "list" | "status" | "alert"} BoardKind */
/** @typedef {"open" | "all" | "done"} LeadState */
/** @typedef {{ id: string; key?: string; kind: BoardKind; title?: string; text?: string; url?: string; session?: string; at: number; deleted?: number; meta?: { host?: string } }} BoardCard */
/** @typedef {{ index: number; text: string; slug: string; done: boolean; raw: string }} LeadItem */

const VIEW = `
  <div class="dochead boardhead">
    <span class="boardtitle">Board</span>
    <div id="boardfilters" class="boardfilters" role="tablist" aria-label="Filter cards">
      <button type="button" role="tab" data-f="all" class="on" aria-selected="true">All</button>
      <button type="button" role="tab" data-f="alert" aria-selected="false">Alerts</button>
      <button type="button" role="tab" data-f="status" aria-selected="false">Status</button>
      <button type="button" role="tab" data-f="leads" aria-selected="false">Leads</button>
      <button type="button" role="tab" data-f="note" aria-selected="false">Notes</button>
    </div>
    <div class="boardacts">
      <button type="button" id="boardadd" class="primary small" aria-label="New card" title="New card">+ Card</button>
      <button type="button" id="boardtrash" class="ghost small boardtrash" aria-label="Trash" title="Trash: restore removed cards">Trash<span id="boardtrashn" class="boardtrashn" hidden></span></button>
    </div>
  </div>
  <div id="boardbar" class="boardbar">
    <input id="boardsearch" class="boardsearch" type="search" placeholder="Filter cards or leads…" aria-label="Filter cards or leads" autocomplete="off">
    <div id="boardleadbar" class="boardleadbar" hidden>
      <div id="boardleadstate" class="boardfilters boardleadstate" role="tablist" aria-label="Lead status">
        <button type="button" role="tab" data-s="open" class="on" aria-selected="true">Open</button>
        <button type="button" role="tab" data-s="all" aria-selected="false">All</button>
        <button type="button" role="tab" data-s="done" aria-selected="false">Finished</button>
      </div>
      <span id="boardleadsum" class="boardleadsum"></span>
    </div>
  </div>
  <div id="boardbody" class="boardbody">
    <div id="boardcards" class="boardcards"></div>
    <p id="boardempty" class="boardempty" hidden>Nothing here yet. Agents post cards with <code>POST /api/board</code>, or add one with + Card.</p>
  </div>
`;
const DIALOGS = `
<dialog id="boardnew-dlg">
  <form id="boardform">
    <div id="boardftype" class="boardftype" role="radiogroup" aria-label="Type">
      <button type="button" data-k="note" class="on">Note</button><button type="button" data-k="link">Link</button><button type="button" data-k="list">List</button>
    </div>
    <input id="boardftitle" placeholder="Title (optional)" maxlength="200" autocomplete="off">
    <textarea id="boardftext" rows="5"></textarea>
    <input id="boardfurl" placeholder="https://…" inputmode="url" autocomplete="off" hidden>
    <p id="boardferr" class="err"></p>
    <div class="row"><span></span><button type="button" id="boardfcancel" class="ghost">Cancel</button><button class="primary">Add</button></div>
  </form>
</dialog>
<dialog id="boardread">
  <form method="dialog">
    <h2 id="boardreadh"></h2>
    <div id="boardreadbody" class="cprose"></div>
    <div class="row"><span></span><button class="primary">Close</button></div>
  </form>
</dialog>
<dialog id="boardbin">
  <form method="dialog">
    <h2>Trash</h2>
    <p class="hint">Cards dropped here are kept 30 days.</p>
    <div id="boardbinlist" class="boardbinlist"></div>
    <div class="row"><span></span><button class="primary">Close</button></div>
  </form>
</dialog>
`;
const ICON = "M3 3h7v7H3zM14 3h7v7h-7zM14 14h7v7h-7zM3 14h7v7H3z";
const EMPTY_DEFAULT = "Nothing here yet. Agents post cards with POST /api/board, or add one with + Card.";
const LEAD_SLUG_RE = /\(#([a-zA-Z0-9_.-]+)\)\s*$/;
const LEAD_BULLET_RE = /^[-*•]\s+/;
const LEAD_TICK_RE = /^\[x\]\s+/i;
const LEAD_DONE_RE = /^(?:[-*•]\s*)?(?:\[x\]\s+|\[(?:done|closed|resolved|completed|cancelled|canceled|superseded)\b[^\]]*\]|(?:done|closed|resolved|cancelled|canceled|superseded)(?=[:([\s]|$)|run\s+\d+\s+\S+\s+done\b)|\[(?:done|closed|resolved|cancelled|canceled|superseded)\]\s*(?:\(#[a-zA-Z0-9_.-]+\))?$/i;

/** @type {DeckPage} */
let deck;
/** Its page, and its dialogs beside Deck's own. @type {HTMLElement[]} */
let roots = [];
/** @template {keyof BoardIds} K @param {K} sel @returns {HTMLElementTagNameMap[BoardIds[K]]} */
function $(sel) {
  for (const root of roots) {
    const el = root.matches(sel) ? root : root.querySelector(sel);
    if (el) return /** @type {HTMLElementTagNameMap[BoardIds[K]]} */ (el);
  }
  throw new Error(`the Board page has no ${sel}`);
}

/** @type {BoardCard[]} */
let boardCards = [];
let boardStamp = "", boardFilter = "all", boardSearch = "", readingCardId = "", boardLoadSeq = 0;
/** @type {LeadState} */
let boardLeadState = "open";
/** @type {Set<string>} */
const expandedLeads = new Set();
/** @type {Set<string>} */
const showDoneLeads = new Set();
/** @type {Map<string, { deleted: number; until: number }>} */
const boardPending = new Map();
const BOARD_SETTLE_MS = 8000;
/** @type {Record<BoardKind, number>} */
const KIND_ORDER = { alert: 0, status: 1, list: 3, link: 4, note: 5 };
/** @type {Record<BoardKind, string>} */
const KIND_LABEL = { alert: "Alert", status: "Status", list: "List", link: "Link", note: "Note" };

/** @param {BoardCard} c */
const isLeads = (c) => Boolean(c.key?.startsWith("leads-"));
/** @param {BoardCard} c */
function leadsProject(c) {
  const title = (c.title || "").replace(/^Leads\s*[·:-]\s*/, "").trim();
  return title || (c.key || "").slice(6) || "Leads";
}
/** @param {string} raw @returns {LeadItem[]} */
function parseLeads(raw) {
  const out = [];
  const lines = raw.split("\n");
  for (let index = 0; index < lines.length; index++) {
    const trimmed = lines[index].trim();
    if (!trimmed) continue;
    const match = LEAD_SLUG_RE.exec(trimmed);
    const slug = match ? match[1] : "";
    const withoutSlug = match ? trimmed.slice(0, match.index).trim() : trimmed;
    const text = withoutSlug.replace(LEAD_BULLET_RE, "").replace(LEAD_TICK_RE, "").trim();
    out.push({ index, text: text || withoutSlug, slug, done: LEAD_DONE_RE.test(trimmed), raw: trimmed });
  }
  return out;
}
/** @param {BoardCard} c @param {string} q @returns {LeadItem[]} */
function matchingLeads(c, q) {
  const items = parseLeads(c.text || "");
  if (!q) return items;
  if (`${leadsProject(c)} ${c.key || ""}`.toLowerCase().includes(q)) return items;
  return items.filter((item) => item.raw.toLowerCase().includes(q));
}
/** @param {BoardCard} c @param {string} f */
function matchesFilter(c, f) {
  if (f === "all") return true;
  if (f === "leads") return isLeads(c);
  if (f === "note") return !isLeads(c) && c.kind !== "alert" && c.kind !== "status";
  return c.kind === f;
}
/** @param {BoardCard} c @param {string} q */
function matchesCard(c, q) {
  if (isLeads(c)) return !q || matchingLeads(c, q).length > 0;
  if (!q) return true;
  return `${c.title || ""}\n${c.text || ""}\n${c.key || ""}\n${c.url || ""}`.toLowerCase().includes(q);
}
const boardCardsStamp = () => JSON.stringify([
  boardFilter, boardSearch, boardLeadState,
  [...expandedLeads].sort((a, b) => a.localeCompare(b)),
  [...showDoneLeads].sort((a, b) => a.localeCompare(b)),
  ...boardCards.map((c) => [c.id, c.at, c.deleted ? 1 : 0, c.key, c.kind, c.title, c.text, c.url]),
]);
/** @param {number} n */
const countText = (n) => (n > 99 ? "99+" : String(n));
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
async function loadBoard() {
  if (!deck.visible()) return;
  const seq = ++boardLoadSeq;
  const fresh = /** @type {BoardCard[] | null} */ (await deck.api("GET", "/api/board").catch(() => null));
  if (!fresh || seq !== boardLoadSeq) return;
  boardCards = applyPendingBoard(fresh);
  if (deck.visible() && boardCardsStamp() !== boardStamp) renderBoardAndBin();
}
function renderBoardAndBin() {
  renderBoard();
  if ($("#boardbin").open) renderBin();
  if (!$("#boardread").open || !readingCardId) return;
  const active = boardCards.find((c) => c.id === readingCardId && !c.deleted);
  if (active) boardRead(active);
  else { readingCardId = ""; $("#boardread").close(); }
}
const cardFrom = (/** @type {BoardCard} */ c) => (c.meta?.host && c.session ? `${c.meta.host}/${c.session}` : c.session || "");
const filterBtns = () => $("#boardfilters").querySelectorAll("button");
const leadStateBtns = () => $("#boardleadstate").querySelectorAll("button");
/** @param {BoardCard[]} active @param {string} q */
function updateLeadBar(active, q) {
  const leadsMode = boardFilter === "leads";
  $("#view-board").classList.toggle("mode-leads", leadsMode);
  $("#boardleadbar").hidden = !leadsMode;
  if (!leadsMode) return;
  let openTotal = 0, doneTotal = 0;
  for (const c of active.filter(isLeads)) {
    for (const item of matchingLeads(c, q)) {
      if (item.done) doneTotal++; else openTotal++;
    }
  }
  $("#boardleadsum").textContent = `${openTotal} open · ${doneTotal} finished`;
  for (const b of leadStateBtns()) {
    const on = b.dataset.s === boardLeadState;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
  }
}
/** @param {BoardCard} c @param {string} q */
function cardMatchesLeadState(c, q) {
  if (boardFilter !== "leads" || boardLeadState === "all") return true;
  const items = matchingLeads(c, q);
  if (boardLeadState === "open") return items.some((x) => !x.done);
  return items.some((x) => x.done);
}
/** @param {BoardCard} a @param {BoardCard} b @param {string} q */
function compareLeadCards(a, b, q) {
  if (boardLeadState === "all") {
    const aOpen = Number(!matchingLeads(a, q).some((x) => !x.done));
    const bOpen = Number(!matchingLeads(b, q).some((x) => !x.done));
    if (aOpen !== bOpen) return aOpen - bOpen;
  }
  return (b.at || 0) - (a.at || 0);
}
/** @param {BoardCard} a @param {BoardCard} b @param {string} q */
function compareCards(a, b, q) {
  if (boardFilter === "leads") return compareLeadCards(a, b, q);
  const rankA = isLeads(a) ? 2 : KIND_ORDER[a.kind];
  const rankB = isLeads(b) ? 2 : KIND_ORDER[b.kind];
  return (rankA - rankB) || ((b.at || 0) - (a.at || 0));
}
function renderBoard() {
  boardStamp = boardCardsStamp();
  const q = boardSearch.trim().toLowerCase();
  const active = boardCards.filter((c) => !c.deleted);
  const binned = boardCards.length - active.length;
  $("#boardtrashn").hidden = !binned;
  $("#boardtrashn").textContent = countText(binned);
  for (const b of filterBtns()) {
    const f = b.dataset.f ?? "all", on = f === boardFilter;
    const count = f === "all" ? 0 : active.filter((c) => matchesFilter(c, f)).length;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
    b.textContent = count ? `${b.dataset.label} ${count}` : b.dataset.label ?? "";
  }
  updateLeadBar(active, q);
  const shown = active
    .filter((c) => matchesFilter(c, boardFilter) && matchesCard(c, q) && cardMatchesLeadState(c, q))
    .sort((a, b) => compareCards(a, b, q));
  const empty = $("#boardempty");
  empty.hidden = shown.length > 0;
  empty.textContent = active.length ? "No matching cards or leads." : EMPTY_DEFAULT;
  $("#boardcards").replaceChildren(...shown.map((c) => boardCard(c, q)));
  markCutCards();
}
function markCutCards() {
  for (const t of $("#boardcards").querySelectorAll(".boardtext")) t.classList.toggle("cut", t.scrollHeight > t.clientHeight + 2);
}
const resized = new ResizeObserver(markCutCards);
/** @param {BoardCard} c @param {number} deleted */
async function setCardDeleted(c, deleted) {
  const done = holdBoardDelete(c.id, deleted);
  boardLoadSeq++;
  const live = boardCards.find((x) => x.id === c.id) ?? c;
  if (deleted) live.deleted = deleted; else delete live.deleted;
  renderBoardAndBin();
  try {
    await deck.api(deleted ? "DELETE" : "POST", deleted ? `/api/board/${c.id}` : `/api/board/${c.id}/restore`);
    done(true);
  } catch (e) {
    done(false);
    deck.toast(deck.errText(e));
  }
  await loadBoard();
}
function renderBin() {
  const gone = boardCards.filter((c) => c.deleted).sort((a, b) => (b.deleted ?? 0) - (a.deleted ?? 0));
  const rows = gone.map((c) => deck.h("div", { class: "boardbinrow" },
    deck.h("span", {}, c.title || (c.text || c.url || "").split("\n")[0].slice(0, 80) || "Card"),
    deck.h("button", { type: "button", class: "ghost", onclick: () => void setCardDeleted(c, 0) }, "Restore")));
  $("#boardbinlist").replaceChildren(...(rows.length ? rows : [deck.h("p", { class: "hint" }, "Empty.")]));
}
/** @param {BoardCard} c @param {LeadItem} item */
async function toggleLead(c, item) {
  const body = item.slug ? { tick: item.index, slug: item.slug } : { tick: item.index };
  await deck.api("PUT", `/api/board/${c.id}`, body).catch((e) => deck.toast(deck.errText(e)));
  await loadBoard();
}
/** @param {BoardCard} c @param {LeadItem} item */
function leadRow(c, item) {
  const tick = deck.h("button", {
    type: "button", class: "boardtick", "aria-pressed": String(item.done),
    "aria-label": item.done ? "Mark lead open" : "Mark lead finished",
    onclick: () => void toggleLead(c, item),
  });
  const body = deck.h("div", { class: "leadbody" },
    deck.h("span", { class: "leadtext" }, item.text),
    item.slug ? deck.h("span", { class: "leadslug" }, `#${item.slug}`) : null);
  return deck.h("li", { class: item.done ? "leadrow done" : "leadrow" }, tick, body);
}
/** @param {BoardCard} c */
function boardRead(c) {
  readingCardId = c.id;
  if (isLeads(c)) {
    const items = parseLeads(c.text || "");
    const open = items.filter((x) => !x.done), done = items.filter((x) => x.done);
    const sections = [];
    if (open.length) sections.push(deck.h("section", { class: "boardreadsec" }, deck.h("h3", {}, `Open (${open.length})`), deck.h("ul", { class: "boardleads" }, ...open.map((x) => leadRow(c, x)))));
    if (done.length) sections.push(deck.h("section", { class: "boardreadsec" }, deck.h("h3", {}, `Finished (${done.length})`), deck.h("ul", { class: "boardleads" }, ...done.map((x) => leadRow(c, x)))));
    $("#boardreadh").textContent = leadsProject(c);
    $("#boardreadbody").replaceChildren(...(sections.length ? sections : [deck.h("p", { class: "hint" }, "No leads.")]));
  } else {
    $("#boardreadh").textContent = c.title || KIND_LABEL[c.kind];
    $("#boardreadbody").innerHTML = deck.markdown(c.text || "");
  }
  if (!$("#boardread").open) $("#boardread").showModal();
}
/** @param {string} text */
function mdDiv(text) {
  const d = deck.h("div", { class: "cprose boardtext" });
  d.innerHTML = deck.markdown(text);
  return d;
}
/** @param {BoardCard} c @param {string} text */
function noteText(c, text) {
  const d = mdDiv(text);
  d.onclick = (e) => {
    if (!(e.target instanceof Element && e.target.closest("a, button, summary, details")) && window.getSelection()?.isCollapsed !== false) boardRead(c);
  };
  return d;
}
/** @param {BoardCard} c @param {number} i */
async function tickItem(c, i) {
  await deck.api("PUT", `/api/board/${c.id}`, { tick: i }).catch((e) => deck.toast(deck.errText(e)));
  await loadBoard();
}
/** @param {BoardCard} c @param {string} ln @param {number} i */
function listItem(c, ln, i) {
  const done = ln.startsWith("[x] ");
  return deck.h("li", { class: done ? "done" : "" }, deck.h("button", { type: "button", class: "boardtick", "aria-pressed": String(done),
    "aria-label": done ? "Untick" : "Tick", onclick: () => void tickItem(c, i) }),
  deck.h("span", {}, done ? ln.slice(4) : ln));
}
/** @param {BoardCard} c */
function linkBody(c) {
  const url = c.url || "", host = URL.canParse(url) ? new URL(url).hostname.replace(/^www\./, "") : "";
  return [deck.h("a", { class: "boardh", href: c.url, target: "_blank", rel: "noopener" }, c.title || host || url),
    c.title && host ? deck.h("div", { class: "boardsub" }, host) : null, c.text ? mdDiv(c.text) : null];
}
/** @param {BoardCard} c @returns {(HTMLElement | null)[]} */
function cardBody(c) {
  const head = c.title ? deck.h("div", { class: "boardh" }, c.title) : null;
  switch (c.kind) {
    case "link": return linkBody(c);
    case "list": return [head, deck.h("ul", { class: "boardlist" }, ...(c.text || "").split("\n").map((ln, i) => (ln.trim() ? listItem(c, ln, i) : null)))];
    case "note": case "status": case "alert": return [head, c.text ? noteText(c, c.text) : null];
  }
}
/** @param {Set<string>} set @param {string} id */
function toggleSet(set, id) {
  if (set.has(id)) set.delete(id); else set.add(id);
  renderBoard();
}
/** @param {number} open @param {number} done */
function leadCountLabel(open, done) {
  if (open === 0 && done > 0) return `All ${done} done`;
  return done ? `${open} open · ${done} done` : `${open} open`;
}
/** @param {LeadItem[]} open @param {LeadItem[]} done */
function selectPrimaryLeads(open, done) {
  if (boardFilter === "leads" && boardLeadState === "done") return { primary: done, showGlobal: true };
  if (boardFilter === "leads" && boardLeadState === "all") return { primary: [...open, ...done], showGlobal: true };
  return { primary: open, showGlobal: false };
}
/** @param {string} id @param {number} shownCap @param {number} primaryLen @param {number} doneLen */
function leadActions(id, shownCap, primaryLen, doneLen) {
  const actions = [];
  const hiddenCount = primaryLen - shownCap;
  if (hiddenCount > 0) {
    actions.push(deck.h("button", { type: "button", class: "ghost small", onclick: () => toggleSet(expandedLeads, id) }, `Show ${hiddenCount} more`));
  } else if (expandedLeads.has(id) && primaryLen > (boardFilter === "leads" ? 6 : 4)) {
    actions.push(deck.h("button", { type: "button", class: "ghost small", onclick: () => toggleSet(expandedLeads, id) }, "Show fewer"));
  }
  if (doneLen > 0) {
    const label = showDoneLeads.has(id) ? "Hide finished" : `Show ${doneLen} finished`;
    actions.push(deck.h("button", { type: "button", class: "ghost small", onclick: () => toggleSet(showDoneLeads, id) }, label));
  }
  return actions.length ? deck.h("div", { class: "leadmore" }, ...actions) : null;
}
/** @param {BoardCard} c @param {string} q */
function leadCardContent(c, q) {
  const items = matchingLeads(c, q);
  const open = items.filter((x) => !x.done), done = items.filter((x) => x.done);
  const { primary, showGlobal } = selectPrimaryLeads(open, done);
  const baseLimit = boardFilter === "leads" ? 6 : 4;
  const limit = q || expandedLeads.has(c.id) ? primary.length : baseLimit;
  const rows = primary.slice(0, limit).map((x) => leadRow(c, x));
  const extraDone = !showGlobal && showDoneLeads.has(c.id) ? done.map((x) => leadRow(c, x)) : [];
  const list = deck.h("ul", { class: "boardleads" }, ...rows, ...extraDone);
  const foot = leadActions(c.id, limit, primary.length, showGlobal ? 0 : done.length);
  const head = deck.h("button", { type: "button", class: "boardh boardh-btn", onclick: () => boardRead(c) }, leadsProject(c));
  return { counts: leadCountLabel(open.length, done.length), body: [head, list, foot] };
}
/** @param {BoardCard} c */
function cardFoot(c) {
  const from = cardFrom(c);
  if (!from) return null;
  const s = deck.sessions.find((x) => x.name === from), at = from.indexOf("/");
  const label = s?.title || s?.label || from.slice(at + 1);
  return deck.h("div", { class: "boardfoot" }, deck.h("button", { type: "button", class: "boardfrom", disabled: s ? null : "",
    title: s ? `${label} · ${from.slice(0, at)}: open session` : `${from} (ended)`,
    onclick: () => deck.open(from) }, label));
}
/** @param {BoardCard} c @param {string} q */
function boardCard(c, q) {
  const leads = isLeads(c);
  const remove = deck.h("button", { type: "button", class: "boardx", "aria-label": "Remove card", title: "Remove (restorable from Trash for 30 days)",
    onclick: (/** @type {MouseEvent} */ e) => { e.stopPropagation(); void setCardDeleted(c, Date.now() / 1000); } }, "×");
  const info = leads ? leadCardContent(c, q) : null;
  const top = deck.h("div", { class: "boardtop" },
    deck.h("span", { class: `boardkind k-${leads ? "leads" : c.kind}` }, leads ? "Leads" : KIND_LABEL[c.kind]),
    info ? deck.h("span", { class: "boardcounts" }, info.counts) : null,
    c.at ? deck.h("span", { class: "boardage" }, deck.since(c.at)) : null,
    remove);
  const body = info ? info.body : cardBody(c);
  return deck.h("article", { class: `boardcard k-${leads ? "leads" : c.kind}`, "data-id": c.id }, top, ...body, cardFoot(c));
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
function openNewCard() {
  $("#boardform").reset(); $("#boardferr").textContent = "";
  $("#boardnew-dlg").showModal(); setBoardType(boardType);
}
function newCard() {
  const kind = boardType, title = $("#boardftitle").value, text = $("#boardftext").value;
  if (kind === "link") return { kind, title, url: $("#boardfurl").value.trim() };
  return { kind, title, text: kind === "list" ? text.split("\n").map((l) => l.trim()).filter(Boolean).join("\n") : text };
}
async function postCard() {
  try {
    await deck.api("POST", "/api/board", newCard());
    $("#boardnew-dlg").close();
    void loadBoard();
  } catch (err) { $("#boardferr").textContent = deck.errText(err); }
}

function connect() {
  for (const b of filterBtns()) {
    b.dataset.label = b.textContent?.trim();
    b.onclick = () => { boardFilter = b.dataset.f ?? "all"; renderBoard(); };
  }
  for (const b of leadStateBtns()) {
    b.onclick = () => {
      const s = b.dataset.s;
      if (s === "open" || s === "all" || s === "done") { boardLeadState = s; renderBoard(); }
    };
  }
  $("#boardsearch").oninput = () => { boardSearch = $("#boardsearch").value; renderBoard(); };
  $("#boardread").addEventListener("close", () => { readingCardId = ""; });
  for (const b of $("#boardftype").querySelectorAll("button")) b.onclick = () => setBoardType(b.dataset.k ?? "note");
  $("#boardadd").onclick = openNewCard;
  $("#boardfcancel").onclick = () => $("#boardnew-dlg").close();
  $("#boardform").onsubmit = (e) => { e.preventDefault(); void postCard(); };
  $("#boardtrash").onclick = () => { renderBin(); $("#boardbin").showModal(); };
  resized.observe($("#boardcards"));
}

/** @param {DeckPage} page @returns {PluginPage} */
export default function start(page) {
  deck = page;
  const el = deck.h("section", { id: "view-board" }), box = deck.h("div");
  el.innerHTML = VIEW;
  box.innerHTML = DIALOGS;
  const dialogs = [...box.querySelectorAll("dialog")];
  roots = [el, ...dialogs];
  document.body.append(...dialogs);
  boardStamp = ""; boardFilter = "all"; boardSearch = ""; boardLeadState = "open"; readingCardId = "";
  expandedLeads.clear(); showDoneLeads.clear();
  connect();
  return {
    el, icon: ICON,
    shown: () => { void loadBoard(); },
    update: () => { void loadBoard(); },
    stop: () => {
      boardLoadSeq++;
      resized.disconnect();
      for (const d of dialogs) d.remove();
    },
  };
}
