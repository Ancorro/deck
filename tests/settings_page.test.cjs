const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

// Settings (13-settings.js), driven through the page: the header's host, what opening Settings shows, how a change
// saves (applied first, rolled back if the host refuses, once more when the host is busy), the default model and
// effort rows, logins, and the voice model list.
const TWO_HOSTS = {
  current: 'cloud-node', alias: 'cloud', led: '#558fec', palette: [], pad: [],
  hosts: [
    { name: 'desk-node', aka: 'desktop', current: false, led: '#f1690e' },
    { name: 'cloud-node', aka: 'cloud', current: true, led: '#558fec' },
  ],
};
const ONE_HOST = { current: 'home', hosts: [{ name: 'home', current: true }] };

// The page modules load once per process, so the tests share one page; `answer` is what the hosts say now
// (undefined: a quiet host). /api/hosts waits until the first test lets it through.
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
// Open Settings afresh with these settings (as /api/settings gave them) and hosts.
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
  assert.equal(document.documentElement.style.getPropertyValue('--on-accent'), '#121311'); // light colour: dark text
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
  await openWith({ agents: ['claude', 'codex'], agent: 'agy', theme: 'dark', yolo: true, chattools: false, folder: '~/src', agentpick: false });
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

test('one host: the Hosts tab is greyed out and opens nothing; two hosts: it opens', async () => {
  await openWith({});
  const tab = el('#settabs [data-tab="hosts"]');
  assert.ok(tab.classList.contains('off'));
  tab.click();
  assert.notEqual(el('#setform').dataset.tab, 'hosts');
  assert.match(el('#toasts').textContent, /Hosts applies once/);
  // one host: the page's colour comes from `led` (settings.hosts lists no hosts), so the accent saves it too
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
  const [ok] = await Promise.all([settings.saveSetting({ debug: true }), tick(800)]); // the retry waits 700 ms
  assert.equal(ok, true);
  assert.deepEqual(puts().slice(from), [{ debug: true }, { debug: true }]);
  answer = () => undefined;
});

test('each agent has a default model row and an effort row; a saved model the host no longer lists stays', async () => {
  answer = (m, url) => (url.startsWith('/api/models/') ? { data: [{ model: 'new', displayName: 'New' }] } : undefined);
  const from = window.fetches.length;
  await openWith({ agents: ['claude', 'pi'], model: { pi: 'old' } });
  const names = (sel) => document.querySelectorAll(`${sel} select`).map((s) => s.name);
  assert.deepEqual(names('#setmodels'), ['model-claude', 'model-codex', 'model-opencode', 'model-pi', 'model-agy', 'model-computer']);
  assert.deepEqual(names('#setefforts'), ['effort-claude', 'effort-codex', 'effort-pi', 'effort-agy']);
  const pi = el('#setform select[name=model-pi]');
  assert.deepEqual(pi.children.map((o) => o.value), ['', 'new', 'old']);
  assert.equal(pi.value, 'old');
  assert.equal(pi.disabled, false);
  const asked = window.fetches.slice(from).filter((x) => x.url.startsWith('/api/models/')).map((x) => x.url);
  assert.equal(asked.filter((u) => u === '/api/models/claude').length, 1, 'Claude and Computer share one fetch');
  assert.ok(!asked.includes('/api/models/computer'));
  answer = () => undefined;
});

test('editing default models and efforts keeps the other choices and sends a cleared one as blank', async () => {
  await openWith({ model: { claude: 'opus', codex: 'old-model' }, effort: { claude: 'high', codex: 'medium' } });
  const pick = async (name, value) => {
    const sel = el(`#setform select[name=${name}]`);
    sel.value = value;
    change(sel);
    await tick(5);
    return puts().at(-1);
  };
  assert.deepEqual(await pick('model-codex', '  gpt-test  '), { model: { claude: 'opus', codex: 'gpt-test' } });
  assert.deepEqual(await pick('model-codex', ''), { model: { claude: 'opus', codex: '' } });
  assert.deepEqual(await pick('effort-codex', 'low'), { effort: { claude: 'high', codex: 'low' } });
  assert.deepEqual(await pick('effort-codex', ''), { effort: { claude: 'high', codex: '' } });
});

