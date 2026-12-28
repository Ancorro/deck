const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const mdSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/08-markdown.js'), 'utf8')
  .replace(/^import\s+\{[^}]+\}\s+from\s+["'][^"']+["'];\s*$/gm, '')
  .replace(/^export\s+\{[^}]+\};\s*$/gm, '');
const chatSrc = fs.readFileSync(path.join(__dirname, '../deck/static/app/07-chat.js'), 'utf8');

function loadMarkdown({ withKatex = false } = {}) {
  const ctx = {
    copyText: () => Promise.resolve(),
    window: withKatex ? { katex: { renderToString: (s) => `<span class="katex">${s}</span>` } } : {},
  };
  vm.createContext(ctx);
  vm.runInContext(mdSrc + '\nthis.chatMarkdown = chatMarkdown;', ctx);
  return ctx.chatMarkdown;
}

function makeNode(tag, attrs = {}, ...kids) {
  const dataset = {};
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith('data-')) dataset[k.slice(5)] = String(v);
  }
  const el = {
    tag,
    attrs,
    className: attrs.class || '',
    hidden: 'hidden' in attrs,
    dataset,
    children: [],
    parentNode: null,
    _text: '',
    _html: '',
    get isConnected() {
      let cur = this;
      while (cur.parentNode) cur = cur.parentNode;
      return !!cur._root;
    },
    get textContent() {
      if (this._html) return this._html.replace(/<[^>]+>/g, '');
      return this._text + this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join('');
    },
    set textContent(v) { this._html = ''; this._text = String(v); },
    get innerHTML() { return this._html; },
    set innerHTML(v) { this._html = String(v); this._text = ''; },
    get lastElementChild() { return this.children.at(-1) || null; },
    get previousElementSibling() {
      const sibs = this.parentNode?.children || [];
      const i = sibs.indexOf(this);
      return i > 0 ? sibs[i - 1] : null;
    },
    classList: {
      contains(c) { return el.className.split(/\s+/).includes(c); },
      add(...cs) { el.className = [...new Set([...el.className.split(/\s+/).filter(Boolean), ...cs])].join(' '); },
      toggle(c, on) {
        const set = new Set(el.className.split(/\s+/).filter(Boolean));
        if (on) set.add(c); else set.delete(c);
        el.className = [...set].join(' ');
      },
    },
    matches(sel) {
      return sel.split(',').some((part) => {
        const p = part.trim();
        if (p === '.cturn') return el.classList.contains('cturn');
        if (p === '.cturnacts') return el.classList.contains('cturnacts');
        if (p === '.cqueued') return el.classList.contains('cqueued');
        if (p === '.cmsg.user:not(.cqueued)') return el.classList.contains('cmsg') && el.classList.contains('user') && !el.classList.contains('cqueued');
        return false;
      });
    },
    append(...xs) {
      for (const x of xs.flat()) {
        if (x == null || x === false) continue;
        if (typeof x === 'object') {
          if (x.parentNode) x.parentNode.children = x.parentNode.children.filter((c) => c !== x);
          x.parentNode = this;
        }
        this.children.push(x);
      }
    },
    replaceChildren(...xs) {
      for (const c of this.children) if (c && typeof c === 'object') c.parentNode = null;
      this.children = [];
      this.append(...xs);
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      const match = (n) => {
        if (sel === '.cprose') return n.classList.contains('cprose');
        if (sel === '.cprose.live') return n.classList.contains('cprose') && n.classList.contains('live');
        if (sel === '.ctool') return n.classList.contains('ctool');
        if (sel === '.ctool, .cthink, .csteps') return n.classList.contains('ctool') || n.classList.contains('cthink') || n.classList.contains('csteps');
        if (sel === '.cqueued') return n.classList.contains('cqueued');
        if (sel === 'details.cthink' || sel === 'details.cfold' || sel === 'details.cfold[open] > summary' || sel === 'details.csteps') return false;
        const turnM = sel.match(/^:scope > \[data-turn="(.+)"\]$/);
        if (turnM) return n.parentNode === el && String(n.dataset.turn) === turnM[1];
        const actsM = sel.match(/^\.cturnacts\[data-acts="(.+)"\]$/);
        if (actsM) return n.classList.contains('cturnacts') && String(n.dataset.acts) === actsM[1];
        const barM = sel.match(/^\.cturn\[data-for="(.+)"\]$/);
        if (barM) return n.classList.contains('cturn') && String(n.dataset.for) === barM[1];
        return false;
      };
      const walk = (node) => {
        for (const c of node.children) {
          if (!c || typeof c !== 'object') continue;
          if (match(c)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    },
  };
  el.append(...kids);
  return el;
}

function loadChatBatchEnv(chatMarkdown) {
  const drawStart = chatSrc.indexOf('function trackBatchSeen(');
  const drawEnd = chatSrc.indexOf('const TOOL_KEYS =', drawStart);
  const syncStart = chatSrc.indexOf('function syncMsgClass(');
  const syncEnd = chatSrc.indexOf('function askDone(', syncStart);
  const evStart = chatSrc.indexOf('function renderLiveProse(');
  const evEnd = chatSrc.indexOf('function stampTime(', evStart);

  const box = makeNode('div', { class: 'chatlog' });
  box._root = true;
  box.scrollHeight = 0;
  box.scrollTop = 0;
  box.clientHeight = 500;

  let mdCalls = 0;
  const wrappedMd = (t, opts) => { mdCalls++; return chatMarkdown(t, opts); };

  const chatView = {
    name: 'desk/s1', box, status: makeNode('div'), stepsEl: makeNode('div'), btwEl: makeNode('div'),
    btws: [], btwIdx: -1, userHistory: [],
    msgs: new Map(), tools: new Map(), outs: new Map(), turn: 0, working: true,
  };
  const ctx = {
    h: makeNode,
    $: () => null,
    S: { prefs: {}, chatView },
    chatView,
    ALL_PANES: [{ id: 'main', view: chatView, syncToLatest: () => {}, syncWorking: () => {}, renderStatus: () => {} }],
    sidePane: { view: null },
    paneOfView: () => ({ syncToLatest: () => {}, syncWorking: () => {} }),
    chatMarkdown: wrappedMd,
    chatShown: () => chatView,
    chatToEnd: () => {},
    foldOldSteps: () => {},
    refreshBars: () => {},
    turnBar: () => {},
    deckContextBlock: () => {},
    renderLiveSteps: () => {},
    clearChatFailure: () => {},
    syncChatFailure: () => {},
    userBubble: (t) => makeNode('div', { class: 'cmsg user' }, makeNode('span', {}, t)),
    debugBlock: () => makeNode('div'),
    AGENT_FROM: /^agent\//,
    hostOf: () => 'desk',
    sentTo: () => null,
    notesChange: () => false,
    toolArg: () => '',
    toolBody: () => [],
    setToolOut: () => {},
    thinkBlock: (t) => makeNode('div', { class: 'cthink' }, t),
    chatFile: () => makeNode('div', { class: 'cfile' }),
    stepsWidget: () => makeNode('details', { class: 'csteps' }),
    saveTurn: () => {},
    copyTurn: () => {},
    foldTurn: () => {},
    cleanHistoryText: (t) => t,
    stripMentionNote: (t) => t,
    splitAttached: (t) => [t, ''],
    attachedFold: () => '',
    peerLine: () => '',
    cmdOf: () => '',
    pickStr: () => '',
    toast: () => {},
    copyText: async () => {},
    editInBox: () => {},
    resetHistoryNav: () => {},
    fitMsg: () => {},
    syncChat2HasText: () => {},
    sendWaitingNow: () => false,
    sendNowNext: null,
    classifyStatus: () => ({ limitsUpdated: false, limitKey: '' }),
    showOptimisticSending: () => {},
    refreshGit: () => {},
    fillMenu: () => {},
    chatFailure: () => {},
    askDone: () => {},
    CSS: { escape: (s) => s },
    HTMLDetailsElement: class {},
    chatBatch: false,
    liveDirty: null,
  };
  vm.createContext(ctx);
  vm.runInContext(
    [
      chatSrc.slice(drawStart, drawEnd),
      chatSrc.slice(syncStart, syncEnd),
      chatSrc.slice(evStart, evEnd),
      'this.drawChatBatch = drawChatBatch; this.chatEvent = chatEvent;',
    ].join('\n'),
    ctx
  );
  return { ...ctx, box, getMdCalls: () => mdCalls };
}

test('streaming text deltas render Markdown immediately without waiting for msg', () => {
  const md = loadMarkdown();
  const { drawChatBatch, chatView, box, getMdCalls } = loadChatBatchEnv(md);

  drawChatBatch(chatView, JSON.stringify([
    { t: 'user', text: 'hi' },
    { t: 'delta', m: 'm1', i: 0, kind: 'text', d: '## Hello\n\nThis is **bold** and ' },
    { t: 'delta', m: 'm1', i: 0, kind: 'text', d: '`code`.\n\n- item one' },
  ]), true);

  assert.equal(getMdCalls(), 1, 'multiple deltas in one batch render Markdown once');
  const msg = chatView.msgs.get('m1');
  const blk = msg.children[0];
  assert.equal(blk.className, 'cprose live');
  assert.match(blk.innerHTML, /<span class="chd chd-2">Hello<\/span>/);
  assert.match(blk.innerHTML, /<b>bold<\/b>/);
  assert.match(blk.innerHTML, /<code>code<\/code>/);
  assert.match(blk.innerHTML, /<span class="cli">/);

  const acts = box.querySelector('.cturnacts[data-acts="1"]');
  assert.equal(acts.hidden, false, 'turn controls unhide on first streaming text delta');

  drawChatBatch(chatView, JSON.stringify([
    { t: 'delta', m: 'm1', i: 0, kind: 'text', d: '\n- item two' },
  ]), true);
  assert.match(blk.innerHTML, /item two/);
  assert.equal(getMdCalls(), 2);
});

test('streaming think deltas stay plain text and msg replaces live blocks without extra live render', () => {
  const md = loadMarkdown();
  const { drawChatBatch, chatView, getMdCalls } = loadChatBatchEnv(md);

  drawChatBatch(chatView, JSON.stringify([
    { t: 'delta', m: 'm2', i: 0, kind: 'think', d: '**not bold**' },
  ]), true);
  assert.equal(getMdCalls(), 0);
  const thinkBlk = chatView.msgs.get('m2').children[0];
  assert.equal(thinkBlk.className, 'cthink live');
  assert.equal(thinkBlk.textContent, '**not bold**');
  assert.equal(thinkBlk.innerHTML, '');

  drawChatBatch(chatView, JSON.stringify([
    { t: 'delta', m: 'm3', i: 0, kind: 'text', d: '**done**' },
    { t: 'msg', m: 'm3', blocks: [{ kind: 'text', text: '**done**' }] },
  ]), true);
  assert.equal(getMdCalls(), 1);
  assert.match(chatView.msgs.get('m3').children[0].innerHTML, /<b>done<\/b>/);
});

test('live Markdown mode avoids premature Mermaid and unclosed LaTeX rendering while streaming', () => {
  const md = loadMarkdown({ withKatex: true });

  const mmdLive = md('```mermaid\ngraph TD\nA-->B\n```', { live: true });
  assert.doesNotMatch(mmdLive, /cmermaid|data-mmd="pending"/);
  assert.match(mmdLive, /<div class="ccode">/);

  const mmdFinal = md('```mermaid\ngraph TD\nA-->B\n```');
  assert.match(mmdFinal, /class="ccode cmermaid" data-mmd="pending"/);

  const unclosedLatex = md('```math\n\\frac{1}{', { live: true });
  assert.doesNotMatch(unclosedLatex, /clatexview/);
  assert.match(unclosedLatex, /<pre><code>/);

  const closedLatex = md('```math\nx^2\n```', { live: true });
  assert.match(closedLatex, /clatexview/);
  assert.match(closedLatex, /<span class="katex">x\^2<\/span>/);
});

test('file:// Markdown links and bare file:// URLs decode into clickable dialog buttons without raw href or XSS', () => {
  const md = loadMarkdown();

  const winPdf = md('[Revision - Final (diff).pdf](file:///C:/Users/alice/work/Revision%20-%20Final%20%28diff%29.pdf)');
  assert.doesNotMatch(winPdf, /href=/, 'must not emit a raw file:// anchor');
  assert.match(winPdf, /<button type="button" class="cfilelink"/);
  assert.match(winPdf, /data-file-path="C:\/Users\/alice\/work\/Revision - Final \(diff\)\.pdf"/);
  assert.match(winPdf, /title="C:\/Users\/alice\/work\/Revision - Final \(diff\)\.pdf"/);
  assert.match(winPdf, />Revision - Final \(diff\)\.pdf<\/button>/);

  const withLine = md('[notes.md](file:///C:/Users/alice/work/notes.md#L10-L20)');
  assert.match(withLine, /data-file-path="C:\/Users\/alice\/work\/notes\.md"/);
  assert.match(withLine, /data-file-line="10"/);
  assert.match(withLine, /title="C:\/Users\/alice\/work\/notes\.md:10"/);

  const posix = md('[report](file:///home/user/my%20report.pdf)');
  assert.match(posix, /data-file-path="\/home\/user\/my report\.pdf"/);

  const localhostFile = md('[log](file://localhost/var/log/app.log#L7)');
  assert.match(localhostFile, /data-file-path="\/var\/log\/app\.log"/);
  assert.match(localhostFile, /data-file-line="7"/);

  const bare = md('See file:///C:/Users/alice/work/Revision%20-%20Final%20%28diff%29.pdf for details.');
  assert.match(bare, /class="cfilelink"/);
  assert.match(bare, /data-file-path="C:\/Users\/alice\/work\/Revision - Final \(diff\)\.pdf"/);
  assert.match(bare, />Revision - Final \(diff\)\.pdf<\/button>/);

  const codeQuoted = md('Avoid `file:///C:/Users/alice/work/a.pdf` in replies.');
  assert.doesNotMatch(codeQuoted, /cfilelink/);
  assert.match(codeQuoted, /<code>file:\/\/\/C:\/Users\/alice\/work\/a\.pdf<\/code>/);

  const xss = md('[bad](file:///C:/tmp/%22onclick=%22alert(1)%3Cimg%3E)');
  assert.match(xss, /class="cfilelink"/);
  assert.doesNotMatch(xss, /onclick="alert/);
  assert.match(xss, /&quot;onclick=&quot;alert\(1\)&lt;img&gt;/);
});

test('local file links open the confirmation dialog before any download', async () => {
  const html = fs.readFileSync(path.join(__dirname, '../deck/static/index.html'), 'utf8');
  assert.match(html, /<dialog id="filedlg">[\s\S]*id="filedlgreveal"[\s\S]*Reveal in Explorer[\s\S]*id="filedlgdl"[\s\S]*Download[\s\S]*<\/dialog>/);
  const { setupDom, load, tick } = require('./frontend_dom.cjs');
  const info = { path: '/w/a.pdf', dir: '/w', name: 'a.pdf', size: 2048, type: 'application/pdf', inline: true, text: false,
    can_reveal: true, reveal_label: 'Reveal in Explorer' };
  const { document, window } = setupDom({ fetch: (m, url) => (url.includes('/api/file/info') ? info : undefined) });
  await load('app/14-start.js');
  const link = document.createElement('button');
  link.className = 'cfilelink'; link.dataset.filePath = '/w/a.pdf';
  document.body.append(link);
  link.click();
  await tick(10);
  const $ = (s) => document.querySelector(s);
  assert.equal($('#filedlg').open, true);
  assert.match($('#filedlgmeta').textContent, /^PDF · 2\.0 KB · on .* open or download this file\?$/);
  assert.equal($('#filedlgreveal').hidden, false);
  assert.equal($('#filedlgdl').hidden, false);
  assert.equal($('#filedlgopen').hidden, false);
  assert.deepEqual(window.fetches.filter((f) => f.url.includes('/api/file')).map((f) => f.url), ['/api/file/info?path=%2Fw%2Fa.pdf']);
});

test('plain local file paths in inline code and prose become clickable file dialog buttons', () => {
  const md = loadMarkdown();

  const winCode = md('Saved to `C:\\Users\\alice\\work\\advisor_brief.docx`.');
  assert.match(winCode, /<button type="button" class="cfilelink" data-file-path="C:\\Users\\alice\\work\\advisor_brief\.docx"/);
  assert.match(winCode, /<code>C:\\Users\\alice\\work\\advisor_brief\.docx<\/code><\/button>/);

  const winSpaces = md('Open `C:\\Users\\alice\\My Docs\\final brief.pdf` please.');
  assert.match(winSpaces, /data-file-path="C:\\Users\\alice\\My Docs\\final brief\.pdf"/);

  const winLine = md('See `C:/Users/alice/work/notes.md:42` and `/home/alice/report.md#L10-L20`.');
  assert.match(winLine, /data-file-path="C:\/Users\/alice\/work\/notes\.md" data-file-line="42"/);
  assert.match(winLine, /data-file-path="\/home\/alice\/report\.md" data-file-line="10"/);

  const bareWin = md('Report at C:\\Users\\alice\\work\\advisor_brief.docx, ready now.');
  assert.match(bareWin, /<button type="button" class="cfilelink" data-file-path="C:\\Users\\alice\\work\\advisor_brief\.docx"/);
  assert.match(bareWin, /, ready now\./);

  const barePosix = md('Check ~/Desktop/notes.md and (/home/alice/out.png).');
  assert.match(barePosix, /data-file-path="~\/Desktop\/notes\.md"/);
  assert.match(barePosix, /data-file-path="\/home\/alice\/out\.png"/);

  const notFiles = md('Run `git -C C:\\Users\\alice\\repo status`, check `C:\\Users\\alice\\work\\`, or visit https://example.com/home/alice/report.pdf.');
  assert.doesNotMatch(notFiles, /cfilelink/);
  assert.match(notFiles, /<a href="https:\/\/example\.com\/home\/alice\/report\.pdf"/);
});

test('fast replies keep their first streamed position and turn across batch boundaries', () => {
  const events = [
    { t: 'user', text: 'first' },
    { t: 'delta', m: 'a', i: 0, kind: 'text', d: 'one' },
    { t: 'user', text: 'follow up' },
    { t: 'msg', m: 'b', blocks: [{ kind: 'text', text: 'two' }] },
    { t: 'msg', m: 'a', blocks: [{ kind: 'text', text: 'one' }] },
  ];
  for (const split of [events.length, 2, 3, 4]) {
    const { drawChatBatch, chatView, box } = loadChatBatchEnv(loadMarkdown());
    drawChatBatch(chatView, JSON.stringify(events.slice(0, split)), true);
    if (split < events.length) drawChatBatch(chatView, JSON.stringify(events.slice(split)), true);
    const a = chatView.msgs.get('a'), b = chatView.msgs.get('b');
    assert.equal(a.dataset.turn, '1');
    assert.equal(b.dataset.turn, '2');
    assert.ok([...box.children].indexOf(a) < [...box.children].indexOf(b));
  }
});
