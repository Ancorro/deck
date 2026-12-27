const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const part = (name) => fs.readFileSync(path.join(__dirname, `../deck/static/app/${name}.js`), 'utf8');
const cut = (src, from, to) => src.slice(src.indexOf(from), src.indexOf(to, src.indexOf(from)));
const settings = part('13-settings'), tabs = part('05-tabs');
const now = Math.floor(Date.now() / 1000);
const h = (tag, attrs, ...kids) => ({ tag, attrs, kids: kids.filter(Boolean) });

function page(tempJob = () => null) {
  const ctx = {
    h, S: { prefs: {}, hostsSeen: [{ name: 'pc' }, { name: 'spot-1' }] }, HOME_HOST: 'pc', newPress: () => ({}), toggleHost: () => {},
    hostLed: () => '#123456', loads: 0, tempJob,
    hostList: [{ name: 'pc', current: true }, { name: 'spot-1', temp: true, expires: now + 41 * 60 + 30 }],
  };
  ctx.loadHosts = () => { ctx.loads++; };
  vm.createContext(ctx);
  vm.runInContext(`${cut(settings, 'const hostLabel', 'function renderSwatches')}
${cut(tabs, 'function hostFold(', '/** @param {ChipUnit[]} units */')}
${cut(tabs, 'let hostsAsked', 'function renderChips')}`, ctx);
  return ctx;
}

test('a temporary host has its own look and shows its time left; a permanent one does not', () => {
  const ctx = page();
  const temp = ctx.hostHeader('spot-1', []), pc = ctx.hostHeader('pc', []);
  assert.match(temp.attrs.class, /\btemp\b/);
  assert.equal(temp.attrs['data-host'], 'spot-1');
  assert.match(JSON.stringify(temp), /"temporary · 42m left"/);
  assert.doesNotMatch(pc.attrs.class, /\btemp\b/);
  assert.equal(pc.attrs['data-host'], 'pc');
  assert.doesNotMatch(JSON.stringify(pc), /chtemp/);
  assert.equal(ctx.tempTag === undefined ? vm.runInContext('tempTag("pc") + tempTag("spot-1")', ctx) : '', ' (temporary)');
});

test('a temporary host header shows active stop or delete job state', () => {
  const stopping = page((name) => (name === 'spot-1' ? { state: 'stopping' } : null));
  assert.match(JSON.stringify(stopping.hostHeader('spot-1', [])), /"stopping…"/);
  const deleting = page((name) => (name === 'spot-1' ? { state: 'deleting' } : null));
  assert.match(JSON.stringify(deleting.hostHeader('spot-1', [])), /"deleting…"/);
});

test('time left reads in hours past an hour, and never goes negative', () => {
  const ctx = page();
  ctx.hostList[1].expires = now + 3 * 3600 + 299;
  assert.equal(ctx.tempLeft('spot-1'), '3h 5m left');
  ctx.hostList[1].expires = now - 90;
  assert.equal(ctx.tempLeft('spot-1'), '0m left');
});

test('a host that drops off the live list reloads the host list once', () => {
  const ctx = page();
  ctx.followHosts();
  assert.equal(ctx.loads, 0);
  ctx.S.hostsSeen = [{ name: 'pc' }];
  ctx.followHosts(); ctx.followHosts();
  assert.equal(ctx.loads, 1);
});

