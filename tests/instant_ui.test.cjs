const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const coreSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/01-core.js'), 'utf8');
const chatSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/07-chat.js'), 'utf8');
const tabsSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/05-tabs.js'), 'utf8');
const composerSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/09-composer.js'), 'utf8');

function loadCoreHelpers() {
  const start = coreSrc.indexOf('const draftSessions = new Map();');
  const end = coreSrc.indexOf('async function poll()', start);
  const block = coreSrc.slice(start, end);
  let renders = 0;
  const S = { prefs: { hosting: true }, sessions: [], syncSeen: '1', remoteHost: 'desk' };
  const ctx = {
    HOME_HOST: 'cloud',
    AGENT_NAME: { claude: 'Claude', codex: 'Codex', agy: 'Gemini' },
    S,
    emitEvent: () => {},
    fullName: (n) => (!n || n.includes('/') ? n : `cloud/${n}`),
    render: () => { renders++; },
    Map, Set, Date, Math, Object, Boolean, Array,
  };
  vm.createContext(ctx);
  vm.runInContext(
    block + '\nthis.apiOut = { isDraft, getDraft, createDraft, dropDraft, markPendingDelete, clearPendingDelete, patchSession, clearSessionPatch, upsertSession, shown, getSessions: () => S.sessions, getRenders: () => renders };',
    ctx,
  );
  return ctx.apiOut;
}

test('local drafts, optimistic patches, and pending deletes survive stale polls cleanly', () => {
  const c = loadCoreHelpers();
  const draft = c.createDraft({ host: 'desk', type: 'codex' });
  assert.equal(c.isDraft(draft.name), true);
  assert.equal(c.getDraft(draft.name).title, 'New chat');
  assert.equal(c.getSessions().some((s) => s.name === draft.name && s.draft), true);

  // Server poll arrives without the local draft: draft stays merged in sessions.
  c.shown([{ name: 'cloud/s1', host: 'cloud', title: 'Old', type: 'claude', running: true }]);
  assert.equal(c.getSessions().some((s) => s.name === draft.name), true);
  assert.equal(c.getSessions().some((s) => s.name === 'cloud/s1'), true);

  // Optimistic patch (rename/swap) overrides stale server poll until cleared.
  c.patchSession('cloud/s1', { title: 'Renamed', type: 'codex' });
  c.shown([{ name: 'cloud/s1', host: 'cloud', title: 'Old', type: 'claude', running: true }]);
  const patched = c.getSessions().find((s) => s.name === 'cloud/s1');
  assert.equal(patched.title, 'Renamed');
  assert.equal(patched.type, 'codex');

  c.clearSessionPatch('cloud/s1');
  assert.equal(c.getSessions().find((s) => s.name === 'cloud/s1').title, 'Old');

  // Pending delete hides a closed tab even if a stale poll still reports it.
  c.markPendingDelete('cloud/s1');
  assert.equal(c.getSessions().some((s) => s.name === 'cloud/s1'), false);
  c.shown([{ name: 'cloud/s1', host: 'cloud', title: 'Old', type: 'claude', running: true }]);
  assert.equal(c.getSessions().some((s) => s.name === 'cloud/s1'), false);

  // Dropping a draft removes it immediately.
  assert.equal(c.dropDraft(draft.name), true);
  assert.equal(c.isDraft(draft.name), false);
});

test('queueChatPayload buffers messages while socket connects and flushChatOutbox delivers them in order', () => {
  const start = chatSrc.indexOf('function flushChatOutbox(');
  const end = chatSrc.indexOf('function migrateDraftChat(', start);
  const block = chatSrc.slice(start, end);
  const sent = [], connected = [], shown = [];
  const ctx = {
    S: { sessions: [{ name: 'cloud/s1', offline: false }] },
    isDraft: () => false,
    connectChat: (n) => connected.push(n),
    showOptimisticSending: (v, text) => shown.push(text),
    JSON,
  };
  vm.createContext(ctx);
  vm.runInContext(block + '\nthis.flushChatOutbox = flushChatOutbox; this.queueChatPayload = queueChatPayload;', ctx);

  const v = { name: 'cloud/s1', outbox: [], socket: { readyState: 0, send: (s) => sent.push(JSON.parse(s)) } };
  assert.equal(ctx.queueChatPayload(v, { t: 'say', d: 'first' }), true);
  assert.equal(ctx.queueChatPayload(v, { t: 'say', d: 'second' }), true);
  assert.equal(sent.length, 0);
  assert.deepEqual(shown, ['first', 'second']);
  assert.deepEqual(connected, ['cloud/s1', 'cloud/s1']);

  v.socket.readyState = 1;
  ctx.flushChatOutbox(v);
  assert.deepEqual(sent, [{ t: 'say', d: 'first' }, { t: 'say', d: 'second' }]);
  assert.equal(v.outbox.length, 0);
});

