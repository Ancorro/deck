const test = require("node:test");
const assert = require("node:assert/strict");
const { setupDom, load, tick, Ev } = require("./frontend_dom.cjs");

const plain = (x) => JSON.parse(JSON.stringify(x));

let page;
async function boot() {
  if (page) return page;
  const answers = [];
  const dom = setupDom({ wide: true, fetch: (m, url, body) => answers.shift()?.(m, url, body) });
  const core = await load("app/01-core.js");
  const prefs = await load("app/02-prefs.js");
  const chat = await load("app/07-chat.js");
  const composer = await load("app/09-composer.js");
  page = { dom, answers, ...core, ...prefs, ...chat, ...composer };
  return page;
}
const lastToast = () => [...document.querySelectorAll("#toasts .toast")].at(-1)?.textContent || "";
const fakeSocket = () => ({ readyState: 1, sent: [], send(d) { this.sent.push(JSON.parse(d)); }, close() {} });
const row = (name, extra = {}) => ({ name, host: name.split("/")[0], type: "claude", label: "Claude", chat: true, running: true, created: 1, ...extra });

async function chats(name = "home/deck-claude-1", { side = "", sessions = [] } = {}) {
  const p = await boot();
  p.S.sessions = [row(name), ...(side ? [row(side, { created: 2 })] : []), ...sessions];
  p.S.chatNames = new Set(p.S.sessions.filter((s) => s.chat).map((s) => s.name));
  p.S.prefs.sendmode = "queue";
  p.useDraft(name);
  p.S.attached = name;
  p.attachChat(name);
  p.setChatShell(true);
  const main = p.S.chatView;
  main.socket = fakeSocket();
  let right = null;
  if (side) {
    p.setPane({ k: "chat2" }, { pickName: side });
    right = p.sidePane.view;
    right.socket = fakeSocket();
  } else if (p.S.pane.k === "chat2") p.setPane({ k: "none" });
  return { p, main, right };
}
const msg = () => document.getElementById("msg");
const msg2 = () => document.getElementById("chat2msg");
const key = (el, k, extra = {}) => { const ev = new Ev("keydown", { key: k, ...extra }); el.dispatchEvent(ev); return ev; };
const type = (el, text) => { el.value = text; el.dispatchEvent(new Ev("input")); };
const submitMain = () => document.getElementById("say").dispatchEvent(new Ev("submit"));
const submitSide = () => document.getElementById("chat2say").dispatchEvent(new Ev("submit"));