function setupHostDom(extra = {}) {
  const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');
  const calls = [];
  const hosts = [
    { name: 'pc', current: true, aka: 'Desktop' },
    { name: 'spot-1', temp: true, expires: now + 3600, spot: true, via: 'iroh' },
    { name: 'spot-2', temp: true, expires: now + 3600, spot: true, via: 'iroh' },
  ];
  const repos = {
    local: [{ name: 'myproj', root: '~/work/myproj', remote: 'https://github.com/Ancorro/myproj.git', branch: 'main' }],
    github: [{ name: 'Ancorro/other', remote: 'https://github.com/Ancorro/other.git', branch: 'dev', private: true }],
  };
  const dom = setupDom({
    wide: extra.wide ?? true,
    coarse: extra.coarse ?? false,
    fetch: (method, url, body) => {
      calls.push({ method, url, body });
      if (url === '/api/hosts') return { hosts, current: 'pc' };
      if (url === '/api/settings') return { agents: ['claude', 'codex'], temphosts: true, hosting: true, mobileui: Boolean(extra.mobileui) };
      if (url === '/peer/spot-1/api/settings') return { agents: ['claude', 'codex'] };
      if (url === '/peer/spot-2/api/settings') return new Promise((resolve) => setTimeout(() => resolve({ agents: ['claude'] }), 15));
      if (url === '/api/sessions/all') {
        return {
          hosts: [
            { name: 'pc', online: true, sessions: [{ name: 'a', type: 'claude', label: 'Claude', chat: true, deck: true, running: true, created: 1 }] },
            { name: 'spot-1', online: true, sessions: [{ name: 'b', type: 'claude', label: 'Claude', chat: true, deck: true, running: true, created: 2 }] },
          ],
          sync: { rev: 1 },
        };
      }
      if (url.startsWith('/api/temp-launch')) return { jobs: [], kept: [] };
      if (url === '/api/git/repos?github=1') return repos;
      if (url.startsWith('/api/git/branches')) return { branches: ['main', 'feature/a'], default: 'main' };
      if (url === '/api/git/workspace/send') return { path: '/home/sfworker/work/.deck-worktrees/myproj/claude-1', branch: 'deck/claude-1', worktree: true };
      if (url === '/peer/spot-1/api/agent') return { session: 'deck-claude-new' };
      if (url === '/peer/spot-2/api/agent') return { session: 'deck-claude-new2' };
      if (url === '/api/folders') return { default: '~/work', recent: [], projects: [] };
      return undefined;
    },
  });
  return { ...dom, calls, load, tick, Ev };
}