test('materializeDraft posts prompt with picked model/effort and rolls back cleanly on error', async () => {
  const start = tabsSrc.indexOf('async function materializeDraft(');
  const end = tabsSrc.indexOf('async function newShell(', start);
  const block = tabsSrc.slice(start, end);
  const posted = [], migrated = [], toasts = [];
  const draft = {
    name: 'desk/draft-1', host: 'desk', label: 'Claude', title: 'New chat', type: 'claude',
    model: 'sonnet', effort: 'high', computer: false, worktree: false, cwd: '',
    created: 100, state: 'your_turn', draft: true, customTitle: false, committing: false,
  };
  const fakeBox = { querySelectorAll: () => [] };
  const fakeView = { name: draft.name, box: fakeBox, pendingStart: null };
  let failNext = false;
  const ctx = {
    HOME_HOST: 'cloud',
    getDraft: (n) => (n === draft.name ? draft : null),
    fullName: (n) => n,
    chatCache: new Map([[draft.name, fakeView]]),
    showOptimisticSending: () => {},
    setOptimisticWorking: () => {},
    patchSession: (_n, patch) => Object.assign(draft, patch),
    startOn: async (p, body, host) => {
      if (failNext) throw new Error('host unreachable');
      posted.push({ p, body, host });
      return { session: `${host}/deck-claude-99`, row: { name: 'deck-claude-99', type: 'claude', state: 'working', running: true } };
    },
    migrateDraftChat: (from, to, row) => migrated.push({ from, to, row }),
    api: async () => ({}),
    toast: (m) => toasts.push(m),
    errText: (e) => e.message,
    Date, Math, String, encodeURIComponent,
  };
  vm.createContext(ctx);
  vm.runInContext(block + '\nthis.materializeDraft = materializeDraft;', ctx);

  // Error path rolls back committing state and shows toast.
  failNext = true;
  assert.equal(await ctx.materializeDraft(draft.name, { text: 'hello world' }), null);
  assert.equal(draft.committing, false);
  assert.equal(draft.state, 'your_turn');
  assert.equal(draft.title, 'New chat');
  assert.deepEqual(toasts, ['host unreachable']);

  // Success path passes model + effort + text in one /api/agent call and migrates chat view.
  failNext = false;
  const real = await ctx.materializeDraft(draft.name, { text: 'hello world' });
  assert.equal(real, 'desk/deck-claude-99');
  assert.deepEqual(JSON.parse(JSON.stringify(posted)), [{
    p: '/api/agent',
    body: { agent: 'claude', text: 'hello world', model: 'sonnet', effort: 'high' },
    host: 'desk',
  }]);
  assert.equal(migrated.length, 1);
  assert.equal(migrated[0].from, 'desk/draft-1');
  assert.equal(migrated[0].to, 'desk/deck-claude-99');
});