test("main chat: a message goes out with its mentions and files, empties the box and its saved draft", async () => {
  const { p, main } = await chats("home/deck-claude-1", { sessions: [row("home/ml-run", { title: "ML run", created: 5 })] });
  p.sessionAttaches.set("home/deck-claude-1", [{ id: "u1", kind: "upload", title: "a.png", text: "Uploaded to home: /tmp/a.png (1 KB)", open: false }]);
  type(msg(), "look @ml-run");
  submitMain();
  const said = main.socket.sent.at(-1);
  assert.equal(said.t, "say");
  assert.equal(said.now, false);
  assert.match(said.d, /^look @ml-run\n\n---\nAttached:\n\n## 1\. File: a\.png/);
  assert.match(said.d, /\[Deck: mentioned sessions: @ml-run -> "ML run"/);
  assert.equal(msg().value, "");
  assert.equal(p.sessionAttaches.has("home/deck-claude-1"), false, "the files went with the message");
  assert.equal(JSON.parse(localStorage.getItem("deck-drafts") || "{}")["home/deck-claude-1"], undefined);
});

test("main chat: files still uploading hold the send", async () => {
  const { p, main } = await chats();
  p.sessionAttaches.set("home/deck-claude-1", [{ id: "u", kind: "upload", title: "big", text: "", open: false, fixed: true }]);
  type(msg(), "wait");
  const before = main.socket.sent.length;
  submitMain();
  assert.equal(main.socket.sent.length, before);
  assert.equal(msg().value, "wait");
  p.sessionAttaches.delete("home/deck-claude-1");
});

test("Ctrl+Enter sends a typed message now, or the waiting messages when the box is empty", async () => {
  const { main } = await chats();
  type(msg(), "go");
  assert.equal(key(msg(), "Enter", { ctrlKey: true }).defaultPrevented, true);
  assert.deepEqual(plain(main.socket.sent.at(-1)), { t: "say", d: "go", via: "PC browser", now: true });
  const waiting = document.createElement("div");
  waiting.className = "cmsg user cqueued csending";
  waiting.innerHTML = '<div class="qacts"><button class="qnow">Send now</button></div>';
  main.box.append(waiting);
  key(msg(), "Enter", { ctrlKey: true });
  assert.deepEqual(main.socket.sent.at(-1), { t: "sendnow" });
  waiting.remove();
});

test("/btw: empty reopens the last side answer, a question goes out, a draft must start first", async () => {
  const { p, main } = await chats();
  type(msg(), "/btw");
  submitMain();
  assert.equal(lastToast(), "Usage: /btw <question>", "no side answer yet to reopen");
  assert.equal(msg().value, "");
  type(msg(), "/btw what port?");
  submitMain();
  assert.deepEqual(plain(main.socket.sent.at(-1)), { t: "say", d: "/btw what port?", via: "PC browser" });

  const draft = p.createDraft({ type: "claude" });
  p.S.sessions = [draft];
  p.useDraft(draft.name);
  p.S.attached = draft.name;
  p.attachChat(draft.name);
  type(msg(), "/btw early?");
  submitMain();
  assert.equal(lastToast(), "Send a first message before using /btw");
  assert.equal(msg().value, "/btw early?", "nothing sent from a draft");
  assert.deepEqual(p.S.chatView.outbox, []);
});

test("main chat: a draft's first message starts the chat; if it cannot start, the text comes back", async () => {
  const p = await boot();
  const draft = p.createDraft({ type: "claude" });
  p.S.sessions = [draft];
  p.useDraft(draft.name);
  p.S.attached = draft.name;
  p.attachChat(draft.name);
  p.answers.push(() => ({ __status: 500, error: "down" }));
  type(msg(), "hello");
  submitMain();
  assert.equal(msg().value, "");
  const post = page.dom.window.fetches.at(-1);
  assert.equal(post.body.text, "hello");
  await tick(5);
  assert.equal(msg().value, "hello", "restored after the failed start");
});

test("split chat: a message shows Sending at once, keeps focus and empties the box", async () => {
  const { p, right } = await chats("home/deck-claude-1", { side: "home/deck-claude-2" });
  type(msg2(), "side hello");
  submitSide();
  assert.deepEqual(plain(right.socket.sent.at(-1)), { t: "say", d: "side hello", via: "PC browser" });
  assert.ok(right.box.querySelector(".csending"), "the Sending bubble shows before the agent echoes");
  assert.equal(right.working, true);
  assert.equal(msg2().value, "");
  assert.equal(document.activeElement, msg2());
  p.setOptimisticWorking(right, false);
});

test("split chat: an offline host says so; an empty /btw also drops the box's files", async () => {
  const { p, right } = await chats("home/deck-claude-1", { side: "home/deck-claude-2" });
  p.S.sessions.find((s) => s.name === "home/deck-claude-2").offline = true;
  type(msg2(), "hi");
  const before = right.socket.sent.length;
  submitSide();
  assert.equal(lastToast(), "That host is offline");
  assert.equal(right.socket.sent.length, before);
  assert.equal(msg2().value, "hi");
  p.S.sessions.find((s) => s.name === "home/deck-claude-2").offline = false;
  p.sessionAttaches.set("home/deck-claude-2", [{ id: "q", kind: "quote", text: "x", from: "a.md", open: false }]);
  type(msg2(), "/btw");
  submitSide();
  assert.equal(p.sessionAttaches.has("home/deck-claude-2"), false);
});

test("the / palette lists commands for the agent and skills; Tab fills one in, Escape closes", async () => {
  const { p } = await chats();
  p.invalidateSlashSkills();
  p.answers.push(() => ({ skills: [{ name: "reports", description: "Write reports", source: "" }] }));
  type(msg(), "/");
  msg().setSelectionRange(1, 1);
  msg().dispatchEvent(new Ev("input"));
  await tick(5);
  const pop = document.getElementById("slashmenu");
  assert.equal(pop.hidden, false);
  const names = [...pop.querySelectorAll(".slashcmd")].map((x) => x.textContent);
  assert.ok(names.includes("/btw") && names.includes("/clear"), "claude gets /clear");
  assert.ok(!names.includes("/thinking"), "pi's /thinking is not offered to claude");
  assert.ok(names.includes("/reports"), "skills follow the commands");
  assert.ok(page.dom.window.fetches.some((f) => f.url === "/api/skills?all=1"), "skills come from /api/skills?all=1");
  type(msg(), "/rep");
  msg().setSelectionRange(4, 4);
  msg().dispatchEvent(new Ev("input"));
  key(msg(), "Tab");
  assert.equal(msg().value, "/reports ");
  type(msg(), "/");
  msg().setSelectionRange(1, 1);
  msg().dispatchEvent(new Ev("input"));
  key(msg(), "Escape");
  assert.equal(pop.hidden, true);
  type(msg(), "");
});

test("the @ palette offers other sessions and inserts a handle", async () => {
  const { p } = await chats("home/deck-claude-1", { sessions: [row("desk/bug-fix", { title: "Bug fix", type: "codex", created: 3 })] });
  type(msg(), "ask @bug");
  msg().setSelectionRange(8, 8);
  msg().dispatchEvent(new Ev("input"));
  const pop = document.getElementById("slashmenu");
  assert.deepEqual([...pop.querySelectorAll(".slashcmd")].map((x) => x.textContent), ["@desk/bug-fix"]);
  key(msg(), "Enter");
  assert.equal(msg().value, "ask @desk/bug-fix ");
  assert.equal(p.S.menuReq, null);
  type(msg(), "");
});

test("Up and Down recall sent messages per box and bring back what was being typed", async () => {
  const { p, main, right } = await chats("home/h1", { side: "home/h2" });
  main.userHistory = ["first msg", "second msg"];
  right.userHistory = ["side one"];
  p.recordSentMessage("home/h1", "/btw side q");
  type(msg(), "wip draft");
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, true);
  assert.equal(msg().value, "/btw side q");
  key(msg(), "ArrowUp");
  assert.equal(msg().value, "second msg");
  key(msg(), "ArrowUp");
  assert.equal(msg().value, "first msg");
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, true, "stays on the oldest");
  assert.equal(msg().value, "first msg");
  key(msg(), "ArrowDown");
  key(msg(), "ArrowDown");
  key(msg(), "ArrowDown");
  assert.equal(msg().value, "wip draft");
  assert.equal(key(msg(), "ArrowDown").defaultPrevented, false);
  key(msg2(), "ArrowUp");
  assert.equal(msg2().value, "side one", "split chat has its own history");
  key(msg2(), "ArrowDown");
  assert.equal(msg2().value, "");

  type(msg(), "line 1\nline 2");
  msg().setSelectionRange(8, 8);
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, false);
  msg().setSelectionRange(3, 3);
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, true, "on the first line, Up recalls");
  p.resetHistoryNav("main");
  type(msg(), "abc");
  msg().setSelectionRange(0, 3);
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, false);
  assert.equal(key(msg(), "ArrowUp", { shiftKey: true }).defaultPrevented, false);
  type(msg(), "");
});

