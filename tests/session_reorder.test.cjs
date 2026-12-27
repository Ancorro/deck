const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const row = (name, created) => ({ name, deck: true, running: true, created });
const folders = [{ id: 'fa', title: 'Work', open: true, tabs: ['home/b', 'home/c'] }];
let failures = 0, delay;
const { document, window } = setupDom({
  wide: true,
  fetch: (m, url) => {
    if (url === '/api/settings' && m === 'PUT') return delay || (failures-- > 0 ? { __status: 503, error: 'no writer' } : {});
    if (url === '/api/settings') return { agents: ['claude'], agent: 'claude', tabfolders: folders, tabs: ['home/a', 'home/b', 'home/c', 'home/d'] };
    if (url === '/api/sessions/all') return { sync: { rev: 1 }, hosts: [{ name: 'home', online: true, sessions: [row('a', 1), row('b', 2), row('c', 3), row('d', 4)] }] };
    return undefined;
  },
});
const ready = load('app/14-start.js').then(() => tick(50));
const names = () => [...document.querySelectorAll('#chips .chip[data-name]')].map((c) => c.dataset.name);
const saves = () => window.fetches.filter((f) => f.method === 'PUT' && f.url === '/api/settings' && f.body?.tabs);

/** Rows are 10 px high, in page order. */
function layOut() {
  [...document.querySelectorAll('#chips .chip')].forEach((c) => {
    c.getBoundingClientRect = () => {
      const i = [...document.querySelectorAll('#chips .chip')].indexOf(c);
      return { left: 0, right: 100, width: 100, height: 10, top: i * 10, bottom: i * 10 + 10 };
    };
  });
}
function drag(from, over, frac) {
  layOut();
  document.elementFromPoint = () => over;
  const r = over.getBoundingClientRect(), y = r.top + r.height * frac;
  from.dispatchEvent(new Ev('pointerdown', { button: 0, pointerId: 1, pointerType: 'mouse', clientX: 0, clientY: 500 }));
  window.dispatchEvent(new Ev('pointermove', { pointerId: 1, clientX: 0, clientY: y }));
  window.dispatchEvent(new Ev('pointerup', { pointerId: 1, clientX: 0, clientY: y }));
}
const chip = (n) => document.querySelector(`#chips .chip[data-name="${n}"]`);

test('dragging a session past another saves the new order', async () => {
  await ready;
  assert.deepEqual(names(), ['home/a', 'home/b', 'home/c', 'home/d']);
  drag(chip('home/d'), chip('home/a'), 0.1);
  await tick(10);
  assert.deepEqual(names(), ['home/d', 'home/a', 'home/b', 'home/c']);
  assert.deepEqual(saves().at(-1).body.tabs, ['home/d', 'home/a', 'home/b', 'home/c']);
});

test('dragging a folder header moves the whole folder and keeps its sessions', async () => {
  await ready;
  drag(document.querySelector('#chips .tabfolder'), chip('home/d'), 0.1);
  await tick(10);
  assert.deepEqual(names(), ['home/b', 'home/c', 'home/d', 'home/a']);
  assert.deepEqual(saves().at(-1).body.tabs, ['home/b', 'home/c', 'home/d', 'home/a']);
  assert.deepEqual(saves().at(-1).body.tabfolders[0].tabs, ['home/b', 'home/c']);
});

test('a new order the host could not save yet is sent again and stays', async () => {
  await ready;
  const before = saves().length;
  failures = 1;
  drag(chip('home/a'), document.querySelector('#chips .tabfolder'), 0.1);
  await tick(1200);
  assert.equal(saves().length, before + 2);
  assert.deepEqual(saves().at(-1).body.tabs, ['home/a', 'home/b', 'home/c', 'home/d']);
  assert.deepEqual(names(), ['home/a', 'home/b', 'home/c', 'home/d']);
});
test('a delayed successful reorder cannot overwrite the next reorder', async () => {
  const { saveState } = await load('app/02-prefs.js');
  const before = saves().length;
  let finish;
  delay = new Promise((resolve) => { finish = resolve; });
  saveState({ tabs: ['home/a', 'home/b'] });
  saveState({ tabs: ['home/b', 'home/a'] });
  await tick(10);
  assert.equal(saves().length, before + 1);
  delay = null;
  finish({});
  await tick(10);
  assert.equal(saves().length, before + 2);
  assert.deepEqual(saves().at(-1).body.tabs, ['home/b', 'home/a']);
});
