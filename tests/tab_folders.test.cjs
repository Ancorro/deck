const test = require('node:test');
const assert = require('node:assert/strict');

test('folders open per browser, and saving them keeps tabs whose host has not answered yet or is offline', async () => {
  const { setupDom, load, tick } = require('./frontend_dom.cjs');
  const folders = [
    { id: 'fa', title: 'Peer work', open: true, tabs: ['desk/a', 'desk/b'] },
    { id: 'fb', title: 'Mixed', open: true, tabs: ['home/one', 'home/gone', 'laptop/c'] },
  ];
  const { document, window } = setupDom({
    fetch: (m, url) => {
      const p = new URL(url, 'https://deck.test/').pathname;
      if (p === '/api/settings' && m === 'GET') return { agents: ['claude'], agent: 'claude', tabfolders: folders };
      if (p === '/api/sessions/all') return { sync: { rev: 1 }, hosts: [
        { name: 'home', online: true, sessions: [{ name: 'one', deck: true, running: true, created: 1 }] },
        { name: 'laptop', online: false, sessions: [] },
      ] };
      return undefined;
    },
  });
  await load('app/14-start.js');
  await tick(50);
  const head = document.querySelector('#chips .tabfolder[data-folder="fb"]');
  assert.ok(head, 'folder header rendered');
  const isOpen = () => document.querySelector('#chips .tabfolder[data-folder="fb"]').classList.contains('open');
  const puts = () => window.fetches.filter((f) => f.method === 'PUT' && f.url.endsWith('/api/settings') && f.body?.tabfolders);
  assert.equal(isOpen(), true);
  head.click();
  await tick(10);
  assert.equal(isOpen(), false);
  assert.equal(puts().length, 0, 'opening or closing does not rewrite the shared folder list');

  const { S } = await load('app/01-core.js');
  const { renderChips } = await load('app/05-tabs.js');
  S.prefs = { ...S.prefs, tabfolders: folders.map((f) => ({ ...f, open: true, title: `${f.title}!` })) };
  renderChips();
  assert.equal(isOpen(), false, 'a list written by another device or agent leaves the folder closed here');

  S.prefs = { ...S.prefs, tabfolders: folders };
  renderChips();
  const { Ev } = require('./frontend_dom.cjs');
  document.querySelector('#chips .tabfolder[data-folder="fa"]')?.dispatchEvent(new Ev('contextmenu', { clientX: 1, clientY: 1 }));
  document.querySelector('#chips .tabfolder[data-folder="fb"]').dispatchEvent(new Ev('contextmenu', { clientX: 1, clientY: 1 }));
  [...document.querySelectorAll('#tabmenu button')].find((x) => x.textContent === 'Rename').click();
  document.querySelector('#chips .foldername').dispatchEvent(new Ev('keydown', { key: 'Enter' }));
  await tick(10);
  const put = window.fetches.filter((f) => f.method === 'PUT' && f.url.endsWith('/api/settings') && f.body?.tabfolders).pop();
  assert.ok(put, 'folder toggle saved');
  assert.deepEqual(put.body.tabfolders.map((f) => [f.id, f.open, f.tabs]), [
    ['fa', true, ['desk/a', 'desk/b']],
    ['fb', true, ['home/one', 'laptop/c']],
  ]);
});