test("editing or moving to the last line of a recalled message still allows Down to return to the saved draft", async () => {
  const { p, main, right } = await chats("home/h3", { side: "home/h4" });
  main.userHistory = ["first", "line 1\nline 2\nline 3"];
  right.userHistory = ["side old"];

  type(msg(), "my wip draft");
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, true);
  assert.equal(msg().value, "line 1\nline 2\nline 3");
  type(msg(), "second edited");
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, true);
  assert.equal(msg().value, "first");
  assert.equal(key(msg(), "ArrowDown").defaultPrevented, true);
  assert.equal(msg().value, "second edited");
  assert.equal(key(msg(), "ArrowDown").defaultPrevented, true);
  assert.equal(msg().value, "my wip draft");
  assert.equal(key(msg(), "ArrowDown").defaultPrevented, false);

  assert.equal(key(msg(), "ArrowUp").defaultPrevented, true);
  assert.equal(msg().value, "line 1\nline 2\nline 3");
  msg().dispatchEvent(new Ev("pointerdown"));
  msg().setSelectionRange(8, 8);
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, false);
  assert.equal(key(msg(), "ArrowDown").defaultPrevented, false);
  msg().setSelectionRange(16, 16);
  assert.equal(key(msg(), "ArrowDown").defaultPrevented, true);
  assert.equal(msg().value, "my wip draft");

  p.resetHistoryNav("main");
  type(msg(), "a very long soft-wrapped line without any explicit newline characters at all");
  msg().offsetHeight = 64;
  msg().scrollHeight = 64;
  msg().setSelectionRange(40, 40);
  assert.equal(key(msg(), "ArrowUp").defaultPrevented, false);
  msg().offsetHeight = 0;
  msg().scrollHeight = 0;

  type(msg2(), "side draft");
  assert.equal(key(msg2(), "ArrowUp").defaultPrevented, true);
  assert.equal(msg2().value, "side old");
  type(msg2(), "side old tweak");
  assert.equal(key(msg2(), "ArrowDown").defaultPrevented, true);
  assert.equal(msg2().value, "side draft");
  type(msg(), "");
  type(msg2(), "");
});

