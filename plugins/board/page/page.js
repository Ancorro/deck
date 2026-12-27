// @ts-check
// The Board: cards that the user and agents post. Deck loads this while the plugin is on (plugins/README.md).

/** @typedef {{ "#boardfilters": "div"; "#boardadd": "button"; "#boardtrash": "button"; "#boardtrashn": "span"; "#boardbody": "div"; "#boardcards": "div"; "#boardempty": "p"; "#boardnew-dlg": "dialog"; "#boardform": "form"; "#boardftype": "div"; "#boardftitle": "input"; "#boardftext": "textarea"; "#boardfurl": "input"; "#boardferr": "p"; "#boardfcancel": "button"; "#boardread": "dialog"; "#boardreadh": "h2"; "#boardreadbody": "div"; "#boardbin": "dialog"; "#boardbinlist": "div" }} BoardIds */
/** @typedef {"note" | "link" | "list" | "status" | "alert"} BoardKind */
/** @typedef {{ id: string; key?: string; kind: BoardKind; title?: string; text?: string; url?: string; session?: string; at: number; deleted?: number; meta?: { host?: string } }} BoardCard */

const VIEW = `
  <div class="dochead boardhead">
    <span class="boardtitle">Board</span>
    <div id="boardfilters" class="boardfilters" role="tablist" aria-label="Filter cards">
      <button type="button" role="tab" data-f="all" class="on" aria-selected="true">All</button>
      <button type="button" role="tab" data-f="alert" aria-selected="false">Alerts</button>
      <button type="button" role="tab" data-f="status" aria-selected="false">Status</button>
      <button type="button" role="tab" data-f="note" aria-selected="false">Notes</button>
    </div>
    <div class="boardacts">
      <button type="button" id="boardadd" class="primary small" aria-label="New card" title="New card">+ Card</button>
      <button type="button" id="boardtrash" class="ghost small boardtrash" aria-label="Trash" title="Trash: restore removed cards">Trash<span id="boardtrashn" class="boardtrashn" hidden></span></button>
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
let boardStamp = "", boardFilter = "all", boardLoadSeq = 0;
/** @type {Map<string, { deleted: number; until: number }>} */
const boardPending = new Map();
const BOARD_SETTLE_MS = 8000;
/** @type {Record<BoardKind, number>} */
const KIND_ORDER = { alert: 0, status: 1, list: 2, link: 3, note: 4 };
/** @type {Record<BoardKind, string>} */
const KIND_LABEL = { alert: "Alert", status: "Status", list: "List", link: "Link", note: "Note" };
/** @param {BoardCard} c @param {string} f */
const matchesFilter = (c, f) => f === "all" || (f === "note" ? c.kind !== "alert" && c.kind !== "status" : c.kind === f);
const boardCardsStamp = () => JSON.stringify([boardFilter, ...boardCards.map((c) => [c.id, c.at, c.deleted ? 1 : 0, c.kind, c.title, c.text, c.url])]);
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
}
const cardFrom = (/** @type {BoardCard} */ c) => (c.meta?.host && c.session ? `${c.meta.host}/${c.session}` : c.session || "");
const filterBtns = () => $("#boardfilters").querySelectorAll("button");
function renderBoard() {
  boardStamp = boardCardsStamp();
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
  const shown = active.filter((c) => matchesFilter(c, boardFilter)).sort((a, b) => (KIND_ORDER[a.kind] - KIND_ORDER[b.kind]) || ((b.at || 0) - (a.at || 0)));
  $("#boardempty").hidden = shown.length > 0;
  $("#boardcards").replaceChildren(...shown.map(boardCard));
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
/** @param {BoardCard} c */
function boardRead(c) {
  $("#boardreadh").textContent = c.title || KIND_LABEL[c.kind];
  $("#boardreadbody").innerHTML = deck.markdown(c.text || "");
  $("#boardread").showModal();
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
/** @param {BoardCard} c */
function boardCard(c) {
  const remove = deck.h("button", { type: "button", class: "boardx", "aria-label": "Remove card", title: "Remove (restorable from Trash for 30 days)",
    onclick: (/** @type {MouseEvent} */ e) => { e.stopPropagation(); void setCardDeleted(c, Date.now() / 1000); } }, "×");
  const top = deck.h("div", { class: "boardtop" }, deck.h("span", { class: `boardkind k-${c.kind}` }, KIND_LABEL[c.kind]),
    c.at ? deck.h("span", { class: "boardage" }, deck.since(c.at)) : null, remove);
  return deck.h("article", { class: `boardcard k-${c.kind}`, "data-id": c.id }, top, ...cardBody(c), cardFoot(c));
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
  boardStamp = "";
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
