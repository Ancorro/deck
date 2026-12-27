const test = require('node:test');
const assert = require('node:assert/strict');

test('New session loads worktrees from permanent peer hosts, disambiguates options, supports default openNew(""), permanent peer target, and branch cancel', async () => {
  const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');
  const now = Math.floor(Date.now() / 1000);
  const calls = [];
  let resolveSlowBranches = null;
  const hosts = [
    { name: 'cloud', current: true, aka: 'Cloud' },
    { name: 'desk', aka: 'Desktop', via: 'iroh', url: 'http://127.0.0.1:20353' },
    { name: 'spot-1', temp: true, expires: now + 3600, spot: true, via: 'iroh' },
  ];
  const dom = setupDom({
    wide: true,
    fetch: (method, url, body) => {
      calls.push({ method, url, body });
      if (url === '/api/hosts') return { hosts, current: 'cloud' };
      if (url === '/api/settings') return { agents: ['claude'], temphosts: true, hosting: true };
      if (url === '/peer/spot-1/api/settings') return { agents: ['claude'] };
      if (url === '/peer/desk/api/settings') return { agents: ['claude'] };
      if (url === '/api/sessions/all') return { hosts: [], sync: { rev: 1 } };
      if (url.startsWith('/api/temp-launch')) return { jobs: [], kept: [] };
      if (url === '/api/git/repos?github=1') {
        return {
          host: 'cloud',
          local: [{
            name: 'quantum',
            root: '~/work/quantum',
            remote: 'https://github.com/Ancorro/quantum.git',
            branch: 'master',
            host: 'cloud',
            worktree: false,
          }],
          github: [],
        };
      }
      if (url === '/peer/desk/api/git/repos') {
        return {
          host: 'desk',
          local: [
            {
              name: 'quantum',
              root: '~/work/quantum',
              remote: 'https://github.com/Ancorro/quantum.git',
              branch: 'master',
              host: 'desk',
              worktree: false,
            },
            {
              name: 'dec21-prize',
              root: '~/work/quantum-worktrees/dec21-prize',
              remote: 'https://github.com/Ancorro/quantum.git',
              branch: 'feat/dec21',
              host: 'desk',
              worktree: true,
            },
            {
              name: 'local-only',
              root: '~/work/local-only',
              remote: '',
              branch: 'main',
              host: 'desk',
              worktree: false,
            },
            {
              name: 'detached-repo',
              root: '~/work/detached-repo',
              remote: '',
              branch: '',
              host: 'desk',
              worktree: false,
            },
          ],
        };
      }
      if (url.startsWith('/api/git/branches?repo=slow')) {
        return new Promise((resolve) => { resolveSlowBranches = resolve; });
      }
      if (url.includes('detached-repo')) return { branches: ['main'], default: '' };
      if (url.startsWith('/peer/desk/api/git/branches')) return { branches: ['feat/dec21', 'master'], default: 'feat/dec21' };
      if (url.startsWith('/api/git/branches')) return { branches: ['master'], default: 'master' };
      if (url === '/peer/desk/api/git/workspace/send') return { path: '/home/sfworker/work/.deck-worktrees/dec21-prize/claude-1', branch: 'deck/claude-1', worktree: true };
      if (url === '/peer/spot-1/api/agent') return { session: 'deck-claude-wt' };
      if (url === '/peer/desk/api/agent') return { session: 'deck-claude-desk' };
      if (url === '/api/agent') return { session: 'deck-claude-home' };
      if (url === '/api/folders') return { default: '~/work', recent: [], projects: [] };
      return undefined;
    },
  });
  const { document } = dom;
  const meta = document.createElement('meta');
  meta.setAttribute('name', 'deck-host');
  meta.setAttribute('content', 'cloud');
  meta.content = 'cloud';
  document.head.append(meta);
  await load('app/01-core.js');
  const tabs = await load('app/05-tabs.js');
  const ws = await load('app/19-workspace.js');
  await load('app/14-start.js');
  await tick(40);

  // 1. Opening on spot-1 loads peer repos with unique datalist values across duplicate remotes.
  await tabs.openNew('spot-1', true);
  await tick(30);
  const optVals = [...document.querySelectorAll('#newrepolist option')].map((o) => o.getAttribute('value'));
  assert.equal(new Set(optVals).size, optVals.length, 'every datalist option value must be unique');
  assert.ok(optVals.includes('cloud:~/work/quantum'));
  assert.ok(optVals.includes('desk:~/work/quantum'));
  assert.ok(optVals.includes('desk:~/work/quantum-worktrees/dec21-prize'));

  // Picking desk's main checkout via datalist must NOT resolve to the earlier worktree.
  const repoInput = document.getElementById('newrepo');
  repoInput.value = 'desk:~/work/quantum';
  repoInput.dispatchEvent(new Ev('change'));
  await tick(15);
  assert.equal(document.getElementById('newbranch').value, 'master');
  assert.equal(document.getElementById('newsyncfrom').textContent, 'Desktop');
  assert.equal(document.getElementById('newsynclocal').checked, false);

  // Typing the remote URL also prefers non-worktree checkout over earlier worktree.
  repoInput.value = 'https://github.com/Ancorro/quantum.git';
  repoInput.dispatchEvent(new Ev('change'));
  await tick(15);
  assert.equal(document.getElementById('newbranch').value, 'master');

  // Picking local-only repo forces sync checked & disabled; changing branch blocks invalid remote-less clone.
  repoInput.value = 'desk:~/work/local-only';
  repoInput.dispatchEvent(new Ev('change'));
  await tick(15);
  assert.equal(document.getElementById('newsynclocal').checked, true);
  assert.equal(document.getElementById('newsynclocal').disabled, true);
  assert.equal(ws.selectedWorkspace()?.sourceRoot, '~/work/local-only');
  document.getElementById('newbranch').value = 'other-branch';
  document.getElementById('newbranch').dispatchEvent(new Ev('input'));
  assert.equal(document.getElementById('newsynclocalwrap').hidden, true);
  assert.equal(ws.selectedWorkspace(), null);

  // Picking desk's worktree chip auto-checks sync and sends from desk to spot-1.
  const wtChip = [...document.querySelectorAll('#newrepochips button')].find((b) => b.textContent === 'dec21-prize');
  assert.ok(wtChip);
  wtChip.click();
  await tick(20);
  assert.equal(document.getElementById('newsynclocalwrap').hidden, false);
  assert.equal(document.getElementById('newsynclocal').checked, true);
  assert.equal(document.getElementById('newsyncfrom').textContent, 'Desktop');
  assert.ok(calls.some((c) => c.method === 'GET' && c.url.startsWith('/peer/desk/api/git/branches?root=')));

  [...document.querySelectorAll('#newlist button')].find((b) => b.textContent.includes('Claude')).click();
  await tick(10);
  const draftName = [...document.querySelectorAll('#chips .chip[data-name]')].map((c) => c.dataset.name).find((n) => n.includes('draft-'));
  await tabs.materializeDraft(draftName, { text: 'run worktree' });
  const sendCall = calls.find((c) => c.method === 'POST' && c.url === '/peer/desk/api/git/workspace/send');
  assert.ok(sendCall);
  assert.equal(sendCall.body.root, '~/work/quantum-worktrees/dec21-prize');
  assert.equal(sendCall.body.target_host, 'spot-1');
  assert.equal(sendCall.body.branch, 'feat/dec21');

  // 2. Default openNew("") falls back to HOME_HOST so cross-host local sync stays enabled.
  await tabs.openNew('', true);
  await tick(30);
  document.getElementById('newmoderepo').click();
  const wtChip2 = [...document.querySelectorAll('#newrepochips button')].find((b) => b.textContent === 'dec21-prize');
  assert.ok(wtChip2);
  wtChip2.click();
  await tick(15);
  assert.equal(document.getElementById('newsynclocalwrap').hidden, false);
  assert.equal(document.getElementById('newsynclocal').checked, true);
  assert.equal(ws.selectedWorkspace()?.sourceHost, 'desk');
  assert.equal(ws.selectedWorkspace()?.sourceRoot, '~/work/quantum-worktrees/dec21-prize');
  document.getElementById('newsess')?.close();

  // 3. Targeting permanent peer "desk" still includes desk's own local repos & worktrees,
  // prefers desk when typing a bare root shared across hosts, and guards detached HEAD.
  await tabs.openNew('desk', true);
  await tick(30);
  document.getElementById('newmoderepo').click();
  const deskOpts = [...document.querySelectorAll('#newrepolist option')].map((o) => o.getAttribute('value'));
  assert.ok(deskOpts.includes('desk:~/work/quantum-worktrees/dec21-prize'));
  assert.ok(deskOpts.includes('desk:~/work/local-only'));

  // Bare root present on both cloud and desk prefers target host "desk".
  repoInput.value = '~/work/quantum';
  repoInput.dispatchEvent(new Ev('change'));
  await tick(15);
  assert.equal(document.getElementById('newsynclocalwrap').hidden, true);
  assert.ok(calls.some((c) => c.method === 'GET' && c.url.startsWith('/peer/desk/api/git/branches?root=')));

  // Detached HEAD on desk (same-host): empty branch allowed; typing a branch rejects local sync.
  repoInput.value = 'desk:~/work/detached-repo';
  repoInput.dispatchEvent(new Ev('change'));
  await tick(15);
  assert.equal(ws.selectedWorkspace()?.sourceRoot, '~/work/detached-repo');
  document.getElementById('newbranch').value = 'main';
  document.getElementById('newbranch').dispatchEvent(new Ev('input'));
  assert.equal(ws.selectedWorkspace(), null);
  document.getElementById('newsess')?.close();

  // Detached HEAD cross-host (cloud -> spot-1 / desk -> spot-1): typing a branch hides & unlocks sync.
  await tabs.openNew('spot-1', true);
  await tick(30);
  repoInput.value = 'desk:~/work/detached-repo';
  repoInput.dispatchEvent(new Ev('change'));
  await tick(15);
  assert.equal(document.getElementById('newsynclocalwrap').hidden, false);
  assert.equal(document.getElementById('newsynclocal').checked, true);
  assert.equal(document.getElementById('newsynclocal').disabled, true);
  document.getElementById('newbranch').value = 'main';
  document.getElementById('newbranch').dispatchEvent(new Ev('input'));
  assert.equal(document.getElementById('newsynclocalwrap').hidden, true);
  assert.equal(document.getElementById('newsynclocal').checked, false);
  assert.equal(document.getElementById('newsynclocal').disabled, false);
  assert.equal(ws.selectedWorkspace(), null);

  // 4. Clearing #newrepo cancels any in-flight loadBranches response and empties #newbranchlist.
  repoInput.value = 'slow/repo';
  repoInput.dispatchEvent(new Ev('change'));
  await tick(5);
  repoInput.value = '';
  repoInput.dispatchEvent(new Ev('change'));
  assert.equal(document.getElementById('newbranchlist').children.length, 0);
  resolveSlowBranches?.({ branches: ['stale-branch'], default: 'stale-branch' });
  await tick(15);
  assert.equal(document.getElementById('newbranchlist').children.length, 0);
  document.getElementById('newsess')?.close();
});