test('Logins: one list for the Deck; Log in goes to a host that lacks it; the setup asks one host', async () => {
  answer = (m, url) => {
    if (url === '/api/logins') return [
      { tool: 'claude', name: 'Claude', what: 'agent', signedin: false, hosts: ['cloud-node', 'desk-node'], missing: ['desk-node'] },
      { tool: 'gh', name: 'GitHub', what: 'git', signedin: true, hosts: ['cloud-node'], missing: [] },
    ];
    if (url === '/peer/desk-node/api/logins?here=1&fresh=1') return [{ tool: 'gh', name: 'GitHub', what: 'git', optional: true, signedin: false }];
    if (url === '/peer/desk-node/api/logins/claude') return { session: 'login-1' };
    return undefined;
  };
  await openWith({}, TWO_HOSTS);
  const rows = document.querySelectorAll('#setlogins .setlogin');
  assert.deepEqual(rows.map((r) => r.querySelector('.loginwhat').textContent), ['agent · sign in on desktop', 'git']);
  assert.ok(!document.querySelector('#setlogins .loginhost'));
  rows[0].querySelector('button').click();
  await tick(10);
  assert.ok(window.fetches.some((x) => x.method === 'POST' && x.url === '/peer/desk-node/api/logins/claude'));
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

test('Model levels render weak/medium/big rows, reuse model fetches, save, and roll back on refusal', async () => {
  answer = (m, url) => {
    if (url === '/api/models/claude') return { data: [{ model: 'haiku', displayName: 'Haiku' }, { model: 'opus', displayName: 'Opus' }] };
    if (url === '/api/models/codex') return { data: [{ model: 'gpt-5', displayName: 'GPT-5' }] };
    if (url.startsWith('/api/models/')) return { data: [{ model: 'm1', displayName: 'M1' }] };
    return undefined;
  };
  const from = window.fetches.length;
  await openWith({ agents: ['claude', 'codex'], model_levels: { weak: { agent: 'claude', model: 'haiku' } } });
  const names = document.querySelectorAll('#setlevels select').map((s) => s.name);
  assert.deepEqual(names, [
    'level-agent-weak', 'level-model-weak',
    'level-agent-medium', 'level-model-medium',
    'level-agent-big', 'level-model-big',
  ]);
  const asked = window.fetches.slice(from).filter((x) => x.url.startsWith('/api/models/')).map((x) => x.url);
  assert.equal(asked.filter((u) => u === '/api/models/claude').length, 1, 'Model levels reuse /api/models/claude fetch');
  assert.equal(el('#setform select[name=level-agent-weak]').value, 'claude');
  assert.equal(el('#setform select[name=level-model-weak]').value, 'haiku');
  assert.equal(el('#setform select[name=level-model-medium]').disabled, true);

  // Switch weak agent to codex -> saves agent and refreshes model list from cached codex fetch.
  const weakAgent = el('#setform select[name=level-agent-weak]');
  weakAgent.value = 'codex';
  change(weakAgent);
  await tick(10);
  assert.deepEqual(puts().at(-1), { model_levels: { weak: { agent: 'codex' } } });
  assert.deepEqual(el('#setform select[name=level-model-weak]').children.map((o) => o.value), ['', 'gpt-5']);

  // Pick a model for weak -> saves agent + model.
  const weakModel = el('#setform select[name=level-model-weak]');
  weakModel.value = 'gpt-5';
  change(weakModel);
  await tick(10);
  assert.deepEqual(puts().at(-1), { model_levels: { weak: { agent: 'codex', model: 'gpt-5' } } });

  // Refused clear rolls back both selects to the prior saved state.
  answer = (m, url) => (m === 'PUT' && url === '/api/settings' ? { __status: 400, error: 'refused' } : undefined);
  weakAgent.value = '';
  change(weakAgent);
  await tick(10);
  assert.deepEqual(S.prefs.model_levels.weak, { agent: 'codex', model: 'gpt-5' });
  assert.equal(el('#setform select[name=level-agent-weak]').value, 'codex');
  assert.equal(el('#setform select[name=level-model-weak]').value, 'gpt-5');
  answer = () => undefined;
});