test('host right-click menu, mobile rail host menu, and Git repo New session flow', async () => {
  const { document, window, calls, load, tick, Ev } = setupHostDom();
  const meta = document.createElement('meta');
  meta.setAttribute('name', 'deck-host');
  meta.setAttribute('content', 'pc');
  meta.content = 'pc';
  document.head.append(meta);
  const core = await load('app/01-core.js');
  const tabs = await load('app/05-tabs.js');
  await load('app/14-start.js');
  await tick(40);
  const tempHead = document.querySelector('.chiphost[data-host="spot-1"]');
  assert.ok(tempHead);

  tempHead.querySelector('.chnew').dispatchEvent(new Ev('contextmenu', { clientX: 20, clientY: 20 }));
  await tick(10);
  assert.equal(document.getElementById('tabmenu'), null);
  document.getElementById('newsess')?.close();

  tempHead.dispatchEvent(new Ev('contextmenu', { clientX: 20, clientY: 20 }));
  const labels = () => [...document.querySelectorAll('#tabmenu button')].map((b) => b.textContent);
  assert.deepEqual(labels(), ['New session', 'Hide sessions', '+1 hour', 'Stop VM (keep files)', 'Delete VM', 'Manage hosts…']);

  const stopBtn = [...document.querySelectorAll('#tabmenu button')].find((b) => b.textContent === 'Stop VM (keep files)');
  stopBtn.click();
  assert.equal(stopBtn.textContent, 'Stop with 1 open?');
  assert.equal(calls.filter((c) => c.url.endsWith('/stop')).length, 0);
  stopBtn.click();
  await tick(20);
  assert.ok(calls.some((c) => c.method === 'POST' && c.url === '/api/temp-launch/spot-1/stop'));

  tempHead.dispatchEvent(new Ev('contextmenu', { clientX: 20, clientY: 20 }));
  const delBtn = [...document.querySelectorAll('#tabmenu button')].find((b) => b.textContent === 'Delete VM');
  delBtn.click();
  delBtn.click();
  await tick(20);
  assert.ok(calls.some((c) => c.method === 'DELETE' && c.url === '/api/temp-launch/spot-1'));

  tempHead.dispatchEvent(new Ev('contextmenu', { clientX: 20, clientY: 20 }));
  [...document.querySelectorAll('#tabmenu button')].find((b) => b.textContent === '+1 hour').click();
  await tick(20);
  assert.ok(calls.some((c) => c.method === 'POST' && c.url === '/api/temp-hosts/spot-1/extend' && c.body?.hours === 1));

  const pcHead = document.querySelector('.chiphost[data-host="pc"]');
  pcHead.dispatchEvent(new Ev('contextmenu', { clientX: 20, clientY: 20 }));
  assert.deepEqual(labels(), ['New session', 'Hide sessions', 'Manage hosts…']);
  assert.ok(core.S.sessions.length >= 2);

  await tabs.openNew('spot-1', true);
  await tick(20);
  assert.equal(document.getElementById('newmoderepo').classList.contains('on'), true);
  assert.equal(document.getElementById('newrepowrap').hidden, false);
  assert.equal(document.getElementById('newfolderwrap').hidden, true);
  assert.equal(document.getElementById('newwt').checked, true);
  const repoChip = [...document.querySelectorAll('#newrepochips button')].find((b) => b.textContent === 'myproj');
  assert.ok(repoChip);
  repoChip.click();
  await tick(20);
  assert.equal(document.getElementById('newrepo').value, 'https://github.com/Ancorro/myproj.git');
  assert.equal(document.getElementById('newbranch').value, 'main');
  assert.equal(document.getElementById('newsynclocalwrap').hidden, false);

  const claudeBtn = [...document.querySelectorAll('#newlist button')].find((b) => b.textContent.includes('Claude'));
  claudeBtn.click();
  await tick(10);
  const draftName = [...document.querySelectorAll('#chips .chip[data-name]')].map((c) => c.dataset.name).find((n) => n.includes('draft-'));
  await tabs.materializeDraft(draftName, { text: 'run check' });
  const directCall = calls.find((c) => c.method === 'POST' && c.url === '/peer/spot-1/api/agent');
  assert.deepEqual(directCall.body.workspace, { repo: 'https://github.com/Ancorro/myproj.git', branch: 'main', worktree: true });

  await tabs.openNew('spot-1', true);
  await tick(20);
  [...document.querySelectorAll('#newrepochips button')].find((b) => b.textContent === 'myproj').click();
  await tick(20);
  document.getElementById('newsynclocal').checked = true;
  document.getElementById('newsynclocal').dispatchEvent(new Ev('change'));
  [...document.querySelectorAll('#newlist button')].find((b) => b.textContent.includes('Claude')).click();
  await tick(10);
  const draft2 = [...document.querySelectorAll('#chips .chip[data-name]')].map((c) => c.dataset.name).find((n) => n.includes('draft-') && n !== draftName);
  await tabs.materializeDraft(draft2, { text: 'run synced' });
  assert.ok(calls.some((c) => c.method === 'POST' && c.url === '/api/git/workspace/send' && c.body.target_host === 'spot-1'));
  const syncedCall = calls.filter((c) => c.method === 'POST' && c.url === '/peer/spot-1/api/agent').at(-1);
  assert.equal(syncedCall.body.cwd, '/home/sfworker/work/.deck-worktrees/myproj/claude-1');
  assert.equal(syncedCall.body.worktree, undefined);
  assert.equal(syncedCall.body.workspace, undefined);

  // Uncached temp host: loadChoices opens modal and initializes workspace immediately.
  const openSpot2 = tabs.openNew('spot-2', true);
  assert.equal(document.getElementById('newsess').open, true);
  assert.equal(document.getElementById('newmoderepo').classList.contains('on'), true);
  document.getElementById('newrepo').value = 'Ancorro/typed-early';
  await openSpot2;
  await tick(40);
  assert.equal(document.getElementById('newrepo').value, 'Ancorro/typed-early');
  assert.equal(document.getElementById('newmoderepo').classList.contains('on'), true);
  assert.equal(document.getElementById('newrepowrap').hidden, false);
  assert.equal(document.getElementById('newwt').checked, true);
  const spot2Repo = [...document.querySelectorAll('#newrepochips button')].find((b) => b.textContent === 'myproj');
  assert.ok(spot2Repo);
  spot2Repo.click();
  await tick(20);
  assert.equal(document.getElementById('newsynclocalwrap').hidden, false);
  document.getElementById('newsynclocal').checked = true;
  document.getElementById('newbranch').value = 'feature-x';
  document.getElementById('newbranch').dispatchEvent(new Ev('input'));
  assert.equal(document.getElementById('newsynclocalwrap').hidden, true);
  assert.equal(document.getElementById('newsynclocal').checked, false);
  document.getElementById('newbranch').value = 'main';
  document.getElementById('newbranch').dispatchEvent(new Ev('input'));
  assert.equal(document.getElementById('newsynclocalwrap').hidden, false);
  document.getElementById('newsess')?.close();

  // Temp host with empty repo never sends worktree: true; switching to Folder unchecks auto-worktree.
  await tabs.openNew('spot-1', true);
  await tick(20);
  assert.equal(document.getElementById('newwt').checked, true);
  [...document.querySelectorAll('#newlist button')].find((b) => b.textContent.includes('Claude')).click();
  await tick(10);
  const emptyRepoDraft = [...document.querySelectorAll('#chips .chip[data-name]')].map((c) => c.dataset.name)
    .find((n) => n.includes('draft-') && n !== draftName && n !== draft2);
  await tabs.materializeDraft(emptyRepoDraft, { text: 'no repo' });
  const emptyRepoCall = calls.filter((c) => c.method === 'POST' && c.url === '/peer/spot-1/api/agent').at(-1);
  assert.equal(emptyRepoCall.body.worktree, undefined);
  assert.equal(emptyRepoCall.body.workspace, undefined);

  await tabs.openNew('spot-1', true);
  await tick(20);
  assert.equal(document.getElementById('newwt').checked, true);
  document.getElementById('newmodefolder').click();
  assert.equal(document.getElementById('newwt').checked, false);
  document.getElementById('newwt').checked = true;
  document.getElementById('newwt').dispatchEvent(new Ev('change'));
  document.getElementById('newmoderepo').click();
  document.getElementById('newmodefolder').click();
  assert.equal(document.getElementById('newwt').checked, true);
  document.getElementById('newsess')?.close();

  window.localStorage.setItem('deck-pc', '0');
  core.S.prefs.mobileui = true;
  core.emitEvent('prefs', undefined);
  await tick(30);
  const btn = [...document.querySelectorAll('#mobrail .mobrailbtn')].find((b) => b.title.includes('spot-1'));
  assert.ok(btn);
  btn.dispatchEvent(new Ev('contextmenu', { clientX: 20, clientY: 20 }));
  const mobLabels = [...document.querySelectorAll('#tabmenu button')].map((b) => b.textContent);
  assert.ok(mobLabels.includes('Stop VM (keep files)'));
  assert.ok(mobLabels.includes('Delete VM'));
  assert.ok(!mobLabels.includes('Hide sessions'));
});

