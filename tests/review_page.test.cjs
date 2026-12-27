const test = require('node:test');
const assert = require('node:assert/strict');
const { setupDom, load, tick, Ev } = require('./frontend_dom.cjs');

const NOTE = { id: 'n1', kind: 'doc', title: 'notes.md', text: '# Hello\n\nbody', file: { name: 'notes.md', type: 'text/markdown', host: '' } };
const PDF = { id: 'p1', kind: 'doc', title: 'paper.pdf', file: { name: 'paper.pdf', type: 'application/pdf', host: '' } };

let answer = () => undefined;
const { document, window } = setupDom({ fetch: (m, url, body) => answer(m, url, body) });
let S, review;
const ready = (async () => {
  ({ S } = await load('app/01-core.js'));
  await load('app/14-start.js');
  review = await load('app/11-review.js');
  await tick(10);
})();
const el = (sel) => document.querySelector(sel);
const asked = (pattern) => window.fetches.filter((f) => pattern.test(f.url));

test('a site that refuses framing shows through the opaque proxy, with a notice and a link out', async () => {
  await ready;
  answer = (m, url) => (url.startsWith('/api/web/probe') ? { url: 'https://example.com/final', frameable: false } : undefined);
  await review.openWeb('example.com', { newTab: true });
  assert.equal(S.pane.k, 'web');
  assert.ok(asked(/^\/api\/web\/probe\?url=https%3A%2F%2Fexample\.com%2F$/).length > 0);
  const frame = el('#webbody .webtabbody:not([hidden]) iframe');
  assert.equal(frame.src, '/api/web/proxy?url=https%3A%2F%2Fexample.com%2Ffinal');
  assert.equal(frame.getAttribute('sandbox'), 'allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox');
  assert.match(el('#webbody .webnotice').textContent, /Proxied view/);
  assert.equal(el('#webaddr').value, 'https://example.com/final');
  assert.equal(el('#webout').href, 'https://example.com/final');

  const nav = (source, url) => window._ls.message.forEach((l) => l.fn({ source, data: { type: 'deck-web-nav', url } }));
  frame.contentWindow = {};
  nav({}, 'https://elsewhere.test/');
  assert.equal(el('#webaddr').value, 'https://example.com/final');
  answer = (m, url) => (url.startsWith('/api/web/probe') ? { frameable: true } : undefined);
  nav(frame.contentWindow, 'javascript:alert(1)');
  nav(frame.contentWindow, 'https://example.org/next');
  await tick(10);
  assert.equal(el('#webaddr').value, 'https://example.org/next');
  assert.equal(el('#webbody .webtabbody:not([hidden]) iframe').src, 'https://example.org/next');
});

test('a local address frames directly without asking the probe', async () => {
  await ready;
  const before = asked(/\/api\/web\/probe/).length;
  await review.openWeb('localhost:3000/app', { newTab: true });
  assert.equal(asked(/\/api\/web\/probe/).length, before);
  assert.equal(el('#webbody .webtabbody:not([hidden]) iframe').src, 'http://localhost:3000/app');
  assert.equal(el('#webtabs .webtab.on .doctabname').textContent, 'localhost:3000/app');
});

test('a Markdown document opens formatted, Source shows its text, and the choice is remembered', async () => {
  await ready;
  answer = (m, url) => (url === '/api/shelf' ? [NOTE, PDF] : url === '/api/shelf/n1' ? NOTE : undefined);
  review.setReview(true);
  await review.openDoc('n1');
  await tick(10);
  assert.equal(el('#docbody .cprose .chd-1').textContent, 'Hello');
  assert.equal(el('#docsrc').hidden, false);
  assert.equal(el('#docsrc').textContent, 'Source');
  assert.equal(el('#docreload').hidden, false);
  assert.equal(el('#docdl').hidden, false);
  el('#docsrc').click();
  assert.equal(el('#docbody pre.doctext').textContent, NOTE.text);
  assert.equal(el('#docsrc').textContent, 'Rendered');
  assert.equal(window.localStorage.getItem('deck-doc-source'), '1');
  el('#docsrc').click();
  assert.equal(window.localStorage.getItem('deck-doc-source'), '');
});

test('refresh asks the host for the open document again', async () => {
  await ready;
  const before = asked(/^\/api\/shelf\/n1$/).length;
  answer = (m, url) => (url === '/api/shelf' ? [NOTE, PDF] : url === '/api/shelf/n1' ? { ...NOTE, text: '# Changed' } : undefined);
  el('#docreload').click();
  await tick(10);
  assert.equal(asked(/^\/api\/shelf\/n1$/).length, before + 1);
  assert.equal(el('#docbody .cprose .chd-1').textContent, 'Changed');
});

test('a PDF shows a card with Download and Open, and the bar keeps Download; closing the last tab hides it', async () => {
  await ready;
  await review.openDoc('p1');
  await tick(10);
  assert.match(el('#docbody .docbinary .hint').textContent, /paper\.pdf \(PDF\)/);
  assert.equal(el('#docbody .docbinary a').href, '/api/shelf/p1/file');
  assert.equal(el('#docdl').hidden, false);
  assert.equal(el('#docsrc').hidden, true);
  for (const x of document.querySelectorAll('#doctabs .doctabx')) x.click();
  await tick(10);
  assert.equal(el('#docdl').hidden, true);
  assert.equal(el('#docsrc').hidden, true);
  assert.equal(el('#docreload').hidden, true);
  assert.match(el('#docbody .hint').textContent, /Drag something from the shelf/);
});

