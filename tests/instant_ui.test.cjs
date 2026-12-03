const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const coreSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/01-core.js'), 'utf8');
const chatSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/07-chat.js'), 'utf8');
const tabsSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/05-tabs.js'), 'utf8');

function loadCoreHelpers() {
  const start = coreSrc.indexOf('const draftSessions = new Map();');
  const end = coreSrc.indexOf('async function poll()', start);
  const block = coreSrc.slice(start, end);
  let renders = 0;
  const ctx = {
    HOME_HOST: 'cloud',
    AGENT_NAME: { claude: 'Claude', codex: 'Codex', agy: 'Gemini' },
    prefs: { hosting: true },
    sessions: [],
    syncSeen: '1',
    coreHooks: { onSessions: () => {}, remoteHost: () => 'desk' },
    fullName: (n) => (!n || n.includes('/') ? n : `cloud/${n}`),
    render: () => { renders++; },
    Map, Date, Math, Object, Boolean, Array,
  };
  vm.createContext(ctx);
  vm.runInContext(
    block + '\nthis.apiOut = { isDraft, getDraft, createDraft, dropDraft, markPendingDelete, clearPendingDelete, patchSession, clearSessionPatch, upsertSession, shown, getSessions: () => sessions, getRenders: () => renders };',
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
    sessions: [{ name: 'cloud/s1', offline: false }],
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
