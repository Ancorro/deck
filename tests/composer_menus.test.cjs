// The message box's menus and dialogs, driven on the real page (frontend_dom.cjs): option menus the agent answers,
// their cache, draft chats, placement on a narrow key row, and the Harness dialogs.
const test = require("node:test");
const assert = require("node:assert/strict");
const { setupDom, load, tick } = require("./frontend_dom.cjs");

const plain = (x) => JSON.parse(JSON.stringify(x));

// One page per file: modules load once, so each test resets what it uses.
let page;
async function boot() {
  if (page) return page;
  const answers = [];
  const dom = setupDom({ wide: true, fetch: (m, url, body) => answers.shift()?.(m, url, body) });
  const core = await load("app/01-core.js");
  const chat = await load("app/07-chat.js");
  const composer = await load("app/09-composer.js");
  page = { dom, answers, ...core, ...chat, ...composer };
  return page;
}

// A live chat in the main pane with its socket open.
async function liveChat(name = "home/deck-claude-1", type = "claude") {
  const p = await boot();
  p.S.sessions = [{ name, host: "home", type, label: "Claude", chat: true, running: true, created: 1 }];
  p.S.chatNames = new Set([name]);
  p.S.attached = name;
  p.attachChat(name);
  const v = p.S.chatView;
  const sock = { readyState: 1, sent: [], send(d) { this.sent.push(JSON.parse(d)); }, close() {} };
  v.socket = sock;
  p.setChatShell(true);
  return { p, v, sock };
}

const key = (cmd) => document.querySelector(`#msgbar button[data-cmd="${cmd}"]`);

test("a key-row menu asks the agent, shows its answer, caches it and answers the pick", async () => {
  const { p, sock } = await liveChat();
  localStorage.removeItem("deck-menu-cache");
  key("/effort").click();
  const ask = sock.sent.at(-1);
  assert.equal(ask.t, "menu");
  assert.equal(ask.text, "/effort");
  const pop = document.getElementById("msgmenu");
  assert.equal(pop.hidden, false);
  assert.equal(p.S.menuSession, p.S.attached, "the menu belongs to the attached session");
  p.fillMenu({ t: "menu", rid: ask.rid, id: "q1", title: "Effort", options: ["low", "high"] });
  assert.deepEqual([...pop.querySelectorAll("button")].map((b) => b.textContent), ["low", "high"]);
  assert.deepEqual(Object.values(JSON.parse(localStorage.getItem("deck-menu-cache"))).map((e) => e.options), [["low", "high"]]);
  pop.querySelectorAll("button")[1].click();
  assert.deepEqual(sock.sent.at(-1), { t: "answer", id: "q1", value: "high" });
  assert.equal(pop.hidden, true);
  assert.equal(p.S.menuReq, null);
});

test("a pick from the cached list before the agent answers is sent once its menu comes", async () => {
  const { p, sock } = await liveChat();
  key("/mode").click();
  const first = sock.sent.at(-1);
  p.fillMenu({ t: "menu", rid: first.rid, id: "q1", options: ["Ask", "Auto"] });
  p.closeMenu();
  key("/mode").click();
  const second = sock.sent.at(-1);
  const pop = document.getElementById("msgmenu");
  assert.deepEqual([...pop.querySelectorAll("button")].map((b) => b.textContent), ["Ask", "Auto"], "the cached list shows at once");
  pop.querySelectorAll("button")[1].click();
  assert.equal(sock.sent.at(-1).t, "menu", "nothing answered yet: the agent has not sent its menu");
  p.fillMenu({ t: "menu", rid: second.rid, id: "q2", options: ["Ask", "Auto "] });
  assert.deepEqual(sock.sent.at(-1), { t: "answer", id: "q2", value: "Auto " }, "matched after trimming");
});

test("the Harness and a key-row menu never show together", async () => {
  const { p } = await liveChat();
  document.getElementById("harnessbtn").click();
  assert.equal(document.getElementById("harness").hidden, false);
  key("/effort").click();
  assert.equal(document.getElementById("harness").hidden, true, "opening a menu shuts the Harness");
  assert.ok(p.S.menuReq);
  document.getElementById("harnessbtn").click();
  assert.equal(p.S.menuReq, null, "opening the Harness shuts the menu");
  assert.equal(document.getElementById("msgmenu").hidden, true);
  document.dispatchEvent(Object.assign(new Event("keydown"), { key: "Escape" }));
  assert.equal(document.getElementById("harness").hidden, true, "Escape shuts the Harness");
});

// A draft chat in the main pane: nothing started on the host yet.
async function draftChat() {
  const p = await boot();
  const draft = p.createDraft({ type: "claude" });
  p.S.sessions = [draft];
  p.S.chatNames = new Set([draft.name]);
  p.S.attached = draft.name;
  p.attachChat(draft.name);
  return { p, draft, v: p.S.chatView };
}
const started = () => page.dom.window.fetches.filter((f) => f.method === "POST" && f.url.endsWith("/api/agent"));

