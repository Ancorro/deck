const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const page = fs.readFileSync(path.join(__dirname, '../app/www/index.html'), 'utf8');
const java = fs.readFileSync(path.join(__dirname, '../app/native/MainActivity.java'), 'utf8');
const KEY = 'a'.repeat(64);
const fn = (name) => {
  const i = page.indexOf(`function ${name}(`);
  assert.ok(i >= 0, `${name} exists`);
  return page.slice(page.lastIndexOf('\n', i) + 1, page.indexOf('\n}\n', i) + 2);
};

function reachCtx(up) {
  const tried = [];
  const ctx = {
    setTimeout, clearTimeout, AbortController, URL,
    Tunnel: { open: async () => ({ port: 4321 }) },
    fetch: async (url) => { tried.push(String(url)); if (up.some((u) => String(url).startsWith(u))) return {}; throw new Error('down'); },
  };
  vm.createContext(ctx);
  vm.runInContext(`const WAIT = 50, TUNNEL_WAIT = 50;\n${fn('probe')}\n${fn('reach')}\nthis.reach = reach;`, ctx);
  return { ctx, tried };
}

test('a host with an iroh key and a Tailscale address connects over iroh first', async () => {
  const { ctx, tried } = reachCtx(['http://127.0.0.1:4321', 'https://cloud.ts.net']);
  assert.equal(await ctx.reach({ url: 'https://cloud.ts.net', key: KEY }), 'http://127.0.0.1:4321');
  assert.ok(tried[0].startsWith('http://127.0.0.1:4321'), `iroh tried first, got ${tried}`);
});

test('a host falls back to its Tailscale address when the iroh tunnel is down', async () => {
  const { ctx } = reachCtx(['https://cloud.ts.net']);
  assert.equal(await ctx.reach({ url: 'https://cloud.ts.net', key: KEY }), 'https://cloud.ts.net');
});

test('a Tailscale pairing link keeps the iroh key and the address as a fallback', () => {
  const ctx = { URL, URLSearchParams, nameOf: (u) => new URL(u).hostname.split('.')[0] };
  vm.createContext(ctx);
  vm.runInContext(`${fn('pairingLink')}\nthis.parse = pairingLink;`, ctx);
  const h = ctx.parse(`https://cloud.x.ts.net:8787/#pair=ABC&iroh=${KEY}&name=cloud`);
  assert.deepEqual({ ...h }, { name: 'cloud', url: 'https://cloud.x.ts.net:8787', key: KEY, pair: 'ABC' });
  const d = ctx.parse(`deck://pair?key=${KEY}&name=desk&code=XYZ`);
  assert.deepEqual({ ...d }, { name: 'desk', url: `iroh:${KEY}`, key: KEY, pair: 'XYZ' });
});

test('a camera-opened Tailscale pairing link hands its pair code and iroh key to the launcher', () => {
  const body = java.slice(java.indexOf('private void toList(Uri link)'));
  for (const p of ['"pair"', '"iroh"', '"name"']) assert.ok(body.includes(`linkParam(link, ${p})`), `toList reads ${p}`);
  assert.match(java, /getEncodedFragment\(\)/, 'link params are read from the #fragment the pairing QR uses');
});
