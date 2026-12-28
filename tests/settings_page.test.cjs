const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const TWO_HOSTS = {
  current: 'cloud-node', alias: 'cloud', led: '#558fec', palette: [], pad: [],
  hosts: [
    { name: 'desk-node', aka: 'desktop', current: false, led: '#f1690e' },
    { name: 'cloud-node', aka: 'cloud', current: true, led: '#558fec' },
  ],
};
const ONE_HOST = { current: 'home', hosts: [{ name: 'home', current: true }] };

let answer = () => undefined;
let letHostsAnswer;
const hostsHeld = new Promise((r) => { letHostsAnswer = r; });
const { document, window } = setupDom({
  fetch: (m, url, body) => (url === '/api/hosts' ? hostsHeld.then(() => answer(m, url, body)) : answer(m, url, body)),
  storage: { 'deck-name': { name: 'mine', led: '#22c7b8' } },
});
let S, settings;
const ready = (async () => {
  ({ S } = await load('app/01-core.js'));
  await load('app/14-start.js');
  settings = await load('app/13-settings.js');
  await tick(10);
})();

const el = (sel) => document.querySelector(sel);
const change = (target) => target.dispatchEvent(new Ev('change'));
const puts = () => window.fetches.filter((x) => x.method === 'PUT' && x.url === '/api/settings').map((x) => x.body);
async function openWith(prefs, hosts = ONE_HOST) {
  await ready;
  const before = answer;
  answer = (m, url, body) => (url === '/api/hosts' ? hosts : before(m, url, body));
  await settings.loadHosts();
  answer = before;
  Object.assign(S.prefs, prefs);
  el('#settings').close();
  el('#hostbtn').click();
  await tick(10);
}

test('a new page shows the remembered Deck name before the host answers', async () => {
  await ready;
  assert.equal(el('#hostname').textContent, 'mine');
  assert.equal(document.documentElement.style.getPropertyValue('--on-accent'), '#121311');
});

test('the header names the host serving the site, in its colour, and remembers it for the next load', async () => {
  await ready;
  answer = (m, url) => {
    if (url === '/api/hosts') return TWO_HOSTS;
    if (url === '/api/site') return { writer: 'desk-node', role: 'follower' };
    return undefined;
  };
  letHostsAnswer();
  await settings.loadHosts();
  assert.equal(el('#hostname').textContent, 'desktop');
  assert.equal(document.title, 'desktop deck');
  assert.equal(document.documentElement.style.getPropertyValue('--power'), '#f1690e');
  assert.deepEqual(JSON.parse(window.localStorage.getItem('deck-name')), { name: 'desktop', led: '#f1690e' });
  answer = () => undefined;
});

test('opening Settings shows the saved settings, Appearance first, and every agent in Default agent', async () => {
  window.localStorage.removeItem('deck-settab');
  await openWith({ agents: ['claude', 'codex'], agent: 'agy', theme: 'dark', yolo: true, chattools: false, folder: '~/src' });
  assert.equal(el('#settings').open, true);
  assert.equal(el('#setform').dataset.tab, 'look');
  assert.equal(el('#setform input[name=theme][value=dark]').checked, true);
  assert.equal(el('#setform input[name=yolo]').checked, true);
  assert.equal(el('#setform input[name=chattools]').checked, false);
  assert.equal(el('#setform input[name=chatjump]').checked, true);
  assert.equal(el('#setform input[name=folder]').value, '~/src');
  const agents = el('#setagent').children;
  assert.equal(agents.find((o) => o.value === 'agy').textContent, 'Gemini (not on this host)');
  assert.equal(agents.find((o) => o.value === 'claude').textContent, 'Claude');
  assert.equal(el('#setagent').value, 'agy');
  assert.equal(el('#setagentwrap').hidden, false);
});