test("a draft chat's Effort menu stays local; its other menus start the chat, or drop when it cannot start", async () => {
  const { p, draft, v } = await draftChat();
  const before = started().length;
  key("/effort").click();
  const pop = document.getElementById("msgmenu");
  assert.equal(pop.querySelector(".mmtitle").textContent, "Effort");
  const levels = [...pop.querySelectorAll("button")];
  assert.ok(levels.length > 0);
  levels.at(-1).click();
  assert.equal(p.getDraft(draft.name).effort, levels.at(-1).textContent);
  assert.equal(started().length, before, "no chat started");

  p.answers.push(() => ({ __status: 500, error: "no" }));
  key("/mode").click();
  assert.deepEqual(plain(v.outbox.map((m) => m.t)), ["menu"], "the menu waits in the outbox");
  assert.equal(p.S.menuSession, draft.name);
  assert.equal(started().length, before + 1, "the chat starts with no prompt");
  assert.equal(started().at(-1).body.text, undefined);
  await tick(5);
  assert.deepEqual(v.outbox, [], "the chat could not start, so the menu request is dropped");
  assert.equal(pop.hidden, true);
});

test("a slash key on a draft queues the command and starts the chat; a menu follows the chat's new name", async () => {
  const { p, draft, v } = await draftChat();
  p.answers.push(() => ({ session: "deck-claude-7", row: null }));
  document.querySelector('#harness button[data-cmd="/new"]').click();
  assert.deepEqual(plain(v.outbox), [{ t: "say", d: "/new", via: "PC browser", now: false }]);
  assert.equal(started().at(-1).body.agent, "claude");
  await tick(5);
  assert.equal(p.isDraft(draft.name), false, "the draft became a real session");

  const second = await draftChat();
  p.answers.push(() => ({ __status: 500, error: "no" }));
  document.querySelector('#harness button[data-cmd="/new"]').click();
  assert.equal(second.v.outbox.length, 1);
  await tick(5);
  assert.deepEqual(second.v.outbox, [], "a chat that cannot start takes its command back");

  const third = await draftChat();
  key("/mode").click();
  assert.equal(p.S.menuSession, third.draft.name);
  p.migrateComposerKey(third.draft.name, "home/deck-claude-9");
  assert.equal(p.S.menuSession, "home/deck-claude-9");
  p.closeMenu();
});

test("a menu on a button far along a narrow key row is pulled back inside the composer", async () => {
  const { p } = await liveChat();
  const btn = key("/mode");
  const pop = document.getElementById("msgmenu"), box = pop.parentElement;
  const rect = (left, width) => ({ left, right: left + width, width, top: 0, bottom: 0, height: 0 });
  box.getBoundingClientRect = () => rect(0, 400);
  pop.getBoundingClientRect = () => rect(parseFloat(pop.style.left) || 0, 220);
  btn.getBoundingClientRect = () => rect(260, 50);
  const mbr = btn.closest(".mbr");
  const cls = mbr.getAttribute("class");
  const reopen = () => { p.closeMenu(); btn.click(); };
  mbr.setAttribute("class", "");
  reopen();
  assert.equal(pop.style.left, "180px", "right edge on the box's right edge (260 + 220 would end at 480 of 400)");
  btn.getBoundingClientRect = () => rect(20, 50);
  reopen();
  assert.equal(pop.style.left, "20px", "a button near the start keeps the menu lined up with it");
  mbr.setAttribute("class", cls);
  pop.getBoundingClientRect = () => rect(-30, 220);
  btn.getBoundingClientRect = () => rect(150, 50);
  reopen();
  assert.equal(pop.style.left, "auto");
  assert.equal(pop.style.right, "170px", "a right-aligned menu that runs off the left edge moves back right");
  p.closeMenu();
});

test("Project saves a folder or a project name, with the session name encoded", async () => {
  const { p } = await liveChat("desk/repo name#1");
  const seen = [];
  p.answers.push((m, url, body) => { seen.push({ m, url, body }); return {}; });
  document.getElementById("projectbtn").click();
  const dlg = document.getElementById("projdlg");
  assert.equal(dlg.open, true);
  dlg.querySelector('[name="project"]').value = "~/code/proj";
  document.getElementById("projform").dispatchEvent(new Event("submit"));
  await tick(5);
  // api() sends a host/name route to that host's /peer path, with the name still encoded.
  assert.deepEqual(plain(seen), [{ m: "PUT", url: "/peer/desk/api/sessions/repo%20name%231/project", body: { folder: "~/code/proj" } }]);
  assert.equal(dlg.open, false);
});
