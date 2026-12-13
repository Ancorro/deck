// Up/Down arrow recalls previous messages in both the main composer (#msg) and PC Split Chat (#chat2msg),
// merging chat history with locally sent commands (including /btw and terminal composer messages).
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const composerSrc = fs.readFileSync(path.join(__dirname, "../deck/static/app/09-composer.js"), "utf8");
const chatSrc = fs.readFileSync(path.join(__dirname, "../deck/static/app/07-chat.js"), "utf8");

function makeBox(initial = "") {
  return {
    value: initial,
    selectionStart: initial.length,
    selectionEnd: initial.length,
    scrollTop: 0,
    scrollHeight: 24,
    offsetHeight: 24,
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
  };
}

function makeKey(key, extra = {}) {
  let prevented = false;
  return {
    key,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    isComposing: false,
    ...extra,
    preventDefault() { prevented = true; },
    get prevented() { return prevented; },
  };
}

function loadHistoryEnv(opts = {}) {
  const start = composerSrc.indexOf("// ---- Up/Down arrow message history ----");
  const end = composerSrc.indexOf("let drafts = {}", start);
  const block = composerSrc.slice(start, end);
  const migStart = composerSrc.indexOf("function migrateComposerKey(");
  const migEnd = composerSrc.indexOf("function useDraft(", migStart);
  const migBlock = composerSrc.slice(migStart, migEnd);

  const storage = new Map(Object.entries(opts.storage || {}));
  const msgBox = makeBox(opts.msg || "");
  const chat2Box = makeBox(opts.chat2msg || "");
  const calls = { closePalette: [], fitMsg: 0, sync: 0, keep: 0, sync2: 0, keep2: 0 };
  let attached = opts.attached ?? "h/s1";
  let chat2Name = opts.chat2Name ?? "h/s2";
  let chatView = opts.chatView ?? { name: "h/s1", userHistory: [] };
  let chat2View = opts.chat2View ?? { name: "h/s2", userHistory: [] };

  const ctx = {
    $: (sel) => (sel === "#msg" ? msgBox : sel === "#chat2msg" ? chat2Box : null),
    get attached() { return attached; },
    set attached(v) { attached = v; },
    get chat2Name() { return chat2Name; },
    set chat2Name(v) { chat2Name = v; },
    get chatView() { return chatView; },
    set chatView(v) { chatView = v; },
    get chat2View() { return chat2View; },
    set chat2View(v) { chat2View = v; },
    drafts: {},
    sessionAttaches: new Map(),
    draftFor: null,
    chat2DraftFor: null,
    menuSession: null,
    setMenuSession: () => {},
    closePalette: (k) => calls.closePalette.push(k),
    fitMsg: () => { calls.fitMsg++; },
    syncHasText: () => { calls.sync++; },
    keepDraft: () => { calls.keep++; },
    syncChat2HasText: () => { calls.sync2++; },
    keepChat2Draft: () => { calls.keep2++; },
    getComputedStyle: () => ({ lineHeight: "20px", fontSize: "14px", paddingTop: "2px", paddingBottom: "2px" }),
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    Date,
    JSON,
    Object,
    Array,
    String,
  };
  vm.createContext(ctx);
  vm.runInContext(
    `${block}\n${migBlock}\nthis.out = { cleanHistoryText, recordSentMessage, mergeMsgHistory, sessionMsgHistory, handleHistoryKey, handleChat2HistoryKey, resetHistoryNav, clearHistoryPristine, onHistoryInput, isAtBoundaryLine, migrateComposerKey, historyNav };`,
    ctx,
  );
  return { ...ctx.out, ctx, msgBox, chat2Box, calls, storage };
}

test("cleanHistoryText strips Deck notes and attachments and ignores interruption markers", () => {
  const { cleanHistoryText } = loadHistoryEnv();
  assert.equal(
    cleanHistoryText("check @s2\n\n[Deck: mentioned sessions: @s2 -> \"Test\"]"),
    "check @s2",
  );
  assert.equal(
    cleanHistoryText("look at this\n\n[Deck: the reader beside this chat has open: notes.md (showing)]"),
    "look at this",
  );
  assert.equal(
    cleanHistoryText("summarize\n\n---\nAttached:\n\n## 1. Document: a.md\n\nbody"),
    "summarize",
  );
  assert.equal(cleanHistoryText("---\nAttached:\n\n## 1. File: x.png"), "");
  assert.equal(cleanHistoryText("[Request interrupted by user]"), "");
  assert.equal(cleanHistoryText("   \n  "), "");
});