test('queued temp-host jobs render waiting state and only toast once completed', async () => {
  const { setupDom, load, tick } = require('./frontend_dom.cjs');
  const polls = [
    { jobs: [{ name: 'spot-a', state: 'starting', at: now }, { name: 'spot-b', state: 'queued', next: 'starting', at: now }], kept: [] },
    { jobs: [{ name: 'spot-a', state: 'starting', at: now }, { name: 'spot-b', state: 'queued', next: 'starting', at: now }], kept: [] },
    { jobs: [{ name: 'spot-b', state: 'starting', at: now }], kept: [] },
    { jobs: [], kept: [] },
  ];
  let pollIdx = 0;
  const dom = setupDom({
    wide: true,
    coarse: false,
    fetch: (method, url) => {
      if (url === '/api/hosts') return { hosts: [{ name: 'pc', current: true }], current: 'pc' };
      if (url === '/api/settings') return { agents: ['claude'], temphosts: true, hosting: true };
      if (url === '/api/sessions/all') return { hosts: [{ name: 'pc', online: true, sessions: [] }], sync: { rev: 1 } };
      if (url.startsWith('/api/temp-launch')) return polls[Math.min(pollIdx++, polls.length - 1)];
      return undefined;
    },
  });
  const { document } = dom;
  const meta = document.createElement('meta');
  meta.setAttribute('name', 'deck-host');
  meta.setAttribute('content', 'pc');
  meta.content = 'pc';
  document.head.append(meta);
  const timers = [];
  const origSetTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (fn, ms, ...rest) => {
    if (ms === 3000) { timers.push(fn); return { unref() {} }; }
    return origSetTimeout(fn, ms, ...rest);
  };
  try {
    await load('app/14-start.js');
    await tick(30);
    const { openTempHosts } = await load('app/18-temphosts.js');
    openTempHosts();
    await tick(30);
    const listText = () => document.getElementById('templist').textContent;
    const toasts = () => [...document.querySelectorAll('#toasts .toast')].map((el) => el.textContent);
    assert.match(listText(), /waiting to start…/);
    assert.deepEqual(toasts(), []);
    // Trigger transition: spot-a finishes, spot-b moves from queued -> starting.
    const nextPoll = timers.pop();
    assert.ok(nextPoll);
    nextPoll();
    await tick(30);
    assert.deepEqual(toasts(), ['spot-a is ready']);
    assert.doesNotMatch(listText(), /waiting to start…/);
    assert.match(listText(), /starting…/);
    // Trigger transition: spot-b finishes.
    const finalPoll = timers.pop();
    assert.ok(finalPoll);
    finalPoll();
    await tick(30);
    assert.deepEqual(toasts(), ['spot-a is ready', 'spot-b is ready']);
  } finally {
    globalThis.setTimeout = origSetTimeout;
  }
});
