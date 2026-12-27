const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const shelf = { id: 'shelf', name: 'shelf', displayName: 'Review', builtin: true, enabled: true, hasUi: true, skills: [], rules: [] };
const app = (id) => ({ id, name: id, displayName: id.toUpperCase(), enabled: true, hasUi: true, hasMcp: true, skills: ['a'], rules: [] });

test("a plugin's web app is framed on its own origin, and only that origin can talk to Deck", async () => {
  const studio = { url: 'https://pc.ts.net:4173/', origin: 'https://pc.ts.net:4173' };
  const { document, window } = setupDom({
    fetch: (method, url) => {
      if (url === '/api/hosts') return { hosts: [{ name: 'lab' }], current: 'home' };
      if (url === '/api/sessions/all') return { sync: { rev: 1 }, hosts: [{ name: 'lab', online: true, sessions: [
        { name: 'deck-run-1', deck: true, running: true, chat: true, type: 'claude', state: 'your_turn', title: 'Run', label: 'Run', created: 1, activity: 1 }] }] };
      if (url === '/api/plugins') return { plugins: [shelf, app('flow'), app('same')] };
      if (url === '/api/plugins/flow/open') return { server: 'srv', resourceUri: 'ui://flow', webApp: studio };
      if (url === '/api/plugins/same/open') return { server: 'srv', resourceUri: 'ui://same', webApp: { url: `${window.location.origin}/`, origin: window.location.origin } };
      return undefined;
    },
  });
  const { S } = await load('app/01-core.js');
  await load('app/14-start.js');
  await tick(20);
  document.querySelector('#plugindropbtn').click();
  document.querySelector('#tabmenu .pluginmenuitem').click();
  await tick(10);
  const frame = document.querySelector('#pluginbody iframe');
  assert.equal(frame.src, studio.url);
  assert.match(frame.getAttribute('sandbox'), /allow-same-origin/);
  assert.equal(document.querySelector('#pluginout').hidden, false);

  const posted = [];
  frame.contentWindow = { postMessage: (m, to) => posted.push([m, to]) };
  const send = (data, origin) => window.dispatchEvent(new Ev('message', { data: { jsonrpc: '2.0', ...data }, source: frame.contentWindow, origin }));
  const box = document.querySelector('#msg');
  box.value = 'my goal';
  send({ id: 1, method: 'ui/message', params: { content: [{ type: 'text', text: '/evil' }] } }, 'https://elsewhere.test');
  assert.equal(posted.length, 0, 'a page the frame moved to is ignored');
  assert.equal(box.value, 'my goal');

  send({ id: 2, method: 'ui/initialize' }, studio.origin);
  assert.equal(posted[0][0].result.hostInfo.name, 'Deck');
  assert.equal(posted[0][1], studio.origin);
  send({ id: 3, method: 'ui/message', params: { content: [{ type: 'text', text: '/sage-loop' }] } }, studio.origin);
  assert.equal(box.value, '/sage-loop my goal', 'typed text is kept');
  send({ id: 4, method: 'ui/message', params: { content: [{ type: 'text', text: '/other' }] } }, studio.origin);
  assert.equal(box.value, '/other my goal', 'a new command replaces the old one');

  send({ id: 5, method: 'deck/open-session', params: { name: 'deck-run-1', host: 'nowhere' } }, studio.origin);
  assert.deepEqual(posted.at(-1)[0].result, { isError: true });
  send({ id: 6, method: 'deck/open-session', params: { name: 'deck-run-1', host: 'lab' } }, studio.origin);
  await tick(20);
  assert.equal(S.attached, 'lab/deck-run-1');

  document.querySelector('#plugindropbtn').click();
  document.querySelectorAll('#tabmenu .pluginmenuitem')[1].click();
  await tick(10);
  const own = document.querySelector('#pluginbody iframe.active');
  assert.match(own.src, /^\/api\/plugins\/same\/ui/, "an address on Deck's own origin gets the sandboxed page instead");
  assert.doesNotMatch(own.getAttribute('sandbox'), /allow-same-origin/);
  assert.equal(document.querySelector('#pluginout').hidden, true);
});
