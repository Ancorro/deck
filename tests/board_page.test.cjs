const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const PAGE = pathToFileURL(path.join(__dirname, '../plugins/board/page/page.js')).href;
const board = { id: 'board', name: 'board', displayName: 'Board', builtin: true, page: true, enabled: true, hasUi: true, skills: [], rules: [] };
let plugins = [board];
let answer = (m, url) => (url === '/api/plugins' ? { plugins } : undefined);
const { document, window } = setupDom({ fetch: (m, url, body) => answer(m, url, body) });
let S, core, pages, pluginsJs;
const ready = (async () => {
  core = await load('app/01-core.js');
  ({ S } = core);
  pages = await load('app/17-pages.js');
  pages.loader.load = async () => import(PAGE);
  await load('app/14-start.js');
  pluginsJs = await load('app/13-plugins.js');
  await tick(20);
})();
const el = (sel) => document.querySelector(sel);
const all = (sel) => document.querySelectorAll(sel);
const asked = (method, pattern) => window.fetches.filter((f) => f.method === method && pattern.test(f.url));
const button = (root, text) => root.querySelectorAll('button').find((b) => b.textContent === text);
const menuItem = () => all('#tabmenu .pluginmenuitem').find((b) => b.querySelector('.pluginmenuname').textContent === 'Board');
function openBoard() {
  if (!menuItem()) el('#plugindropbtn').click();
  menuItem().click();
}

test('Board is in the Plugins menu without a notification count, opens in the plugin pane, and links a card to its chat', async () => {
  await ready;
  answer = (m, url) => (url === '/api/plugins' ? { plugins } : url === '/api/board' && m === 'GET'
    ? [{ id: 'n1', kind: 'status', title: 'New', at: Date.now() / 1000, session: 'deck-1', meta: { host: 'home' } }] : undefined);
  core.emitEvent('sessions', { sessions: S.sessions, rev: 'r1' });
  await tick(10);
  assert.equal(el('.tabbar [data-plugin="board"]'), null, 'no tab of its own');
  assert.equal(el('#plugindropbtn .tabcount').hidden, true);
  el('#plugindropbtn').click();
  assert.equal(menuItem().querySelector('.tabcount').hidden, true);
  menuItem().click();
  await tick(10);
  assert.deepEqual(S.pane, { k: 'plugin', id: 'board' });
  assert.equal(el('#pagepane').hidden, false);
  assert.equal(el('#pluginpane').hidden, true);
  assert.equal(el('#plugindropbtn').classList.contains('on'), true);
  assert.equal(el('#plugindropbtn .tl').textContent, 'Board');
  assert.equal(el('#plugindropbtn .tabcount').hidden, true);
  S.sessions = [{ name: 'home/deck-1', host: 'home', label: 'Claude', title: 'My chat', created: 1, running: true }];
  el('#boardfilters button').click();
  assert.equal(el('#boardcards .boardfrom').textContent, 'My chat');
  S.sessions = [];
  el('.tabbar [data-view="term"]').click();
  assert.equal(el('#pagepane').hidden, true);
});

test('a removed Board card stays removed while a stale host still lists it, and comes back when restored', async () => {
  await ready;
  const card1 = { id: 'b1', kind: 'note', title: 'One', text: 'x', at: 1 };
  let list = [card1, { id: 'b2', kind: 'alert', title: 'Two', at: 2 }];
  answer = (m, url) => (url === '/api/board' && m === 'GET' ? structuredClone(list) : url === '/api/plugins' ? { plugins } : undefined);
  openBoard();
  await tick(10);
  assert.deepEqual(all('#boardcards .boardcard').map((c) => c.dataset.id), ['b2', 'b1']);
  assert.equal(el('#boardfilters [data-f="alert"]').textContent, 'Alerts 1');
  el('#boardcards [data-id="b1"] .boardx').click();
  assert.deepEqual(all('#boardcards .boardcard').map((c) => c.dataset.id), ['b2']);
  await tick(10);
  assert.equal(asked('DELETE', /^\/api\/board\/b1$/).length, 1);
  core.emitEvent('sessions', { sessions: S.sessions, rev: 'next' });
  await tick(10);
  assert.deepEqual(all('#boardcards .boardcard').map((c) => c.dataset.id), ['b2']);
  assert.equal(el('#boardtrashn').textContent, '1');

  list = [{ ...card1, deleted: 9 }, list[1]];
  el('#boardtrash').click();
  button(el('#boardbinlist'), 'Restore').click();
  assert.deepEqual(all('#boardcards .boardcard').map((c) => c.dataset.id), ['b2', 'b1']);
  await tick(10);
  assert.equal(asked('POST', /^\/api\/board\/b1\/restore$/).length, 1);
  el('#boardbin').close();
});

test('a new Board list card keeps its lines trimmed, without blank ones; a link sends its address', async () => {
  await ready;
  el('#boardadd').click();
  el('#boardftype').querySelector('[data-k="list"]').click();
  assert.equal(el('#boardfurl').hidden, true);
  assert.equal(el('#boardftitle').placeholder, 'List name');
  el('#boardftitle').value = 'Groceries';
  el('#boardftext').value = ' milk \n\n eggs ';
  el('#boardform').dispatchEvent(new Ev('submit'));
  await tick(5);
  assert.deepEqual(asked('POST', /^\/api\/board$/).at(-1).body, { kind: 'list', title: 'Groceries', text: 'milk\neggs' });
  el('#boardadd').click();
  assert.equal(el('#boardftitle').placeholder, 'List name');
  el('#boardftype').querySelector('[data-k="link"]').click();
  el('#boardfurl').value = ' https://example.com ';
  el('#boardform').dispatchEvent(new Ev('submit'));
  await tick(5);
  assert.deepEqual(asked('POST', /^\/api\/board$/).at(-1).body, { kind: 'link', title: '', url: 'https://example.com' });
});

test('turning Board off removes its menu entry, page, styles and dialogs; turning it on brings them back', async () => {
  await ready;
  answer = (m, url) => (url === '/api/plugins' ? { plugins } : undefined);
  openBoard();
  await tick(10);
  plugins = [{ ...board, enabled: false }];
  await pluginsJs.loadPlugins();
  await tick(10);
  assert.deepEqual(S.pane, { k: 'none' });
  for (const gone of ['#plugindropbtn', '#boardbin', 'link[href="/static/plugins/board/style.css"]']) assert.equal(el(gone), null, gone);
  assert.equal(el('#pagepane').hidden, true);
  plugins = [board];
  await pluginsJs.loadPlugins();
  await tick(10);
  openBoard();
  await tick(10);
  assert.ok(el('#pagepane #boardcards'));
  assert.equal(all('#boardbin').length, 1);
});

test('a page that cannot load says so and leaves Deck working', async () => {
  await ready;
  const { load: good } = pages.loader, { error } = console;
  console.error = () => {};
  plugins = [];
  await pluginsJs.loadPlugins();
  pages.loader.load = async () => { throw new Error('no such file'); };
  plugins = [board];
  await pluginsJs.loadPlugins();
  openBoard();
  await tick(10);
  assert.match(el('#pagepane').textContent, /Could not open Board\. no such file/);
  pages.loader.load = good;
  await pluginsJs.loadPlugins();
  await tick(10);
  openBoard();
  await tick(10);
  assert.ok(el('#pagepane #boardcards'), 'reloading the list tries again');
  console.error = error;
});