test('one host: the Hosts tab stays enabled with connect prompt; two hosts: it lists both hosts', async () => {
  await openWith({});
  const tab = el('#settabs [data-tab="hosts"]');
  assert.ok(!tab.classList.contains('off'));
  tab.click();
  assert.equal(el('#setform').dataset.tab, 'hosts');
  assert.equal(el('#sethostsone').hidden, false);
  assert.equal(el('#sethostsmany').hidden, true);
  assert.ok(el('#sethostsmanage'));
  el('#setaccent').value = '#123456';
  el('#setaccent').onchange();
  await tick(5);
  assert.deepEqual(puts().at(-1), { led: '#123456', hostnames: { home: { alias: '', led: '#123456' } } });
  el('#settabs [data-tab="general"]').click();
  assert.equal(el('#setform').dataset.tab, 'general');
  assert.equal(window.localStorage.getItem('deck-settab'), 'general');
  await openWith({}, TWO_HOSTS);
  assert.equal(el('#setform').dataset.tab, 'general', 'the last tab opens again');
  assert.ok(!tab.classList.contains('off'));
  tab.click();
  assert.equal(el('#setform').dataset.tab, 'hosts');
  assert.equal(el('#sethostsone').hidden, true);
  assert.equal(el('#sethostsmany').hidden, false);
  assert.equal(el('#sethosts').children.length, 2);
});

test('a change applies at once, saves, and rolls back when the host refuses', async () => {
  await openWith({ yolo: false, theme: 'system' });
  let refuse = false;
  answer = (m, url) => (m === 'PUT' && url === '/api/settings' && refuse ? { __status: 400, error: 'no thanks' } : undefined);
  const yolo = el('#setform input[name=yolo]');
  yolo.checked = true;
  change(yolo);
  assert.equal(S.prefs.yolo, true, 'applied before the host answers');
  await tick(10);
  assert.deepEqual(puts().at(-1), { yolo: true });
  assert.equal(el('#setsaved').textContent, 'Saved');
  refuse = true;
  const theme = el('#setform input[name=theme][value=light]');
  theme.checked = true;
  change(theme);
  assert.equal(S.prefs.theme, 'light');
  await tick(10);
  assert.equal(S.prefs.theme, 'system', 'rolled back');
  assert.equal(el('#setform input[name=theme][value=system]').checked, true);
  assert.equal(el('#seterr').textContent, 'no thanks');
  answer = () => undefined;
});

test('a host busy syncing (503, retry) gets the save once more', async () => {
  await ready;
  let n = 0;
  answer = (m, url) => (m === 'PUT' && url === '/api/settings' && n++ === 0 ? { __status: 503, error: 'busy', retry: true } : undefined);
  const from = puts().length;
  const [ok] = await Promise.all([settings.saveSetting({ debug: true }), tick(800)]);
  assert.equal(ok, true);
  assert.deepEqual(puts().slice(from), [{ debug: true }, { debug: true }]);
  answer = () => undefined;
});

test('Settings uses a single effort selector and fetches no model lists on open', async () => {
  const from = window.fetches.length;
  await openWith({ agents: ['claude', 'pi'], model: { pi: 'old' }, effort: { claude: 'high' } });
  assert.ok(el('#seteffort'));
  assert.equal(el('#setmodels'), null);
  assert.equal(el('#setefforts'), null);
  assert.equal(el('#setform input[name=modellast]'), null);
  assert.equal(document.querySelectorAll('#setform select').filter((x) => x.name.startsWith('model-') || x.name.startsWith('effort-')).length, 0);
  const asked = window.fetches.slice(from).filter((x) => x.url.startsWith('/api/models/'));
  assert.equal(asked.length, 0);
});

test('Wide chat lives in Chat settings and updates both panes locally', async () => {
  await openWith({});
  const box = el('#setform #widechat'), count = puts().length;
  assert.equal(box.checked, true);
  for (const on of [false, true]) {
    box.checked = on;
    change(box);
    assert.equal(el('#app').classList.contains('widechat'), on);
    assert.equal(window.localStorage.getItem('deck-wide-chat'), on ? 'on' : 'off');
  }
  assert.equal(puts().length, count);
});

