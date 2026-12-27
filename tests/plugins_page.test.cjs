const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const shelf = { id: 'shelf', name: 'shelf', displayName: 'Review', builtin: true, enabled: true, hasUi: true, skills: [], rules: [] };
const app = (id) => ({ id, name: id, displayName: id.toUpperCase(), enabled: true, hasUi: true, hasMcp: true, skills: ['a'], rules: [] });

test('plugins from this host and a peer fill the tab bar, the menu and Settings; an app talks to its own host', async () => {
  const { document, window } = setupDom({
    fetch: (method, url) => {
      if (url === '/api/hosts') return { hosts: [{ name: 'lab' }], current: 'home' };
      if (url === '/api/sessions/all') return { sync: { rev: 1 }, hosts: [{ name: 'lab', online: true, sessions: [
        { name: 'deck-desk-1', deck: true, running: true, chat: true, type: 'claude', state: 'your_turn', title: 'Desk', label: 'Desk', created: 1, activity: 1 }] }] };
      if (url === '/api/plugins') return { plugins: [shelf, app('demo')] };
      if (url === '/peer/lab/api/plugins') return { plugins: [shelf, app('labapp')] };
      if (url === '/peer/lab/api/plugins/labapp/open') return { server: 'srv', resourceUri: 'ui://labapp' };
      if (url === '/peer/lab/api/plugins/labapp/rpc') return { result: { ok: 1 } };
      return undefined;
    },
  });
  const { S } = await load('app/01-core.js');
  await load('app/14-start.js');
  await tick(20);

  const nav = document.querySelector('.tabbar');
  const order = nav.children.map((b) => b.id || b.dataset.plugin || b.dataset.view);
  assert.ok(order.indexOf('shelf') < order.indexOf('codetab'), 'the Shelf tab sits before Code');
  assert.ok(order.indexOf('plugindropbtn') < order.indexOf('webtab'), 'the Plugins menu sits before Web');
  assert.equal(nav.querySelectorAll('.plugintabbtn').length, 1, "a peer's built-in Shelf is not listed again");
  assert.deepEqual(document.querySelectorAll('#setplugins .setplugin b').map((b) => b.textContent), ['DEMO', 'LABAPP'], 'Review is part of Deck, not a plugin');

  document.querySelector('#plugindropbtn').click();
  const items = document.querySelectorAll('#tabmenu .pluginmenuitem');
  assert.deepEqual(items.map((b) => b.querySelector('.pluginmenuname').textContent), ['DEMO', 'LABAPP']);
  assert.equal(items[1].querySelector('.pluginmenuhost').textContent, 'lab');
  items[1].click();
  await tick(10);
  assert.deepEqual(S.pane, { k: 'plugin', id: 'lab/labapp' });
  const frame = document.querySelector('#pluginbody iframe');
  assert.match(frame.src, /^\/peer\/lab\/api\/plugins\/labapp\/ui\?server=srv&uri=ui%3A%2F%2Flabapp$/);

  const posted = [];
  frame.contentWindow = { postMessage: (m) => posted.push(m) };
  const send = (data) => window.dispatchEvent(new Ev('message', { data, source: frame.contentWindow }));
  send({ jsonrpc: '2.0', id: 1, method: 'ui/initialize' });
  send({ jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name: 'go' } });
  send({ jsonrpc: '2.0', id: 3, method: 'nope' });
  window.dispatchEvent(new Ev('message', { data: { jsonrpc: '2.0', id: 4, method: 'ping' }, source: {} }));
  await tick(10);
  assert.equal(posted.find((m) => m.id === 1).result.protocolVersion, '2026-01-26');
  assert.deepEqual(window.fetches.find((f) => f.url.endsWith('/rpc')).body, { method: 'tools/call', params: { name: 'go' }, server: 'srv' });
  assert.deepEqual(posted.find((m) => m.id === 2), { jsonrpc: '2.0', id: 2, result: { ok: 1 } });
  assert.equal(posted.find((m) => m.id === 3).error.code, -32601);
  assert.ok(!posted.some((m) => m.id === 4), 'messages from other windows are ignored');

  send({ jsonrpc: '2.0', id: 5, method: 'deck/open-session', params: { name: '../x' } });
  send({ jsonrpc: '2.0', id: 6, method: 'deck/open-session', params: { name: 'deck-desk-1' } });
  await tick(20);
  assert.deepEqual(posted.find((m) => m.id === 5).result, { isError: true });
  assert.deepEqual(posted.find((m) => m.id === 6).result, {});
  assert.equal(S.attached, 'lab/deck-desk-1', "a plugin opens its own host's session");
});
