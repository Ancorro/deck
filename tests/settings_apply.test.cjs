const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// A setting shows the moment it's changed (user: "changing light/dark is laggy"): the page applies it, then tells
// the host; a host a tunnel away must not be waited on, and a theme change must not re-measure every chat reply.
const root = path.join(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(root, p), 'utf8');


test('a theme change does not re-measure the chat; a font or chat-shape change does', () => {
  const js = read('deck/static/app/02-prefs.js');
  const fn = js.slice(js.indexOf('function applyPrefs('), js.indexOf('\n}\n', js.indexOf('function applyPrefs(')));
  assert.match(fn, /const shape = `\$\{font\(\)\}\|\$\{uiZoom\(\)\}\|\$\{uiText\(\)\}\|\$\{String\(S\.prefs\.chattools\)\}/);
  assert.match(fn, /if \(S\.chatView && shape !== chatShape\) refreshBars\(\);/);
  assert.doesNotMatch(fn, /if \(S\.chatView\) refreshBars\(\);/);
});

test('the head script sets the theme for System too, so a light OS does not flash dark', () => {
  const html = read('deck/static/index.html');
  const head = html.slice(0, html.indexOf('</head>'));
  assert.match(head, /matchMedia\("\(prefers-color-scheme: dark\)"\)\.matches \? "dark" : "light"/);
});

test('a reload from the host keeps the settings this page is still saving', () => {
  const js = read('deck/static/app/02-prefs.js');
  const vm = require('node:vm');
  const holdStart = js.indexOf('function holdPrefs('), end = js.indexOf('async function loadPrefs(');
  const ctx = { Date, Map, Infinity, Object, SAVE_SETTLE_MS: 8000, savingPrefs: new Map() };
  vm.runInNewContext(`${js.slice(holdStart, end)}; this.holdPrefs = holdPrefs; this.withSaving = withSaving;`, ctx);
  const done = ctx.holdPrefs({ look: 'zine', theme: 'light' });
  // the sync poll's reload lands before the follower has the save: the page keeps its own values
  assert.deepEqual({ ...ctx.withSaving({ look: 'pad', theme: 'dark', font: 14 }) }, { look: 'zine', theme: 'light', font: 14 });
  done(true); // saved: still kept a while, until the host surely has it
  assert.equal(ctx.withSaving({ look: 'pad' }).look, 'zine');
  const refused = ctx.holdPrefs({ font: 20 });
  refused(false); // the host refused it: the host's value wins again
  assert.equal(ctx.withSaving({ font: 14 }).font, 14);
  assert.match(js.slice(end), /S\.prefs = withSaving\(.*await api\("GET", "\/api\/settings"\)/);
});

test("the user's own messages sit on the right in style.css", () => {
  const css = read('deck/static/style.css');
  for (const m of css.matchAll(/^\.cmsg\.user \{[^}]*\}/gm)) assert.doesNotMatch(m[0], /align-self: stretch/);
});

test('the light theme does not paint a surface pure white', () => {
  const css = read('deck/static/style.css');
  const block = css.match(/^:root\[data-theme=light\] \{[^}]*\}/m)?.[0] || '';
  for (const m of block.matchAll(/--(bg|frame|frame-2|frame-3|pane|pane-2|pane-3|paper|bubble|sheet|field):\s*(#[0-9a-f]+)/gi))
    assert.ok(!/^#(fff|ffffff)$/i.test(m[2]), `style.css --${m[1]} is pure white`);
});

test('Default agent offers every agent, Gemini included, even where it is not installed', () => {
  const js = read('deck/static/app/13-settings.js');
  const core = read('deck/static/app/01-core.js');
  const vm = require('node:vm');
  const names = core.slice(core.indexOf('const AGENTS ='), core.indexOf('\n', core.indexOf('const AGENT_NAME')));
  const fn = js.slice(js.indexOf('const lastAgentLabel'), js.indexOf('\n}\n', js.indexOf('function fillAgentControls(')) + 2);
  const select = { value: '', options: [], replaceChildren(...o) { this.options = o; } };
  const ctx = { S: { prefs: { agent: 'agy', agents: ['claude', 'codex'] } }, modelEntries: () => [], showModelLevels: () => {},
    f: (name) => (name === 'agent' ? select : {}), $: (s) => (s === '#setagent' ? select : {}),
    h: (_t, a, text) => ({ value: a.value, text }), agentsOn: (s) => s.agents };
  vm.runInNewContext(`${names.replace(/const /g, 'var ')}\n${fn}\nfillAgentControls();`, ctx);
  const gemini = select.options.find((o) => o.value === 'agy');
  assert.equal(gemini.text, 'Gemini (not on this host)');
  assert.equal(select.options.find((o) => o.value === 'claude').text, 'Claude');
  assert.equal(select.value, 'agy');
});

test('syncSettingControls keeps Default agent select and Last used label in sync with agent/agentlast', () => {
  const js = read('deck/static/app/13-settings.js');
  const core = read('deck/static/app/01-core.js');
  const vm = require('node:vm');
  const names = core.slice(core.indexOf('const AGENTS ='), core.indexOf('\n', core.indexOf('const AGENT_NAME')));
  const labelFn = js.slice(js.indexOf('const lastAgentLabel'), js.indexOf('\n', js.indexOf('const lastAgentLabel')));
  const block = js.slice(js.indexOf('function refreshThinkBlocks('), js.indexOf('\n}\n', js.indexOf('function syncSettingControls(')) + 2);
  const lastOpt = { value: 'last', textContent: 'Last used (now Gemini)' };
  const agentSel = { value: 'last', querySelector: (s) => (s === 'option[value="last"]' ? lastOpt : null) };
  const ctx = {
    S: { prefs: { agent: 'codex', agentlast: true } },
    syncControl: () => {}, optField: (name) => (name === 'agent' ? agentSel : undefined),
    $: () => ({}), document: { querySelectorAll: () => [] }, thinkBlock: () => {},
  };
  vm.runInNewContext(`${names.replace(/const /g, 'var ')}\n${labelFn}\n${block}\nthis.syncSettingControls = syncSettingControls;`, ctx);
  ctx.syncSettingControls({ agent: 'codex' });
  assert.equal(agentSel.value, 'last');
  assert.equal(lastOpt.textContent, 'Last used (now Codex)');
  ctx.S.prefs.agentlast = false;
  ctx.syncSettingControls({ agentlast: false });
  assert.equal(agentSel.value, 'codex');
});

test('Default agent "Last used" follows draft agent switches, materializeDraft, and session swap', () => {
  const composer = read('deck/static/app/09-composer.js');
  const tabs = read('deck/static/app/05-tabs.js');
  const remFn = composer.slice(composer.indexOf('const rememberLastAgent'), composer.indexOf('\n/** @param {string} target', composer.indexOf('const rememberLastAgent')));
  const draftFn = composer.slice(composer.indexOf('function pickDraftModel('), composer.indexOf('async function swapAgent('));
  const swapFn = composer.slice(composer.indexOf('async function swapAgent('), composer.indexOf('function showPaneStatus('));
  assert.match(remFn, /if \(S\.prefs\.agentlast && type && type !== S\.prefs\.agent\) void saveSetting\(\{ agent: type \}\)/);
  assert.match(draftFn, /rememberLastAgent\(prov\.id\)/);
  assert.match(swapFn, /\/swap`[\s\S]*if \(res\.row\) upsertSession\(res\.row, host\);[\s\S]*rememberLastAgent\(prov\.id\)/);
  const matFn = tabs.slice(tabs.indexOf('async function materializeDraft('), tabs.indexOf('async function newShell('));
  assert.match(matFn, /if \(S\.prefs\.agentlast && draft\.type && draft\.type !== S\.prefs\.agent\) void saveSetting\(\{ agent: draft\.type \}\)/);
});