test('Default effort saves per agent, clears and rolls back on refusal', async () => {
  await openWith({ agent: 'codex', modellast: false, model: {}, effort: { claude: 'high' } });
  const select = el('#seteffort');
  assert.ok(select.children.some((o) => o.value === 'xhigh'));
  const choose = async (v) => { select.value = v; change(select); await tick(8); };
  await choose('xhigh');
  assert.deepEqual(puts().at(-1), { effort: { codex: 'xhigh' } });
  assert.equal(S.prefs.effort.claude, 'high');
  answer = (m, url) => m === 'PUT' && url === '/api/settings' ? { __status: 400, error: 'bad effort' } : undefined;
  await choose('low');
  assert.equal(select.value, 'xhigh');
  answer = () => undefined;
  await choose('');
  assert.deepEqual(puts().at(-1), { effort: { codex: '' } });
  assert.equal(S.prefs.effort.codex, undefined);
});

test('Default workflow agent renders near Default agent, inherits it by default, saves, clears, and rolls back', async () => {
  await openWith({ agents: ['claude', 'codex'], agent: 'agy', workflow_agent: '' });
  assert.equal(el('#setagentwrap').hidden, false);
  assert.equal(el('#setform input[name=agentpick]'), null);
  assert.equal(el('#setworkflowagentwrap').hidden, false);
  const sel = el('#setworkflowagent');
  assert.equal(sel.value, '');
  assert.equal(sel.children[0].textContent, 'Same as Default agent (Gemini)');
  assert.equal(sel.children.find((o) => o.value === 'agy').textContent, 'Gemini (not on this host)');
  assert.equal(sel.children.find((o) => o.value === 'codex').textContent, 'Codex');

  sel.value = 'codex';
  change(sel);
  await tick(5);
  assert.deepEqual(puts().at(-1), { workflow_agent: 'codex' });
  assert.equal(S.prefs.workflow_agent, 'codex');

  let refuse = true;
  answer = (m, url) => (m === 'PUT' && url === '/api/settings' && refuse ? { __status: 400, error: 'bad agent' } : undefined);
  sel.value = '';
  change(sel);
  await tick(5);
  assert.equal(S.prefs.workflow_agent, 'codex', 'rolled back on refusal');
  assert.equal(sel.value, 'codex');
  refuse = false;
  answer = () => undefined;

  sel.value = '';
  change(sel);
  await tick(5);
  assert.deepEqual(puts().at(-1), { workflow_agent: '' });
  assert.equal(sel.value, '');
  settings.saveSetting({ agent: 'codex' });
  await tick(5);
  assert.equal(sel.children[0].textContent, 'Same as Default agent (Codex)');
});

