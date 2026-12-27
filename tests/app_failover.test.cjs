const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const page = fs.readFileSync(path.join(__dirname, '../app/www/index.html'), 'utf8');
const start = page.indexOf('const WAIT =');
const screen = () => { const els = {}; return (id) => (els[id] ||= { className: '', textContent: '', hidden: false }); };
const end = page.indexOf('/** Goes straight to', start);
assert.ok(start >= 0 && end > start, 'reach and open remain available');

function run(hosts, upUrls, h, pair, setting, deck = null) {
  const $ = screen(), msg = $('waitmsg');
  let stored = JSON.stringify(hosts);
  const ctx = {
    location: { href: '' }, sessionStorage: { setItem() {} }, localStorage: { getItem: () => null }, setTimeout, clearTimeout, AbortController,
    $, Tunnel: null, Fs: null,
    load: () => JSON.parse(stored), save: async (x) => { stored = JSON.stringify(x); },
    fetch: async (url) => { if (!upUrls.some((u) => url.startsWith(u))) throw new Error('down'); return {}; },
  };
  vm.createContext(ctx);
  vm.runInContext(`${page.slice(start, end)}\nthis.go = open; this.rows = rows; this.merge = mergeDeck; deck = ${JSON.stringify(deck)}; appPrefs = ${JSON.stringify(setting === 'off' ? { failover: false } : {})};`, ctx);
  return ctx.go(h, pair).then(() => ({ href: ctx.location.href, msg, hosts: JSON.parse(stored), rows: ctx.rows, merge: ctx.merge }));
}

test('a host with an address and an iroh key falls back to the tunnel when the address is down', async () => {
  const h = { name: 'cloud', url: 'https://cloud', key: 'K', used: 3 };
  const ctxHosts = [h];
  const msg = { className: '', textContent: '' };
  const ctx = {
    location: { href: '' }, sessionStorage: { setItem() {} }, localStorage: { getItem: () => null }, setTimeout, clearTimeout, AbortController,
    $: () => msg, Fs: null, Tunnel: { open: async ({ key }) => ({ port: key === 'K' ? 4321 : 0 }) },
    load: () => JSON.parse(JSON.stringify(ctxHosts)), save: async () => {},
    fetch: async (url) => { if (String(url).startsWith('http://127.0.0.1:4321')) return {}; throw new Error('no tailnet'); },
  };
  vm.createContext(ctx);
  vm.runInContext(`${page.slice(start, end)}\nthis.go = open; deck = null; appPrefs = {};`, ctx);
  await ctx.go(h);
  assert.equal(ctx.location.href, 'http://127.0.0.1:4321/');
});

test('a dead iroh tunnel triggers failover instead of navigating to a broken localhost port', async () => {
  const first = { name: 'cloud', url: 'https://cloud', key: 'K1', used: 3 };
  const second = { name: 'desk', url: 'https://desk', used: 2 };
  const ctxHosts = [first, second];
  const msg = { className: '', textContent: '' };
  const ctx = {
    location: { href: '' }, sessionStorage: { setItem() {} }, localStorage: { getItem: () => null }, setTimeout, clearTimeout, AbortController,
    $: () => msg, Fs: null, Tunnel: { open: async ({ key }) => ({ port: key === 'K1' ? 4321 : 0 }) },
    load: () => JSON.parse(JSON.stringify(ctxHosts)), save: async () => {},
    fetch: async (url) => { if (String(url).startsWith('https://desk')) return {}; throw new Error('dead'); },
  };
  vm.createContext(ctx);
  vm.runInContext(`${page.slice(start, end)}\nthis.go = open; deck = null; appPrefs = {};`, ctx);
  await ctx.go(first);
  assert.equal(ctx.location.href, 'https://desk/');
});

test('a newer host tap cancels an earlier in-flight open() via openSeq', async () => {
  let resolveFirst;
  const h1 = { name: 'cloud', url: 'https://cloud', used: 3 };
  const h2 = { name: 'desk', url: 'https://desk', used: 2 };
  const msg = { className: '', textContent: '' };
  const ctx = {
    location: { href: '' }, sessionStorage: { setItem() {} }, localStorage: { getItem: () => null }, setTimeout, clearTimeout, AbortController,
    $: () => msg, Tunnel: null, Fs: null,
    load: () => [h1, h2], save: async () => {},
    fetch: async (url) => url.startsWith('https://cloud') ? new Promise((r) => { resolveFirst = r; }) : {},
  };
  vm.createContext(ctx);
  vm.runInContext(`${page.slice(start, end)}\nthis.go = open; deck = null; appPrefs = {};`, ctx);
  const p1 = ctx.go(h1);
  const p2 = ctx.go(h2);
  await p2;
  assert.equal(ctx.location.href, 'https://desk/');
  resolveFirst({});
  await p1;
  assert.equal(ctx.location.href, 'https://desk/');
});

