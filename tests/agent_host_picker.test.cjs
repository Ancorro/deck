const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../deck/static/app/05-tabs.js'), 'utf8');
const start = source.indexOf('let newSessionRequest =');
const end = source.indexOf('$("#newclose")', start);
const core = fs.readFileSync(path.join(__dirname, '../deck/static/app/01-core.js'), 'utf8');
const helpers = core.slice(core.indexOf('const AGENTS ='), core.indexOf('const TEXT_LABEL')) + '\n' +
  core.slice(core.indexOf('const agentsOn ='), core.indexOf('function icon')) + '\n' +
  core.slice(core.indexOf('const hostBase ='), core.indexOf('\n', core.indexOf('const hostBase ='))) + '\n';

function picker(remote, prefs = { agents: ['claude', 'codex', 'opencode', 'pi'] }) {
  const calls = [], list = { children: [], replaceChildren(...children) { this.children = children; } };
  const heading = {};
  const dialog = { open: false, shown: 0, querySelector: () => heading,
    showModal() { this.open = true; this.shown++; }, close() { this.open = false; } };
  const store = new Map();
  const worktreeBox = { checked: false };
  let seq = 0;
  const ctx = {
    HOME_HOST: 'cloud', S: { prefs }, ICON: { computer: '▭' },
    readJson: (k, fallback) => store.has(k) ? JSON.parse(store.get(k)) : fallback,
    writeJson: (k, v) => store.set(k, JSON.stringify(v)),
    errText: (e) => e instanceof Error ? e.message : String(e),
    wide: { matches: false },
    $: (selector) => ({ '#newsess': dialog, '#newlist': list, '#newwt': worktreeBox })[selector] ?? null,
    h: (tag, attrs, ...children) => ({ tag, ...attrs, children }), icon: (type) => type,
    hostRow: ({ glyph, title, onclick }) => ({ children: [{ children: [glyph] }, { children: [title] }], onclick }),
    createDraft: (opts) => {
      const target = opts.host || 'cloud';
      const draft = { ...opts, host: target, name: `${target}/draft-${++seq}` };
      calls.push({ draft });
      return draft;
    },
    api: async (method, url, body) => {
      calls.push({ method, url, body });
      return method === 'GET' ? await remote() : { session: 'deck-agy-test' };
    },
    poll: async () => {}, openSession: (name) => calls.push({ opened: name }),
    openChat2: (name) => calls.push({ openedChat2: name }),
    newShell: () => {}, toast: (message) => calls.push({ error: message }),
    saveSetting: async (fields) => { calls.push({ saved: fields }); Object.assign(prefs, fields); },
    opened: [],
  };
  vm.createContext(ctx);
  vm.runInContext(helpers + source.slice(start, end) + '\nthis.openNew = openNew;', ctx);
  return { ctx, calls, list, dialog };
}

test('cloud page offers agy installed on the selected PC and opens a local draft for it immediately', async () => {
  const { ctx, calls, list } = picker(async () => ({ agents: ['claude', 'codex', 'opencode', 'agy'] }));
  await ctx.openNew('desk');
  assert.equal(calls[0].url, '/peer/desk/api/settings');
  const agy = list.children.find((row) => row.children[1].children[0] === 'Gemini');
  assert.ok(agy);
  assert.ok(!list.children.some((row) => row.children[1].children[0] === 'Pi'));
  await agy.onclick();
  assert.equal(calls.filter((c) => c.method === 'POST').length, 0);
  assert.deepEqual({ ...calls[1].draft }, { host: 'desk', type: 'agy', computer: false, worktree: false, name: 'desk/draft-1' });
  assert.equal(calls[2].opened, 'desk/draft-1');
});

test('remote host picker renders immediately from cache on repeat opens while refreshing in background', async () => {
  let fetches = 0;
  let releaseSecond;
  const { ctx, list, dialog } = picker(() => {
    fetches++;
    if (fetches === 1) return Promise.resolve({ agents: ['claude', 'agy'] });
    return new Promise((resolve) => { releaseSecond = resolve; });
  });
  await ctx.openNew('desk');
  dialog.close();
  // Second open must populate immediately without waiting for the second network call.
  const second = ctx.openNew('desk');
  assert.deepEqual(labels(list), ['Terminal', 'Claude', 'Gemini']);
  assert.equal(fetches, 2);
  releaseSecond({ agents: ['claude', 'codex'] });
  await second;
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(labels(list), ['Terminal', 'Claude', 'Codex']);
});

