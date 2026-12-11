const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../deck/static/app/13-settings.js'), 'utf8');
const core = fs.readFileSync(path.join(__dirname, '../deck/static/app/01-core.js'), 'utf8');
const agentCfg = core.slice(core.indexOf('const AGENTS ='), core.indexOf('const TEXT_LABEL'));

test('each agent has a data-driven default model menu and keeps an unavailable saved choice', async () => {
  const mkBox = () => ({ children: [], replaceChildren(...c) { this.children = c; } });
  const setmodels = mkBox(), setefforts = mkBox();
  const select = { replaceChildren(...items) { this.items = items; }, append(item) { this.items.push(item); } };
  const asked = [];
  const context = {
    $: (s) => s === '#setmodels' ? setmodels : s === '#setefforts' ? setefforts : s === '#setform' ? { elements: { 'model-pi': select } } : s === '#seterr' ? {} : {},
    HOME_HOST: 'a', document: { activeElement: null },
    hostList: [{ name: 'a' }, { name: 'b' }],
    S: { prefs: { model: { pi: 'old' } } },
    api: async (_, url) => { asked.push(url); return { data: [{ model: 'new', displayName: 'New' }] }; },
    h: (tag, attrs, ...children) => ({ tag, ...attrs, children }),
  };
  const start = source.indexOf('const MODEL_ENTRIES');
  const end = source.indexOf('function openSettings()', start);
  vm.runInNewContext(agentCfg + source.slice(start, end) + '; this.loadModelDefaults = loadModelDefaults;', context);

  const generatedModels = setmodels.children.map((row) => row.children.find((c) => c?.tag === 'select')?.name);
  assert.deepEqual(generatedModels, ['model-claude', 'model-codex', 'model-opencode', 'model-pi', 'model-agy', 'model-computer']);
  const generatedEfforts = setefforts.children.map((row) => row.children.find((c) => c?.tag === 'select')?.name);
  assert.deepEqual(generatedEfforts, ['effort-claude', 'effort-codex', 'effort-pi', 'effort-agy']);

  await context.loadModelDefaults('pi');
  assert.deepEqual(asked, ['/api/models/pi']);
  assert.deepEqual(select.items.map((x) => x.value), ['', 'new', 'old']);
  assert.equal(select.disabled, false);
  assert.equal(select.value, 'old');
});

test('openSettings fetches /api/models/claude once and shares it with computer', () => {
  const fn = source.slice(source.indexOf('function openSettings()'), source.indexOf('\nlet savedTimer;'));
  assert.match(fn, /const claudeModels = api\("GET", "\/api\/models\/claude"\);/);
  assert.match(fn, /loadModelDefaults\(k, \(k === "claude" \|\| k === "computer"\) \? claudeModels : null\)/);
});

test('editing two default models keeps the other choices, including clearing one', async () => {
  let handler;
  const calls = [];
  const context = {
    $: () => ({ addEventListener: (_, fn) => { handler = fn; } }),
    S: { prefs: { model: { claude: 'opus', codex: 'old-model' } } },
    saveSetting: async (fields) => { calls.push(fields); Object.assign(context.S.prefs, fields); },
  };
  const start = source.indexOf('$("#setform").addEventListener("change"');
  const end = source.indexOf('$("#setform").onsubmit', start);
  vm.runInNewContext(source.slice(start, end), context);
  await handler({target: {name: 'model-codex', value: '  gpt-test  '}});
  assert.equal(calls[0].model.claude, 'opus');
  assert.equal(calls[0].model.codex, 'gpt-test');
  await handler({target: {name: 'model-agy', value: 'gemini-test'}});
  assert.equal(calls[1].model.codex, 'gpt-test');
  await handler({target: {name: 'model-codex', value: ''}});
  assert.equal(calls[2].model.codex, '');
  assert.equal(calls[2].model.claude, 'opus');
  assert.equal(calls[2].model.agy, 'gemini-test');
});

test('editing and clearing default effort sends the cleared key for server merge', async () => {
  let handler;
  const calls = [];
  const context = {
    $: () => ({ addEventListener: (_, fn) => { handler = fn; } }),
    S: { prefs: { effort: { claude: 'high', codex: 'medium' } } },
    saveSetting: async (fields) => { calls.push(fields); Object.assign(context.S.prefs, fields); },
  };
  const start = source.indexOf('$("#setform").addEventListener("change"');
  const end = source.indexOf('$("#setform").onsubmit', start);
  vm.runInNewContext(source.slice(start, end), context);
  await handler({target: {name: 'effort-codex', value: 'low'}});
  assert.equal(calls[0].effort.claude, 'high');
  assert.equal(calls[0].effort.codex, 'low');
  await handler({target: {name: 'effort-codex', value: ''}});
  assert.equal(calls[1].effort.codex, '');
  assert.equal(calls[1].effort.claude, 'high');
});
