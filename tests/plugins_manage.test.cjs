const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick } = require('./frontend_dom.cjs');

const shelf = { id: 'shelf', name: 'shelf', displayName: 'Review', builtin: true, enabled: true, hasUi: true, removable: false, skills: [], rules: [] };
const app = (id) => ({ id, name: id, displayName: id.toUpperCase(), enabled: true, hasUi: true, hasMcp: true, removable: true, skills: ['a'], rules: [] });

test('Settings Plugins adds a plugin on local or peer host and removes non-builtin plugins with confirmation', async () => {
  const local = [shelf, app('demo')];
  const peer = [shelf, app('labapp')];
  const { document, window } = setupDom({
    fetch: (method, url, body) => {
      if (url === '/api/hosts') return { hosts: [{ name: 'home', current: true }, { name: 'lab', current: false }], current: 'home' };
      if (url === '/api/sessions/all') return { sync: { rev: 1 }, hosts: [{ name: 'lab', online: true, sessions: [] }] };
      if (url === '/api/plugins' && method === 'GET') return { plugins: [...local] };
      if (url === '/peer/lab/api/plugins' && method === 'GET') return { plugins: [...peer] };
      if (url === '/api/plugins/add' && method === 'POST') {
        const added = { ...app(body.id || 'extra'), displayName: 'Extra' };
        local.push(added);
        return { plugin: added };
      }
      if (url === '/peer/lab/api/plugins/add' && method === 'POST') {
        const added = { ...app(body.id || 'peerext'), displayName: 'PeerExt' };
        peer.push(added);
        return { plugin: added };
      }
      if (url === '/peer/lab/api/plugins/labapp' && method === 'DELETE') {
        const i = peer.findIndex((p) => p.id === 'labapp');
        if (i >= 0) peer.splice(i, 1);
        return { removed: 'labapp', wasLink: true };
      }
      return undefined;
    },
  });
  await load('app/01-core.js');
  await load('app/14-start.js');
  await tick(20);

  const rows = document.querySelectorAll('#setplugins .setplugin');
  assert.equal(rows.length, 2, 'Review is part of Deck and is not listed');
  const labRemove = rows[1].querySelectorAll('button').find((b) => b.textContent === 'Remove');
  assert.ok(labRemove);
  labRemove.click();
  assert.equal(labRemove.textContent, 'Remove?');
  labRemove.click();
  await tick(15);
  assert.ok(window.fetches.some((f) => f.method === 'DELETE' && f.url === '/peer/lab/api/plugins/labapp'));
  assert.ok(!document.querySelectorAll('#setplugins .setplugin b').some((b) => b.textContent === 'LABAPP'));

  document.querySelector('#pluginaddbtn').click();
  document.querySelector('#pluginaddsrc').value = 'C:\\plugins\\extra';
  document.querySelector('#pluginaddid').value = 'extra';
  document.querySelector('#pluginaddgo').click();
  await tick(15);
  assert.deepEqual(window.fetches.find((f) => f.method === 'POST' && f.url === '/api/plugins/add').body, { source: 'C:\\plugins\\extra', id: 'extra' });
  assert.ok(document.querySelectorAll('#setplugins .setplugin b').some((b) => b.textContent === 'Extra'));

  document.querySelector('#pluginaddbtn').click();
  document.querySelector('#pluginaddhost').value = 'lab';
  document.querySelector('#pluginaddsrc').value = 'https://example.com/peerext.git';
  document.querySelector('#pluginaddgo').click();
  await tick(15);
  assert.deepEqual(window.fetches.find((f) => f.method === 'POST' && f.url === '/peer/lab/api/plugins/add').body, { source: 'https://example.com/peerext.git' });
});