test('Default model and Default workflow model each open the chat model picker and save agent and model together', async () => {
  const providers = [
    { id: 'claude', name: 'Claude', models: [{ model: 'opus', displayName: 'Opus 5.6' }, { model: 'haiku', displayName: 'Haiku 5.5', supportedReasoningEfforts: [{ reasoningEffort: 'low' }, { reasoningEffort: 'high' }] }] },
    { id: 'agy', name: 'Gemini', models: [{ model: 'neon-low', displayName: 'Neon (Low)' }, { model: 'neon-high', displayName: 'Neon (High)' }] },
  ];
  answer = (m, url) => (url === '/api/models' ? { providers } : undefined);
  await openWith({ agents: ['claude', 'agy'], agent: 'claude', modellast: false, model: { claude: 'opus' }, effort: {}, workflow_agent: '', workflow_model: '' });
  const open = async (id) => { el(id).click(); await tick(10); };
  const row = (text) => document.querySelectorAll('#modelpop .mprowmain').find((b) => b.textContent.includes(text));
  assert.match(el('#setworkflowmodel').textContent, /^Same \(Opus/);

  await open('#setmodel');
  assert.equal(el('#modeldlg').open, true);
  assert.ok(row('Agent default') && row('Opus') && !row('Neon'), 'opens on the default agent');
  assert.equal(document.querySelectorAll('dialog').find((d) => d.open), el('#modeldlg'), 'Android back closes the first open dialog: the picker, not Settings');
  row('Haiku').click();
  await tick(10);
  assert.equal(el('#modeldlg').open, false);
  assert.deepEqual(puts().at(-1), { agent: 'claude', modellast: false, model: { claude: 'haiku' } });
  assert.match(el('#setmodel').textContent, /Haiku/);
  assert.deepEqual(el('#seteffort').children.map((o) => o.value), ['', 'low', 'high']);

  await open('#setworkflowmodel');
  document.querySelectorAll('#modelpop .mprailbtn').find((b) => b.getAttribute('aria-label') === 'Gemini').click();
  document.querySelectorAll('#modelpop .mpeff').find((b) => b.textContent === 'H').click();
  await tick(10);
  assert.deepEqual(puts().at(-1), { workflow_agent: 'agy', workflow_model: 'neon-high' });
  assert.equal(el('#setworkflowagent').value, 'agy');
  assert.equal(S.prefs.model.agy, undefined, 'new chats keep their own model');

  await open('#setworkflowmodel');
  row('Same as new chats').click();
  await tick(10);
  assert.deepEqual(puts().at(-1), { workflow_agent: 'agy', workflow_model: '' });

  await settings.saveSetting({ workflow_model: 'neon-high' });
  el('#setworkflowagent').value = 'claude';
  change(el('#setworkflowagent'));
  await tick(10);
  assert.deepEqual(puts().at(-1), { workflow_agent: 'claude', workflow_model: '' });
  await settings.saveSetting({ agent: 'agy', model: { agy: 'neon-low' } });
  const effort = el('#seteffort');
  assert.deepEqual(effort.children.map((o) => o.value), ['low', 'high']);
  assert.equal(effort.value, 'low');
  effort.value = 'high';
  change(effort);
  await tick(10);
  assert.equal(S.prefs.model.agy, 'neon-high');
  assert.equal(S.prefs.effort.agy, 'high');
  answer = () => undefined;
});

test('Logins: one list for the Deck; inline Log in targets missing host; the setup asks one host', async () => {
  answer = (m, url) => {
    if (url === '/api/logins') return [
      { tool: 'claude', name: 'Claude', what: 'agent', signedin: false, hosts: ['cloud-node', 'desk-node'], missing: ['desk-node'] },
      { tool: 'gh', name: 'GitHub', what: 'git', signedin: true, hosts: ['cloud-node'], missing: [] },
    ];
    if (url === '/peer/desk-node/api/logins?here=1&fresh=1') return [{ tool: 'gh', name: 'GitHub', what: 'git', optional: true, signedin: false }];
    if (url === '/peer/desk-node/api/logins/claude/flow') return { id: 'f1', tool: 'claude', name: 'Claude', status: 'waiting', url: 'https://claude.ai/oauth/test' };
    return undefined;
  };
  await openWith({}, TWO_HOSTS);
  const rows = document.querySelectorAll('#setlogins .setlogin');
  assert.deepEqual(rows.map((r) => r.querySelector('.loginwhat').textContent), ['agent · missing on desktop', 'git']);
  assert.ok(!document.querySelector('#setlogins .loginhost'));
  rows[0].querySelector('.setlogin-head button').click();
  await tick(2);
  rows[0].querySelector('.loginflow-actions button').click();
  await tick(10);
  assert.ok(window.fetches.some((x) => x.method === 'POST' && x.url === '/peer/desk-node/api/logins/claude/flow'));
  const box = document.createElement('div');
  await settings.renderLogins(box, { fresh: true, only: 'desk-node' });
  assert.equal(box.querySelector('.loginwhat').textContent, 'git (optional)');
  answer = () => undefined;
});

test('the voice model list waits while its dropdown is open, and shows size and type', async () => {
  const models = [
    { id: 'auto', label: 'Auto — parakeet-v2', size: '0.6B', mode: 'Not streaming' },
    { id: 'parakeet-v2', label: 'Parakeet TDT v2', size: '0.6B', mode: 'Not streaming' },
    { id: 'whisper-turbo', label: 'Whisper Large v3 Turbo', size: '809M', streaming: false },
  ];
  answer = (m, url) => (url === '/api/transcribe/models' ? { models, reachable: true, gpu: true } : undefined);
  await ready;
  const list = el('#sttmodels');
  const before = list.children.length;
  list.focus();
  await openWith({ transcribe: true, stt_model: 'parakeet-v2' });
  assert.equal(list.children.length, before, 'not replaced while focused');
  S.prefs.stt_model = 'whisper-turbo';
  list.blur();
  assert.deepEqual(list.children.map((o) => o.value), ['auto', 'parakeet-v2', 'whisper-turbo']);
  assert.equal(list.value, 'whisper-turbo');
  assert.equal(el('#stthint').textContent, 'Size: 809M · Type: Not streaming · GPU active');
  answer = () => undefined;
});

test('a settings reload that lands while a save is out keeps the value being saved', async () => {
  await ready;
  let finish;
  answer = (m, url) => {
    if (m === 'PUT' && url === '/api/settings') return new Promise((r) => { finish = r; });
    if (url === '/api/settings') return { agents: ['claude'], scripts: false };
    return undefined;
  };
  const saving = settings.saveSetting({ scripts: true });
  const { loadPrefs } = await load('app/02-prefs.js');
  await loadPrefs();
  assert.equal(S.prefs.scripts, true, 'the reload does not undo the change being saved');
  finish({});
  assert.equal(await saving, true);
  answer = () => undefined;
});

test('Settings has no model level rows', async () => {
  await openWith({ agents: ['claude'], model_levels: { weak: { agent: 'claude', model: 'haiku' } } });
  assert.equal(document.querySelectorAll('#setform select').filter((x) => x.name.startsWith('level-')).length, 0);
});

test('the header keeps its name and colour while the answer briefly has no site writer', async () => {
  await ready;
  const site = (writer) => { answer = (m, url) => (url === '/api/hosts' ? TWO_HOSTS : url === '/api/site' ? { writer, role: 'follower' } : undefined); };
  site('desk-node');
  await settings.loadHosts();
  assert.equal(el('#hostname').textContent, 'desktop');
  answer = (m, url) => (url === '/api/hosts' ? TWO_HOSTS : { __status: 503 });
  await settings.loadHosts();
  assert.match(el('#setorder').textContent, /serves the site now/);
  site(null);
  await settings.loadHosts();
  assert.equal(el('#hostname').textContent, 'desktop');
  assert.doesNotMatch(el('#setorder').textContent, /serves the site now/);
  const now = Date.now;
  try {
    Date.now = () => now() + 11000;
    await settings.loadHosts();
    assert.equal(el('#hostname').textContent, 'cloud');
  } finally { Date.now = now; }
  answer = () => undefined;
});

test('a delayed settings write cannot overwrite the next choice', async () => {
  await openWith({ chatjump: true });
  let finish, stored = true;
  const calls = [];
  answer = async (m, url, fields) => {
    if (m !== 'PUT' || url !== '/api/settings') return undefined;
    calls.push(fields.chatjump);
    if (calls.length === 1) await new Promise(resolve => { finish = resolve; });
    stored = fields.chatjump;
    return {};
  };
  const first = settings.saveSetting({ chatjump: false });
  const second = settings.saveSetting({ chatjump: true });
  await tick(15);
  assert.deepEqual(calls, [false]);
  assert.equal(el('#setform input[name=chatjump]').checked, true);
  finish();
  await Promise.all([first, second]);
  assert.deepEqual(calls, [false, true]);
  assert.equal(stored, true);
  answer = () => undefined;
});

test('a superseded retry does not run or become a rollback value', async () => {
  await openWith({ pcui: 100 });
  const calls = [];
  answer = (m, url, fields) => {
    if (m !== 'PUT' || url !== '/api/settings') return undefined;
    calls.push(fields.pcui);
    return { __status: calls.length === 1 ? 503 : 400, error: 'busy' };
  };
  const first = settings.saveSetting({ pcui: 110 });
  const second = settings.saveSetting({ pcui: 125 });
  assert.equal(S.prefs.pcui, 125);
  await Promise.all([first, second, tick(800)]);
  assert.deepEqual(calls, [110, 125]);
  assert.equal(S.prefs.pcui, 100);
  answer = () => undefined;
});

test('an unchanged host refresh keeps the same settings controls', async () => {
  answer = (m, url) => (url === '/api/hosts' ? TWO_HOSTS : undefined);
  await settings.loadHosts();
  const row = el('#setorder').firstChild;
  await settings.loadHosts();
  assert.equal(el('#setorder').firstChild, row);
  answer = () => undefined;
});

test('an old preferences response cannot undo a newer UI text size', async () => {
  const { loadPrefs } = await load('app/02-prefs.js');
  let release;
  answer = (m, url) => {
    if (m !== 'GET' || url !== '/api/settings') return undefined;
    if (release) return { pcuitext: 125 };
    return new Promise(resolve => { release = resolve; });
  };
  const old = loadPrefs();
  await loadPrefs();
  release({ pcuitext: 90 });
  await old;
  assert.equal(S.prefs.pcuitext, 125);
  answer = () => undefined;
});

test('opening Settings refreshes STT models and syncs S.prefs.transcribe from res.configured', async () => {
  answer = (m, url) => (url === '/api/transcribe/models' ? {
    configured: true,
    reachable: true,
    gpu: true,
    models: [
      { id: 'auto', label: 'Auto', size: '0.6B', streaming: false, mode: 'Not streaming' },
      { id: 'hex', label: 'Hex [Streaming] — Parakeet Unified English (vulkan)', size: 'Parakeet Unified English', streaming: true, mode: 'Streaming' },
    ],
  } : undefined);
  await openWith({ transcribe: false, stt_model: 'auto' });
  assert.equal(S.prefs.transcribe, true);
  assert.ok(el('#sttmodels').children.some((o) => o.value === 'hex'));
  assert.match(el('#stthint').textContent, /GPU active/);

  answer = (m, url) => (url === '/api/transcribe/models' ? { configured: false, reachable: false, models: [] } : undefined);
  await openWith({ transcribe: true, stt_model: 'auto' });
  assert.equal(S.prefs.transcribe, false);
  assert.doesNotMatch(el('#stthint').textContent, /STT server offline/);
  answer = () => undefined;
});

test('phone keeps native choices and offers live Hex without an on-device download', async () => {
  window.Capacitor = { Plugins: { Dictation: { modelStatus: async () => ({ ready: false }) } } };
  answer = (m, url) => url === '/api/transcribe/models' ? {
    configured: true, reachable: true, models: [{ id: 'hex', label: 'Hex', streaming: true }, 'parakeet-unified'],
  } : undefined;
  try {
    await openWith({ stt_model: 'hex', transcribe: false });
    const list = el('#sttmodels');
    assert.deepEqual(list.children.map(o => o.value), ['parakeet-unified', 'system', 'hex', 'auto']);
    assert.equal(list.value, 'hex');
    assert.equal(S.prefs.transcribe, true);
    assert.match(el('#stthint').textContent, /Hex on Deck server/);
    assert.equal(el('#sttdlbtn').hidden, true);
  } finally {
    delete window.Capacitor;
    answer = () => undefined;
  }
});

test('pairing opens from the settings header without going through More', async () => {
  await openWith({});
  assert.equal(el('#setprojects'), null);
  answer = (m, url) => url === '/api/devices' ? [] : url === '/api/pair/start' ? { code: 'test-only', name: 'desk' } : undefined;
  try {
    el('#setpair').click();
    await tick(10);
    assert.equal(el('#devices').open, true);
    assert.equal(el('#pairbox').hidden, false);
  } finally {
    el('#devclose').click();
    answer = () => undefined;
  }
});