test('home picker uses home capabilities without a peer request', async () => {
  const { ctx, calls, list } = picker(() => assert.fail('unexpected peer request'));
  await ctx.openNew();
  assert.equal(calls.length, 0);
  assert.ok(!list.children.some((row) => row.children[1].children[0] === 'Gemini'));
});

test('late peer response cannot overwrite a newer host picker', async () => {
  let release;
  const { ctx, list } = picker(() => new Promise((resolve) => { release = resolve; }));
  const pending = ctx.openNew('desk');
  await ctx.openNew('cloud');
  release({ agents: ['agy'] });
  await pending;
  assert.ok(!list.children.some((row) => row.children[1].children[0] === 'Gemini'));
});

test('unreachable selected host shows its error without offering local agents', async () => {
  const { ctx, list } = picker(async () => { throw Error('desk is offline'); });
  await ctx.openNew('desk');
  assert.equal(list.children[0].children[0], 'desk is offline');
});

const labels = (list) => list.children.map((row) => row.children?.[1]?.children[0]).filter(Boolean);

test('picker offers only the agents set up on the host', async () => {
  const { ctx, list } = picker(null, { agents: ['claude', 'pi'] });
  await ctx.openNew();
  assert.deepEqual(labels(list), ['Terminal', 'Claude', 'Pi']);
});

test('choose-each-time off starts the default agent without the picker', async () => {
  const { ctx, calls, dialog } = picker(null, { agents: ['claude', 'codex'], agentpick: false, agent: 'codex' });
  await ctx.openNew();
  assert.equal(dialog.open, false);
  assert.equal(calls[0].draft.type, 'codex');
  assert.equal(calls[1].opened, 'cloud/draft-1');
});

test('choose-each-time off falls back to the picker when the default agent is not set up', async () => {
  const { ctx, calls, dialog, list } = picker(null, { agents: ['claude'], agentpick: false, agent: 'codex' });
  await ctx.openNew();
  assert.equal(dialog.open, true);
  assert.equal(calls.length, 0);
  assert.deepEqual(labels(list), ['Terminal', 'Claude']);
});

test('choose-each-time off starts the default agent on another host when it is set up there', async () => {
  const { ctx, calls, dialog } = picker(async () => ({ agents: ['codex'] }), { agents: ['claude', 'codex'], agentpick: false, agent: 'codex' });
  await ctx.openNew('desk');
  assert.equal(dialog.open, false);
  assert.equal(calls[1].draft.host, 'desk');
  assert.equal(calls[1].draft.type, 'codex');
});

test('holding + opens the picker even with choose-each-time off', async () => {
  const { ctx, calls, dialog, list } = picker(null, { agents: ['claude', 'codex'], agentpick: false, agent: 'codex' });
  await ctx.openNew('', true);
  assert.equal(dialog.open, true);
  assert.equal(calls.length, 0);
  assert.deepEqual(labels(list), ['Terminal', 'Claude', 'Codex']);
});

test('choose-each-time off never flashes the picker while another host answers (user: "annoying dialogue")', async () => {
  const { ctx, calls, dialog } = picker(async () => ({ agents: ['codex'] }), { agents: ['claude', 'codex'], agentpick: false, agent: 'codex' });
  await ctx.openNew('desk');
  assert.equal(dialog.shown, 0);
  assert.equal(calls[1].draft.host, 'desk');
  assert.equal(calls[1].draft.type, 'codex');
});

test('choose-each-time off opens the picker on another host only when the default agent is not set up there', async () => {
  const { ctx, dialog, list } = picker(async () => ({ agents: ['claude'] }), { agents: ['claude', 'codex'], agentpick: false, agent: 'codex' });
  await ctx.openNew('desk');
  assert.equal(dialog.shown, 1);
  assert.deepEqual(labels(list), ['Terminal', 'Claude']);
});