test('addHost rejects plaintext http:// addresses', () => {
  const from = page.indexOf('function addHost');
  const endAdd = page.indexOf('$("addform")', from);
  const msg = { className: '', textContent: '' };
  let saved = false;
  const ctx = {
    URL, URLSearchParams,
    $: () => msg, load: () => [], save: () => { saved = true; }, render: () => {},
    pairingLink: () => null, nameOf: (u) => new URL(u).hostname.split('.')[0],
  };
  vm.createContext(ctx);
  vm.runInContext(`${page.match(/^const say = .*$/m)[0]}\n${page.slice(from, endAdd)}\nthis.addHost = addHost;`, ctx);
  assert.equal(ctx.addHost('http://desk.x.ts.net'), false);
  assert.equal(msg.className, 'err');
  assert.equal(saved, false);
});

test('a host first saved by its iroh key merges into the Deck entry, keeping when it was used', async () => {
  const { merge, rows } = await run(hosts, ['https://cloud'], hosts[0]);
  const saved = [{ name: 'desk', url: 'iroh:K1', key: 'K1', used: 9 }];
  const d = { name: 'cloud', hosts: [{ name: 'desk', url: 'https://desk', key: 'K1' }, { name: 'box', url: 'iroh:K2', key: 'K2' }] };
  const out = merge(saved, d);
  assert.equal(out.length, 2);
  assert.deepEqual({ ...out.find((x) => x.url === 'https://desk') }, { name: 'desk', url: 'https://desk', key: 'K1', used: 9 });
  const list = rows(out, d);
  assert.equal(list.length, 1);
  assert.equal(list[0].count, 2);
});

test('the Add box and Scan take a pairing link, iroh key and code included', () => {
  const from = page.indexOf('function pairingLink');
  const ctx = { URL, URLSearchParams, nameOf: (u) => new URL(u).hostname.split('.')[0] };
  vm.createContext(ctx);
  vm.runInContext(`${page.slice(from, page.indexOf('\n}\n', from) + 2)}\nthis.p = pairingLink;`, ctx);
  assert.deepEqual({ ...ctx.p('https://desk.x.ts.net/#pair=C1&iroh=K1&name=desk') },
    { name: 'desk', url: 'https://desk.x.ts.net', key: 'K1', pair: 'C1' });
  assert.deepEqual({ ...ctx.p('deck://pair?key=K2&name=box&code=C2') }, { name: 'box', url: 'iroh:K2', key: 'K2', pair: 'C2' });
  assert.deepEqual({ ...ctx.p('https://desk.x.ts.net/#pair=C3') }, { name: 'desk', url: 'https://desk.x.ts.net', pair: 'C3' });
  assert.equal(ctx.p('https://desk.x.ts.net/'), null);
  assert.equal(ctx.p('not a link'), null);
});

async function boot({ hosts = [], hash = '', up = [] } = {}) {
  const script = page.slice(page.indexOf('<script>') + 8, page.lastIndexOf('</script>'));
  const els = new Map(), store = new Map(hosts.length ? [['deck-app-hosts', JSON.stringify(hosts)]] : []);
  const el = () => ({ hidden: false, value: '', textContent: '', className: '', style: {}, showModal() {}, close() {}, kids: [],
    append(...k) { this.kids.push(...k); }, replaceChildren(...k) { this.kids = k; } });
  const get = (id) => els.get(id) || els.set(id, el()).get(id);
  const ctx = {
    document: { getElementById: get, createElement: el, addEventListener() {}, visibilityState: 'visible' },
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) },
    location: { hash, pathname: '/', href: '' }, history: { replaceState() {} }, window: { addEventListener() {} },
    navigator: {}, setTimeout, clearTimeout, AbortController, URL, URLSearchParams, console,
    fetch: async (url) => { if (up.some((u) => String(url).startsWith(u))) return {}; throw new Error('down'); },
  };
  vm.createContext(ctx);
  vm.runInContext(script, ctx);
  await new Promise((r) => setTimeout(r, 30));
  return { href: ctx.location.href, pairing: !get('home').hidden, failed: !get('waitacts').hidden, get, ctx, up };
}

test('the app goes straight to the last used Deck and never lists hosts', async () => {
  assert.doesNotMatch(page, /id="list"/);
  const r = await boot({ hosts, up: ['https://cloud', 'https://desk'] });
  assert.equal(r.href, 'https://cloud/');
  assert.equal(r.pairing, false);
});

test('with no Deck yet the app shows pairing', async () => {
  const r = await boot();
  assert.deepEqual([r.href, r.pairing, r.failed], ['', true, false]);
});

test('Deck pages can open pairing, also by the link older Decks use', async () => {
  for (const hash of ['#pair', '#hosts']) {
    const r = await boot({ hosts, hash, up: ['https://cloud'] });
    assert.deepEqual([r.href, r.pairing], ['', true]);
  }
});