test("mergeMsgHistory combines bridge history with local /btw and in-flight messages without duplicates", () => {
  const { mergeMsgHistory } = loadHistoryEnv();
  assert.deepEqual(
    [...mergeMsgHistory(["from phone", "first", "second"], ["first", "/btw quick q", "second", "in flight"])],
    ["from phone", "first", "/btw quick q", "second", "in flight"],
  );
  assert.deepEqual([...mergeMsgHistory(["y", "y", "ok"], ["ok", "ok"])], ["y", "ok"]);
  assert.deepEqual([...mergeMsgHistory([], ["ls -la", "git status"])], ["ls -la", "git status"]);
});

test("ArrowUp and ArrowDown cycle previous messages and restore saved draft in #msg and #chat2msg", () => {
  const env = loadHistoryEnv({
    chatView: { name: "h/s1", userHistory: ["first msg", "second msg"] },
    chat2View: { name: "h/s2", userHistory: ["side one"] },
  });
  env.recordSentMessage("h/s1", "/btw side q");
  env.msgBox.value = "wip draft";
  env.msgBox.setSelectionRange(9, 9);

  // Up -> newest (/btw side q), then second msg, then first msg, then stays at oldest
  const up1 = makeKey("ArrowUp");
  assert.equal(env.handleHistoryKey("main", up1), true);
  assert.equal(up1.prevented, true);
  assert.equal(env.msgBox.value, "/btw side q");
  assert.equal(env.msgBox.selectionStart, "/btw side q".length);
  assert.deepEqual(env.calls.closePalette, ["main"]);

  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), true);
  assert.equal(env.msgBox.value, "second msg");

  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), true);
  assert.equal(env.msgBox.value, "first msg");

  const upExtra = makeKey("ArrowUp");
  assert.equal(env.handleHistoryKey("main", upExtra), true);
  assert.equal(upExtra.prevented, true);
  assert.equal(env.msgBox.value, "first msg");

  // Down walks forward and restores the exact saved draft
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), true);
  assert.equal(env.msgBox.value, "second msg");
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), true);
  assert.equal(env.msgBox.value, "/btw side q");
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), true);
  assert.equal(env.msgBox.value, "wip draft");
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), false);

  // Right pane (#chat2msg) has independent history and navigation
  const c2Up = makeKey("ArrowUp");
  assert.equal(env.handleChat2HistoryKey(c2Up), true);
  assert.equal(env.chat2Box.value, "side one");
  assert.equal(env.handleChat2HistoryKey(makeKey("ArrowDown")), true);
  assert.equal(env.chat2Box.value, "");
});

test("multi-line and soft-wrapped text respect caret movement while keeping rapid Up/Down cycling smooth", () => {
  const env = loadHistoryEnv({
    chatView: { name: "h/s1", userHistory: ["older", "line 1\nline 2\nline 3"] },
  });

  // Rapid Up, Up skips smoothly past a multi-line message while pristine
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), true);
  assert.equal(env.msgBox.value, "line 1\nline 2\nline 3");
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), true);
  assert.equal(env.msgBox.value, "older");
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), true);
  assert.equal(env.msgBox.value, "line 1\nline 2\nline 3");

  // Moving caret (ArrowLeft or pointerdown) exits pristine mode so Up/Down move inside the multi-line text
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowLeft")), false);
  env.msgBox.setSelectionRange(8, 8); // middle line ("line 2")
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), false);
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), false);

  // Caret on the first line (even not at 0) allows ArrowUp; caret on the last line (even not at end) allows ArrowDown
  env.msgBox.setSelectionRange(3, 3); // middle of "line 1"
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), true);
  assert.equal(env.msgBox.value, "older");

  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), true);
  assert.equal(env.msgBox.value, "line 1\nline 2\nline 3");
  env.clearHistoryPristine("main");
  env.msgBox.setSelectionRange(16, 16); // middle of "line 3" (val.length is 20)
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), true);
  assert.equal(env.msgBox.value, "");

  // Soft-wrapped single paragraph draft with caret not at 0 is not hijacked
  env.resetHistoryNav("main");
  env.msgBox.value = "a very long soft-wrapped line without any explicit newline characters at all";
  env.msgBox.scrollHeight = 64; // > 1.6 * 20 + 4
  env.msgBox.setSelectionRange(40, 40);
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), false);

  // Modified keys and non-collapsed selections are left to the browser
  env.msgBox.value = "";
  env.msgBox.scrollHeight = 24;
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp", { shiftKey: true })), false);
  env.msgBox.value = "abc";
  env.msgBox.setSelectionRange(0, 3);
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), false);
});

