const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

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
  assert.deepEqual({ ...ctx.withSaving({ look: 'pad', theme: 'dark', font: 14 }) }, { look: 'zine', theme: 'light', font: 14 });
  done(true);
  assert.equal(ctx.withSaving({ look: 'pad' }).look, 'zine');
  const refused = ctx.holdPrefs({ font: 20 });
  refused(false);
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
  const fn = js.slice(js.indexOf('function defaultAgentValue('), js.indexOf('\n}\n', js.indexOf('function fillAgentControls(')) + 2);
  const select = { value: '', options: [], replaceChildren(...o) { this.options = o; } };
  const ctx = { S: { prefs: { agent: 'agy', agents: ['claude', 'codex'] } }, modelEntries: () => [],
    syncModelLastHint: () => {}, showModelLevels: () => {},
    f: (name) => (name === 'agent' ? select : {}), $: (s) => (s === '#setagent' ? select : {}),
    h: (_t, a, text) => ({ value: a.value, text }), agentsOn: (s) => s.agents };
  vm.runInNewContext(`${names.replace(/const /g, 'var ')}\n${fn}\nfillAgentControls();`, ctx);
  const gemini = select.options.find((o) => o.value === 'agy');
  assert.equal(gemini.text, 'Gemini (not on this host)');
  assert.equal(select.options.find((o) => o.value === 'claude').text, 'Claude');
  assert.equal(select.value, 'agy');
});

test('syncSettingControls keeps Default agent select, models, efforts, and modellast hint in sync', () => {
  const js = read('deck/static/app/13-settings.js');
  const core = read('deck/static/app/01-core.js');
  const vm = require('node:vm');
  const names = core.slice(core.indexOf('const AGENTS ='), core.indexOf('\n', core.indexOf('const AGENT_NAME')));
  const hintFn = js.slice(js.indexOf('function modelLastText('), js.indexOf('\n}\n', js.indexOf('function syncModelLastHint(')) + 2);
  const block = js.slice(js.indexOf('function refreshThinkBlocks('), js.indexOf('\n}\n', js.indexOf('function syncSettingControls(')) + 2);
  const agentSel = { value: 'claude' };
  const modelSel = { value: '', options: [{ value: 'opus' }], append(o) { this.options.push(o); } };
  const effortSel = { value: '' };
  const hintEl = { textContent: '' };
  const ctx = {
    S: { prefs: { agent: 'codex', modellast: true, model: { codex: 'gpt-6-luna' }, effort: { codex: 'high' } } },
    HTMLSelectElement: class {},
    modelEntries: () => [{ id: 'codex' }],
    h: (_t, a) => ({ value: a.value }),
    syncControl: () => {},
    optField: (name) => ({ agent: agentSel, 'model-codex': modelSel, 'effort-codex': effortSel })[name],
    $: (s) => (s === '#setmodellasthint' ? hintEl : {}),
    document: { querySelectorAll: () => [] }, thinkBlock: () => {},
  };
  Object.setPrototypeOf(modelSel, ctx.HTMLSelectElement.prototype);
  vm.runInNewContext(`${names.replace(/const /g, 'var ')}\n${hintFn}\n${block}\nthis.syncSettingControls = syncSettingControls;`, ctx);
  ctx.syncSettingControls({ agent: 'codex', model: { codex: 'gpt-6-luna' }, effort: { codex: 'high' } });
  assert.equal(agentSel.value, 'codex');
  assert.equal(modelSel.value, 'gpt-6-luna');
  assert.equal(effortSel.value, 'high');
  assert.equal(hintEl.textContent, 'now: Codex · gpt-6-luna · high');
  ctx.S.prefs.modellast = false;
  ctx.syncSettingControls({ modellast: false });
  assert.equal(hintEl.textContent, 'on: + starts the last agent, model, and effort you picked');
});

test('model picks, typed /model or /effort, /effort menu, and commitDraft route through recordModelUse/recordEffortUse', () => {
  const composer = read('deck/static/app/09-composer.js');
  const tabs = read('deck/static/app/05-tabs.js');
  const settings = read('deck/static/app/13-settings.js');
  assert.match(composer, /void recordModelUse\(prov\.id, modelId, drop\)/);
  assert.match(composer, /recordTypedModel\(name, clean\)/);
  assert.match(composer, /void recordEffortUse\(sess\.type, eff\)/);
  assert.match(composer, /recordMenuEffort\(req, o\)/);
  assert.match(tabs, /if \(draft\.type && \(usedModel \|\| usedEffort\)\) void recordModelUse\(draft\.type, usedModel, null, usedEffort\)/);
  assert.match(settings, /api\("POST", "\/api\/models\/recent", payload\)/);
});
