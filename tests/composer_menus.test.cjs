const test = require("node:test");
const assert = require("node:assert/strict");
const { setupDom, load, tick } = require("./frontend_dom.cjs");

const plain = (x) => JSON.parse(JSON.stringify(x));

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
  assert.deepEqual(plain(seen), [{ m: "PUT", url: "/peer/desk/api/sessions/repo%20name%231/project", body: { folder: "~/code/proj" } }]);
  assert.equal(dlg.open, false);
});

const SAMPLE_PROVIDERS = [
  {
    id: "claude",
    name: "Claude",
    models: [
      { model: "claude-sonnet-4-5-low", displayName: "Sonnet 4.5 (low)" },
      { model: "claude-sonnet-4-5-med", displayName: "Sonnet 4.5 (medium)" },
      { model: "claude-sonnet-4-5-high", displayName: "Sonnet 4.5 (high)" },
      { model: "claude-opus-4-6", displayName: "Opus 4.6" },
      { model: "claude-haiku-4-5", displayName: "Haiku 4.5" },
    ],
  },
  {
    id: "codex",
    name: "Codex",
    models: [
      { model: "gpt-5", displayName: "GPT-5" },
      { model: "gpt-5-mini", displayName: "GPT-5 Mini" },
      { model: "o3-pro", displayName: "o3 Pro" },
      { model: "o4-mini", displayName: "o4 Mini" },
    ],
  },
];

async function openModels(name = "home/deck-claude-1", providers = SAMPLE_PROVIDERS, curModel = "", type = "claude") {
  const ctx = await liveChat(name, type);
  ctx.p.S.ws = null;
  document.getElementById("agentbar").dataset.model = "";
  const modelKey = key("/model");
  modelKey.dataset.raw = curModel;
  ctx.p.answers.length = 0;
  ctx.p.answers.push((m, url) => (url.endsWith("/api/models") ? { providers } : undefined));
  modelKey.click();
  await tick(10);
  ctx.p.answers.length = 0;
  return { ...ctx, pop: document.getElementById("msgmenu"), modelKey };
}

test("model picker defaults to Recently used, shows note or current model, and Browse all switches to All", async () => {
  const p0 = await boot();
  delete p0.S.prefs.recent_models;
  localStorage.removeItem("deck-recent-models");
  const { p, pop } = await openModels("home/deck-claude-1");
  const railBtns = [...pop.querySelectorAll(".mprailbtn")];
  assert.equal(railBtns[0].getAttribute("aria-label"), "Recently used");
  assert.equal(railBtns[0].classList.contains("on"), true);
  assert.equal(railBtns[1].getAttribute("aria-label"), "All providers");
  assert.equal(pop.querySelector(".mpgtitle").textContent, "Recently used");
  assert.equal(pop.querySelector(".mmnote").textContent, "Models you pick appear here.");

  const browse = pop.querySelector(".mpmore");
  assert.equal(browse.textContent, "Browse all models ›");
  browse.click();
  const afterBtns = [...pop.querySelectorAll(".mprailbtn")];
  assert.equal(afterBtns[1].classList.contains("on"), true, "Browse all models switches to All providers tab");
  assert.deepEqual([...pop.querySelectorAll(".mpgroup .mpgtitle")].map((el) => el.textContent), ["Claude", "Codex"]);
  p.closeMenu();

  await openModels("home/deck-claude-1", SAMPLE_PROVIDERS, "claude-opus-4-6");
  assert.deepEqual([...pop.querySelectorAll(".mprow .mpname")].map((el) => el.textContent), ["Opus 4.6"]);
  key("/model").dataset.raw = "";
  p.closeMenu();
});

test("model picker records recent picks, deduplicates grouped variants, orders newest-first, and caps display at 5", async () => {
  const p0 = await boot();
  delete p0.S.prefs.recent_models;
  localStorage.removeItem("deck-recent-models");
  const { p, sock, pop } = await openModels("home/deck-claude-1");

  const pickFromAll = async (provLabel, modelTitle, effortText = null) => {
    pop.querySelector(`.mprailbtn[aria-label="${provLabel}"]`).click();
    const row = [...pop.querySelectorAll(".mprow")].find((r) => r.querySelector(".mpname").textContent === modelTitle);
    assert.ok(row, `expected row ${modelTitle}`);
    if (effortText) [...row.querySelectorAll(".mpeff")].find((b) => b.textContent === effortText).click();
    else row.querySelector(".mprowmain").click();
    await tick(5);
  };

  await pickFromAll("Claude", "Sonnet 4.5", "H");
  assert.equal(sock.sent.at(-1).d, "/model claude-sonnet-4-5-high");

  for (const [prov, name] of [
    ["Claude", "Opus 4.6"],
    ["Claude", "Haiku 4.5"],
    ["Codex", "GPT-5"],
    ["Codex", "GPT-5 Mini"],
    ["Codex", "o3 Pro"],
    ["Codex", "o4 Mini"],
  ]) {
    await openModels("home/deck-claude-1");
    await pickFromAll(prov, name);
  }

  await openModels("home/deck-claude-1");
  await pickFromAll("Claude", "Sonnet 4.5", "L");

  const stored = JSON.parse(localStorage.getItem("deck-recent-models"));
  assert.equal(stored.length, 7, "stores all distinct picks up to 12");
  assert.deepEqual(stored[0], { p: "claude", m: "claude-sonnet-4-5-low" });
  assert.equal(stored.filter((x) => x.p === "claude" && x.m.startsWith("claude-sonnet-4-5")).length, 1, "effort variants deduplicate");

  const reopened = await openModels("home/deck-claude-1");
  const recentNames = [...pop.querySelectorAll(".mprow .mpname")].map((el) => el.textContent);
  assert.deepEqual(recentNames, ["Sonnet 4.5", "o4 Mini", "o3 Pro", "GPT-5 Mini", "GPT-5"], "caps Recent display at 5 newest-first");
  assert.equal(pop.querySelectorAll(".mprow .mpprovtag").length, 5, "recent rows show provider tags");
  const sonnetSaved = pop.querySelector('.mprow .mpeff.saved');
  assert.equal(sonnetSaved?.textContent, "L", "inactive recent row highlights saved effort variant");

  pop.querySelector(".mprow .mprowmain").click();
  assert.equal(reopened.sock.sent.at(-1).d, "/model claude-sonnet-4-5-low");
  assert.ok(page.dom.window.fetches.some((f) => f.method === "POST" && f.url.endsWith("/api/models/recent")), "posts model use to server");
  p.closeMenu();

  await openModels("desk/deck-claude-1", [SAMPLE_PROVIDERS[0]]);
  assert.deepEqual(
    [...pop.querySelectorAll(".mprow .mpname")].map((el) => el.textContent),
    ["Sonnet 4.5", "Haiku 4.5", "Opus 4.6"],
  );
  p.closeMenu();
});