test('the pairing screen can open or remove a saved machine; the start screen lists none', async () => {
  const r = await boot({ hosts, hash: '#pair', up: ['https://desk'] });
  const names = () => r.get('savedrows').kids.map((row) => row.kids[0].textContent);
  assert.deepEqual(names(), ['cloud', 'desk', 'laptop']);
  const drop = async (answer) => {
    const done = r.get('savedrows').kids[2]?.kids[1].onclick();
    r.get(answer).onclick();
    await done;
  };
  await drop('askno');
  assert.equal(names().length, 3);
  await drop('askyes');
  assert.deepEqual(names(), ['cloud', 'desk']);
  assert.doesNotMatch(r.ctx.localStorage.getItem('deck-app-hosts'), /laptop/);
  r.get('savedrows').kids[1].kids[0].onclick();
  await new Promise((done) => setTimeout(done, 30));
  assert.equal(r.ctx.location.href, 'https://desk/');
  assert.equal((await boot()).get('saved').hidden, true);
});

test('when nothing answers the app offers Try again, which connects once a host is back', async () => {
  const r = await boot({ hosts });
  assert.deepEqual([r.href, r.pairing, r.failed], ['', false, true]);
  r.up.push('https://desk');
  r.get('retry').onclick();
  await new Promise((done) => setTimeout(done, 30));
  assert.equal(r.ctx.location.href, 'https://desk/');
});

test("the app's own QR reader decodes a host's pairing code (no Play Services needed)", () => {
  const jsQR = require('../app/www/vendor/jsQR.js');
  const rows = JSON.parse(fs.readFileSync(path.join(__dirname, 'pair_qr.json'), 'utf8'));
  const k = 6, n = rows.length * k, px = new Uint8ClampedArray(n * n * 4);
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
    const v = rows[Math.floor(y / k)][Math.floor(x / k)] === '1' ? 0 : 255;
    px.set([v, v, v, 255], (y * n + x) * 4);
  }
  assert.match(jsQR(px, n, n).data, /#pair=C1&iroh=814f.*&name=desk$/);
});

test('the app asks in its own dialog, never the system confirm', () => {
  const script = page.slice(page.indexOf('<script>'));
  assert.doesNotMatch(script, /\bconfirm\(/);
  assert.match(page, /<dialog id="ask">/);
});

const deck = { name: 'cloud', hosts: [{ name: 'cloud', url: 'https://cloud' }, { name: 'desk', url: 'https://desk' }] };

test('the Deck\'s hosts show as one row named after the Deck; other hosts keep their own', async () => {
  const { rows } = await run(hosts, ['https://cloud'], hosts[0], undefined, undefined, deck);
  const list = rows(hosts, deck);
  assert.equal(list.length, 2);
  assert.equal(list.find((r) => r.deck).name, 'cloud');
  assert.equal(list.find((r) => r.deck).count, 2);
  assert.equal(list.find((r) => !r.deck).name, 'laptop');
});

test("a Deck host falls back only to the Deck's other hosts", async () => {
  assert.equal((await run(hosts, ['https://desk', 'https://laptop'], hosts[0], undefined, undefined, deck)).href, 'https://desk/');
  const r = await run(hosts, ['https://laptop'], hosts[0], undefined, undefined, deck);
  assert.equal(r.href, '');
  assert.match(r.msg.textContent, /Can't reach your Deck \(cloud, desk\)/);
});

const hosts = [
  { name: 'cloud', url: 'https://cloud', used: 3 },
  { name: 'desk', url: 'https://desk', used: 2 },
  { name: 'laptop', url: 'https://laptop', used: 1 },
];

test('the chosen host opens when it answers', async () => {
  const r = await run(hosts, ['https://cloud', 'https://desk'], hosts[0]);
  assert.equal(r.href, 'https://cloud/');
});

test('a host that is down hands over to the most recently used one that answers', async () => {
  const r = await run(hosts, ['https://laptop', 'https://desk'], hosts[0]);
  assert.equal(r.href, 'https://desk/');
  assert.ok(r.hosts.find((x) => x.name === 'desk').used > 3, 'the host that opened becomes the last used');
});

test('nothing answering says so', async () => {
  const r = await run(hosts, [], hosts[0]);
  assert.equal(r.href, '');
  assert.match(r.msg.textContent, /Can't reach your Deck/);
});

test('pairing never fails over to another host', async () => {
  const r = await run(hosts, ['https://desk'], hosts[0], 'CODE');
  assert.equal(r.href, '');
});

test('with the setting off, a down host just says so', async () => {
  const r = await run(hosts, ['https://desk'], hosts[0], undefined, 'off');
  assert.equal(r.href, '');
  assert.match(r.msg.textContent, /Can't reach your Deck \(cloud\)/);
});