test('sendDraftCommand and openMenu run slash commands and bridge menus on draft chats', async () => {
  const sendStart = composerSrc.indexOf('function sendDraftCommand(');
  const sendEnd = composerSrc.indexOf('for (const k of document.querySelectorAll', sendStart);
  const sendBlock = composerSrc.slice(sendStart, sendEnd);

  const menuStart = composerSrc.indexOf('function openMenu(');
  const menuEnd = composerSrc.indexOf('function fillMenu(', menuStart);
  const menuBlock = composerSrc.slice(menuStart, menuEnd);

  const migrateStart = composerSrc.indexOf('function migrateComposerKey(');
  const migrateEnd = composerSrc.indexOf('function useDraft(', migrateStart);
  const migrateBlock = composerSrc.slice(migrateStart, migrateEnd);

  const materializeCalls = [];
  const patches = [];
  let failMat = false;
  let attached = 'cloud/draft-1';
  let menuReq = null;
  let menuSession = null;
  const draft = { name: 'cloud/draft-1', type: 'claude', committing: false };
  const fakeView = { name: 'cloud/draft-1', outbox: [] };
  const pop = { hidden: true, dataset: {}, children: [], replaceChildren(...xs) { this.children = xs; } };
  const btn = { dataset: { cmd: '/resume' }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };
  const S = { attached: 'cloud/draft-1', chatView: fakeView, menuReq: null, menuSession: null };
  const ctx = {
    $: (sel) => (sel === '#msgmenu' ? pop : null),
    AGENTS: [{ id: 'claude', effort: ['low', 'medium', 'high'] }],
    VIA: 'PC browser',
    S,
    isDraft: (n) => n === draft.name,
    getDraft: (n) => (n === draft.name ? draft : null),
    patchSession: (n, p) => patches.push({ n, p }),
    renderDraftStatus: () => {},
    showHarness: () => {},
    closeSlash: () => {},
    closeMenu: () => { pop.hidden = true; S.menuReq = null; },
    openModelPicker: () => {},
    menuCacheKey: () => '',
    getCachedMenu: () => null,
    renderMenuOptions: () => {},
    placeMenu: () => {},
    pendingMenuPicks: new Map(),
    queueChatPayload: (v, payload) => { v.outbox.push(payload); return true; },
    materializeDraft: async (name, opts) => {
      materializeCalls.push({ name, opts });
      return failMat ? null : 'cloud/deck-claude-1';
    },
    toast: () => {},
    h: (tag, attrs, ...kids) => ({ tag, attrs, kids }),
    drafts: {},
    sessionAttaches: new Map(),
    draftFor: null,
    localStorage: { setItem: () => {} },
    setTimeout: () => 0,
    Date, JSON,
  };
  vm.createContext(ctx);
  vm.runInContext(
    `${sendBlock}\n${menuBlock}\n${migrateBlock}\nthis.out = { sendDraftCommand, openMenu, migrateComposerKey };`,
    ctx,
  );

  // 1. Slash command on a draft chat queues {t:"say"} and materializes with empty text.
  let failed = false;
  assert.equal(ctx.out.sendDraftCommand('cloud/draft-1', '/plan fix it', { onFail: () => { failed = true; } }), true);
  await Promise.resolve();
  assert.equal(failed, false);
  assert.deepEqual(JSON.parse(JSON.stringify(materializeCalls)), [{ name: 'cloud/draft-1', opts: { text: '' } }]);
  assert.equal(fakeView.outbox.length, 1);
  assert.equal(fakeView.outbox[0].t, 'say');
  assert.equal(fakeView.outbox[0].d, '/plan fix it');

  // 2. Materialization failure rolls back the queued command and invokes onFail.
  fakeView.outbox.length = 0;
  materializeCalls.length = 0;
  failMat = true;
  ctx.out.sendDraftCommand('cloud/draft-1', '/resume', { onFail: () => { failed = true; } });
  await Promise.resolve();
  assert.equal(failed, true);
  assert.equal(fakeView.outbox.length, 0);

  // 3. Effort menu on a draft stays local without materializing.
  failMat = false;
  materializeCalls.length = 0;
  const effBtn = { dataset: { cmd: '/effort' }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };
  ctx.out.openMenu(effBtn);
  assert.equal(materializeCalls.length, 0);
  assert.equal(pop.hidden, false);

  // 4. Bridge menu (/resume) on a draft queues {t:"menu"}, materializes with empty text, and migrates menuSession.
  ctx.out.openMenu(btn);
  assert.equal(fakeView.outbox.length, 1);
  assert.equal(fakeView.outbox[0].t, 'menu');
  assert.equal(fakeView.outbox[0].text, '/resume');
  assert.equal(S.menuSession, 'cloud/draft-1');
  ctx.out.migrateComposerKey('cloud/draft-1', 'cloud/deck-claude-1');
  assert.equal(S.menuSession, 'cloud/deck-claude-1');
  await Promise.resolve();
  assert.deepEqual(JSON.parse(JSON.stringify(materializeCalls)), [{ name: 'cloud/draft-1', opts: { text: '' } }]);
});

