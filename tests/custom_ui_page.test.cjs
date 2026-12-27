const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const ui = (id, version, more = {}) => ({ id, name: id[0].toUpperCase() + id.slice(1), description: '', version, css: false, js: true, undo: false, ...more });
let answer = () => undefined;
const { document, window } = setupDom({ fetch: (m, url, body) => answer(m, url, body) });
let S, custom, core, prefs, composer;
/** Scripts by `id/version`. */
const scripts = {};
const ready = (async () => {
  core = await load('app/01-core.js');
  ({ S } = core);
  await load('app/14-start.js');
  prefs = await load('app/02-prefs.js');
  composer = await load('app/09-composer.js');
  custom = await load('app/16-custom.js');
  custom.loader.load = async (url) => {
    const [, id, version] = /custom-ui\/([^/]+)\/([^/]+)\//.exec(url);
    const fn = scripts[`${id}/${version}`];
    if (fn instanceof Error) throw fn;
    return { default: fn };
  };
  await tick(10);
})();
const el = (sel) => document.querySelector(sel);
/** Page timers don't keep Node running, so wait on a real one. */
async function held(job) {
  let done = false;
  job.finally(() => { done = true; });
  while (!done) await tick(2);
  return job;
}
const reports = () => window.fetches.filter((x) => /\/report$/.test(x.url)).map((x) => ({ url: x.url, ...x.body }));
async function use(id, customs) {
  await ready;
  Object.assign(S.prefs, { customui: id, custom_uis: customs });
  await held(custom.syncCustomUi());
  custom.renderCustoms();
  await tick(5);
}
const rows = () => [...el('#setcustoms').querySelectorAll('.customline')];

test('a custom interface adds to slots, commands and tabs, and Default takes all of it away', async () => {
  const removed = [], ran = [];
  scripts['calm/v1'] = (deck) => {
    deck.add('header', deck.h('button', { id: 'mine' }, 'Hi'));
    deck.command({ name: 'standup', desc: 'Write it', run: (a) => ran.push(a) });
    deck.tab({ id: 'busy', title: 'Busy', render: (box) => { box.append('in tab'); return () => removed.push('tab'); } });
    deck.onRemove(() => removed.push('all'));
  };
  await use('calm', [ui('calm', 'v1')]);
  assert.equal(el('#slot-header #mine').textContent, 'Hi');
  assert.deepEqual(custom.customSlashItems().map((x) => [x.name, x.desc, x.source]), [['standup', 'Write it', 'Calm']]);
  assert.equal(custom.runCustomCommand('/standup for Monday'), true);
  assert.equal(custom.runCustomCommand('/other'), false);
  assert.deepEqual(ran, ['for Monday']);
  const tab = el('.tabbar [data-view="custom:busy"]');
  assert.equal(tab.textContent, 'Busy');
  prefs.setPane({ k: 'custom', id: 'busy' });
  assert.equal(el('#custompane').hidden, false);
  assert.equal(el('#custompane').textContent, 'in tab');
  assert.equal(reports().at(-1).ok, true);

  await use('', [ui('calm', 'v1')]);
  assert.equal(el('#mine'), null);
  assert.equal(el('.tabbar [data-view="custom:busy"]'), null);
  assert.equal(el('#custompane').hidden, true);
  assert.deepEqual(custom.customSlashItems(), []);
  assert.deepEqual(removed.sort(), ['all', 'tab']);
});

test('swapping goes straight from one custom to another, and a new version replaces the old', async () => {
  const put = (text) => (deck) => { deck.add('sidebar-top', deck.h('b', {}, text)); };
  Object.assign(scripts, { 'one/v1': put('one'), 'two/v1': put('two'), 'two/v2': put('two again') });
  await use('one', [ui('one', 'v1'), ui('two', 'v1')]);
  assert.equal(el('#slot-sidebar-top').textContent, 'one');
  await use('two', [ui('one', 'v1'), ui('two', 'v1')]);
  assert.equal(el('#slot-sidebar-top').textContent, 'two');
  await use('two', [ui('one', 'v1'), ui('two', 'v2')]);
  assert.equal(el('#slot-sidebar-top').textContent, 'two again');
  await use('', []);
});

test('Settings lists Default and every custom, marks the one in use, and choosing another saves it', async () => {
  const customs = [ui('one', 'v1', { description: 'Blue' }), ui('two', 'v2')];
  await use('one', customs);
  assert.deepEqual(rows().map((r) => r.querySelector('.customrow').textContent), ['DefaultDeck as it comes', 'OneBlue', 'Two']);
  const radios = [...el('#setcustoms').querySelectorAll('input')];
  assert.deepEqual(radios.map((r) => r.checked), [false, true, false]);
  radios[1].checked = false;
  radios[0].checked = true;
  radios[0].dispatchEvent(new Ev('change'));
  await tick(10);
  assert.deepEqual(window.fetches.filter((x) => x.method === 'PUT' && x.url === '/api/settings').at(-1).body, { customui: '' });
  assert.equal(S.prefs.customui, '');
  await held(custom.syncCustomUi());
  assert.equal(el('#slot-sidebar-top').textContent, '', 'back to Default');
  assert.ok(el('#customadd'), 'more can be added');
});