test('an open shelf text document is watched and reopens when its file changes', async (t) => {
  await ready;
  t.mock.timers.enable({ apis: ['setInterval'] });
  let version = 1;
  answer = (m, url) => {
    if (url === '/api/shelf') return [NOTE];
    if (url === '/api/shelf/n1') return { ...NOTE, text: `# Version ${version}` };
    if (url === '/api/shelf/n1/mtime') return { mtime: version, size: 1 };
    return undefined;
  };
  S.view = 'term';
  await review.openDoc('n1');
  await tick(10);
  t.mock.timers.tick(2000);
  await tick(10);
  version = 2;
  t.mock.timers.tick(2000);
  await tick(20);
  assert.equal(el('#docbody .cprose .chd-1').textContent, 'Version 2');
  review.setReview(false);
});

test('the proxy notice can be dismissed', async () => {
  await ready;
  answer = (m, url) => (url.startsWith('/api/web/probe') ? { frameable: false } : undefined);
  await review.openWeb('example.net', { newTab: true });
  el('#webbody .webtabbody:not([hidden]) .webnotice-x').dispatchEvent(new Ev('click'));
  assert.equal(el('#webbody .webtabbody:not([hidden]) .webnotice'), null);
});

test('discarding an edit lets the page reload again', async () => {
  await ready;
  answer = (m, url) => (url === '/api/shelf' ? [NOTE] : url === '/api/shelf/n1' ? NOTE : undefined);
  review.setReview(true);
  await review.openDoc('n1');
  await tick(10);
  el('#docedit').click();
  const ta = el('#docbody textarea');
  ta.value = 'changed';
  ta.dispatchEvent(new Ev('input'));
  assert.equal(S.docDirty, true);
  el('#docedit').click();
  el('#docedit').click();
  assert.equal(el('#docbody textarea'), null);
  assert.equal(S.docDirty, false);
  review.setReview(false);
});

test('closing an unsaved code tab lets the page reload again', async () => {
  await ready;
  const { codeTabs, setCode } = await load('app/12-code.js');
  codeTabs.push({ key: 'k', host: '', root: '/r', path: 'a.txt', name: 'a.txt', state: null, dirty: true, note: 'x' });
  S.codeDirty = true;
  setCode(true);
  el('#codetabs .doctabx').click();
  el('#codetabs .doctabx').click();
  assert.equal(codeTabs.length, 0);
  assert.equal(S.codeDirty, false);
  setCode(false);
});

test('a renamed layout replaces its input with the named button', async () => {
  await ready;
  const { saveState, applyLayout } = await load('app/02-prefs.js');
  saveState({ layouts: [{ id: 'l1', name: '1', layout: {} }] });
  applyLayout();
  el('#layouts [data-layout="l1"]').dispatchEvent(new Ev('contextmenu'));
  document.querySelector('#tabmenu button').click();
  const input = el('#layouts input');
  input.value = 'Desk';
  input.dispatchEvent(new Ev('keydown', { key: 'Enter' }));
  await tick(5);
  assert.equal(el('#layouts input'), null);
  assert.equal(el('#layouts [data-layout="l1"]').textContent, 'Desk');
  saveState({ layouts: [] });
  applyLayout();
});

test('joined Review switches between Files, Git, and Deck files and shares open tabs across strips', async () => {
  await ready;
  answer = (m, url) => (url === '/api/shelf' ? [NOTE] : url === '/api/shelf/n1' ? NOTE : undefined);
  const { codeTabs } = await load('app/12-code.js');
  codeTabs.push({ key: 'k2', host: '', root: '/r', path: 'b.js', name: 'b.js', state: null, dirty: false, note: 'x' });
  await review.openDoc('n1');
  await tick(10);
  el('#shelftabfiles').click();
  await tick(10);
  assert.deepEqual(S.pane, { k: 'code' });
  assert.equal(window.localStorage.getItem('deck-review-part'), 'code');
  assert.ok(el('#codeother').children.some((c) => c.querySelector('.doctabname')?.textContent === 'notes.md'));
  assert.ok(el('#docother').children.some((c) => c.querySelector('.doctabname')?.textContent === 'b.js'));

  el('#shelftabgit').click();
  await tick(10);
  assert.deepEqual(S.pane, { k: 'code' });
  assert.equal(el('#codetabgit').getAttribute('aria-selected'), 'true');

  el('#codetabdeck').click();
  await tick(10);
  assert.deepEqual(S.pane, { k: 'review', shelf: true });
  assert.equal(window.localStorage.getItem('deck-review-part'), 'deck');

  const { setPane } = await load('app/02-prefs.js');
  const reviewBtn = document.createElement('button');
  reviewBtn.setAttribute('data-view', 'plugin:shelf');
  document.querySelector('.tabbar').append(reviewBtn);
  setPane({ k: 'none' });
  reviewBtn.click();
  assert.deepEqual(S.pane, { k: 'review', shelf: true });
  window.localStorage.setItem('deck-review-part', 'code');
  setPane({ k: 'none' });
  reviewBtn.click();
  assert.deepEqual(S.pane, { k: 'code' });
  reviewBtn.remove();
  codeTabs.length = 0;
  setPane({ k: 'none' });
});