test('migrateDraftChat connects and flushes outbox even if user switched tabs during materialization', () => {
  const start = chatSrc.indexOf('function renameCachedView(');
  const end = chatSrc.indexOf('function scheduleChatReconnect(', start);
  const block = chatSrc.slice(start, end);
  const connected = [];
  const fakeView = { name: 'cloud/draft-1', outbox: [{ t: 'say', d: '/resume' }], restored: false };
  const chatCache = new Map([['cloud/draft-1', fakeView]]);
  const mainPane = { name: 'cloud/other-tab', view: null };
  const sidePane = { name: '', view: null };
  const ctx = {
    chatCache,
    S: { attached: 'cloud/other-tab' },
    mainPane,
    sidePane,
    saveChat2State: () => {},
    syncChat2Picker: () => {},
    migrateComposerKey: () => {},
    dropDraft: () => {},
    upsertSession: () => {},
    hostOf: () => 'cloud',
    saveState: () => {},
    sessionKey: () => 'deck-session',
    connectChat: (n) => connected.push(n),
  };
  vm.createContext(ctx);
  vm.runInContext(`${block}\nthis.migrateDraftChat = migrateDraftChat;`, ctx);

  ctx.migrateDraftChat('cloud/draft-1', 'cloud/deck-claude-2', { name: 'deck-claude-2' });
  assert.equal(chatCache.get('cloud/deck-claude-2'), fakeView);
  assert.deepEqual(connected, ['cloud/deck-claude-2']);

  // Also verify right-pane draft migration updates sidePane.name, saves state, syncs picker, and connects.
  const rightView = { name: 'cloud/draft-2', outbox: [], restored: false };
  chatCache.set('cloud/draft-2', rightView);
  sidePane.name = 'cloud/draft-2';
  sidePane.view = rightView;
  let savedRight = 0, syncedRight = 0;
  ctx.saveChat2State = () => { savedRight++; };
  ctx.syncChat2Picker = () => { syncedRight++; };
  ctx.migrateDraftChat('cloud/draft-2', 'cloud/deck-codex-3', { name: 'deck-codex-3' });
  assert.equal(sidePane.name, 'cloud/deck-codex-3');
  assert.equal(savedRight, 1);
  assert.equal(syncedRight, 1);
  assert.deepEqual(connected, ['cloud/deck-claude-2', 'cloud/deck-codex-3']);
});

