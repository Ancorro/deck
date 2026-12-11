const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(root, p), 'utf8');

function makeNode(tag, attrs = {}, children = []) {
  const classes = new Set((attrs.class || '').split(/\s+/).filter(Boolean));
  const node = {
    tagName: tag.toUpperCase(),
    attrs: { ...attrs },
    children: [],
    hidden: 'hidden' in attrs,
    disabled: Boolean(attrs.disabled),
    scrollTop: 0,
    scrollHeight: 100,
    clientHeight: 100,
    innerHTML: '',
    textContent: '',
    classList: {
      toggle(c, on) { if (on === undefined) { classes.has(c) ? classes.delete(c) : classes.add(c); } else if (on) classes.add(c); else classes.delete(c); },
      contains(c) { return classes.has(c); },
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
    },
    append(...xs) {
      for (const x of xs) {
        if (x == null || x === false || x === '') continue;
        if (typeof x === 'string') { this.textContent += x; continue; }
        this.children.push(x);
      }
    },
    replaceChildren(...xs) {
      this.children = [];
      this.textContent = '';
      this.append(...xs);
    },
    querySelector(sel) {
      if (sel.startsWith('.')) {
        const cls = sel.slice(1);
        for (const c of this.children) {
          if (c.classList?.contains(cls)) return c;
          const hit = c.querySelector?.(sel);
          if (hit) return hit;
        }
      }
      return null;
    },
    findAll(cls) {
      const out = [];
      for (const c of this.children) {
        if (c.classList?.contains(cls)) out.push(c);
        if (c.findAll) out.push(...c.findAll(cls));
      }
      return out;
    },
    click() { this.attrs.onclick?.(); },
  };
  node.append(...children);
  return node;
}

test('09-composer.js exposes /btw in SLASH_COMMANDS, handles empty /btw reopen, and Escape dismisses open /btw', () => {
  const js = read('deck/static/app/09-composer.js');
  assert.match(js, /\{\s*name:\s*"btw",\s*desc:\s*"Ask a quick side question without adding to chat history"\s*\}/);
  assert.match(js, /if\s*\(hasOpenBtw\(\)\)\s*\{\s*dismissOpenBtw\(\);\s*\}/);
  assert.match(js, /if\s*\(!reopenBtw\(S\.chatView\)\)\s*toast\("Usage: \/btw <question>"\)/);
  assert.match(js, /if\s*\(isDraft\(target\)\)\s*\{\s*toast\("Send a first message before using \/btw"\);/);
});

test('07-chat.js renders streaming /btw overlay, supports history paging, stop, copy, dismiss, and reopen without polluting main chat', () => {
  const js = read('deck/static/app/07-chat.js');
  const slice = js.slice(js.indexOf('function btwPrimaryAction('), js.indexOf('function askOtherControls('));
  const sentWs = [];
  const copied = [];
  const toasts = [];
  const v = {
    btwEl: makeNode('div', { class: 'chatbtw', hidden: '' }),
    btws: [],
    btwIdx: -1,
    socket: { readyState: 1, send: (s) => sentWs.push(JSON.parse(s)) },
  };
  const ctx = {
    h: (tag, attrs, ...kids) => makeNode(tag, attrs, kids),
    chatMarkdown: (t) => `<md>${t}</md>`,
    copyText: async (t) => { copied.push(t); },
    toast: (t) => toasts.push(t),
    S: { chatView: v },
    sidePane: { view: null },
    ALL_PANES: [{ view: v }, { view: null }],
    document: { activeElement: null },
  };
  vm.createContext(ctx);
  vm.runInContext(`${slice}\nthis.renderBtw = renderBtw; this.dismissBtw = dismissBtw; this.reopenBtw = reopenBtw; this.hasOpenBtw = hasOpenBtw; this.dismissOpenBtw = dismissOpenBtw;`, ctx);

  // Start a working /btw
  v.btws.push({ id: 'btw-1', q: 'What port?', text: '', status: 'working', dismissed: false });
  v.btwIdx = 0;
  ctx.renderBtw(v);
  assert.equal(v.btwEl.hidden, false);
  assert.equal(ctx.hasOpenBtw(), true);
  assert.ok(v.btwEl.querySelector('.btwwait'));
  // Stop sends btw_abort
  const stopBtn = v.btwEl.querySelector('.btwstop');
  assert.ok(stopBtn);
  stopBtn.click();
  assert.deepEqual(sentWs.pop(), { t: 'btw_abort', id: 'btw-1' });

  // Stream text and finish
  v.btws[0].text = 'Port **8787**';
  v.btws[0].status = 'done';
  ctx.renderBtw(v);
  assert.equal(v.btwEl.querySelector('.cprose').innerHTML, '<md>Port **8787**</md>');

  // Add a second /btw and verify pager
  v.btws.push({ id: 'btw-2', q: 'Second?', text: 'Yes', status: 'done', dismissed: false });
  v.btwIdx = 1;
  ctx.renderBtw(v);
  assert.equal(v.btwEl.querySelector('.btwcount').textContent, '2/2');
  const navBtns = v.btwEl.findAll('btwnavbtn');
  navBtns[0].click(); // Previous
  assert.equal(v.btwIdx, 0);
  assert.equal(v.btwEl.querySelector('.btwcount').textContent, '1/2');

  // Dismiss via Escape helper sends btw_dismiss and hides overlay
  assert.equal(ctx.dismissOpenBtw(), true);
  assert.equal(v.btwEl.hidden, true);
  assert.equal(ctx.hasOpenBtw(), false);
  assert.deepEqual(sentWs.pop(), { t: 'btw_dismiss', id: 'btw-1' });

  // Reopen brings back the latest /btw
  assert.equal(ctx.reopenBtw(v), true);
  assert.equal(v.btwIdx, 1);
  assert.equal(v.btwEl.hidden, false);
});

test('07-chat.js Split Chat right pane handles /btw without setting optimistic working', () => {
  const js = read('deck/static/app/07-chat.js');
  const submit = js.slice(js.indexOf('function submitChat2Btw('), js.indexOf('const setChatShell'));
  assert.match(submit, /btwMatch\s*=\s*\/\^\\\/btw/);
  assert.match(submit, /if\s*\(!reopenBtw\(v\)\)\s*toast\("Usage: \/btw <question>"\)/);
  // /btw branch returns before setOptimisticWorking(v, true)
  const btwIdx = submit.indexOf('submitChat2Btw(v, inp, rawVal, typed)');
  const optIdx = submit.indexOf('setOptimisticWorking(v, true)', btwIdx);
  assert.ok(btwIdx > 0 && optIdx > btwIdx);
});

test('style.css defines .chatbtw overlay layout using design tokens', () => {
  const css = read('deck/static/style.css');
  assert.match(css, /\.chatbtw\s*\{[^}]*margin:\s*4px var\(--gutter-r, var\(--gutter\)\) 6px var\(--gutter-l, var\(--gutter\)\)/);
  assert.match(css, /#chat2body \.chatbtw\s*\{/);
});