test('choose-each-time off reports an unreachable host as a toast, not a dialog', async () => {
  const { ctx, calls, dialog } = picker(async () => { throw Error('desk is offline'); }, { agents: ['claude'], agentpick: false, agent: 'claude' });
  await ctx.openNew('desk');
  assert.equal(dialog.shown, 0);
  assert.deepEqual(calls.at(-1), { error: 'desk is offline' });
});

test('Computer mode is offered for all installed agents and lets the user pick which agent drives the desktop', async () => {
  const { ctx, calls, list, dialog } = picker(null, { agents: ['codex', 'agy'], computer: true });
  await ctx.openNew();
  assert.deepEqual(labels(list), ['Terminal', 'Codex', 'Gemini', 'Computer']);
  const comp = list.children.find((r) => r.children[1].children[0] === 'Computer');
  await comp.onclick();
  assert.equal(dialog.open, true);
  assert.deepEqual(labels(list), ['Codex', 'Gemini', 'Back']);
  const gem = list.children.find((r) => r.children[1].children[0] === 'Gemini');
  await gem.onclick();
  assert.equal(dialog.open, false);
  assert.deepEqual({ ...calls[0].draft }, { host: 'cloud', type: 'agy', computer: true, worktree: false, name: 'cloud/draft-1' });
});

test('Computer mode starts immediately when only one non-Claude agent is installed', async () => {
  const { ctx, calls, list, dialog } = picker(null, { agents: ['agy'], computer: true });
  await ctx.openNew();
  const comp = list.children.find((r) => r.children[1].children[0] === 'Computer');
  await comp.onclick();
  assert.equal(dialog.open, false);
  assert.deepEqual({ ...calls[0].draft }, { host: 'cloud', type: 'agy', computer: true, worktree: false, name: 'cloud/draft-1' });
});

test('openNew with pane=chat2 offers chat agents only and opens the new draft in the right pane', async () => {
  const { ctx, calls, list, dialog } = picker(null, { agents: ['claude', 'codex'], computer: true });
  await ctx.openNew('', false, { pane: 'chat2' });
  assert.equal(dialog.open, true);
  assert.deepEqual(labels(list), ['Claude', 'Codex']);
  await list.children[1].onclick();
  assert.equal(dialog.open, false);
  assert.deepEqual({ ...calls[0].draft }, { host: 'cloud', type: 'codex', computer: false, worktree: false, name: 'cloud/draft-1' });
  assert.deepEqual(calls[1], { openedChat2: 'cloud/draft-1' });
});

test('openNew with pane=chat2 and choose-each-time off opens default agent directly in the right pane', async () => {
  const { ctx, calls, dialog } = picker(null, { agents: ['claude', 'codex'], agentpick: false, agent: 'codex' });
  await ctx.openNew('', false, { pane: 'chat2' });
  assert.equal(dialog.shown, 0);
  assert.deepEqual(calls[1], { openedChat2: 'cloud/draft-1' });
});

test('Default agent "Last used": the agent a session starts with becomes the next default', async () => {
  // user 2026-12-11: "each new session Previous agent used Not the set default"
  const prefs = { agents: ['claude', 'codex'], agentpick: false, agent: 'claude', agentlast: true };
  const { ctx, calls, list } = picker(null, prefs);
  await ctx.openNew('', true);  // hold +: choose Codex this time
  await list.children.find((row) => row.children[1].children[0] === 'Codex').onclick();
  assert.deepEqual({ ...calls.find((c) => c.saved).saved }, { agent: 'codex' });
  calls.length = 0;
  await ctx.openNew();  // a plain + now starts Codex
  assert.equal(calls[0].draft.type, 'codex');
  assert.ok(!calls.some((c) => c.saved));  // same agent: nothing to save
});

test('a fixed Default agent never follows the last session', async () => {
  const prefs = { agents: ['claude', 'codex'], agentpick: false, agent: 'claude' };
  const { ctx, calls, list } = picker(null, prefs);
  await ctx.openNew('', true);
  await list.children.find((row) => row.children[1].children[0] === 'Codex').onclick();
  assert.ok(!calls.some((c) => c.saved));
  assert.equal(prefs.agent, 'claude');
});