test("sent-message history drops Deck's notes and files and follows a draft to its real name", async () => {
  const { p } = await chats("home/draft-x");
  assert.equal(p.cleanHistoryText('check @s2\n\n[Deck: mentioned sessions: @s2 -> "Test"]'), "check @s2");
  assert.equal(p.cleanHistoryText("look\n\n[Deck: the reader beside this chat has open: notes.md (showing)]"), "look");
  assert.equal(p.cleanHistoryText("summarize\n\n---\nAttached:\n\n## 1. Document: a.md\n\nbody"), "summarize");
  assert.equal(p.cleanHistoryText("---\nAttached:\n\n## 1. File: x.png"), "");
  assert.equal(p.cleanHistoryText("[Request interrupted by user]"), "");
  p.recordSentMessage("home/draft-x", "hello draft");
  p.migrateComposerKey("home/draft-x", "home/deck-claude-99");
  const { main } = await chats("home/deck-claude-99");
  main.userHistory = [];
  key(msg(), "ArrowUp");
  assert.equal(msg().value, "hello draft");
  type(msg(), "");
});

test("each session keeps its own unsent text in both boxes", async () => {
  const { p } = await chats("home/a", { side: "home/b" });
  type(msg(), "for a");
  type(msg2(), "for b");
  msg().dispatchEvent(new Ev("blur", { bubbles: false }));
  msg2().dispatchEvent(new Ev("blur", { bubbles: false }));
  p.useDraft("home/c");
  assert.equal(msg().value, "");
  p.useChat2Draft(null);
  assert.equal(msg2().value, "");
  p.useDraft("home/a");
  p.useChat2Draft("home/b");
  assert.equal(msg().value, "for a");
  assert.equal(msg2().value, "for b");
  const saved = JSON.parse(localStorage.getItem("deck-drafts"));
  assert.deepEqual([saved["home/a"]?.text, saved["home/b"]?.text], ["for a", "for b"]);
  type(msg(), ""); type(msg2(), "");
  msg().dispatchEvent(new Ev("blur", { bubbles: false }));
  msg2().dispatchEvent(new Ev("blur", { bubbles: false }));
});

test("pasted files upload to the chat they are pasted in; plain text is left to the browser", async () => {
  const { p } = await chats("home/up1");
  const seen = [];
  p.answers.push((m, url) => { seen.push(url); return { name: "pasted.png", host: "home", path: "/tmp/pasted.png", size: 2048 }; });
  p.S.view = "term";
  const file = { name: "image.png", type: "image/png", size: 10 };
  globalThis.File = class { constructor(parts, name, o) { Object.assign(this, { name, type: o.type, size: 10 }); } };
  const text = new Ev("paste", { clipboardData: { files: [] } });
  msg().dispatchEvent(text);
  assert.equal(text.defaultPrevented, false);
  const ev = new Ev("paste", { clipboardData: { files: [file] } });
  msg().dispatchEvent(ev);
  assert.equal(ev.defaultPrevented, true);
  await tick(5);
  assert.match(seen[0], /\/peer\/home\/api\/sessions\/up1\/upload\?name=pasted-[\d-]+\.png$/);
  assert.equal(p.sessionAttaches.get("home/up1")[0].text, "Uploaded to home: /tmp/pasted.png (2 KB)");
  p.sessionAttaches.delete("home/up1");
});

