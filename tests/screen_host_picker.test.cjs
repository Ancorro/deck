const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const NodeEvent = Event; // setupDom puts the stand-in DOM's Event in its place
const { setupDom, load, tick } = require('./frontend_dom.cjs');

// The Stream tab's host picker (screen.js), on the page. Each case loads screen.js afresh (a new ?case= address) over
// one shared page; `screens` is what each host's /api/screen says, `kept` the host chosen last time.
let screens = {};
const { document, window } = setupDom({
  fetch: (m, url) => {
    if (url === '/api/hosts') return { hosts: [{ name: 'home', current: true }, { name: 'desk' }, { name: 'laptop' }, { name: 'down' }] };
    if (url === '/api/screen') return screens.home || { enabled: false };
    const host = decodeURIComponent((url.match(/^\/peer\/([^/]+)\/api\/screen$/) || [])[1] || '');
    if (host === 'down') return { __status: 502 };
    if (host) return screens[host] || { enabled: false };
    return undefined;
  },
});
let n = 0;
async function page(found, kept = null) {
  screens = found;
  if (kept) window.localStorage.setItem('deck.screenhost', kept); else window.localStorage.removeItem('deck.screenhost');
  for (const id of ['#screenhost', '#screentab']) document.querySelector(id).hidden = true;
  await load(`screen.js?case=${++n}`);
  await tick(10);
  const sel = document.querySelector('#screenhost');
  return { sel, tab: document.querySelector('#screentab'), options: sel.children.map((o) => [o.textContent, o.value]) };
}

const on = (path = '/vnc/websockify') => ({ enabled: true, path, password: 'x' });

test('the picker lists every host with a screen, this one first, and skips a peer that fails', async () => {
  const { sel, options } = await page({ home: on(), desk: on() });
  assert.deepEqual(options, [['home', ''], ['desk', 'desk']]);
  assert.equal(sel.hidden, false);
  assert.equal(sel.disabled, false);
  assert.equal(sel.value, '');
});

test('a kept choice opens that host, through /peer', async () => {
  const { sel } = await page({ home: on(), desk: on() }, 'desk');
  assert.equal(sel.value, 'desk');
  assert.ok(window.fetches.some((f) => f.url === '/peer/desk/api/screen/phone'), 'the phone screen is asked of that host');
});

test('with no screen here, the first other host that has one is shown, as before', async () => {
  const { sel } = await page({ laptop: on() });
  assert.equal(sel.value, 'laptop');
  assert.equal(sel.hidden, false);
  assert.equal(sel.disabled, true);
});

test('only this host has a screen: no picker', async () => {
  const { sel, tab } = await page({ home: on() });
  assert.equal(sel.hidden, true);
  assert.equal(tab.hidden, false);
});

test('no VNC screen anywhere: Stream tab stays hidden', async () => {
  const { tab } = await page({});
  assert.equal(tab.hidden, true);
});

// noVNC comes from the CDN, so this runs screen.js's connection steps in a VM with a stand-in RFB.
test('Stop shows OFF: the closing connection is no longer current, so its own event is ignored', () => {
  const source = fs.readFileSync(path.join(__dirname, '../deck/static/screen.js'), 'utf8');
  const src = source.slice(source.indexOf('/** @param {string} text */\nfunction status('), source.indexOf('// Stream start and stop'));
  const els = { '#screenstatus': { textContent: 'LIVE' }, '#screencontrol': { checked: false } };
  class FakeRfb extends EventTarget { disconnect() { this.closed = true; } }
  const ctx = { $: (s) => els[s], inner: {}, location: { protocol: 'https:', host: 'deck.test' }, at: (p) => p,
    applyZoom() {}, syncToggle() {}, fitPhone() {}, resetZoom() { ctx.resets = (ctx.resets || 0) + 1; }, rfb: null };
  vm.createContext(ctx);
  vm.runInContext(`var rfb = null;\n${src}\nthis.openRfb = openRfb; this.disconnect = disconnect; this.cur = () => rfb;`, ctx);
  ctx.openRfb(FakeRfb, { enabled: true, path: '/vnc/websockify', password: 'x' });
  const conn = ctx.cur();
  conn.dispatchEvent(new NodeEvent('connect'));
  assert.equal(els['#screenstatus'].textContent, 'LIVE');
  ctx.disconnect();
  assert.ok(conn.closed);
  assert.equal(ctx.resets, 1);
  assert.equal(els['#screenstatus'].textContent, 'OFF');
  conn.dispatchEvent(Object.assign(new NodeEvent('disconnect'), { detail: { clean: false } }));
  assert.equal(els['#screenstatus'].textContent, 'OFF', 'not LOST: that connection was already let go');
});

test('Web, Stream, and Board share the side-by-side right pane and divider on PC, and use mobile layouts on phones', () => {
  const prefsJs = fs.readFileSync(path.join(__dirname, '../deck/static/app/02-prefs.js'), 'utf8');
  const css = fs.readFileSync(path.join(__dirname, '../deck/static/style.css'), 'utf8');
  assert.match(prefsJs, /putAfter\(\$\("#webpane"\), \$\("#view-screen"\)\);/);
  assert.match(prefsJs, /putAfter\(\$\("#view-screen"\), \$\("#view-board"\)\);/);
  assert.match(prefsJs, /putBefore\(\$\("#screengrip"\), \$\("#view-screen"\)\);/);
  assert.match(prefsJs, /putEnd\(\$\("#app"\), \$\("#view-board"\)\);/);
  assert.match(prefsJs, /web:\s*\{[\s\S]*?paneId:\s*"#webpane"/);
  assert.match(prefsJs, /screen:\s*\{[\s\S]*?paneId:\s*"#view-screen"/);
  assert.match(prefsJs, /board:\s*\{[\s\S]*?paneId:\s*"#view-board"/);
  assert.match(css, /#app\.review :is\(#docpane, #codepane, #webpane, #pluginpane, #chat2pane, #view-screen, #view-board\):not\(\[hidden\]\)/);
  assert.match(css, /#app\.screening\.scrsolo #screencol, #app\.screening\.scrsolo #docgrip \{ display: none; \}/);
});