test("typing in the search box from the default Recently used tab searches across all providers", async () => {
  const p0 = await boot();
  delete p0.S.prefs.recent_models;
  localStorage.removeItem("deck-recent-models");
  const { p, pop } = await openModels("home/deck-claude-1");
  assert.equal(pop.querySelector('.mprailbtn[aria-label="Recently used"]').classList.contains("on"), true);
  const search = pop.querySelector(".mpsearch");
  search.value = "gpt-5";
  search.dispatchEvent(new Event("input"));
  assert.deepEqual([...pop.querySelectorAll(".mprow .mpname")].map((el) => el.textContent), ["GPT-5", "GPT-5 Mini"]);
  assert.deepEqual([...pop.querySelectorAll(".mpgroup .mpgtitle")].map((el) => el.textContent), ["Codex"]);
  p.closeMenu();
});

test("empty draft provider name does not falsely match a model, and typing /model records recent use", async () => {
  const p = await boot();
  p.S.prefs.recent_models = [];
  const agyProviders = [
    {
      id: "agy", name: "Gemini",
      models: [
        { model: "gemini-4-neon-medium", displayName: "Gemini Neon (Medium)" },
        { model: "gemini-helium-xhigh", displayName: "Gemini Helium (XHigh)" },
      ],
    },
  ];
  const { p: p2, pop } = await openModels("home/deck-agy-1", agyProviders, "Gemini", "agy");
  assert.equal(pop.querySelectorAll(".mprow").length, 0, "bare provider name must not match Gemini Neon");
  p2.closeMenu();
  p.recordSentMessage("home/deck-agy-1", "/model gemini-helium-xhigh");
  assert.deepEqual(plain(p.S.prefs.recent_models), [{ p: "agy", m: "gemini-helium-xhigh" }]);
});

test("composer status buttons split hyphenated effort, show orchestrator planner/executor, and show draft defaults", async () => {
  const { p, v } = await liveChat("home/deck-agy-status", "agy");
  v.orchestrator = false;
  p.mainPane.renderStatus({ t: "status", parts: ["gemini-4-neon-high", "Context 10% used"], mode: "yolo", ts: 1 });
  assert.equal(key("/model").textContent, "Gemini 4 Neon");
  assert.equal(key("/effort").textContent, "High");

  v.orchestrator = true;
  p.mainPane.renderStatus({
    t: "status",
    parts: ["gemini-pro-orchestrator-neon", "plan: Neon (High)", "exec: Helium (Medium)"],
    mode: "yolo",
    orchestrator: true,
    ts: 2,
  });
  assert.equal(key("/model").textContent, "Orchestrator Neon");
  assert.equal(key("/model").title, "Model: gemini-pro-orchestrator-neon");
  assert.equal(key("/planner").textContent, "Plan: Neon (High)");
  assert.equal(key("/executor").textContent, "Exec: Helium (Medium)");

  p.mainPane.renderStatus({ t: "status", parts: ["gemini-pro-orchestrator-neon"], mode: "yolo", orchestrator: true, ts: 3 });
  assert.equal(key("/planner").textContent, "Plan: Default");
  assert.equal(key("/executor").textContent, "Exec: Default");

  p.S.prefs.model = { agy: "gemini-4-neon-medium" };
  p.S.prefs.effort = { agy: "low" };
  const draft = p.createDraft({ host: "home", type: "agy" });
  p.S.attached = draft.name;
  p.attachChat(draft.name);
  p.renderDraftStatus(draft.name);
  assert.equal(key("/model").textContent, "Gemini 4 Neon");
  assert.equal(key("/effort").textContent, "Medium");

  p.S.prefs.model = { agy: "gemini-pro-orchestrator-neon" };
  p.renderDraftStatus(draft.name);
  assert.equal(key("/model").textContent, "Orchestrator Neon");
  assert.equal(key("/planner").textContent, "Plan: Default");
  assert.equal(key("/executor").textContent, "Exec: Default");
  p.dropDraft(draft.name);
});