test("FlowSpec workflows load from peers, match /flowspec and /workflow, and attach workflow tag notes", async () => {
  const { p, main } = await chats("workstation/deck-agy-1");
  p.S.hostsSeen = [{ name: "home", online: true, sessions: [] }, { name: "workstation", online: true, sessions: [] }];
  p.invalidateSlashSkills();
  const wfRows = [
    {
      id: "dual-pool-auditor-workflow",
      name: "Research & Audit",
      runHost: "workstation",
      description: "Dual-pool workflow with workers and auditors",
      category: "research",
      nodeCount: 9,
      edgeCount: 18,
      file: "/tmp/agent-workflow-viewer/workflows/dual-pool-auditor-workflow.json",
    },
    {
      id: "model-specializer",
      name: "Model Specializer",
      description: "Domain model adaptation pipeline",
      category: "research",
      nodeCount: 10,
      edgeCount: 16,
      file: "/tmp/agent-workflow-viewer/workflows/model-specializer.json",
    },
  ];
  const seen = [];
  const origShift = p.answers.shift.bind(p.answers);
  p.answers.shift = () => (m, url) => {
    seen.push(url);
    if (url.startsWith("/api/skills")) return { skills: [] };
    if (url === "/api/flowspec/workflows") return { workflows: [] };
    if (url === "/peer/workstation/api/flowspec/workflows?local=1") return { workflows: wfRows };
    return undefined;
  };
  try {
    msg().focus();
    type(msg(), "/flow");
    msg().setSelectionRange(5, 5);
    msg().dispatchEvent(new Ev("input"));
    await tick(10);
    const pop = document.getElementById("slashmenu");
    assert.equal(pop.hidden, false);
    assert.ok(seen.includes("/peer/workstation/api/flowspec/workflows?local=1"));
    const flowCmds = [...pop.querySelectorAll(".slashcmd")].map((x) => x.textContent);
    assert.ok(flowCmds.includes("/research-and-audit"), "matches FlowSpec source");
    assert.ok(flowCmds.includes("/model-specializer"), "matches all FlowSpec workflows on /flow");

    type(msg(), "/workflow");
    msg().setSelectionRange(9, 9);
    msg().dispatchEvent(new Ev("input"));
    const wfCmds = [...pop.querySelectorAll(".slashcmd")].map((x) => x.textContent);
    assert.ok(wfCmds.includes("/model-specializer"), "matches workflows keyword even when id omits workflow");

    type(msg(), "/research-and-audit run this");
    submitMain();
    const sentLocal = main.socket.sent.at(-1).d;
    assert.match(sentLocal, /\[Deck: tagged workflows: \/research-and-audit -> "Research & Audit" \(9 roles, 18 edges,/);
    assert.match(sentLocal, /API http:\/\/127\.0\.0\.1:4173\/api\/workflows\/dual-pool-auditor-workflow\/summary\)\]/);

    const remoteNote = p.withMentions("/dual-pool-auditor-workflow check", "home/deck-claude-1");
    assert.match(remoteNote, /definition host workstation/);
    assert.match(remoteNote, /run on workstation/);
    assert.doesNotMatch(remoteNote, /127\.0\.0\.1:4173/);
  } finally {
    p.answers.shift = origShift;
    type(msg(), "");
  }
});

test("main chat: text that answers an open question leaves no Sending bubble behind", async () => {
  const { main } = await chats("home/deck-claude-9");
  const card = document.createElement("div");
  card.className = "cask";
  card.append(document.createElement("button"));
  main.box.append(card);
  type(msg(), "my own answer");
  submitMain();
  assert.equal(main.socket.sent.at(-1).d, "my own answer");
  assert.equal(main.box.querySelectorAll(".csending").length, 0);
});