test('one that fails to load goes back to Default here, says why, and is not tried again until picked', async () => {
  scripts['bad/v1'] = (deck) => { deck.add('header', deck.h('i', { id: 'half' }, 'x')); throw new Error('boom'); };
  answer = (m, url) => (/^\/api\/custom-ui\/bad\/v1\/ui\.js/.test(url) ? {} : undefined);
  await use('bad', [ui('bad', 'v1'), ui('bad2', 'v1')]);
  await tick(10);
  assert.equal(el('#half'), null, 'nothing of it stays');
  assert.match(el('#toasts').textContent, /Bad is off on this device.*boom/);
  assert.equal(reports().at(-1).ok, false);
  assert.match(reports().at(-1).error, /boom/);
  const tries = reports().length;
  await use('bad', [ui('bad', 'v1'), ui('bad2', 'v1')]);
  assert.equal(reports().length, tries, 'not tried again');
  assert.match(rows()[1].textContent, /tap to retry/);

  scripts['bad/v2'] = (deck) => { deck.add('header', deck.h('i', { id: 'whole' }, 'x')); };
  await use('bad', [ui('bad', 'v2')]);
  assert.ok(el('#whole'), 'a repaired version loads by itself');
  answer = () => undefined;
  await use('', []);
});

test('one that froze another page is turned off here, and a healthy page never clears that mark', async () => {
  const mark = 'deck-ui-trying-ice@v1';
  let ran = 0;
  scripts['ice/v1'] = () => { ran++; };
  scripts['fine/v1'] = () => {};
  window.localStorage.setItem(mark, `otherpage ${Date.now() - 5000}`);
  await use('fine', [ui('fine', 'v1'), ui('ice', 'v1')]);
  assert.match(window.localStorage.getItem(mark), /^otherpage /);
  await use('ice', [ui('fine', 'v1'), ui('ice', 'v1')]);
  assert.equal(ran, 0);
  assert.match(reports().at(-1).error, /froze the page/);
  window.localStorage.setItem('deck-ui-bad', '');
  await use('', [ui('fine', 'v1'), ui('ice', 'v1')]);
  await use('ice', [ui('fine', 'v1'), ui('ice', 'v1')]);
  assert.equal(ran, 1, 'picking it again retries');
  await use('', []);
});

test('an error in one button or command is shown and leaves the rest working', async () => {
  scripts['loud/v1'] = (deck) => {
    deck.add('header', deck.h('i', { id: 'stays' }, 'x'));
    deck.command({ name: 'oops', run: () => { throw new Error('bad click'); } });
  };
  await use('loud', [ui('loud', 'v1')]);
  assert.equal(custom.runCustomCommand('/oops'), true);
  await tick(5);
  assert.match(reports().at(-1).error, /\/oops: bad click/);
  assert.ok(el('#stays'));
  await use('', []);
});

test("Deck's own commands, unknown slots and unknown events are refused with the names that work", async () => {
  const errs = [];
  const tryIt = (fn) => { try { fn(); } catch (e) { errs.push(e.message); } };
  scripts['names/v1'] = (deck) => {
    tryIt(() => deck.command({ name: 'model', run() {} }));
    tryIt(() => deck.add('nowhere', deck.h('i')));
    tryIt(() => deck.on('typing', () => {}));
  };
  await use('names', [ui('names', 'v1')]);
  assert.equal(composer.isBuiltInCommand('model'), true);
  assert.match(errs[0], /Deck's own command/);
  assert.match(errs[1], /use header, sidebar-top/);
  assert.match(errs[2], /use sessions, chat, settings/);
  await use('', []);
});

test('docs/custom-ui.md names every slot and every call of the deck object', async () => {
  let api;
  scripts['doc/v1'] = (deck) => { api = deck; };
  await use('doc', [ui('doc', 'v1')]);
  const guide = require('node:fs').readFileSync(require('node:path').join(__dirname, '../docs/custom-ui.md'), 'utf8');
  for (const slot of api.slots) assert.ok(guide.includes(`\`${slot}\``), slot);
  const calls = guide.slice(guide.indexOf('| Call |'));
  for (const name of Object.keys(api).filter((k) => k !== 'slots')) assert.match(calls, new RegExp(`\`${name}\\b`), name);
  await use('', []);
});