test("editing a recalled message still allows ArrowDown to return to the saved draft", () => {
  const env = loadHistoryEnv({
    msg: "my wip draft",
    chat2msg: "side draft",
    chatView: { name: "h/s1", userHistory: ["first", "second"] },
    chat2View: { name: "h/s2", userHistory: ["side old"] },
  });

  // Recall "second", edit it, then ArrowDown returns to "my wip draft"
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), true);
  assert.equal(env.msgBox.value, "second");
  env.msgBox.value = "second edited";
  env.msgBox.setSelectionRange(13, 13);
  env.onHistoryInput("main");

  // Going up then down preserves the in-progress edit, and another down restores the saved draft
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), true);
  assert.equal(env.msgBox.value, "first");
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), true);
  assert.equal(env.msgBox.value, "second edited");
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), true);
  assert.equal(env.msgBox.value, "my wip draft");
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowDown")), false);

  // Same for PC Split Chat (#chat2msg)
  assert.equal(env.handleChat2HistoryKey(makeKey("ArrowUp")), true);
  assert.equal(env.chat2Box.value, "side old");
  env.chat2Box.value = "side old tweak";
  env.chat2Box.setSelectionRange(14, 14);
  env.onHistoryInput("chat2");
  assert.equal(env.handleChat2HistoryKey(makeKey("ArrowDown")), true);
  assert.equal(env.chat2Box.value, "side draft");
});

test("migrateComposerKey carries message history from a draft session to its real name", () => {
  const env = loadHistoryEnv({ attached: "h/draft-1", chatView: { name: "h/draft-1", userHistory: [] } });
  env.recordSentMessage("h/draft-1", "hello draft");
  env.migrateComposerKey("h/draft-1", "h/deck-claude-99");
  env.ctx.attached = "h/deck-claude-99";
  env.ctx.chatView = { name: "h/deck-claude-99", userHistory: [] };
  assert.equal(env.handleHistoryKey("main", makeKey("ArrowUp")), true);
  assert.equal(env.msgBox.value, "hello draft");
});

test("wiring checks: palette runs before history, peer messages excluded, and both composers record sends", () => {
  assert.match(
    composerSrc,
    /\$\("#msg"\)\.addEventListener\("keydown", \(ev\) => \{\s*if \(handlePaletteKey\("main", ev\)\) return;\s*if \(handleHistoryKey\("main", ev\)\) return;/,
  );
  assert.match(
    chatSrc,
    /\$\("#chat2msg"\)\?\.addEventListener\("keydown", \(e\) => \{\s*if \(handleChat2PaletteKey\(e\)\) return;\s*if \(handleChat2HistoryKey\(e\)\) return;/,
  );
  assert.match(chatSrc, /const peerFrom = AGENT_FROM\.test\(ev\.from \|\| ""\) \? ev\.from : "";\s*if \(!peerFrom\) \{/);
  assert.match(chatSrc, /recordSentMessage\(v\.name, rawVal\);/);
  assert.match(composerSrc, /recordSentMessage\(target, rawTyped\);/);
  assert.match(composerSrc, /\$\("#msg"\)\.oninput = \(ev\) => \{ onHistoryInput\("main"\);/);
  assert.match(composerSrc, /\$\("#chat2msg"\)\?\.addEventListener\("input", \(\) => \{ onHistoryInput\("chat2"\);/);
});
