/** Speed limits for the page. The server here never answers a message, so anything that waits for it fails. */
const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const MAX_SEND_MS = 100;
const MAX_FIRST_REQUESTS = 40;
const row = (name, created) => ({ name, type: 'claude', label: 'Claude', chat: true, deck: true, running: true, created });
const { document, window } = setupDom({
  wide: true,
  fetch: (_m, url) => (url === '/api/sessions/all'
    ? { sync: { rev: 1 }, hosts: [{ name: 'home', online: true, sessions: [row('one', 1), row('two', 2)] }] } : undefined),
});
const ready = load('app/14-start.js').then(() => tick(60));

async function openChat(name) {
  await ready;
  const { S } = await load('app/01-core.js');
  const chat = await load('app/07-chat.js');
  const composer = await load('app/09-composer.js');
  composer.useDraft(name);
  S.attached = name;
  chat.attachChat(name);
  chat.setChatShell(true);
  await tick(20);
  const v = S.chatView;
  if (!v.socket) chat.connectChat(name);
  const sent = [];
  v.socket.readyState = 1;
  v.socket.send = (d) => sent.push(JSON.parse(d));
  return { v, sent, socket: v.socket };
}
function sendMain(text) {
  const box = document.getElementById('msg');
  box.value = text;
  box.dispatchEvent(new Ev('input'));
  const t0 = performance.now();
  document.getElementById('say').dispatchEvent(new Ev('submit'));
  return performance.now() - t0;
}

test('opening the page makes a limited number of requests', async () => {
  await ready;
  const n = window.fetches.length;
  assert.ok(n <= MAX_FIRST_REQUESTS, `${n} requests on opening the page, limit ${MAX_FIRST_REQUESTS}`);
});

test('a sent message is on screen before the server answers, and its echo replaces it', async () => {
  const { v, sent, socket } = await openChat('home/one');
  sendMain('show me now');
  assert.equal(sent.filter((m) => m.t === 'say').length, 1);
  const waiting = () => v.box.querySelectorAll('.csending');
  assert.equal(waiting().length, 1, 'shown at once');
  assert.match(waiting()[0].textContent, /show me now/);
  socket.onmessage({ data: JSON.stringify([{ t: 'queued', id: 'q1', text: 'show me now', keys: [] }]) });
  assert.equal(waiting().length, 1, 'the echo does not double it');
  socket.onmessage({ data: JSON.stringify([{ t: 'user', text: 'show me now' }]) });
  assert.equal(waiting().length, 0);
  assert.equal(v.box.querySelectorAll('.cmsg.user').length, 1);
});

test('sending stays fast in a long chat', async () => {
  const { v, socket } = await openChat('home/two');
  const events = Array.from({ length: 400 }, (_, i) => (i % 2
    ? { t: 'msg', m: `m${i}`, blocks: [{ kind: 'text', text: `answer ${i}` }] } : { t: 'user', text: `question ${i}` }));
  socket.onmessage({ data: JSON.stringify(events) });
  assert.ok(v.box.children.length >= 400);
  const times = Array.from({ length: 5 }, (_, i) => sendMain(`message ${i}`)).sort((a, b) => a - b);
  assert.ok(times[2] < MAX_SEND_MS, `sending took ${times[2].toFixed(0)} ms, limit ${MAX_SEND_MS} ms`);
});
test('one user echo leaves a shorter pending message alone', async () => {
  const { v, socket } = await openChat('home/one');
  sendMain('please go');
  sendMain('go');
  socket.onmessage({ data: JSON.stringify([{ t: 'user', text: 'please go' }]) });
  assert.deepEqual([...v.box.querySelectorAll('.csending')].map(q => q.dataset.raw), ['go']);
  socket.onmessage({ data: JSON.stringify([{ t: 'user', text: 'go' }]) });
});

test('one queued echo replaces only one identical pending message', async () => {
  const { v, socket } = await openChat('home/one');
  sendMain('again');
  sendMain('again');
  socket.onmessage({ data: JSON.stringify([{ t: 'queued', id: 'q2', text: 'again', keys: [] }]) });
  assert.equal(v.box.querySelectorAll('.csending').length, 2);
  socket.onmessage({ data: JSON.stringify([{ t: 'user', text: 'again' }]) });
  assert.equal(v.box.querySelectorAll('.csending').length, 1);
  assert.equal(v.box.querySelector('.csending').dataset.local, '1');
});