test('split-view right-pane draft stays attached through migrateDraftChat and stale session snapshots', () => {
  const coreStart = coreSrc.indexOf('const draftSessions = new Map();');
  const coreEnd = coreSrc.indexOf('async function poll()', coreStart);
  const coreBlock = coreSrc.slice(coreStart, coreEnd);

  const migStart = chatSrc.indexOf('function renameCachedView(');
  const migEnd = chatSrc.indexOf('function scheduleChatReconnect(', migStart);
  const migBlock = chatSrc.slice(migStart, migEnd);

  const candStart = chatSrc.indexOf('function chat2Candidates(');
  const candEnd = chatSrc.indexOf('function sideAttaches(', candStart);
  const candBlock = chatSrc.slice(candStart, candEnd);

  const syncStart = chatSrc.indexOf('function sessionIconNode(');
  const syncEnd = chatSrc.indexOf('function enterChat2(', syncStart);
  const syncBlock = chatSrc.slice(syncStart, syncEnd);

  for (const extraChats of [[{ name: 'cloud/other', host: 'cloud', chat: true, running: true, title: 'Other', created: 2 }], []]) {
    const attachedCalls = [], connected = [];
    let detached = 0;
    const baseSessions = [
      { name: 'cloud/left', host: 'cloud', chat: true, running: true, title: 'Left', created: 1 },
      ...extraChats,
    ];
    const titleEl = { textContent: '' };
    const S = { prefs: { hosting: true }, sessions: [], syncSeen: '1', attached: 'cloud/left', pane: { k: 'chat2' }, remoteHost: 'desk' };
    const mainPane = { name: 'cloud/left', view: null };
    const sidePane = { name: '', view: null };
    const ctx = {
      HOME_HOST: 'cloud',
      AGENT_NAME: { claude: 'Claude', codex: 'Codex', agy: 'Gemini' },
      S,
      mainPane,
      sidePane,
      chatCache: new Map(),
      emitEvent: (ev) => { if (ev === 'sessions') ctx.syncChat2Picker(); },
      fullName: (n) => (!n || n.includes('/') ? n : `cloud/${n}`),
      hostOf: (n) => (n.includes('/') ? n.slice(0, n.indexOf('/')) : 'cloud'),
      hostLabel: (h) => h,
      tint: () => '#ff6a33',
      icon: () => '✳',
      ICON: { computer: '▭' },
      $: (sel) => (sel === '#chat2title' ? titleEl : null),
      render: () => {},
      saveState: () => {},
      sessionKey: () => 'deck-session',
      saveChat2State: () => {},
      migrateComposerKey: () => {},
      setChat2EmptyState: () => {},
      syncChat2Chips: () => {},
      attachChat2: (n) => { attachedCalls.push(n); sidePane.name = n; },
      detachChat2: () => { detached++; sidePane.view = null; },
      connectChat: (n) => connected.push(n),
      Map, Set, Date, Math, Object, Boolean, Array,
    };
    vm.createContext(ctx);
    vm.runInContext(
      `${coreBlock}\n${migBlock}\n${candBlock}\n${syncBlock}\n` +
      'this.createDraft = createDraft; this.shown = shown; this.markPendingDelete = markPendingDelete; ' +
      'this.migrateDraftChat = migrateDraftChat; this.syncChat2Picker = syncChat2Picker; ' +
      'this.getSessions = () => S.sessions;',
      ctx,
    );

    ctx.shown(baseSessions);
    const draft = ctx.createDraft({ host: 'cloud', type: 'claude' });
    const rightView = { name: draft.name, outbox: [], restored: false };
    ctx.chatCache.set(draft.name, rightView);
    sidePane.name = draft.name;
    sidePane.view = rightView;
    ctx.syncChat2Picker();
    assert.equal(sidePane.name, draft.name);
    attachedCalls.length = 0;
    detached = 0;

    // Sending first message materializes the draft into a real session: must stay on it.
    ctx.migrateDraftChat(draft.name, 'cloud/deck-claude-new', {
      name: 'deck-claude-new', chat: true, running: true, title: 'New session', created: 10,
    });
    assert.equal(sidePane.name, 'cloud/deck-claude-new');
    assert.equal(sidePane.view, rightView);
    assert.equal(detached, 0);
    assert.deepEqual(attachedCalls, []);
    assert.deepEqual(connected, ['cloud/deck-claude-new']);
    assert.equal(ctx.getSessions().some((s) => s.name === draft.name), false);
    assert.equal(ctx.getSessions().some((s) => s.name === 'cloud/deck-claude-new'), true);

    // A stale server snapshot arriving before the backend stream includes the new session must not kick chat2 off it.
    ctx.shown(baseSessions);
    assert.equal(sidePane.name, 'cloud/deck-claude-new');
    assert.equal(detached, 0);
    assert.deepEqual(attachedCalls, []);

    // Once the server snapshot includes the new session, its authoritative row takes over and deletion works immediately.
    ctx.shown([
      ...baseSessions,
      { name: 'cloud/deck-claude-new', host: 'cloud', chat: true, running: true, title: 'Server title', created: 10 },
    ]);
    assert.equal(ctx.getSessions().find((s) => s.name === 'cloud/deck-claude-new')?.title, 'Server title');
    ctx.markPendingDelete('cloud/deck-claude-new');
    assert.equal(ctx.getSessions().some((s) => s.name === 'cloud/deck-claude-new'), false);
  }
});

test('chat menus are mutually exclusive, right-aligned menus clamp left overflow, and tabMenu includes Restart', () => {
  assert.match(composerSrc, /function showHarness\(on\) \{\s*if \(on\) \{ closeMenu\(\); closeSlash\(\); \}/);
  assert.match(composerSrc, /function openMenu\(btn\) \{\s*showHarness\(false\);\s*closeSlash\(\);\s*closeMenu\(\);/);
  assert.match(composerSrc, /const overL = \(o\.left - pop\.getBoundingClientRect\(\)\.left\) \/ uiZoom\(\);/);
  assert.match(tabsSrc, /const agentChat = s\.chat && !s\.draft && AGENT_TYPES\.includes\(s\.type\);/);
  assert.match(tabsSrc, /agentChat \? item\("Restart"/);
});
